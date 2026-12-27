# -*- coding: utf-8 -*-
"""Build script to compile translations and package addon/ into a standard UTF-8 .nvda-addon archive."""

import hashlib
import os
import pathlib
import re
import sys
import zipfile


def _read_manifest_meta(manifest_path: pathlib.Path):
    text = manifest_path.read_text(encoding="utf-8")
    name_m = re.search(r'^\s*name\s*=\s*"?([^"\r\n]+)"?', text, re.MULTILINE)
    ver_m = re.search(r'^\s*version\s*=\s*"?([^"\r\n]+)"?', text, re.MULTILINE)
    if not name_m or not ver_m:
        raise ValueError(f"Could not parse name/version from {manifest_path}")
    return name_m.group(1).strip(), ver_m.group(1).strip()


def build() -> str:
    root = pathlib.Path(__file__).resolve().parent
    tools_dir = root / "tools"
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import compile_translations
    compile_translations.validate_and_compile()

    addon_dir = root / "addon"
    dist_dir = root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    addon_id, version = _read_manifest_meta(addon_dir / "manifest.ini")
    out_path = dist_dir / f"{addon_id}-{version}.nvda-addon"

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(addon_dir):
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
            for fn in sorted(filenames):
                if fn.endswith((".pyc", ".pyo")):
                    continue
                full_path = os.path.join(dirpath, fn)
                rel_path = os.path.relpath(full_path, addon_dir).replace("\\", "/")
                zf.write(full_path, rel_path)

    sha = hashlib.sha256(out_path.read_bytes()).hexdigest()
    print(f"Built {out_path} ({out_path.stat().st_size} bytes, sha256={sha})")
    return str(out_path)


if __name__ == "__main__":
    build()
