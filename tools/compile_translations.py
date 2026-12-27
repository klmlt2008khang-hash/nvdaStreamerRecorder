# -*- coding: utf-8 -*-
"""Extract gettext strings from addon/, validate PO coverage, and compile .mo catalogs."""

import ast
import gettext
import os
import pathlib
import re
import struct
from typing import Dict, List, Set, Tuple

ROOT = pathlib.Path(__file__).resolve().parent.parent
ADDON_DIR = ROOT / "addon"
PO_PATH = ADDON_DIR / "locale" / "vi" / "LC_MESSAGES" / "nvda.po"
MO_PATH = ADDON_DIR / "locale" / "vi" / "LC_MESSAGES" / "nvda.mo"

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def extract_msgids(addon_dir: pathlib.Path) -> List[str]:
    """Extract all static string arguments to ``_()`` and ``N_()`` in addon Python sources."""
    msgids: List[str] = []
    seen: Set[str] = set()
    for py_path in sorted(addon_dir.rglob("*.py")):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("_", "N_")
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                val = node.args[0].value
                if val not in seen:
                    seen.add(val)
                    msgids.append(val)
    return msgids


def _unescape_po(raw: str) -> str:
    return (
        raw.replace(r"\\", "\x00")
        .replace(r"\n", "\n")
        .replace(r"\r", "\r")
        .replace(r"\t", "\t")
        .replace(r'\"', '"')
        .replace("\x00", "\\")
    )


def parse_po(po_path: pathlib.Path) -> Dict[str, str]:
    """Parse a UTF-8 .po file into a ``{msgid: msgstr}`` mapping."""
    catalog: Dict[str, str] = {}
    cur_id: List[str] = []
    cur_str: List[str] = []
    section = None

    def _flush() -> None:
        if section is not None:
            msgid = "".join(cur_id)
            msgstr = "".join(cur_str)
            catalog[msgid] = msgstr

    for raw_line in po_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            if not line and section is not None:
                _flush()
                cur_id, cur_str, section = [], [], None
            continue
        if line.startswith("msgid "):
            _flush()
            cur_id = [_unescape_po(line[6:].strip()[1:-1])]
            cur_str = []
            section = "id"
        elif line.startswith("msgstr "):
            cur_str = [_unescape_po(line[7:].strip()[1:-1])]
            section = "str"
        elif line.startswith('"') and line.endswith('"'):
            piece = _unescape_po(line[1:-1])
            if section == "id":
                cur_id.append(piece)
            elif section == "str":
                cur_str.append(piece)

    _flush()
    return catalog


def write_mo(catalog: Dict[str, str], mo_path: pathlib.Path) -> None:
    """Write a standard GNU gettext binary ``.mo`` file (UTF-8, little-endian)."""
    entries: List[Tuple[bytes, bytes]] = []
    for k, v in catalog.items():
        if k == "" or v:
            entries.append((k.encode("utf-8"), v.encode("utf-8")))
    entries.sort(key=lambda item: item[0])

    n = len(entries)
    header_size = 28
    orig_table_offset = header_size
    trans_table_offset = orig_table_offset + n * 8
    data_offset = trans_table_offset + n * 8

    orig_offsets: List[Tuple[int, int]] = []
    trans_offsets: List[Tuple[int, int]] = []
    key_blob = bytearray()
    val_blob = bytearray()

    cur_key_pos = data_offset
    for k_bytes, _ in entries:
        orig_offsets.append((len(k_bytes), cur_key_pos))
        key_blob.extend(k_bytes)
        key_blob.append(0)
        cur_key_pos += len(k_bytes) + 1

    cur_val_pos = cur_key_pos
    for _, v_bytes in entries:
        trans_offsets.append((len(v_bytes), cur_val_pos))
        val_blob.extend(v_bytes)
        val_blob.append(0)
        cur_val_pos += len(v_bytes) + 1

    out = bytearray()
    out.extend(struct.pack("<IIIIIII", 0x950412DE, 0, n, orig_table_offset, trans_table_offset, 0, 0))
    for length, offset in orig_offsets:
        out.extend(struct.pack("<II", length, offset))
    for length, offset in trans_offsets:
        out.extend(struct.pack("<II", length, offset))
    out.extend(key_blob)
    out.extend(val_blob)

    mo_path.parent.mkdir(parents=True, exist_ok=True)
    mo_path.write_bytes(bytes(out))


def validate_and_compile() -> None:
    msgids = extract_msgids(ADDON_DIR)
    catalog = parse_po(PO_PATH)

    missing = [m for m in msgids if m not in catalog or not catalog[m].strip()]
    if missing:
        raise SystemExit(
            f"ERROR: {len(missing)} string(s) missing Vietnamese translation in {PO_PATH}:\n"
            + "\n".join(f"  - {m!r}" for m in missing)
        )

    placeholder_errors: List[str] = []
    for m in msgids:
        src_ph = sorted(_PLACEHOLDER_RE.findall(m))
        dst_ph = sorted(_PLACEHOLDER_RE.findall(catalog[m]))
        if src_ph != dst_ph:
            placeholder_errors.append(f"Placeholder mismatch for {m!r}: {src_ph} vs {dst_ph}")
    if placeholder_errors:
        raise SystemExit("\n".join(placeholder_errors))

    write_mo(catalog, MO_PATH)

    with MO_PATH.open("rb") as fp:
        tr = gettext.GNUTranslations(fp)
    for m in msgids:
        translated = tr.gettext(m)
        if not translated or translated == "":
            raise SystemExit(f"ERROR: Empty MO lookup for {m!r}")

    print(f"OK: Compiled {MO_PATH} ({len(msgids)} verified strings, 0 missing, 0 placeholder mismatches).")


if __name__ == "__main__":
    validate_and_compile()
