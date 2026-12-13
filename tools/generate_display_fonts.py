"""Generate the firmware's LovyanGFX bitmap fonts from Noto Sans SC.

Usage: python3 tools/generate_display_fonts.py /path/to/NotoSansSC.ttf
Requires FontTools and lv_font_conv on PATH (see assets/fonts/README.md).
"""

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "assets" / "fonts"


def gb2312_characters():
    for lead in range(0xA1, 0xF8):
        for trail in range(0xA1, 0xFF):
            character = bytes((lead, trail)).decode("gb2312", errors="ignore")
            if character:
                yield character


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("font", type=Path)
    args = parser.parse_args()

    font = TTFont(args.font, recalcTimestamp=False)
    font = instantiateVariableFont(font, {"wght": 500}, inplace=True)
    available = font.getBestCmap()
    ui_characters = set("°℃→↑↓…—“”‘’·")
    for source in (ROOT / "src").glob("*.cpp"):
        ui_characters.update(ch for ch in source.read_text(encoding="utf-8") if ord(ch) >= 32)
    codepoints = set(range(32, 127)) | {ord(ch) for ch in ui_characters}
    full_codepoints = codepoints | {ord(ch) for ch in gb2312_characters()}

    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp_dir:
        medium_font = Path(temp_dir) / "medium.ttf"
        font.save(medium_font)
        for size, name, characters in (
            (13, "desk_label", codepoints),
            (16, "desk_text", full_codepoints),
        ):
            ranges = ",".join(str(cp) for cp in sorted(characters.intersection(available)))
            subprocess.run(
                ["lv_font_conv", "--font", str(medium_font), "--range", ranges,
                 "--size", str(size), "--bpp", "4", "--no-kerning", "--format", "bin",
                 "--output", str(OUTPUT / f"{name}.bin")],
                check=True,
            )


if __name__ == "__main__":
    main()
