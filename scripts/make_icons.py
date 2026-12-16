#!/usr/bin/env python3
"""Kuro Sargas ikonų generatorius be papildomų bibliotekų (tik zlib + struct).

Piešia baltą kuro kolonėlę mėlyname fone (--primary #0b5cc4 iš app.css) ir rašo PNG:
  frontend/icons/icon-192.png, icon-512.png           – PWA „any“ (suapvalintas kvadratas)
  frontend/icons/icon-maskable-512.png               – PWA „maskable“ (visas fonas)
  android/app/src/main/res/mipmap-*/ic_launcher.png  – senų Android versijų ikona
  android/app/src/main/res/mipmap-*/ic_launcher_round.png
  android/app/src/main/res/mipmap-*/ic_launcher_foreground.png – adaptive icon (Android 8+)

Paleidimas: python3 scripts/make_icons.py
"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BG = (0x0B, 0x5C, 0xC4)
FG = (0xFF, 0xFF, 0xFF)
SS = 3  # supersampling (SS x SS mėginių pikseliui)


def _rrect(x, y, x0, y0, x1, y1, r):
    """Ar taškas suapvalintame stačiakampyje."""
    if x < x0 or x > x1 or y < y0 or y > y1:
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _seg(x, y, ax, ay, bx, by, w):
    """Ar taškas storoje atkarpoje (pusplotis w)."""
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
    px, py = ax + t * dx, ay + t * dy
    return (x - px) ** 2 + (y - py) ** 2 <= w * w


def glyph(x, y):
    """Kuro kolonėlė vienetiniame kvadrate [0,1]² (centras ~0.5, 0.5)."""
    # korpusas su „ekranėliu“
    if _rrect(x, y, 0.27, 0.20, 0.57, 0.80, 0.04) and not _rrect(x, y, 0.32, 0.26, 0.52, 0.42, 0.02):
        return True
    # pagrindas
    if _rrect(x, y, 0.22, 0.76, 0.62, 0.82, 0.015):
        return True
    # žarna: iš korpuso į dešinę, žemyn, aukštyn iki pistoleto
    w = 0.028
    if _seg(x, y, 0.57, 0.50, 0.66, 0.50, w):
        return True
    if _seg(x, y, 0.66, 0.50, 0.66, 0.66, w):
        return True
    if _seg(x, y, 0.66, 0.66, 0.74, 0.66, w):
        return True
    if _seg(x, y, 0.74, 0.66, 0.74, 0.36, w):
        return True
    if _seg(x, y, 0.74, 0.36, 0.66, 0.27, w):
        return True
    return False


def render(size, bg_shape, scale):
    """bg_shape: 'square' | 'rounded' | 'circle' | None (permatomas). scale – simbolio mastelis."""
    rows = []
    n = SS * SS
    for py in range(size):
        row = bytearray([0])  # PNG filtras „None“
        for px in range(size):
            bg_hits = fg_hits = 0
            for sy in range(SS):
                for sx in range(SS):
                    x = (px + (sx + 0.5) / SS) / size
                    y = (py + (sy + 0.5) / SS) / size
                    if bg_shape is None:
                        inside = False
                    elif bg_shape == 'square':
                        inside = True
                    elif bg_shape == 'circle':
                        inside = (x - 0.5) ** 2 + (y - 0.5) ** 2 <= 0.25
                    else:
                        inside = _rrect(x, y, 0.0, 0.0, 1.0, 1.0, 0.18)
                    gx = 0.5 + (x - 0.5) / scale
                    gy = 0.5 + (y - 0.5) / scale
                    g = glyph(gx, gy)
                    if g and (inside or bg_shape is None):
                        fg_hits += 1
                    elif inside:
                        bg_hits += 1
            a = (bg_hits + fg_hits) / n
            if a == 0:
                row += bytes((0, 0, 0, 0))
                continue
            f = fg_hits / (bg_hits + fg_hits)
            rgb = [round(BG[i] * (1 - f) + FG[i] * f) for i in range(3)]
            row += bytes((*rgb, round(a * 255)))
        rows.append(bytes(row))
    return png(size, size, b''.join(rows))


def png(w, h, raw):
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)  # 8 bit RGBA
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')


def write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    print(f'{path.relative_to(ROOT)}  {len(data)} B')


def main():
    icons = ROOT / 'frontend' / 'icons'
    write(icons / 'icon-192.png', render(192, 'rounded', 0.95))
    write(icons / 'icon-512.png', render(512, 'rounded', 0.95))
    # maskable: simbolis telpa į 80 % saugią zoną
    write(icons / 'icon-maskable-512.png', render(512, 'square', 0.78))

    res = ROOT / 'android' / 'app' / 'src' / 'main' / 'res'
    if not res.is_dir():
        print('android/ nerastas – Android ikonos praleistos')
        return
    legacy = {'mdpi': 48, 'hdpi': 72, 'xhdpi': 96, 'xxhdpi': 144, 'xxxhdpi': 192}
    for dpi, s in legacy.items():
        write(res / f'mipmap-{dpi}' / 'ic_launcher.png', render(s, 'rounded', 0.95))
        write(res / f'mipmap-{dpi}' / 'ic_launcher_round.png', render(s, 'circle', 0.85))
        # adaptive foreground: 108 dp drobė, saugi zona 66 dp skersmens
        fs = round(s * 108 / 48)
        write(res / f'mipmap-{dpi}' / 'ic_launcher_foreground.png', render(fs, None, 0.62))


if __name__ == '__main__':
    main()
