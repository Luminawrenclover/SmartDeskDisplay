# Desk display fonts

`desk_text.bin` is the 16 px Chinese UI font with GB2312 and firmware UI characters.
`desk_label.bin` is the 13 px font for compact UI labels. Both use 4-bit grayscale at weight 500. The firmware falls back to LovyanGFX efontCN for characters outside these subsets.

The source is [Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc), under the included [SIL Open Font License](OFL.txt). The input font SHA-256 is `a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da`.

To regenerate the prebuilt assets, install `fonttools==4.59.2` and place `lv_font_conv@1.5.3` on `PATH`, then run `python3 tools/generate_display_fonts.py /path/to/NotoSansSC.ttf` from the project root.
