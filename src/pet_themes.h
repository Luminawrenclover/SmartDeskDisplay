#pragma once
#include <Arduino.h>
#include <stdint.h>

// Compile-time RGB888 -> RGB565 converter
static constexpr uint16_t rgb565c(uint8_t r, uint8_t g, uint8_t b) {
  return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}

enum PetThemeId : uint8_t {
  PET_THEME_CAPYLULU = 0,       // 01 · 水豚噜噜 · 鼠尾草双拼 (方案一 · 日间冷暖互补)
  PET_THEME_CAPYLULU_DARK = 1,  // 02 · 水豚暗橱窗 · 微光暗调 (方案二 · 暖炭黑聚光灯)
  PET_THEME_MATCHA_FROG = 2,    // 03 · 抹茶小青蛙 · 奶杏双拼 (方案一)
  PET_THEME_SHIBA = 3,          // 04 · 红领巾阿柴 · 晴空双拼 (方案一)
  PET_THEME_RETRO_BOT = 4,      // 05 · 复古掌机崽 · 薄荷双拼 (方案一)
  PET_THEME_ASTRO_DARK = 5,     // 06 · 像素宇航员 · 星舰暗橱窗 (方案二 · 深空聚光灯)
  PET_THEME_COUNT = 6
};

enum PetPose : uint8_t {
  POSE_NORMAL = 0,
  POSE_HAPPY,
  POSE_LISTENING,
  POSE_THINKING,
  POSE_FLAT,
  POSE_GEEK
};

struct PetPalette {
  uint16_t bg;          // 主基准底色（单色视图/回退使用）
  uint16_t bgTop;       // 垂直建筑材质渐变顶色 (World A Editorial Depth Cover)
  uint16_t bgBot;       // 垂直建筑材质渐变底色
  uint16_t sheenCol;    // 柔和定向环境光色调（非装饰圆圈）
  uint8_t  sheenAlpha;  // 定向环境光峰值透明度 (0..255)
  uint16_t stageBg;     // 兼容字段 / 暗调次级舞台色
  uint16_t stageHalo;   // 兼容字段 / 柔和聚光中心色
  uint16_t floorBg;     // 兼容字段 / 地面参考色
  uint16_t cardBg;      // 卡片/弹窗填充色
  uint16_t cardAlt;     // 次级表面色
  uint16_t border;      // 1px 建筑发丝线色
  uint16_t ink;         // 主文字与巨幅时钟色
  uint16_t subInk;      // 次级日期/天气/次要排班色
  uint16_t mutedInk;    // 弱化标签色 ("今日"/"明日")
  uint16_t accent;      // 主强调色 (时钟冒号 / 今日微圆点)
  uint16_t accentSoft;  // 浅强调底色 (日历今日高亮格)
  uint16_t accent2;     // 辅强调色 (明日微圆点 / 休息 / 在线)
  uint16_t onAccent;    // 强调表面文字色
  uint16_t waveBg;      // 底部声浪/网速深底舱
  uint16_t waveHi;      // 声浪主柱色
  uint16_t waveLo;      // 声浪副柱色
  uint16_t shadowCol;   // 角色脚底接触阴影基准色
  uint8_t  shadowAlpha; // 角色脚底接触阴影峰值透明度
  bool isDark;          // false -> 画廊浅调材质; true -> 曜石暗调材质
};

struct PetThemeSpec {
  PetThemeId id;
  const char* slug;
  const char* displayName;
  bool useCapy3D;
  PetPalette palette;
};

// 6 套 Impeccable 旗舰建筑材质色板（World A · iOS 景深画报，全系适配 ST7789 IPS 背光物理特性）
static const PetThemeSpec PET_THEMES[PET_THEME_COUNT] = {
  // 01 · 水豚噜噜 · 暖石灰画廊 (A1：Gallery Limestone — 温润石灰石渐变 × 焦糖陶土冒号)
  {
    PET_THEME_CAPYLULU,
    "capylulu",
    "水豚噜噜",
    true,
    {
      rgb565c(240, 236, 229), // bg         #F0ECE5
      rgb565c(244, 241, 235), // bgTop      #F4F1EB Warm Limestone Top
      rgb565c(232, 227, 217), // bgBot      #E8E3D9 Warm Limestone Base
      rgb565c(255, 253, 248), // sheenCol   Directional Window Daylight
      92,                     // sheenAlpha
      rgb565c(235, 230, 221), // stageBg
      rgb565c(248, 245, 239), // stageHalo
      rgb565c(224, 218, 208), // floorBg
      rgb565c(250, 248, 244), // cardBg     #FAF8F4
      rgb565c(229, 224, 214), // cardAlt
      rgb565c(210, 203, 192), // border     #D2CBC0 1px Hairline
      rgb565c(30,  27,  24),  // ink        #1E1B18 Architectural Charcoal
      rgb565c(116, 108, 98),  // subInk     #746C62 Warm Taupe
      rgb565c(146, 138, 128), // mutedInk   #928A80 Muted Stone
      rgb565c(198, 92,  38),  // accent     #C65C26 Burnt Terracotta
      rgb565c(248, 235, 222), // accentSoft
      rgb565c(86,  132, 98),  // accent2    #568462 Botanical Sage
      rgb565c(255, 255, 255), // onAccent
      rgb565c(28,  25,  23),  // waveBg     #1C1917
      rgb565c(218, 114, 52),  // waveHi
      rgb565c(238, 192, 116), // waveLo
      rgb565c(60,  50,  38),  // shadowCol
      62,                     // shadowAlpha
      false
    }
  },
  // 02 · 水豚暗橱窗 · 丝绒曜石黑 (A2：Velvet Obsidian — 博物馆暗炭黑 × 暖琥珀定向顶光)
  {
    PET_THEME_CAPYLULU_DARK,
    "capylulu_dark",
    "水豚暗橱窗",
    true,
    {
      rgb565c(16,  15,  14),  // bg         #100F0E
      rgb565c(21,  20,  19),  // bgTop      #151413 Velvet Obsidian Top
      rgb565c(11,  10,  10),  // bgBot      #0B0A0A Velvet Obsidian Base
      rgb565c(140, 96,  52),  // sheenCol   Warm Gallery Ceiling Graze
      48,                     // sheenAlpha
      rgb565c(32,  28,  24),  // stageBg
      rgb565c(164, 112, 56),  // stageHalo
      rgb565c(9,   8,   8),   // floorBg
      rgb565c(28,  26,  24),  // cardBg     #1C1A18
      rgb565c(40,  37,  33),  // cardAlt
      rgb565c(46,  43,  39),  // border     #2E2B27 1px Hairline
      rgb565c(238, 232, 221), // ink        #EEE8DD Warm Alabaster
      rgb565c(154, 146, 136), // subInk     #9A9288 Muted Sand
      rgb565c(116, 109, 100), // mutedInk   #746D64 Ash Stone
      rgb565c(224, 132, 54),  // accent     #E08436 Warm Amber Gold
      rgb565c(52,  39,  26),  // accentSoft
      rgb565c(112, 174, 132), // accent2    #70AE84 Soft Sage
      rgb565c(18,  16,  15),  // onAccent
      rgb565c(22,  20,  18),  // waveBg
      rgb565c(224, 132, 54),  // waveHi
      rgb565c(242, 206, 138), // waveLo
      rgb565c(0,   0,   0),   // shadowCol
      142,                    // shadowAlpha
      true
    }
  },
  // 03 · 抹茶小青蛙 · 京都和纸石 (Washi Matcha Stone)
  {
    PET_THEME_MATCHA_FROG,
    "matcha_frog",
    "抹茶小青蛙",
    false,
    {
      rgb565c(239, 241, 235), // bg
      rgb565c(243, 245, 240), // bgTop      Washi Mist Top
      rgb565c(229, 233, 223), // bgBot      Washi Mist Base
      rgb565c(255, 255, 250), // sheenCol
      88,                     // sheenAlpha
      rgb565c(232, 236, 226), // stageBg
      rgb565c(246, 249, 242), // stageHalo
      rgb565c(220, 226, 214), // floorBg
      rgb565c(250, 251, 248), // cardBg
      rgb565c(224, 232, 220), // cardAlt
      rgb565c(204, 210, 198), // border
      rgb565c(26,  34,  28),  // ink        Deep Moss Ink
      rgb565c(102, 112, 102), // subInk
      rgb565c(136, 146, 134), // mutedInk
      rgb565c(69,  127, 84),  // accent     #457F54 Kyoto Matcha
      rgb565c(228, 239, 228), // accentSoft
      rgb565c(204, 96,  66),  // accent2    Persimmon Coral
      rgb565c(255, 255, 255), // onAccent
      rgb565c(25,  32,  26),  // waveBg
      rgb565c(88,  166, 106), // waveHi
      rgb565c(226, 116, 82),  // waveLo
      rgb565c(38,  48,  38),  // shadowCol
      58,                     // shadowAlpha
      false
    }
  },
  // 04 · 红领巾阿柴 · 暖陶白瓷 (Warm Ceramic Ivory)
  {
    PET_THEME_SHIBA,
    "shiba",
    "红领巾阿柴",
    false,
    {
      rgb565c(240, 237, 232), // bg
      rgb565c(245, 242, 237), // bgTop
      rgb565c(232, 227, 219), // bgBot
      rgb565c(255, 253, 249), // sheenCol
      90,                     // sheenAlpha
      rgb565c(234, 230, 224), // stageBg
      rgb565c(248, 246, 241), // stageHalo
      rgb565c(222, 217, 210), // floorBg
      rgb565c(251, 249, 246), // cardBg
      rgb565c(229, 225, 220), // cardAlt
      rgb565c(210, 205, 197), // border
      rgb565c(34,  28,  24),  // ink        Espresso Ink
      rgb565c(114, 106, 98),  // subInk
      rgb565c(146, 138, 130), // mutedInk
      rgb565c(201, 70,  50),  // accent     #C94632 Vermilion Bandana
      rgb565c(250, 234, 231), // accentSoft
      rgb565c(74,  123, 166), // accent2    Slate Sky
      rgb565c(255, 255, 255), // onAccent
      rgb565c(30,  26,  24),  // waveBg
      rgb565c(208, 76,  56),  // waveHi
      rgb565c(227, 151, 71),  // waveLo
      rgb565c(56,  46,  38),  // shadowCol
      58,                     // shadowAlpha
      false
    }
  },
  // 05 · 复古掌机崽 · 阳极氧化石 (Anodized DMG Stone)
  {
    PET_THEME_RETRO_BOT,
    "retro_bot",
    "复古掌机崽",
    false,
    {
      rgb565c(234, 235, 228), // bg
      rgb565c(239, 240, 234), // bgTop
      rgb565c(226, 228, 218), // bgBot
      rgb565c(252, 253, 248), // sheenCol
      82,                     // sheenAlpha
      rgb565c(226, 230, 220), // stageBg
      rgb565c(242, 245, 236), // stageHalo
      rgb565c(214, 219, 208), // floorBg
      rgb565c(247, 248, 244), // cardBg
      rgb565c(221, 228, 218), // cardAlt
      rgb565c(199, 205, 195), // border
      rgb565c(26,  38,  29),  // ink        Graphite Pine
      rgb565c(94,  108, 96),  // subInk
      rgb565c(130, 142, 132), // mutedInk
      rgb565c(53,  122, 92),  // accent     #357A5C Emerald
      rgb565c(222, 237, 228), // accentSoft
      rgb565c(212, 85,  58),  // accent2    Arcade Vermilion
      rgb565c(255, 255, 255), // onAccent
      rgb565c(24,  34,  27),  // waveBg
      rgb565c(92,  168, 134), // waveHi
      rgb565c(232, 186, 80),  // waveLo
      rgb565c(36,  46,  38),  // shadowCol
      56,                     // shadowAlpha
      false
    }
  },
  // 06 · 像素宇航员 · 深空黑曜石 (Deep Space Obsidian)
  {
    PET_THEME_ASTRO_DARK,
    "astro_dark",
    "星舰宇航",
    false,
    {
      rgb565c(12,  15,  22),  // bg
      rgb565c(15,  29,  49),  // bgTop
      rgb565c(7,   13,  24),  // bgBot
      rgb565c(52,  132, 146), // sheenCol   Subtle Nebula Overhead Graze
      44,                     // sheenAlpha
      rgb565c(22,  30,  44),  // stageBg
      rgb565c(88,  194, 184), // stageHalo
      rgb565c(7,   9,   14),  // floorBg
      rgb565c(22,  28,  41),  // cardBg
      rgb565c(33,  42,  61),  // cardAlt
      rgb565c(40,  51,  72),  // border
      rgb565c(238, 242, 248), // ink        Starlight Alabaster
      rgb565c(169, 189, 214), // subInk
      rgb565c(100, 115, 138), // mutedInk
      rgb565c(90,  212, 192), // accent     #5AD4C0 Nebula Cyan
      rgb565c(24,  44,  62),  // accentSoft
      rgb565c(230, 110, 50),  // accent2    Visor Amber
      rgb565c(12,  16,  24),  // onAccent
      rgb565c(18,  23,  34),  // waveBg
      rgb565c(90,  212, 192), // waveHi
      rgb565c(230, 110, 50),  // waveLo
      rgb565c(0,   0,   0),   // shadowCol
      145,                    // shadowAlpha
      true
    }
  }
};

// 23:00 深夜躺平专用丝绒暗调色板
static const PetPalette NIGHT_SLEEP_PALETTE = {
  rgb565c(14,  13,  12),  // bg
  rgb565c(19,  17,  15),  // bgTop      Velvet Night Top
  rgb565c(9,   8,   8),   // bgBot      Velvet Night Base
  rgb565c(136, 94,  48),  // sheenCol   Soft Overhead Warm Nightlight
  46,                     // sheenAlpha
  rgb565c(28,  24,  20),  // stageBg
  rgb565c(164, 112, 54),  // stageHalo
  rgb565c(8,   7,   7),   // floorBg
  rgb565c(26,  23,  20),  // cardBg
  rgb565c(38,  34,  29),  // cardAlt
  rgb565c(46,  41,  36),  // border
  rgb565c(238, 224, 192), // ink        Warm Moonlight Ivory
  rgb565c(152, 141, 126), // subInk
  rgb565c(112, 104, 94),  // mutedInk
  rgb565c(222, 134, 58),  // accent
  rgb565c(48,  36,  24),  // accentSoft
  rgb565c(122, 162, 206), // accent2    zZz Soft Blue
  rgb565c(16,  14,  12),  // onAccent
  rgb565c(20,  18,  16),  // waveBg
  rgb565c(222, 134, 58),  // waveHi
  rgb565c(242, 204, 132), // waveLo
  rgb565c(0,   0,   0),   // shadowCol
  150,                    // shadowAlpha
  true
};

static inline PetThemeId petThemeFromSlug(const String& slug) {
  String s = slug;
  s.trim();
  s.toLowerCase();
  for (uint8_t i = 0; i < PET_THEME_COUNT; i++) {
    if (s == PET_THEMES[i].slug) return (PetThemeId)i;
  }
  return PET_THEME_CAPYLULU;
}

static inline const char* petThemeToSlug(PetThemeId id) {
  if ((uint8_t)id >= PET_THEME_COUNT) return PET_THEMES[0].slug;
  return PET_THEMES[(uint8_t)id].slug;
}

// ==================== 4 位像素宠物的 16×16 紧凑矩阵 ====================
static const char* const PIXEL_FROG_BASE[16] = {
  "................",
  "...KKK....KKK...",
  "..KGGGK..KGGGK..",
  "..KGWKK..KKWGK..",
  "..KGGGGKKGGGGK..",
  ".KGGGGGGGGGGGGK.",
  ".KGGPPGGGGPPGGK.",
  ".KGGGGKGGKGGGGK.",
  ".KGGGGKKKKGGGGK.",
  "..KGGLLLLLLGGK..",
  "..KGGLLLLLLGGK..",
  "...KGGLLLLGGK...",
  "..KKGGGGGGGGKK..",
  ".KGGKGGGGGGKGGK.",
  ".KKKK.KKKK.KKKK.",
  "................"
};
static const char* const PIXEL_FROG_HAPPY[16] = {
  "................",
  "...KKK....KKK...",
  "..KGGGK..KGGGK..",
  "..KGKGG..GGKGK..",
  "..KGGGGKKGGGGK..",
  ".KGGGGGGGGGGGGK.",
  ".KGGPPGGGGPPGGK.",
  ".KGGGKKKKKKGGGK.",
  ".KGGGGKPPKGGGGK.",
  "..KGGLLLLLLGGK..",
  "..KGGLLLLLLGGK..",
  ".KKGGLLLLLLGGKK.",
  ".KGGGGGGGGGGGGK.",
  "..KKKGGGGGGKKK..",
  "....KKKKKKKK....",
  "................"
};
static const char* const PIXEL_FROG_SLEEP[16] = {
  "................",
  "................",
  "................",
  "................",
  "....KKK..KKK....",
  "...KGGGKGGGK....",
  "..KGGGGGGGGGGK..",
  ".KGGKKGGGGKKGGK.",
  ".KGGPPGGGGPPGGK.",
  ".KGGGGGGGGGGGGK.",
  ".KGGLLLLLLLLGGK.",
  ".KGGLLLLLLLLGGK.",
  "..KKKKKKKKKKKK..",
  "................",
  "................",
  "................"
};

static const char* const PIXEL_SHIBA_BASE[16] = {
  "................",
  "..KK........KK..",
  ".KACK......KCAK.",
  ".KAAKK....KKAAK.",
  ".KAAAAKKKKAAAAK.",
  ".KAAAAAAAAAAAAK.",
  ".KAAKAAAAAAKAAK.",
  ".KAACCCCCCCAAAK.",
  ".KACCCCKKCCCCAK.",
  "..KACCCCCCCCAK..",
  "..KKRRRRRRRRKK..",
  "...KRRRRRRRRK...",
  "..KAAACCCCAAAK..",
  "..KAAKCCCCKAAK..",
  "...KK.KKKK.KK...",
  "................"
};
static const char* const PIXEL_SHIBA_HAPPY[16] = {
  "................",
  "..KK........KK..",
  ".KACK......KCAK.",
  ".KAAKK....KKAAK.",
  ".KAAAAKKKKAAAAK.",
  ".KAAKAAAAAAKAAK.",
  ".KAKAKAAAAKAKAK.",
  ".KAACCCCCCCAAAK.",
  ".KACCCCKKCCCCAK.",
  "..KACCCPPCCCAK..",
  "..KKRRRRRRRRKK..",
  ".KKARRRRRRRRAKK.",
  ".KAAAACCCCAAAAK.",
  "..KKAKCCCCKAKK..",
  "...KK.KKKK.KK...",
  "................"
};
static const char* const PIXEL_SHIBA_SLEEP[16] = {
  "................",
  "................",
  "................",
  "................",
  "..KK......KK....",
  ".KACK....KCAK...",
  ".KAAAKKKKAAAK...",
  ".KAAAAAAAAAAAAK.",
  ".KAKKAAAAKKAAAK.",
  ".KACCCCCCCAAAK..",
  ".KRRRRRRRRRAAK..",
  "..KAAACCCCAAAK..",
  "...KKKKKKKKKK...",
  "................",
  "................",
  "................"
};

static const char* const PIXEL_BOT_BASE[16] = {
  "................",
  "....KKKKKKKK....",
  "...KTTTTTTTTK...",
  "..KTDDDDDDDDTK..",
  "..KTDDDDDDDDTK..",
  "..KTDDKDDKDDTK..",
  "..KTDDDDDDDDTK..",
  "..KTDDKKKKDDTK..",
  "..KTDDDDDDDDTK..",
  "..KTTTTTTTTTTK..",
  "..KTYTTTTTTRTK..",
  "..KTYYTTTTGGTK..",
  "..KTYTTTTTTGTK..",
  "...KKTTTTTTKK...",
  "....KK....KK....",
  "................"
};
static const char* const PIXEL_BOT_HAPPY[16] = {
  "................",
  "....KKKKKKKK....",
  "...KTTTTTTTTK...",
  "..KTDDDDDDDDTK..",
  "..KTDKDDDDKDTK..",
  "..KTKDKDDKDKTK..",
  "..KTDDDDDDDDTK..",
  "..KTDDKPPKDDTK..",
  "..KTDDDDDDDDTK..",
  ".KKTTTTTTTTTTKK.",
  ".KTKTYTTTTTRTK..",
  "..KKTYYTTTGGTK..",
  "...KTYTTTTTGTK..",
  "...KKTTTTTTKK...",
  "....KK....KK....",
  "................"
};
static const char* const PIXEL_BOT_SLEEP[16] = {
  "................",
  "....KKKKKKKK....",
  "...KTTTTTTTTK...",
  "..KTDDDDDDDDTK..",
  "..KTDDDDDDDDTK..",
  "..KTDKKDDKKDTK..",
  "..KTDDDDDDDDTK..",
  "..KTDDDKDDDDTK..",
  "..KTDDDDDDDDTK..",
  "..KTTTTTTTTTTK..",
  "..KTYTTTTTTRTK..",
  "..KTYYTTTTGGTK..",
  "..KTYTTTTTTGTK..",
  "...KKTTTTTTKK...",
  "....KK....KK....",
  "................"
};

static const char* const PIXEL_ASTRO_BASE[16] = {
  ".......OO.......",
  ".......KK.......",
  "....KKKKKKKK....",
  "...KWWWWWWWWK...",
  "..KWVVVVVVVVWK..",
  "..KWVSVVVVVVWK..",
  "..KWVVCVVCCVWK..",
  "..KWVVVVVVVVWK..",
  "..KWVVVKKVVVWK..",
  "...KWWWWWWWWK...",
  "..KKBBBBBBBBKK..",
  ".KWWBWOWWGBBWWK.",
  ".KWWBWWWWWWBWWK.",
  "..KKBWWWWWWBKK..",
  "....KKK..KKK....",
  "................"
};
static const char* const PIXEL_ASTRO_HAPPY[16] = {
  ".......OO.......",
  ".......KK.......",
  "....KKKKKKKK....",
  "...KWWWWWWWWK...",
  "..KWVVVVVVVVWK..",
  "..KWVSVVVVVVWK..",
  "..KWVCCVVCCVWK..",
  "..KWVVVVVVVVWK..",
  "..KWVVCKKCVVWK..",
  "...KWWWWWWWWK...",
  ".KKKBBBBBBBBKKK.",
  ".KWWBWOWWGBBWWK.",
  "..KKBWWWWWWBKK..",
  "...KBWWWWWWBK...",
  "....KKK..KKK....",
  "................"
};
static const char* const PIXEL_ASTRO_SLEEP[16] = {
  ".......SS.......",
  ".......KK.......",
  "....KKKKKKKK....",
  "...KWWWWWWWWK...",
  "..KWVVVVVVVVWK..",
  "..KWVVVVVVVVWK..",
  "..KWVSSVVSSVWK..",
  "..KWVVVVVVVVWK..",
  "..KWVVVVVVVVWK..",
  "...KWWWWWWWWK...",
  "..KKBBBBBBBBKK..",
  ".KWWBWWWWWWBWWK.",
  ".KWWBWWWWWWBWWK.",
  "..KKBWWWWWWBKK..",
  "....KKK..KKK....",
  "................"
};
