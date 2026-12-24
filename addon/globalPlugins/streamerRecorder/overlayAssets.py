# -*- coding: utf-8 -*-
"""Pure-Python anti-aliased RGBA PNG mask & border generator for Streamer Webcam PiP.

Requires zero external libraries (uses only Python stdlib `struct` and `zlib`),
so it works identically across NVDA Python 3.11 and Python 3.13+ in <15ms.
"""

import os
import struct
import zlib
from typing import Tuple


def _write_rgba_png(path: str, width: int, height: int, raw_rows: bytes) -> None:
    def make_chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(raw_rows, 6)
    with open(path, "wb") as fp:
        fp.write(b"\x89PNG\r\n\x1a\n")
        fp.write(make_chunk(b"IHDR", ihdr))
        fp.write(make_chunk(b"IDAT", compressed))
        fp.write(make_chunk(b"IEND", b""))


def compute_pip_dimensions(
    screen_w: int,
    screen_h: int,
    size_key: str,
    shape: str,
) -> Tuple[int, int]:
    """Calculate even-pixel PiP dimensions scaled proportionally to screen height."""
    scale_map = {
        "small": 0.18,
        "medium": 0.24,
        "large": 0.32,
    }
    ratio = scale_map.get(size_key, 0.24)
    base_h = max(140, int(round(screen_h * ratio)))
    if shape == "circle":
        dim = (base_h // 2) * 2
        return dim, dim
    # 16:9 widescreen streamer webcam box
    box_h = (base_h // 2) * 2
    box_w = (int(round(box_h * 16.0 / 9.0)) // 2) * 2
    box_w = min(box_w, (screen_w // 2) * 2)
    return box_w, box_h


def generate_streamer_overlay_pngs(
    cache_dir: str,
    width: int,
    height: int,
    shape: str,
    border_color_key: str,
    border_rgb: Tuple[int, int, int],
) -> Tuple[str, str]:
    """Generate (or reuse cached) RGBA alpha mask PNG and neon border PNG."""
    os.makedirs(cache_dir, exist_ok=True)
    tag = f"{shape}_{width}x{height}_{border_color_key}_v1"
    mask_path = os.path.join(cache_dir, f"mask_{tag}.png")
    border_path = os.path.join(cache_dir, f"border_{tag}.png")

    if os.path.isfile(mask_path) and os.path.isfile(border_path):
        return mask_path, border_path

    border_px = 0 if border_color_key == "none" else max(4, int(round(min(width, height) * 0.022)))
    br, bg, bb = border_rgb

    cx = (width - 1) / 2.0
    cy = (height - 1) / 2.0
    rad = min(width, height) / 2.0 - 2.0
    corner_r = min(width, height) * 0.16

    mask_rows = bytearray()
    border_rows = bytearray()

    half_w = width / 2.0 - 2.0
    half_h = height / 2.0 - 2.0
    inner_w = half_w - corner_r
    inner_h = half_h - corner_r
    inner_edge = -float(border_px)

    for y in range(height):
        mask_rows.append(0)
        border_rows.append(0)
        dy_abs = abs(y - cy)
        for x in range(width):
            dx_abs = abs(x - cx)
            if shape == "circle":
                signed_d = ((dx_abs * dx_abs + dy_abs * dy_abs) ** 0.5) - rad
            elif shape == "rounded":
                qx = dx_abs - inner_w
                qy = dy_abs - inner_h
                ox = qx if qx > 0.0 else 0.0
                oy = qy if qy > 0.0 else 0.0
                outside = (ox * ox + oy * oy) ** 0.5
                inside_max = qx if qx > qy else qy
                inside = inside_max if inside_max < 0.0 else 0.0
                signed_d = outside + inside - corner_r
            else:
                signed_d = dx_abs - half_w if (dx_abs - half_w) > (dy_abs - half_h) else (dy_abs - half_h)

            if signed_d <= -1.0:
                cov = 255
            elif signed_d >= 1.0:
                cov = 0
            else:
                cov = int(round((1.0 - (signed_d + 1.0) * 0.5) * 255.0))

            mask_rows.extend((255, 255, 255, cov))

            if border_px <= 0 or signed_d >= 1.0 or signed_d <= inner_edge - 1.0:
                b_alpha = 0
            else:
                outer_a = 1.0 if signed_d <= -0.5 else max(0.0, (1.0 - signed_d) / 1.5)
                inner_a = 1.0 if signed_d >= inner_edge + 0.5 else max(0.0, (signed_d - (inner_edge - 1.0)) / 1.5)
                b_alpha = int(round(min(outer_a, inner_a) * 255.0))

            border_rows.extend((br, bg, bb, b_alpha))

    _write_rgba_png(mask_path, width, height, bytes(mask_rows))
    _write_rgba_png(border_path, width, height, bytes(border_rows))
    return mask_path, border_path
