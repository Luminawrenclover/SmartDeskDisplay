#!/usr/bin/env python3
"""Generate compact RLE RGB565 + 8-bit Alpha C++ headers for 3D CapyLulu sprites.

Encoding format per row (pixel cursor x = 0..w-1):
  op = byte:
    (op & 0x80) == 0:
        skip (op + 1) fully transparent pixels (alpha < 8)
    (op & 0xC0) == 0x80:
        copy ((op & 0x3F) + 1) fully opaque pixels, each 2 bytes little-endian RGB565
    (op & 0xC0) == 0xC0:
        blend ((op & 0x3F) + 1) semi-transparent edge pixels, each 3 bytes:
        rgb565_lo, rgb565_hi, alpha (8..247)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SPRITE_SRC_DIR = ROOT / "assets" / "sprites" / "capylulu"
OUT_HEADER = ROOT / "src" / "capylulu_sprites.h"
WEB_SPRITE_DIR = ROOT / "server" / "static" / "sprites"

# Target native dimensions on 320x240 ST7789 IPS display (World A Editorial Depth Cover)
SPECS = [
    ("normal",    "capylulu_sprite_normal.png",    112, 138),
    ("happy",     "capylulu_sprite_happy.png",     110, 110),
    ("listening", "capylulu_sprite_listening.png", 110, 110),
    ("thinking",  "capylulu_sprite_thinking.png",  110, 110),
    ("flat",      "capylulu_sprite_flat.png",      156, 94),
    ("geek",      "capylulu_sprite_geek.png",      110, 110),
]


def rgb888_to_565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def rgb565_to_888(c: int) -> tuple[int, int, int]:
    r = ((c >> 11) & 0x1F) * 255 // 31
    g = ((c >> 5) & 0x3F) * 255 // 63
    b = (c & 0x1F) * 255 // 31
    return r, g, b


def fit_sprite(img: Image.Image, tw: int, th: int) -> Image.Image:
    rgba = img.convert("RGBA")
    alpha = rgba.split()[3]
    bbox = alpha.point(lambda v: 255 if v >= 12 else 0).getbbox()
    if bbox:
        rgba = rgba.crop(bbox)
    cw, ch = rgba.size
    # Keep 2px safe margin inside target box, bottom-aligned
    scale = min((tw - 4) / cw, (th - 4) / ch)
    nw = max(1, int(round(cw * scale)))
    nh = max(1, int(round(ch * scale)))
    resized = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    ox = (tw - nw) // 2
    oy = th - nh - 2
    canvas.paste(resized, (ox, oy), resized)
    return canvas


def encode_rle_rgba565(img: Image.Image) -> bytes:
    w, h = img.size
    px = img.load()
    out = bytearray()

    for y in range(h):
        x = 0
        while x < w:
            r, g, b, a = px[x, y]
            if a < 10:
                run = 1
                while x + run < w and run < 128 and px[x + run, y][3] < 10:
                    run += 1
                out.append(run - 1)
                x += run
            elif a >= 246:
                run = 1
                while x + run < w and run < 64 and px[x + run, y][3] >= 246:
                    run += 1
                out.append(0x80 | (run - 1))
                for k in range(run):
                    pr, pg, pb, _ = px[x + k, y]
                    c565 = rgb888_to_565(pr, pg, pb)
                    out.append(c565 & 0xFF)
                    out.append((c565 >> 8) & 0xFF)
                x += run
            else:
                run = 1
                while x + run < w and run < 64 and 10 <= px[x + run, y][3] < 246:
                    run += 1
                out.append(0xC0 | (run - 1))
                for k in range(run):
                    pr, pg, pb, pa = px[x + k, y]
                    c565 = rgb888_to_565(pr, pg, pb)
                    out.append(c565 & 0xFF)
                    out.append((c565 >> 8) & 0xFF)
                    out.append(pa)
                x += run
    return bytes(out)


def decode_rle_rgba565(data: bytes, w: int, h: int, bg_rgb: tuple[int, int, int]) -> Image.Image:
    out = Image.new("RGB", (w, h), bg_rgb)
    opx = out.load()
    idx = 0
    total = w * h
    pos = 0
    while idx < len(data) and pos < total:
        op = data[idx]
        idx += 1
        if (op & 0x80) == 0:
            pos += (op & 0x7F) + 1
        elif (op & 0xC0) == 0x80:
            run = (op & 0x3F) + 1
            for _ in range(run):
                c565 = data[idx] | (data[idx + 1] << 8)
                idx += 2
                if pos < total:
                    opx[pos % w, pos // w] = rgb565_to_888(c565)
                pos += 1
        else:
            run = (op & 0x3F) + 1
            for _ in range(run):
                c565 = data[idx] | (data[idx + 1] << 8)
                a = data[idx + 2]
                idx += 3
                if pos < total:
                    x, y = pos % w, pos // w
                    fr, fg, fb = rgb565_to_888(c565)
                    br, bgc, bb = opx[x, y]
                    inv = 255 - a
                    opx[x, y] = (
                        (br * inv + fr * a + 127) // 255,
                        (bgc * inv + fg * a + 127) // 255,
                        (bb * inv + fb * a + 127) // 255,
                    )
                pos += 1
    assert pos == total, f"Decoded {pos} != {total}"
    assert idx == len(data), f"Trailing bytes {idx} != {len(data)}"
    return out


def format_c_array(name: str, data: bytes) -> str:
    lines = [f"static const uint8_t {name}[{len(data)}] PROGMEM = {{"]
    for i in range(0, len(data), 16):
        chunk = ", ".join(f"0x{b:02X}" for b in data[i : i + 16])
        lines.append(f"  {chunk},")
    lines.append("};")
    return "\n".join(lines)


def main() -> int:
    if not SPRITE_SRC_DIR.is_dir():
        print(f"Missing source dir: {SPRITE_SRC_DIR}", file=sys.stderr)
        return 1

    WEB_SPRITE_DIR.mkdir(parents=True, exist_ok=True)
    header_parts = [
        "#pragma once",
        "#include <Arduino.h>",
        "",
        "// Auto-generated by tools/generate_pet_sprites.py",
        "// Authentic 3D blind-box CapyLulu (水豚噜噜) RLE-compressed RGB565 + 8-bit Alpha sprites",
        "",
        "struct RleAlphaSprite {",
        "  uint16_t width;",
        "  uint16_t height;",
        "  uint32_t length;",
        "  const uint8_t* data;",
        "};",
        "",
    ]

    total_bytes = 0
    qa_light = []
    qa_dark = []

    for pose, filename, tw, th in SPECS:
        src = SPRITE_SRC_DIR / filename
        img = Image.open(src)
        fitted = fit_sprite(img, tw, th)
        encoded = encode_rle_rgba565(fitted)
        total_bytes += len(encoded)
        print(f"[SPRITE] {pose:10s} {tw}x{th} -> {len(encoded):6d} bytes ({len(encoded)/1024:.1f} KB)")

        # Round-trip verification on both warm cream & dark espresso
        qa_light.append(decode_rle_rgba565(encoded, tw, th, (255, 251, 240)))
        qa_dark.append(decode_rle_rgba565(encoded, tw, th, (32, 24, 18)))

        arr_name = f"capylulu_rle_{pose}_data"
        header_parts.append(format_c_array(arr_name, encoded))
        header_parts.append(
            f"static const RleAlphaSprite CAPYLULU_SPRITE_{pose.upper()} = {{{tw}, {th}, {len(encoded)}, {arr_name}}};"
        )
        header_parts.append("")

        # Export crisp 160x160 web thumbnail for normal & happy
        if pose in ("normal", "happy"):
            thumb = fit_sprite(img, 160, 160)
            thumb.save(WEB_SPRITE_DIR / f"capylulu_{pose}.png", "PNG", optimize=True)

    OUT_HEADER.write_text("\n".join(header_parts) + "\n", encoding="utf-8")
    print(f"[DONE] Wrote {OUT_HEADER} — total Flash size: {total_bytes} bytes ({total_bytes/1024:.1f} KB)")

    # Write round-trip QA preview if requested via env var
    qa_out = os.environ.get("CAPYLULU_QA_OUT")
    if qa_out:
        canvas = Image.new("RGB", (6 * 124, 2 * 104), (255, 251, 240))
        d = ImageDraw.Draw(canvas)
        d.rectangle([0, 104, 6 * 124, 208], fill=(32, 24, 18))
        for i, (im_l, im_d) in enumerate(zip(qa_light, qa_dark)):
            ox = i * 124 + (124 - im_l.width) // 2
            oy = 104 - im_l.height - 6
            canvas.paste(im_l, (ox, oy))
            canvas.paste(im_d, (ox, oy + 104))
        canvas.save(qa_out, "PNG")
        print(f"[QA] Saved decoded RGB565 round-trip QA image: {qa_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
