#include "display_manager.h"
#include "app_state.h"
#include "utf8_utils.h"
#include "ble_manager.h"
#include "network_manager.h"
#include "ws_gateway.h"
#include "capylulu_sprites.h"
#include "pet_themes.h"
#include "clock_font_editorial.h"
#include "ui_font_smooth.h"
#include <cmath>
#include <Preferences.h>

// 颜色定义实体（随激活主题动态同步）
uint16_t C_BG;
uint16_t C_CARD_BG;
uint16_t C_CARD_BORDER;
uint16_t C_CARD_BORDER_HI;
uint16_t C_ITEM_BG;
uint16_t C_WHITE;
uint16_t C_GRAY;
uint16_t C_MUTED;
uint16_t C_CLAUDE;
uint16_t C_GREEN;
uint16_t C_YELLOW;
uint16_t C_CYAN;
uint16_t C_BLUE;
uint16_t C_PURPLE;
uint16_t C_RED;
uint16_t C_ORANGE;
uint16_t C_AMBER;

LGFX::LGFX(void) {
  {
    auto cfg = _bus_instance.config();
    cfg.spi_host    = LCD_SPI_HOST;
    cfg.spi_mode    = 0;
    cfg.freq_write  = 40000000;
    cfg.freq_read   = 5000000;
    cfg.spi_3wire   = false;
    cfg.use_lock    = true;
    cfg.dma_channel = SPI_DMA_CH_AUTO;
    cfg.pin_sclk    = LCD_PIN_SCLK;
    cfg.pin_mosi    = LCD_PIN_MOSI;
    cfg.pin_miso    = -1;
    cfg.pin_dc      = LCD_PIN_DC;
    _bus_instance.config(cfg);
    _panel_instance.setBus(&_bus_instance);
  }
  {
    auto cfg = _panel_instance.config();
    cfg.pin_cs          = LCD_PIN_CS;
    cfg.pin_rst         = LCD_PIN_RST;
    cfg.pin_busy        = -1;
    cfg.panel_width     = LCD_WIDTH;
    cfg.panel_height    = LCD_HEIGHT;
    cfg.offset_x        = 0;
    cfg.offset_y        = 0;
    cfg.offset_rotation = 0;
    cfg.readable        = false;
    cfg.invert          = false;
    cfg.rgb_order       = false;
    cfg.dlen_16bit      = false;
    cfg.bus_shared      = false;
    _panel_instance.config(cfg);
  }
  setPanel(&_panel_instance);
}

LGFX lcd;
LGFX_Sprite canvas(&lcd);
static LGFX_Sprite bgCache(&lcd);
static bool bgCacheReady = false;
static bool canvasBufSwapped = true;

enum BgCacheScene : uint8_t {
  BG_SCENE_NONE = 0,
  BG_SCENE_DASHBOARD,
  BG_SCENE_NIGHT,
  BG_SCENE_XIAOZHI,
  BG_SCENE_PC,
  BG_SCENE_BOOT
};
static BgCacheScene cachedBgScene = BG_SCENE_NONE;
static PetThemeId cachedBgTheme = PET_THEME_COUNT;

static inline uint16_t rawRead565(const uint16_t* buf, int idx) {
  uint16_t v = buf[idx];
  return canvasBufSwapped ? __builtin_bswap16(v) : v;
}

static inline void rawWrite565(uint16_t* buf, int idx, uint16_t c) {
  buf[idx] = canvasBufSwapped ? __builtin_bswap16(c) : c;
}

// ==================== 主题与背光运行时状态 ====================
static PetThemeId currentPetTheme = PET_THEME_CAPYLULU;
static bool nightAutoTheme = false;
static bool forceNightPreview = false;

static const PetThemeSpec& activeSpec() {
  uint8_t idx = (uint8_t)currentPetTheme;
  if (idx >= PET_THEME_COUNT) idx = 0;
  return PET_THEMES[idx];
}

// RGB565 极速 Alpha 混合
static inline uint16_t blend565(uint16_t bg, uint16_t fg, uint8_t alpha) {
  if (alpha == 0) return bg;
  if (alpha == 255) return fg;
  uint32_t inv = 255 - alpha;
  uint32_t br = (bg >> 11) & 0x1F, bgc = (bg >> 5) & 0x3F, bb = bg & 0x1F;
  uint32_t fr = (fg >> 11) & 0x1F, fgc = (fg >> 5) & 0x3F, fb = fg & 0x1F;
  uint32_t r = (br * inv + fr * alpha + 127) / 255;
  uint32_t g = (bgc * inv + fgc * alpha + 127) / 255;
  uint32_t b = (bb * inv + fb * alpha + 127) / 255;
  return (uint16_t)((r << 11) | (g << 5) | b);
}

void initColors() {
  const PetPalette& p = activeSpec().palette;
  C_BG             = p.bg;
  C_CARD_BG        = p.cardBg;
  C_CARD_BORDER    = p.border;
  C_CARD_BORDER_HI = p.accent;
  C_ITEM_BG        = p.cardAlt;
  C_WHITE          = p.isDark ? rgb565c(248, 250, 252) : rgb565c(255, 255, 255);
  C_GRAY           = p.subInk;
  C_MUTED          = blend565(p.cardBg, p.subInk, 150);
  C_CLAUDE         = rgb565c(224, 132, 42);
  C_GREEN          = rgb565c(62,  148, 92);
  C_YELLOW         = rgb565c(246, 200, 68);
  C_CYAN           = rgb565c(42,  156, 178);
  C_BLUE           = rgb565c(58,  118, 214);
  C_PURPLE         = rgb565c(130, 84,  204);
  C_RED            = rgb565c(216, 72,  62);
  C_ORANGE         = rgb565c(235, 134, 42);
  C_AMBER          = rgb565c(226, 148, 38);
}

void setPetTheme(PetThemeId theme, bool persist) {
  if ((uint8_t)theme >= PET_THEME_COUNT) theme = PET_THEME_CAPYLULU;
  currentPetTheme = theme;
  initColors();
  if (persist) {
    Preferences prefs;
    if (prefs.begin("display", false)) {
      prefs.putString("pet_theme", petThemeToSlug(theme));
      prefs.end();
    }
  }
}

void setPetThemeBySlug(const String& slug, bool persist) {
  setPetTheme(petThemeFromSlug(slug), persist);
}

PetThemeId getPetTheme() { return currentPetTheme; }
const char* getPetThemeSlug() { return petThemeToSlug(currentPetTheme); }

void setNightAutoTheme(bool enabled, bool persist) {
  nightAutoTheme = enabled;
  if (persist) {
    Preferences prefs;
    if (prefs.begin("display", false)) {
      prefs.putBool("night_auto", enabled);
      prefs.end();
    }
  }
}

bool getNightAutoTheme() { return nightAutoTheme; }
void setForceNightPreview(bool enabled) { forceNightPreview = enabled; }
bool getForceNightPreview() { return forceNightPreview; }

// ==================== 硬件 PWM 背光控制 ====================
static uint8_t maxBrightness = 230;
static uint8_t currentBrightness = 230;
static bool isDimmed = false;

void setBacklightBrightness(uint8_t brightness) {
  currentBrightness = brightness;
  ledcWrite(LCD_BL_PIN, currentBrightness);
}

uint8_t getBacklightBrightness() { return currentBrightness; }

void setMaxBrightness(uint8_t brightness) {
  uint8_t clamped = constrain(brightness, 20, 255);
  if (clamped == maxBrightness) return;
  maxBrightness = clamped;
  Preferences prefs;
  if (prefs.begin("display", false)) {
    prefs.putInt("brightness", maxBrightness);
    prefs.end();
  }
  setBacklightBrightness(maxBrightness);
}

uint8_t getMaxBrightness() { return maxBrightness; }

void initBacklightPWM() {
  ledcAttach(LCD_BL_PIN, 5000, 8);
  pinMode(LCD_BL_PIN_ALT, OUTPUT);
  digitalWrite(LCD_BL_PIN_ALT, HIGH);

  Preferences prefs;
  if (prefs.begin("display", true)) {
    maxBrightness = prefs.getInt("brightness", 230);
    String savedTheme = prefs.getString("pet_theme", "capylulu");
    currentPetTheme = petThemeFromSlug(savedTheme);
    nightAutoTheme = prefs.getBool("night_auto", false);
    prefs.end();
  }

  setBacklightBrightness(maxBrightness);
  Serial.printf("[DISPLAY] PWM背光已初始化 (%d/255), 宠物主题=%s, 夜间自动躺平=%s\n",
                maxBrightness, getPetThemeSlug(), nightAutoTheme ? "开" : "关");
}

void initBacklight() { initBacklightPWM(); }

void updateBacklightAutoDim(unsigned long lastActivityMs) {
  unsigned long now = millis();
  unsigned long idleTime = now - lastActivityMs;
  static unsigned long lastDimStep = 0;

  if (!isDimmed && idleTime > 45000) {
    isDimmed = true;
    Serial.println("[POWER] 待机超时，背光自动切入微暗省电模式 (50/255)");
  } else if (isDimmed && idleTime <= 2000) {
    isDimmed = false;
    Serial.println("[POWER] 侦测到活动，背光恢复全亮！");
  }

  uint8_t targetBrightness = isDimmed ? min(50, (int)maxBrightness) : maxBrightness;
  if (currentState == STATE_STANDBY_DASHBOARD &&
      cachedBgScene == BG_SCENE_NIGHT) {
    targetBrightness = min(32, (int)targetBrightness);
  }
  if (currentBrightness != targetBrightness && (now - lastDimStep >= 12)) {
    lastDimStep = now;
    if (currentBrightness > targetBrightness) {
      setBacklightBrightness(max((int)targetBrightness, (int)currentBrightness - 8));
    } else {
      setBacklightBrightness(min((int)targetBrightness, (int)currentBrightness + 12));
    }
  }
}

void initDisplay() {
  initBacklightPWM();
  lcd.init();
  lcd.setRotation(1);
  canvas.setColorDepth(16);
  canvas.setPsram(true);
  canvas.createSprite(320, 240);
  // 动态检测 LovyanGFX 16-bit Sprite 内部字节序，确保直接显存指针操作 100% 兼容任意版本
  canvas.drawPixel(0, 0, 0x1234);
  uint16_t* testBuf = (uint16_t*)canvas.getBuffer();
  canvasBufSwapped = (testBuf && testBuf[0] != 0x1234);

  bgCache.setColorDepth(16);
  bgCache.setPsram(true);
  bgCacheReady = (bgCache.createSprite(320, 240) != nullptr);
  cachedBgScene = BG_SCENE_NONE;
  cachedBgTheme = PET_THEME_COUNT;
  initColors();
}

// ==================== 旗舰建筑材质渐变与定向光影引擎（PSRAM 极速直写 + 零开销缓存） ====================

static void drawVerticalGradientTo(LGFX_Sprite& target, uint16_t topCol, uint16_t botCol) {
  uint16_t* buf = (uint16_t*)target.getBuffer();
  if (!buf) {
    for (int y = 0; y < 240; y++) {
      uint8_t t = (uint8_t)((y * 255) / 239);
      target.drawFastHLine(0, y, 320, blend565(topCol, botCol, t));
    }
    return;
  }
  for (int y = 0; y < 240; y++) {
    uint8_t t = (uint8_t)((y * 255) / 239);
    uint16_t c = blend565(topCol, botCol, t);
    uint16_t raw = canvasBufSwapped ? __builtin_bswap16(c) : c;
    uint16_t* row = buf + y * 320;
    for (int x = 0; x < 320; x++) row[x] = raw;
  }
}

// 丝滑立方衰减椭圆环境光 / 地面接触阴影（直接操作 16-bit 显存缓冲，比 readPixel/drawPixel 快 80 倍！）
static void drawDirectionalSheenTo(LGFX_Sprite& target, int cx, int cy, int rx, int ry, uint16_t tintCol, uint8_t peakAlpha) {
  if (rx <= 0 || ry <= 0 || peakAlpha == 0) return;
  uint16_t* buf = (uint16_t*)target.getBuffer();
  int x0 = max(0, cx - rx);
  int x1 = min(319, cx + rx);
  int y0 = max(0, cy - ry);
  int y1 = min(239, cy + ry);
  float invRx = 1.0f / (float)rx;
  float invRy = 1.0f / (float)ry;

  for (int y = y0; y <= y1; y++) {
    float dy = (float)(y - cy) * invRy;
    float dy2 = dy * dy;
    if (dy2 >= 1.0f) continue;
    int rowOff = y * 320;
    for (int x = x0; x <= x1; x++) {
      float dx = (float)(x - cx) * invRx;
      float d2 = dx * dx + dy2;
      if (d2 < 1.0f) {
        float f = 1.0f - d2;
        uint8_t a = (uint8_t)(peakAlpha * f * f * f);
        if (a > 0) {
          if (buf) {
            int idx = rowOff + x;
            uint16_t bg = rawRead565(buf, idx);
            rawWrite565(buf, idx, blend565(bg, tintCol, a));
          } else {
            target.drawPixel(x, y, blend565(target.readPixel(x, y), tintCol, a));
          }
        }
      }
    }
  }
}

static void drawDirectionalSheen(int cx, int cy, int rx, int ry, uint16_t tintCol, uint8_t peakAlpha) {
  drawDirectionalSheenTo(canvas, cx, cy, rx, ry, tintCol, peakAlpha);
}

static void drawAstroLandscape(LGFX_Sprite& target, const PetPalette& pal) {
  drawDirectionalSheenTo(target, 248, 130, 132, 146, pal.sheenCol, 85);
  const uint16_t stars[][3] = {
    {204,54,1}, {277,41,3}, {232,65,1}, {192,166,2}, {219,42,1},
    {197,126,1}, {307,130,2}, {297,79,1}, {294,185,1}, {252,51,1}
  };
  for (const auto& star : stars) {
    const int x = star[0], y = star[1], r = star[2];
    uint16_t color = r == 1 ? pal.subInk : pal.accent;
    target.drawFastHLine(x - r, y, 2*r + 1, color);
    target.drawFastVLine(x, y - r, 2*r + 1, color);
  }
  for (int x = 0; x < 320; x += 4) {
    int dx = x - 255;
    int y = 202 + 3 * (dx * dx / (49 * 49));
    if (y >= 240) continue;
    target.fillRect(x, y, 4, 240 - y, rgb565c(24, 43, 69));
    target.fillRect(x, y, 4, 2, rgb565c(54, 88, 113));
    target.fillRect(x, y + 3, 4, 4, rgb565c(36, 63, 93));
  }
  target.fillRect(196, 223, 12, 3, pal.stageBg);
  target.fillRect(266, 216, 14, 3, pal.stageBg);
  target.fillRect(275, 219, 19, 3, pal.stageBg);
  target.fillRect(238, 230, 8, 3, pal.stageBg);
}

static void drawPetLandscape(LGFX_Sprite& target, const PetPalette& pal) {
  if (currentPetTheme == PET_THEME_ASTRO_DARK) {
    drawAstroLandscape(target, pal);
    return;
  }
  drawDirectionalSheenTo(target, 250, 126, 120, 143, pal.sheenCol, pal.sheenAlpha);
  uint16_t edge = blend565(pal.bgBot, pal.accent, 82);
  uint16_t base = blend565(pal.bgBot, pal.accent, 26);
  uint16_t soft = blend565(pal.bgTop, pal.accent2, 72);
  if (activeSpec().useCapy3D) {
    target.fillEllipse(250, 201, 62, 12, base);
    target.drawEllipse(250, 201, 62, 12, edge);
    if (pal.isDark) {
      target.fillCircle(296, 64, 12, pal.accent);
      target.fillCircle(301, 59, 11, pal.bgTop);
      for (int x : {198, 209, 274, 306}) {
        int y = 52 + (x * 7 % 40);
        target.drawFastVLine(x, y - 3, 7, edge);
        target.drawFastHLine(x - 2, y, 5, edge);
      }
    } else {
      target.fillCircle(293, 68, 16, blend565(pal.bgTop, pal.accent, 104));
      for (int x : {202, 298}) {
        target.drawLine(x, 198, x - 5, 170, soft);
        target.fillEllipse(x - 8, 171, 5, 9, soft);
        target.fillEllipse(x + 4, 182, 7, 4, soft);
      }
    }
  } else if (currentPetTheme == PET_THEME_MATCHA_FROG) {
    target.fillEllipse(251, 200, 61, 11, base);
    target.drawEllipse(251, 200, 61, 11, edge);
    target.fillEllipse(251, 196, 51, 8, blend565(pal.bgBot, pal.accent, 135));
    for (int x : {200, 297}) {
      target.fillEllipse(x, 192, 11, 4, edge);
      for (int i = -1; i <= 1; ++i)
        target.fillEllipse(x + 4*i, 187 + abs(i)*2, 3, 5, soft);
    }
    for (int x : {203, 276, 293}) target.drawCircle(x, 57 + x % 17, 3 + x % 4, edge);
  } else if (currentPetTheme == PET_THEME_SHIBA) {
    target.fillCircle(275, 83, 29, blend565(pal.bgTop, rgb565c(249, 157, 55), 124));
    target.fillEllipse(284, 206, 86, 23, soft);
    target.fillEllipse(240, 212, 65, 20, base);
    for (int x : {201, 292}) {
      target.fillRoundRect(x - 10, 69, 29, 7, 3, pal.sheenCol);
      target.fillCircle(x, 67, 6, pal.sheenCol);
    }
  } else {
    for (int i = -3; i <= 3; ++i)
      target.drawLine(250 + i*13, 193, 250 + i*22, 230, soft);
    for (int y : {193, 199, 207, 218, 230})
      target.drawFastHLine(186, y, 128, edge);
    for (int x : {205, 285, 302}) {
      int y = 54 + x % 18;
      target.fillRect(x - 6, y - 2, 12, 4, edge);
      target.fillRect(x - 2, y - 6, 4, 12, edge);
    }
  }
}

static void restoreCachedSceneBackground(BgCacheScene scene, const PetPalette& pal) {
  bool petScene = scene == BG_SCENE_DASHBOARD || scene == BG_SCENE_XIAOZHI;
  if (bgCacheReady && canvas.getBuffer() && bgCache.getBuffer()) {
    if (cachedBgScene != scene || cachedBgTheme != currentPetTheme) {
      drawVerticalGradientTo(bgCache, pal.bgTop, pal.bgBot);
      if (petScene) {
        drawPetLandscape(bgCache, pal);
      } else if (scene == BG_SCENE_NIGHT) {
        drawDirectionalSheenTo(bgCache, 160, 168, 128, 92, pal.sheenCol, pal.sheenAlpha);
      } else if (scene == BG_SCENE_PC) {
        if (pal.isDark) drawDirectionalSheenTo(bgCache, 254, 118, 96, 96, pal.sheenCol, pal.sheenAlpha);
        else drawDirectionalSheenTo(bgCache, 90, 60, 180, 140, pal.sheenCol, pal.sheenAlpha);
      } else if (scene == BG_SCENE_BOOT) {
        drawDirectionalSheenTo(bgCache, 160, 104, 130, 110, pal.sheenCol, pal.sheenAlpha);
      }
      cachedBgScene = scene;
      cachedBgTheme = currentPetTheme;
    }
    memcpy(canvas.getBuffer(), bgCache.getBuffer(), 320 * 240 * sizeof(uint16_t));
    return;
  }
  drawVerticalGradientTo(canvas, pal.bgTop, pal.bgBot);
  if (petScene) drawPetLandscape(canvas, pal);
  cachedBgScene = scene;
  cachedBgTheme = currentPetTheme;
}

// ==================== 丝滑 4-bit 抗锯齿 DIN Condensed 建筑时钟渲染器 ====================

static int measureEditorialClock(const char* str, const EditorialClockGlyph* glyphs, int count) {
  int total = 0;
  for (const char* p = str; *p; ++p) {
    for (int i = 0; i < count; i++) {
      EditorialClockGlyph g;
      memcpy_P(&g, &glyphs[i], sizeof(EditorialClockGlyph));
      if (g.codepoint == (uint8_t)*p) {
        total += (*(p + 1)) ? g.advance : (g.xOffset + g.w);
        break;
      }
    }
  }
  return total;
}

static void drawEditorialClock(int x, int y, const char* str,
                               const EditorialClockGlyph* glyphs, int count, const uint8_t* bitmap,
                               uint16_t fgCol, uint16_t colonCol) {
  uint16_t* buf = (uint16_t*)canvas.getBuffer();
  int cx = x;
  for (const char* p = str; *p; ++p) {
    EditorialClockGlyph g;
    bool found = false;
    for (int i = 0; i < count; i++) {
      memcpy_P(&g, &glyphs[i], sizeof(EditorialClockGlyph));
      if (g.codepoint == (uint8_t)*p) { found = true; break; }
    }
    if (!found) continue;
    uint16_t drawCol = (*p == ':') ? colonCol : fgCol;
    int gx0 = cx + g.xOffset;
    int gy0 = y + g.yOffset;
    int stride = (g.w + 1) / 2;
    for (int row = 0; row < g.h; row++) {
      int py = gy0 + row;
      if (py < 0 || py >= 240) continue;
      int rowOff = py * 320;
      uint32_t rowBase = g.offset + (uint32_t)row * (uint32_t)stride;
      for (int bx = 0; bx < stride; bx++) {
        uint8_t packed = pgm_read_byte(&bitmap[rowBase + bx]);
        uint8_t a0 = packed >> 4;
        int px0 = gx0 + bx * 2;
        if (a0 > 0 && px0 >= 0 && px0 < 320) {
          if (buf) {
            int idx = rowOff + px0;
            rawWrite565(buf, idx, (a0 == 15) ? drawCol : blend565(rawRead565(buf, idx), drawCol, a0 * 17));
          } else {
            canvas.drawPixel(px0, py, (a0 == 15) ? drawCol : blend565(canvas.readPixel(px0, py), drawCol, a0 * 17));
          }
        }
        uint8_t a1 = packed & 0x0F;
        int px1 = px0 + 1;
        if (a1 > 0 && (bx * 2 + 1) < g.w && px1 >= 0 && px1 < 320) {
          if (buf) {
            int idx = rowOff + px1;
            rawWrite565(buf, idx, (a1 == 15) ? drawCol : blend565(rawRead565(buf, idx), drawCol, a1 * 17));
          } else {
            canvas.drawPixel(px1, py, (a1 == 15) ? drawCol : blend565(canvas.readPixel(px1, py), drawCol, a1 * 17));
          }
        }
      }
    }
    cx += g.advance;
  }
}

// ==================== 丝滑 4-bit 抗锯齿「苹方 SC」中文 UI 渲染引擎 ====================

static bool decodeUtf8Next(const char*& p, uint32_t& outCp, char outUtf8[5]) {
  uint8_t c = (uint8_t)*p;
  if (c == 0) return false;
  if (c < 0x80) {
    outCp = c;
    outUtf8[0] = (char)c; outUtf8[1] = 0;
    p += 1;
    return true;
  } else if ((c & 0xE0) == 0xC0 && p[1]) {
    outCp = ((uint32_t)(c & 0x1F) << 6) | (uint32_t)((uint8_t)p[1] & 0x3F);
    outUtf8[0] = p[0]; outUtf8[1] = p[1]; outUtf8[2] = 0;
    p += 2;
    return true;
  } else if ((c & 0xF0) == 0xE0 && p[1] && p[2]) {
    outCp = ((uint32_t)(c & 0x0F) << 12) | ((uint32_t)((uint8_t)p[1] & 0x3F) << 6) | (uint32_t)((uint8_t)p[2] & 0x3F);
    outUtf8[0] = p[0]; outUtf8[1] = p[1]; outUtf8[2] = p[2]; outUtf8[3] = 0;
    p += 3;
    return true;
  } else if ((c & 0xF8) == 0xF0 && p[1] && p[2] && p[3]) {
    outCp = 0xFFFD;
    outUtf8[0] = p[0]; outUtf8[1] = p[1]; outUtf8[2] = p[2]; outUtf8[3] = p[3]; outUtf8[4] = 0;
    p += 4;
    return true;
  }
  outCp = c;
  outUtf8[0] = (char)c; outUtf8[1] = 0;
  p += 1;
  return true;
}

static bool lookupSmoothGlyph(const SmoothUiFont& font, uint32_t cp, SmoothUiGlyph& outG) {
  if (cp > 0xFFFF) return false;
  int lo = 0, hi = (int)font.count - 1;
  while (lo <= hi) {
    int mid = (lo + hi) >> 1;
    SmoothUiGlyph g;
    memcpy_P(&g, &font.glyphs[mid], sizeof(SmoothUiGlyph));
    if (g.codepoint == (uint16_t)cp) {
      outG = g;
      return true;
    }
    if (g.codepoint < (uint16_t)cp) lo = mid + 1;
    else hi = mid - 1;
  }
  return false;
}

static int measureSmoothText(const String& str, const SmoothUiFont& font) {
  const char* p = str.c_str();
  uint32_t cp = 0;
  char chBuf[5];
  int total = 0;
  const lgfx::IFont* fbFont = (font.lineHeight >= 20) ? (const lgfx::IFont*)&fonts::efontCN_14_b
                                                      : (const lgfx::IFont*)&fonts::efontCN_12_b;
  while (decodeUtf8Next(p, cp, chBuf)) {
    SmoothUiGlyph g;
    if (lookupSmoothGlyph(font, cp, g)) {
      total += g.advance;
    } else {
      canvas.setFont(fbFont);
      total += canvas.textWidth(chBuf);
    }
  }
  return total;
}

static void drawSmoothGlyphBitmap(int cx, int y, const SmoothUiFont& font, const SmoothUiGlyph& g, uint16_t fgCol) {
  if (g.w == 0 || g.h == 0) return;
  uint16_t* buf = (uint16_t*)canvas.getBuffer();
  int gx0 = cx + g.xOffset;
  int gy0 = y + g.yOffset;
  int stride = (g.w + 1) / 2;
  for (int row = 0; row < g.h; row++) {
    int py = gy0 + row;
    if (py < 0 || py >= 240) continue;
    int rowOff = py * 320;
    uint32_t rowBase = g.offset + (uint32_t)row * (uint32_t)stride;
    for (int bx = 0; bx < stride; bx++) {
      uint8_t packed = pgm_read_byte(&font.bitmap[rowBase + bx]);
      uint8_t a0 = packed >> 4;
      int px0 = gx0 + bx * 2;
      if (a0 > 0 && px0 >= 0 && px0 < 320) {
        if (buf) {
          int idx = rowOff + px0;
          rawWrite565(buf, idx, (a0 == 15) ? fgCol : blend565(rawRead565(buf, idx), fgCol, a0 * 17));
        } else {
          canvas.drawPixel(px0, py, (a0 == 15) ? fgCol : blend565(canvas.readPixel(px0, py), fgCol, a0 * 17));
        }
      }
      uint8_t a1 = packed & 0x0F;
      int px1 = px0 + 1;
      if (a1 > 0 && (bx * 2 + 1) < g.w && px1 >= 0 && px1 < 320) {
        if (buf) {
          int idx = rowOff + px1;
          rawWrite565(buf, idx, (a1 == 15) ? fgCol : blend565(rawRead565(buf, idx), fgCol, a1 * 17));
        } else {
          canvas.drawPixel(px1, py, (a1 == 15) ? fgCol : blend565(canvas.readPixel(px1, py), fgCol, a1 * 17));
        }
      }
    }
  }
}

static int drawSmoothText(int x, int y, const String& str, const SmoothUiFont& font, uint16_t fgCol, int maxW = 0) {
  const char* p = str.c_str();
  uint32_t cp = 0;
  char chBuf[5];
  int cx = x;
  const lgfx::IFont* fbFont = (font.lineHeight >= 20) ? (const lgfx::IFont*)&fonts::efontCN_14_b
                                                      : (const lgfx::IFont*)&fonts::efontCN_12_b;
  SmoothUiGlyph ellipsisG;
  bool hasEllipsis = lookupSmoothGlyph(font, 0x2026, ellipsisG);
  int ellipsisW = hasEllipsis ? ellipsisG.advance : 10;

  while (decodeUtf8Next(p, cp, chBuf)) {
    SmoothUiGlyph g;
    bool found = lookupSmoothGlyph(font, cp, g);
    int adv = 0;
    if (found) {
      adv = g.advance;
    } else {
      canvas.setFont(fbFont);
      adv = canvas.textWidth(chBuf);
    }

    if (maxW > 0 && (cx - x + adv) > maxW) {
      if (hasEllipsis && (cx - x + ellipsisW) <= maxW + 4) {
        drawSmoothGlyphBitmap(cx, y, font, ellipsisG, fgCol);
        cx += ellipsisW;
      }
      break;
    }

    if (found) {
      drawSmoothGlyphBitmap(cx, y, font, g, fgCol);
    } else {
      canvas.setFont(fbFont);
      canvas.setTextColor(fgCol);
      canvas.setTextDatum(textdatum_t::top_left);
      canvas.drawString(chBuf, cx, y + 2);
    }
    cx += adv;
  }
  return cx - x;
}

static int drawSmoothTextRight(int rightX, int y, const String& str, const SmoothUiFont& font, uint16_t fgCol, int maxW = 0) {
  int w = measureSmoothText(str, font);
  if (maxW > 0 && w > maxW) w = maxW;
  return drawSmoothText(rightX - w, y, str, font, fgCol, maxW);
}

static void drawSmoothTextCenter(int centerX, int y, const String& str, const SmoothUiFont& font, uint16_t fgCol, int maxW = 0) {
  int w = measureSmoothText(str, font);
  if (maxW > 0 && w > maxW) w = maxW;
  drawSmoothText(centerX - w / 2, y, str, font, fgCol, maxW);
}

// 1px 瑞士极简几何天气标（替代圆胖卡通图标，匹配 World A 建筑画报气质）
static void drawMinimalWeatherIcon(int cx, int cy, int code, uint16_t sunCol, uint16_t cloudCol) {
  if (code == 0) {
    // 晴：1px 极简太阳圆环 + 8 向短芒
    canvas.drawCircle(cx, cy, 3, sunCol);
    canvas.drawPixel(cx, cy - 5, sunCol);
    canvas.drawPixel(cx, cy - 6, sunCol);
    canvas.drawPixel(cx, cy + 5, sunCol);
    canvas.drawPixel(cx, cy + 6, sunCol);
    canvas.drawPixel(cx - 5, cy, sunCol);
    canvas.drawPixel(cx - 6, cy, sunCol);
    canvas.drawPixel(cx + 5, cy, sunCol);
    canvas.drawPixel(cx + 6, cy, sunCol);
    canvas.drawPixel(cx - 4, cy - 4, sunCol);
    canvas.drawPixel(cx + 4, cy - 4, sunCol);
    canvas.drawPixel(cx - 4, cy + 4, sunCol);
    canvas.drawPixel(cx + 4, cy + 4, sunCol);
  } else if (code <= 3) {
    // 多云 / 阴：极简 1px 轮廓云 + 若为少云则右上点缀微阳
    if (code == 1 || code == 2) {
      canvas.drawCircle(cx + 3, cy - 3, 2, sunCol);
    }
    canvas.drawFastHLine(cx - 4, cy + 3, 9, cloudCol);
    canvas.drawPixel(cx - 5, cy + 2, cloudCol);
    canvas.drawPixel(cx - 5, cy + 1, cloudCol);
    canvas.drawPixel(cx - 4, cy, cloudCol);
    canvas.drawPixel(cx - 3, cy - 1, cloudCol);
    canvas.drawFastHLine(cx - 2, cy - 2, 4, cloudCol);
    canvas.drawPixel(cx + 2, cy - 1, cloudCol);
    canvas.drawPixel(cx + 3, cy, cloudCol);
    canvas.drawPixel(cx + 4, cy, cloudCol);
    canvas.drawPixel(cx + 5, cy + 1, cloudCol);
    canvas.drawPixel(cx + 5, cy + 2, cloudCol);
  } else {
    // 雨 / 雪：1px 几何云 + 3 道利落雨丝
    canvas.drawFastHLine(cx - 4, cy + 1, 9, cloudCol);
    canvas.drawPixel(cx - 5, cy, cloudCol);
    canvas.drawPixel(cx - 4, cy - 1, cloudCol);
    canvas.drawPixel(cx - 3, cy - 2, cloudCol);
    canvas.drawFastHLine(cx - 2, cy - 3, 4, cloudCol);
    canvas.drawPixel(cx + 2, cy - 2, cloudCol);
    canvas.drawPixel(cx + 3, cy - 1, cloudCol);
    canvas.drawPixel(cx + 4, cy - 1, cloudCol);
    canvas.drawPixel(cx + 5, cy, cloudCol);
    canvas.drawLine(cx - 3, cy + 3, cx - 4, cy + 5, sunCol);
    canvas.drawLine(cx,     cy + 3, cx - 1, cy + 5, sunCol);
    canvas.drawLine(cx + 3, cy + 3, cx + 2, cy + 5, sunCol);
  }
}

// 绘制 RLE 压缩 RGB565 + 8-bit 透明通道精灵（支持任意纯色/渐变/聚光灯背景零白边！）
static void drawRleAlphaSprite(int dstX, int dstY, const RleAlphaSprite& sp) {
  uint16_t* buf = (uint16_t*)canvas.getBuffer();
  const uint8_t* ptr = sp.data;
  const uint8_t* end = sp.data + sp.length;
  int w = sp.width;
  int total = w * sp.height;
  int pos = 0;

  while (ptr < end && pos < total) {
    uint8_t op = pgm_read_byte(ptr++);
    if ((op & 0x80) == 0) {
      pos += (op & 0x7F) + 1;
    } else if ((op & 0xC0) == 0x80) {
      int run = (op & 0x3F) + 1;
      for (int i = 0; i < run; i++) {
        uint8_t lo = pgm_read_byte(ptr++);
        uint8_t hi = pgm_read_byte(ptr++);
        uint16_t c565 = (uint16_t)(lo | ((uint16_t)hi << 8));
        if (pos < total) {
          int px = dstX + (pos % w);
          int py = dstY + (pos / w);
          if (px >= 0 && px < 320 && py >= 0 && py < 240) {
            if (buf) rawWrite565(buf, py * 320 + px, c565);
            else canvas.drawPixel(px, py, c565);
          }
        }
        pos++;
      }
    } else {
      int run = (op & 0x3F) + 1;
      for (int i = 0; i < run; i++) {
        uint8_t lo = pgm_read_byte(ptr++);
        uint8_t hi = pgm_read_byte(ptr++);
        uint8_t a = pgm_read_byte(ptr++);
        uint16_t c565 = (uint16_t)(lo | ((uint16_t)hi << 8));
        if (pos < total) {
          int px = dstX + (pos % w);
          int py = dstY + (pos / w);
          if (px >= 0 && px < 320 && py >= 0 && py < 240) {
            if (buf) {
              int idx = py * 320 + px;
              rawWrite565(buf, idx, blend565(rawRead565(buf, idx), c565, a));
            } else {
              canvas.drawPixel(px, py, blend565(canvas.readPixel(px, py), c565, a));
            }
          }
        }
        pos++;
      }
    }
  }
}

static bool lookupPixelPetColor(PetThemeId themeId, char ch, uint16_t& outCol) {
  if (ch == '.' || ch == ' ') return false;
  switch (themeId) {
    case PET_THEME_MATCHA_FROG:
      switch (ch) {
        case 'K': outCol = rgb565c(31, 36, 29); return true;
        case 'G': outCol = rgb565c(88, 166, 106); return true;
        case 'L': outCol = rgb565c(207, 232, 184); return true;
        case 'W': outCol = rgb565c(255, 255, 255); return true;
        case 'P': outCol = rgb565c(243, 138, 123); return true;
        default: return false;
      }
    case PET_THEME_SHIBA:
      switch (ch) {
        case 'K': outCol = rgb565c(46, 34, 25); return true;
        case 'A': outCol = rgb565c(227, 151, 71); return true;
        case 'C': outCol = rgb565c(255, 245, 228); return true;
        case 'R': outCol = rgb565c(223, 73, 55); return true;
        case 'P': outCol = rgb565c(242, 124, 124); return true;
        default: return false;
      }
    case PET_THEME_RETRO_BOT:
      switch (ch) {
        case 'K': outCol = rgb565c(27, 42, 30); return true;
        case 'T': outCol = rgb565c(100, 179, 146); return true;
        case 'D': outCol = rgb565c(220, 234, 209); return true;
        case 'Y': outCol = rgb565c(243, 195, 79); return true;
        case 'R': outCol = rgb565c(230, 92, 65); return true;
        case 'G': outCol = rgb565c(67, 147, 108); return true;
        case 'P': outCol = rgb565c(238, 124, 114); return true;
        default: return false;
      }
    case PET_THEME_ASTRO_DARK:
      switch (ch) {
        case 'K': outCol = rgb565c(11, 17, 28); return true;
        case 'W': outCol = rgb565c(238, 242, 247); return true;
        case 'B': outCol = rgb565c(181, 195, 212); return true;
        case 'V': outCol = rgb565c(30, 48, 75); return true;
        case 'S': outCol = rgb565c(98, 223, 204); return true;
        case 'C': outCol = rgb565c(98, 223, 204); return true;
        case 'O': outCol = rgb565c(240, 106, 46); return true;
        case 'G': outCol = rgb565c(76, 201, 141); return true;
        default: return false;
      }
    default:
      return false;
  }
}

static void drawPixelPet(int cx, int bottomY, PetThemeId themeId, PetPose pose, int px) {
  const char* const* grid = nullptr;
  bool useHappy = (pose == POSE_HAPPY);
  bool useSleep = (pose == POSE_FLAT);

  switch (themeId) {
    case PET_THEME_MATCHA_FROG:
      grid = useSleep ? PIXEL_FROG_SLEEP : (useHappy ? PIXEL_FROG_HAPPY : PIXEL_FROG_BASE);
      break;
    case PET_THEME_SHIBA:
      grid = useSleep ? PIXEL_SHIBA_SLEEP : (useHappy ? PIXEL_SHIBA_HAPPY : PIXEL_SHIBA_BASE);
      break;
    case PET_THEME_RETRO_BOT:
      grid = useSleep ? PIXEL_BOT_SLEEP : (useHappy ? PIXEL_BOT_HAPPY : PIXEL_BOT_BASE);
      break;
    case PET_THEME_ASTRO_DARK:
      grid = useSleep ? PIXEL_ASTRO_SLEEP : (useHappy ? PIXEL_ASTRO_HAPPY : PIXEL_ASTRO_BASE);
      break;
    default:
      return;
  }

  int totalW = 16 * px;
  int totalH = 16 * px;
  int ox = cx - totalW / 2;
  int oy = bottomY - totalH;

  for (int r = 0; r < 16; r++) {
    const char* rowStr = grid[r];
    for (int c = 0; c < 16; c++) {
      uint16_t col = 0;
      if (lookupPixelPetColor(themeId, rowStr[c], col)) {
        canvas.fillRect(ox + c * px, oy + r * px, px, px, col);
      }
    }
  }

  if (pose == POSE_GEEK) {
    int ey = oy + 6 * px;
    uint16_t glassCol = (themeId == PET_THEME_ASTRO_DARK) ? rgb565c(248, 211, 98) : rgb565c(46, 34, 25);
    canvas.drawCircle(cx - 3 * px, ey, px + 2, glassCol);
    canvas.drawCircle(cx + 3 * px, ey, px + 2, glassCol);
    canvas.drawFastHLine(cx - px - 1, ey, 2 * px + 2, glassCol);
  }
}

// 16×16 原始像素图负责身体，面罩和天线按半格绘制。
static void drawAstroPet(int cx, PetPose pose, float energy, bool waking = false) {
  const PetPalette& pal = activeSpec().palette;
  const uint32_t now = millis();
  bool listening = pose == POSE_LISTENING;
  bool talking = pose == POSE_HAPPY;
  bool thinking = pose == POSE_THINKING;
  bool offline = !isWsConnected() && pose == POSE_NORMAL;
  int bob = (int)roundf(2.0f * sinf((now % 3600) * (2.0f * PI / 3600)));
  uint32_t elapsed = now - stateEnterTime;
  bool greeting = listening && !waking && elapsed < 540;
  if (greeting) bob -= (int)(7 * sinf(PI * elapsed / 540.0f));
  if (talking) bob -= constrain((int)(energy / 35), 0, 3);
  const int top = 75 + bob;
  const uint16_t visor = rgb565c(30, 48, 75);
  uint16_t light = offline ? pal.mutedInk : pal.accent;
  drawDirectionalSheen(cx, 201, 52, 8, pal.shadowCol, pal.shadowAlpha);
  drawPixelPet(cx, top + 128, PET_THEME_ASTRO_DARK, pose, 8);
  canvas.fillRect(cx - 24, top + 40, 48, 32, visor);
  canvas.fillRect(cx - 24, top + 40, 8, 3, rgb565c(85, 112, 136));

  static uint32_t nextBlink = 0;
  if ((int32_t)(now - nextBlink) >= 160) nextBlink = now + random(2800, 6400);
  bool blink = (int32_t)(now - nextBlink) >= 0;
  int glance = 0;
  if (pose == POSE_NORMAL && now % 13000 < 1300) glance = (now / 13000) % 2 ? 4 : -4;
  for (int side : {-1, 1}) {
    int x = cx + side * 16 - 4 + glance;
    if (talking) {
      canvas.fillRect(x - 4, top + 48, 16, 4, light);
      canvas.fillRect(x - 4, top + 52, 4, 4, light);
      canvas.fillRect(x + 8, top + 52, 4, 4, light);
    } else if (blink || offline) {
      canvas.fillRect(x - 3, top + 53, 14, 3, light);
    } else {
      canvas.fillRect(x, top + (thinking ? 41 : 44), 8, listening ? 16 : 12, light);
    }
  }
  bool yawn = pose == POSE_NORMAL && now % 47000 > 45800;
  int mouth = talking ? constrain((int)(energy / 9), 0, 8) : (yawn ? 8 : 0);
  canvas.fillRect(cx - (mouth ? 6 : 4), top + 63 - mouth / 2, mouth ? 12 : 8, 3 + mouth, light);
  if (listening) {
    uint16_t antenna = waking ? C_ORANGE : pal.accent;
    drawDirectionalSheen(cx, top + 4, 28, 22, antenna, 94);
    canvas.fillRect(cx - 8, top, 16, 8, antenna);
    int level = constrain((int)(energy / 80), 0, 7);
    for (int side : {-1, 1}) {
      for (int i = 0; i < 2; ++i) {
        int h = 3 + level + 3*i;
        canvas.fillRect(cx + side * (13 + 6*i) - 1, top + 4 - h, 2, 2*h, antenna);
      }
    }
    if (greeting) {
      int handY = top + 70 + ((elapsed / 135) % 2) * 6;
      canvas.fillRect(cx + 44, handY, 16, 24, pal.ink);
      canvas.fillRect(cx + 44, handY + 16, 16, 6, pal.subInk);
    }
  } else if (thinking) {
    for (int i = 0; i < 3; ++i) {
      canvas.fillCircle(cx + 31 + 11*i, top + 13 - 3*i, 2 + (int)((now / 280) % 3 == i), pal.subInk);
    }
  } else if (offline) {
    canvas.fillRect(cx - 8, top, 16, 8, pal.mutedInk);
  }
}

static void drawActivePet(int cx, int bottomY, PetPose pose, uint16_t shadowRefBg, bool isDark, int yBounce = 0, int pixelScale = 6) {
  (void)shadowRefBg;
  (void)isDark;
  const PetPalette& pal = activeSpec().palette;
  int shadowRx = (pose == POSE_FLAT) ? 62 : 44;
  int shadowRy = (pose == POSE_FLAT) ? 11 : 10;
  drawDirectionalSheen(cx, bottomY - 3, shadowRx, shadowRy, pal.shadowCol, pal.shadowAlpha);

  if (activeSpec().useCapy3D) {
    const RleAlphaSprite* sp = &CAPYLULU_SPRITE_NORMAL;
    switch (pose) {
      case POSE_HAPPY:     sp = &CAPYLULU_SPRITE_HAPPY; break;
      case POSE_LISTENING: sp = &CAPYLULU_SPRITE_LISTENING; break;
      case POSE_THINKING:  sp = &CAPYLULU_SPRITE_THINKING; break;
      case POSE_FLAT:      sp = &CAPYLULU_SPRITE_FLAT; break;
      case POSE_GEEK:      sp = &CAPYLULU_SPRITE_GEEK; break;
      default:             sp = &CAPYLULU_SPRITE_NORMAL; break;
    }
    drawRleAlphaSprite(cx - sp->width / 2, bottomY - sp->height + yBounce, *sp);
  } else {
    drawPixelPet(cx, bottomY + yBounce, currentPetTheme, pose, pixelScale);
  }
}

void drawWeatherIcon(int x, int y, int code) {
  const PetPalette& pal = activeSpec().palette;
  if (code == 0) {
    canvas.fillCircle(x + 8, y + 8, 4, pal.accent);
    canvas.drawCircle(x + 8, y + 8, 6, C_YELLOW);
  } else if (code <= 3) {
    if (code == 1 || code == 2) canvas.fillCircle(x + 12, y + 5, 3, pal.accent);
    uint16_t cloudCol = pal.isDark ? rgb565c(224, 232, 242) : rgb565c(255, 255, 255);
    canvas.fillCircle(x + 6, y + 10, 3, cloudCol);
    canvas.fillCircle(x + 11, y + 8, 4, cloudCol);
    canvas.fillRoundRect(x + 3, y + 9, 13, 5, 2, cloudCol);
    canvas.drawRoundRect(x + 3, y + 9, 13, 5, 2, blend565(pal.bg, pal.subInk, 120));
  } else {
    uint16_t cloudCol = pal.isDark ? rgb565c(190, 206, 224) : rgb565c(216, 224, 234);
    canvas.fillCircle(x + 6, y + 7, 3, cloudCol);
    canvas.fillCircle(x + 11, y + 6, 4, cloudCol);
    canvas.fillRoundRect(x + 3, y + 7, 13, 5, 2, cloudCol);
    canvas.drawLine(x + 6, y + 13, x + 5, y + 17, C_BLUE);
    canvas.drawLine(x + 10, y + 13, x + 9, y + 17, C_BLUE);
    canvas.drawLine(x + 14, y + 13, x + 13, y + 17, C_BLUE);
  }
}

void drawBatteryIndicator(int x, int y) {
  const PetPalette& pal = activeSpec().palette;
  BatteryInfo b = getBatterySafe();
  canvas.drawRoundRect(x, y + 5, 16, 9, 2, pal.subInk);
  canvas.fillRect(x + 16, y + 7, 2, 5, pal.subInk);
  int fillW = b.isUsbPowered ? 12 : constrain((b.percentage * 12) / 100, 1, 12);
  canvas.fillRect(x + 2, y + 7, fillW, 5, (b.isUsbPowered || b.percentage > 30) ? pal.accent2 : C_RED);
}

void drawXiaozhiEyes(int centerX, int centerY, XiaozhiUIPhase phase, float audioRms) {
  PetPose pose = POSE_NORMAL;
  if (phase == UI_TALKING) pose = POSE_HAPPY;
  else if (phase == UI_THINKING_FOLLOWUP) pose = POSE_THINKING;
  else if (phase == UI_LISTENING_FOLLOWUP || phase == UI_CONTINUOUS) pose = POSE_LISTENING;
  const PetPalette& pal = activeSpec().palette;
  int bounce = (phase == UI_TALKING && audioRms > 2.0f) ? (int)(sinf(millis() * 0.02f) * 2.0f) : 0;
  drawActivePet(centerX, centerY + 46, pose, pal.isDark ? pal.bg : pal.stageBg, pal.isDark, bounce);
}

void drawLuluFace(int cx, int cy, LuluEmotion emotion, bool blinking, int mouthHeight, bool isChat) {
  (void)blinking;
  PetPose pose = POSE_NORMAL;
  if (emotion == EMOTE_HAPPY) pose = POSE_HAPPY;
  else if (emotion == EMOTE_THINKING) pose = POSE_THINKING;
  else if (emotion == EMOTE_LISTENING) pose = POSE_LISTENING;
  const PetPalette& pal = activeSpec().palette;
  int bounce = (isChat && mouthHeight > 0) ? (int)(sinf(millis() * 0.022f) * min((float)mouthHeight, 2.0f)) : 0;
  drawActivePet(cx, cy + 48, pose, pal.isDark ? pal.bg : pal.stageBg, pal.isDark, bounce);
}

void drawFluidWave(int startX, int cy, int totalW, float energy, uint16_t colPrimary, uint16_t colSecondary) {
  int halfW = totalW / 2;
  float amp = constrain(energy * 0.45f + 4.0f, 4.0f, 22.0f);
  unsigned long t = millis();
  for (int dx = -halfW; dx <= halfW; dx += 2) {
    float normX = (float)dx / (float)halfW;
    float envelope = max(0.0f, 1.0f - normX * normX);
    float w1 = sinf(dx * 0.16f + (float)t * 0.010f) * amp * envelope;
    float w2 = cosf(dx * 0.30f - (float)t * 0.015f) * (amp * 0.5f) * envelope;
    int h = max(2, (int)fabs(w1 + w2));
    int px = startX + halfW + dx;
    canvas.drawFastVLine(px, cy - h / 2, h, colPrimary);
    if (h > 6) {
      canvas.drawPixel(px, cy - h / 2 - 1, colSecondary);
      canvas.drawPixel(px, cy + h / 2, colSecondary);
    }
  }
}

// ==================== 排班分类与日期解析引擎 ====================

static bool isStandaloneWord(const String& s, const String& word) {
  int idx = s.indexOf(word);
  if (idx < 0) return false;
  int wLen = word.length();
  int sLen = s.length();
  bool prevOk = (idx == 0) || (!isAlphaNumeric(s[idx - 1]) && s[idx - 1] != '_');
  bool nextOk = (idx + wLen == sLen) || (!isAlphaNumeric(s[idx + wLen]) && s[idx + wLen] != '_');
  return prevOk && nextOk;
}

static int classifyShiftInfo(const String& text, String& outCode, String& outBadge, uint16_t& outColor, bool& outIsChinese) {
  if (text.indexOf("N1") >= 0) { outCode = "N1"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = false; return 10; }
  if (text.indexOf("N2") >= 0) { outCode = "N2"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = false; return 10; }
  if (text.indexOf("N3") >= 0) { outCode = "N3"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = false; return 10; }
  if (text.indexOf("N4") >= 0) { outCode = "N4"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = false; return 10; }
  if (text.indexOf("大夜") >= 0) { outCode = "大夜"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = true; return 10; }
  if (text.indexOf("前夜") >= 0 || text.indexOf("后夜") >= 0) { outCode = "夜班"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = true; return 10; }
  if (text.indexOf("夜班") >= 0 || text.indexOf("[夜]") >= 0 || text.indexOf("(夜)") >= 0) { outCode = "夜"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = true; return 10; }
  if (isStandaloneWord(text, "N")) { outCode = "N"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = false; return 10; }
  if (text.indexOf("夜") >= 0) { outCode = "夜"; outBadge = "夜"; outColor = C_PURPLE; outIsChinese = true; return 10; }

  if (text.indexOf("E12") >= 0) { outCode = "E12"; outBadge = "小"; outColor = C_CYAN; outIsChinese = false; return 9; }
  if (text.indexOf("E8") >= 0) { outCode = "E8"; outBadge = "E8"; outColor = C_CYAN; outIsChinese = false; return 9; }
  if (text.indexOf("小夜") >= 0) { outCode = "小夜"; outBadge = "小"; outColor = C_CYAN; outIsChinese = true; return 9; }
  if (text.indexOf("中班") >= 0) { outCode = "中班"; outBadge = "中"; outColor = C_CYAN; outIsChinese = true; return 9; }
  if (isStandaloneWord(text, "E")) { outCode = "E"; outBadge = "小"; outColor = C_CYAN; outIsChinese = false; return 9; }

  if (text.indexOf("D*") >= 0) { outCode = "D*"; outBadge = "白"; outColor = C_BLUE; outIsChinese = false; return 8; }
  if (text.indexOf("D1") >= 0) { outCode = "D1"; outBadge = "白"; outColor = C_BLUE; outIsChinese = false; return 8; }
  if (text.indexOf("D2") >= 0) { outCode = "D2"; outBadge = "白"; outColor = C_BLUE; outIsChinese = false; return 8; }
  if (text.indexOf("D3") >= 0) { outCode = "D3"; outBadge = "白"; outColor = C_BLUE; outIsChinese = false; return 8; }
  if (text.indexOf("D4") >= 0) { outCode = "D4"; outBadge = "白"; outColor = C_BLUE; outIsChinese = false; return 8; }
  if (text.indexOf("D5") >= 0) { outCode = "D5"; outBadge = "白"; outColor = C_BLUE; outIsChinese = false; return 8; }
  if (text.indexOf("DT2") >= 0) { outCode = "DT2"; outBadge = "白"; outColor = C_BLUE; outIsChinese = false; return 8; }
  if (text.indexOf("大白") >= 0 || text.indexOf("早班") >= 0) { outCode = "早班"; outBadge = "白"; outColor = C_BLUE; outIsChinese = true; return 8; }
  if (text.indexOf("白班") >= 0 || text.indexOf("[白]") >= 0 || text.indexOf("(白)") >= 0 || text.indexOf("日班") >= 0) { outCode = "白"; outBadge = "白"; outColor = C_BLUE; outIsChinese = true; return 8; }
  if (isStandaloneWord(text, "D")) { outCode = "D"; outBadge = "白"; outColor = C_BLUE; outIsChinese = false; return 8; }

  if (text.indexOf("手术") >= 0 || text.indexOf("开刀") >= 0 || text.indexOf("上台") >= 0) {
    outCode = "手术"; outBadge = "术"; outColor = C_RED; outIsChinese = true; return 8;
  }
  if (text.indexOf("急诊") >= 0 || text.indexOf("抢救") >= 0) {
    outCode = "急诊"; outBadge = "急"; outColor = C_RED; outIsChinese = true; return 8;
  }
  if (text.indexOf("门诊") >= 0 || isStandaloneWord(text, "M") || text.indexOf(" M(") >= 0 || text.indexOf("M (") >= 0) {
    outCode = "门诊"; outBadge = "门"; outColor = C_CLAUDE; outIsChinese = true; return 7;
  }
  if (text.indexOf("H8") >= 0) { outCode = "H8"; outBadge = "连"; outColor = C_ORANGE; outIsChinese = false; return 7; }
  if (text.indexOf("连班") >= 0 || text.indexOf("8小时") >= 0 || text.indexOf("8h") >= 0 || text.indexOf("8H") >= 0) {
    outCode = "连班"; outBadge = "连"; outColor = C_ORANGE; outIsChinese = true; return 7;
  }
  if (text.indexOf("查房") >= 0) { outCode = "查房"; outBadge = "查"; outColor = C_CYAN; outIsChinese = true; return 6; }
  if (text.indexOf("备班") >= 0 || text.indexOf("机动") >= 0) { outCode = "备班"; outBadge = "备"; outColor = C_ORANGE; outIsChinese = true; return 5; }
  if (text.indexOf("休") >= 0 || text.indexOf("假") >= 0 || isStandaloneWord(text, "R") || text.indexOf(" R(") >= 0 || text.indexOf("R (") >= 0) {
    outCode = "休"; outBadge = "休"; outColor = C_GREEN; outIsChinese = true; return 5;
  }
  if (text.indexOf("会议") >= 0 || text.indexOf("开会") >= 0 || text.indexOf("例会") >= 0 ||
      text.indexOf("晨会") >= 0 || text.indexOf("科会") >= 0 || text.indexOf("培训") >= 0 ||
      text.indexOf("讲座") >= 0 || text.indexOf("业务学习") >= 0) {
    outCode = "会议"; outBadge = "会"; outColor = C_AMBER; outIsChinese = true; return 4;
  }
  if (text.indexOf("健身") >= 0 || text.indexOf("锻炼") >= 0 || text.indexOf("运动") >= 0) {
    outCode = "健身"; outBadge = "健";
    outColor = (text.indexOf("夜") >= 0 || text.indexOf("晚") >= 0) ? C_PURPLE : C_BLUE;
    outIsChinese = true;
    return 6;
  }
  if (text.indexOf("班") >= 0) { outCode = "班"; outBadge = "班"; outColor = C_BLUE; outIsChinese = true; return 2; }
  outCode = "待办"; outBadge = "办"; outColor = C_GRAY; outIsChinese = true; return 1;
}

int getShiftPriority(const String& s) {
  String code, badge; uint16_t color; bool isZh;
  return classifyShiftInfo(s, code, badge, color, isZh);
}

ShiftBadge getShiftBadge(const String& text) {
  String code, badge; uint16_t color; bool isZh;
  classifyShiftInfo(text, code, badge, color, isZh);
  return {badge, color};
}

bool matchDateInText(const String& s, int targetMonth, int targetDay, int targetYear) {
  int len = s.length();
  if (len < 2) return false;
  if (s.indexOf("每天") >= 0 || s.indexOf("每日") >= 0) return true;

  int yueIdx = s.indexOf("月");
  if (yueIdx > 0) {
    int mStart = yueIdx - 1;
    while (mStart >= 0 && isDigit(s[mStart])) mStart--;
    mStart++;
    if (yueIdx - mStart >= 1 && yueIdx - mStart <= 2) {
      int m = s.substring(mStart, yueIdx).toInt();
      if (targetYear > 0 && mStart >= 4) {
        int nianIdx = s.substring(0, mStart).lastIndexOf("年");
        if (nianIdx >= 4) {
          int y = s.substring(nianIdx - 4, nianIdx).toInt();
          if (y > 2000 && y != targetYear) return false;
        }
      }
      if (m == targetMonth) {
        int afterMonth = yueIdx + 3;
        while (afterMonth < len && (s[afterMonth] == ' ' || s[afterMonth] == '\t')) afterMonth++;
        if (afterMonth < len && isDigit(s[afterMonth])) {
          int dEnd = afterMonth;
          while (dEnd < len && isDigit(s[dEnd])) dEnd++;
          int d = s.substring(afterMonth, dEnd).toInt();
          if (d == targetDay) return true;
        }
      }
    }
  }

  for (int i = 0; i < len - 1; i++) {
    char sep = s[i];
    if (sep == '/' || sep == '-' || sep == '.') {
      if (i > 0 && isDigit(s[i - 1])) {
        int d1Start = i - 1;
        while (d1Start > 0 && isDigit(s[d1Start - 1])) d1Start--;
        int numLen = i - d1Start;
        if (numLen == 4) {
          int y = s.substring(d1Start, i).toInt();
          if (targetYear > 0 && y != targetYear) return false;
          continue;
        }
        if (numLen >= 1 && numLen <= 2) {
          int m = s.substring(d1Start, i).toInt();
          if (m < 1 || m > 12) continue;
          if (i + 1 < len && isDigit(s[i + 1])) {
            int dEnd = i + 1;
            while (dEnd < len && isDigit(s[dEnd])) dEnd++;
            int d = s.substring(i + 1, dEnd).toInt();
            if (d < 1 || d > 31) continue;
            if (sep == '.' || sep == '-') {
              String tail = s.substring(dEnd);
              if (tail.startsWith("小时") || tail.startsWith("分") || tail.startsWith("点") ||
                  tail.startsWith("元") || tail.startsWith("斤") || tail.startsWith("米") ||
                  tail.startsWith("kg") || tail.startsWith("KG") || tail.startsWith("h") ||
                  tail.startsWith("H") || tail.startsWith("%") || tail.startsWith("V")) {
                continue;
              }
            }
            if (m == targetMonth && d == targetDay) return true;
          }
        }
      }
    }
  }

  if (s.indexOf("月") < 0 && s.indexOf("/") < 0 && s.indexOf("-") < 0) {
    int rIdx = s.indexOf("日");
    if (rIdx < 0) rIdx = s.indexOf("号");
    if (rIdx > 0 && isDigit(s[rIdx - 1])) {
      int dStart = rIdx - 1;
      while (dStart > 0 && isDigit(s[dStart - 1])) dStart--;
      int d = s.substring(dStart, rIdx).toInt();
      if (d == targetDay) return true;
    }
  }
  return false;
}

String normalizeScheduleDate(const String& rawText) {
  String s = rawText;
  s.trim();
  if (s.length() == 0) return s;
  if (s.indexOf('/') >= 0 || s.indexOf('-') >= 0 || s.indexOf("月") >= 0 ||
      s.indexOf("每天") >= 0 || s.indexOf("每日") >= 0) {
    return s;
  }

  time_t rawtime;
  time(&rawtime);
  struct tm curTmBuf;
  struct tm* curTm = localtime_r(&rawtime, &curTmBuf);
  if (!curTm || curTm->tm_year < 120) return s;

  int offsetDays = -1;
  String replaceTarget = "";

  if (s.indexOf("今天") >= 0) { offsetDays = 0; replaceTarget = "今天"; }
  else if (s.indexOf("大后天") >= 0) { offsetDays = 3; replaceTarget = "大后天"; }
  else if (s.indexOf("后天") >= 0) { offsetDays = 2; replaceTarget = "后天"; }
  else if (s.indexOf("明天") >= 0) { offsetDays = 1; replaceTarget = "明天"; }
  else {
    int curWday = curTm->tm_wday;
    int curMonOffset = (curWday + 6) % 7;
    const char* weekNames[7]  = {"周日", "周一", "周二", "周三", "周四", "周五", "周六"};
    const char* weekNames2[7] = {"星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"};
    const char* nextShort[7]  = {"下周日", "下周一", "下周二", "下周三", "下周四", "下周五", "下周六"};
    const char* nextAlt[7]    = {"下星期日", "下星期一", "下星期二", "下星期三", "下星期四", "下星期五", "下星期六"};

    for (int w = 0; w < 7; w++) {
      bool isNextWeek = false;
      String matched = "";
      if (s.indexOf(nextShort[w]) >= 0) { matched = nextShort[w]; isNextWeek = true; }
      else if (s.indexOf(nextAlt[w]) >= 0) { matched = nextAlt[w]; isNextWeek = true; }
      else if (w == 0 && (s.indexOf("下周天") >= 0 || s.indexOf("下星期天") >= 0)) {
        matched = s.indexOf("下周天") >= 0 ? "下周天" : "下星期天";
        isNextWeek = true;
      } else if (s.indexOf(weekNames[w]) >= 0) { matched = weekNames[w]; }
      else if (s.indexOf(weekNames2[w]) >= 0) { matched = weekNames2[w]; }
      else if (w == 0 && s.indexOf("周天") >= 0) { matched = "周天"; }
      else if (w == 0 && s.indexOf("星期天") >= 0) { matched = "星期天"; }

      if (matched.length() > 0) {
        if (s.indexOf("下周") >= 0 || s.indexOf("下星期") >= 0) isNextWeek = true;
        if (isNextWeek) {
          int targetMonOffset = (w + 6) % 7;
          offsetDays = (7 - curMonOffset) + targetMonOffset;
          s.replace(matched, "");
          s.replace("下周", "");
          s.replace("下星期", "");
          replaceTarget = "";
        } else {
          int diff = (w - curWday + 7) % 7;
          if (diff == 0) diff = 7;
          offsetDays = diff;
          replaceTarget = matched;
        }
        break;
      }
    }
  }

  if (offsetDays >= 0) {
    time_t targetSec = rawtime + (time_t)offsetDays * 86400;
    struct tm tTmBuf;
    struct tm* tTm = localtime_r(&targetSec, &tTmBuf);
    if (tTm) {
      char dateBuf[16];
      snprintf(dateBuf, sizeof(dateBuf), "%02d/%02d ", tTm->tm_mon + 1, tTm->tm_mday);
      if (replaceTarget.length() > 0) s.replace(replaceTarget, "");
      s.trim();
      return String(dateBuf) + s;
    }
  }
  return s;
}

static int extractDateKey(const String& s) {
  if (s.indexOf("每天") >= 0 || s.indexOf("每日") >= 0) return 0;
  time_t rawtime;
  time(&rawtime);
  struct tm curTmBuf;
  struct tm* curTm = localtime_r(&rawtime, &curTmBuf);
  int curYear = curTm ? (curTm->tm_year + 1900) : 2026;

  int yIdx = s.indexOf("月");
  if (yIdx > 0) {
    int mStart = yIdx - 1;
    while (mStart >= 0 && isDigit(s[mStart])) mStart--;
    mStart++;
    int m = s.substring(mStart, yIdx).toInt();
    int after = yIdx + 3;
    while (after < (int)s.length() && (s[after] == ' ' || s[after] == '\t')) after++;
    if (after < (int)s.length() && isDigit(s[after])) {
      int dEnd = after;
      while (dEnd < (int)s.length() && isDigit(s[dEnd])) dEnd++;
      int d = s.substring(after, dEnd).toInt();
      if (m >= 1 && m <= 12 && d >= 1 && d <= 31) return curYear * 10000 + m * 100 + d;
    }
  }

  for (int i = 0; i < (int)s.length() - 1; i++) {
    char sep = s[i];
    if (sep == '/' || sep == '-' || sep == '.') {
      if (i > 0 && isDigit(s[i - 1])) {
        int d1Start = i - 1;
        while (d1Start > 0 && isDigit(s[d1Start - 1])) d1Start--;
        int numLen = i - d1Start;
        if (numLen == 4) continue;
        if (numLen >= 1 && numLen <= 2) {
          int m = s.substring(d1Start, i).toInt();
          if (i + 1 < (int)s.length() && isDigit(s[i + 1])) {
            int dEnd = i + 1;
            while (dEnd < (int)s.length() && isDigit(s[dEnd])) dEnd++;
            int d = s.substring(i + 1, dEnd).toInt();
            if (m >= 1 && m <= 12 && d >= 1 && d <= 31) return curYear * 10000 + m * 100 + d;
          }
        }
      }
    }
  }
  return 99999999;
}

void sortTodoList() {
  if (lockTodoList(pdMS_TO_TICKS(200))) {
    std::stable_sort(todoList.begin(), todoList.end(), [](const TodoItem& a, const TodoItem& b) {
      int keyA = extractDateKey(a.text);
      int keyB = extractDateKey(b.text);
      if (keyA != keyB) return keyA < keyB;
      return false;
    });
    unlockTodoList();
  }
}

String formatShiftDisplay(const String& raw) {
  String s = raw;
  s.trim();
  int len = s.length();
  if (len == 0) return "";

  for (int i = 1; i <= 5 && i < len; i++) {
    if (s[i] == '/' || s[i] == '-' || s[i] == '.') {
      bool allDigitsBefore = true;
      for (int k = 0; k < i; k++) {
        if (!isDigit(s[k])) { allDigitsBefore = false; break; }
      }
      if (allDigitsBefore) {
        int dEnd = i + 1;
        while (dEnd < len && isDigit(s[dEnd])) dEnd++;
        if (dEnd > i + 1) {
          s = s.substring(dEnd);
          s.trim();
          break;
        }
      }
    }
  }

  int yueIdx = s.indexOf("月");
  if (yueIdx > 0 && yueIdx <= 4) {
    int afterYue = yueIdx + 3;
    while (afterYue < (int)s.length() && (s[afterYue] == ' ' || isDigit(s[afterYue]))) afterYue++;
    if (s.substring(afterYue).startsWith("日") || s.substring(afterYue).startsWith("号")) afterYue += 3;
    s = s.substring(afterYue);
    s.trim();
  }

  const char* tags[] = {"[白班]","[夜班]","[休]","[门诊]","[手术]","[查房]","[会议]","[连班]","[急诊]","[班]"};
  for (const char* t : tags) s.replace(t, "");
  s.replace("(白)", " 白班"); s.replace("(夜)", " 夜班"); s.replace("(休)", " 休息");
  s.replace("(小夜)", " 小夜"); s.replace("(门诊)", " 门诊"); s.replace("(8小时)", " 8小时");
  s.replace("（白）", " 白班"); s.replace("（夜）", " 夜班"); s.replace("（休）", " 休息");
  s.replace("（小夜）", " 小夜"); s.replace("（门诊）", " 门诊"); s.replace("（8小时）", " 8小时");
  s.replace("  ", " ");
  s.trim();
  return s.length() > 0 ? s : raw;
}

static DayShiftInfo getShiftForDayFromList(const std::vector<TodoItem>& list, int targetDay, int targetMonth, int targetYear) {
  DayShiftInfo bestInfo;
  bestInfo.hasShift = false;
  bestInfo.code = "";
  bestInfo.badgeColor = C_BLUE;
  bestInfo.isChinese = false;
  bestInfo.isDone = false;
  bestInfo.fullText = "";
  int bestScore = -1;

  for (const auto& item : list) {
    if (matchDateInText(item.text, targetMonth, targetDay, targetYear)) {
      String code, badge;
      uint16_t color;
      bool isZh;
      int prio = classifyShiftInfo(item.text, code, badge, color, isZh);
      bool isDaily = (item.text.indexOf("每天") >= 0 || item.text.indexOf("每日") >= 0);
      int totalScore = prio + (item.done ? 0 : (isDaily ? 80 : 100));
      if (totalScore > bestScore) {
        bestScore = totalScore;
        bestInfo.hasShift = true;
        bestInfo.code = code;
        bestInfo.badgeColor = color;
        bestInfo.isChinese = isZh;
        bestInfo.isDone = item.done;
        bestInfo.fullText = item.text;
      }
    }
  }
  return bestInfo;
}

DayShiftInfo getShiftForDay(int targetDay, int targetMonth, int targetYear) {
  std::vector<TodoItem> snapshot = getTodoListCopy();
  return getShiftForDayFromList(snapshot, targetDay, targetMonth, targetYear);
}

struct MiniShiftItem {
  String whenTag;
  String title;
  String code;
  uint16_t color;
};

static std::vector<MiniShiftItem> collectUpcomingShifts(const std::vector<TodoItem>& tasks, const struct tm& nowTm, int maxCount) {
  std::vector<MiniShiftItem> out;
  if (tasks.empty()) return out;

  time_t baseTime;
  time(&baseTime);
  struct tm curBuf;
  struct tm* cur = localtime_r(&baseTime, &curBuf);
  int curYear = cur ? (cur->tm_year + 1900) : (nowTm.tm_year + 1900);
  int curMonth = cur ? (cur->tm_mon + 1) : (nowTm.tm_mon + 1);
  int curDay = cur ? cur->tm_mday : nowTm.tm_mday;

  for (int offset = 0; offset <= 30 && (int)out.size() < maxCount; offset++) {
    time_t tSec = baseTime + (time_t)offset * 86400;
    struct tm tb;
    struct tm* ftm = localtime_r(&tSec, &tb);
    if (!ftm) continue;
    int fy = (offset == 0) ? curYear : (ftm->tm_year + 1900);
    int fm = (offset == 0) ? curMonth : (ftm->tm_mon + 1);
    int fd = (offset == 0) ? curDay : ftm->tm_mday;

    DayShiftInfo info = getShiftForDayFromList(tasks, fd, fm, fy);
    if (info.hasShift && !info.isDone) {
      char tag[16];
      if (offset == 0) strcpy(tag, "今日");
      else if (offset == 1) strcpy(tag, "明日");
      else snprintf(tag, sizeof(tag), "%d/%d", fm, fd);

      String disp = formatShiftDisplay(info.fullText);
      if (disp.length() == 0) disp = info.code;
      out.push_back({String(tag), disp, info.code, info.badgeColor});
    }
  }

  if (out.empty()) {
    for (const auto& item : tasks) {
      if ((int)out.size() >= maxCount) break;
      if (!item.done) {
        String code, badge; uint16_t color; bool isZh;
        classifyShiftInfo(item.text, code, badge, color, isZh);
        out.push_back({"待办", formatShiftDisplay(item.text), code, color});
      }
    }
  }
  return out;
}

// ==================== 视图 1A：深夜躺平丝绒暗屏（World A 暗调美学） ====================

static void renderNightSleepDashboard(const struct tm& timeinfo) {
  const PetPalette& pal = (currentPetTheme == PET_THEME_ASTRO_DARK) ? activeSpec().palette : NIGHT_SLEEP_PALETTE;
  restoreCachedSceneBackground(BG_SCENE_NIGHT, pal);

  bool timeValid = (timeinfo.tm_year >= 120);
  char timeStr[16] = "--:--";
  if (timeValid) snprintf(timeStr, sizeof(timeStr), "%02d:%02d", timeinfo.tm_hour, timeinfo.tm_min);

  int cw = measureEditorialClock(timeStr, din_clk_night_glyphs, DIN_CLK_NIGHT_COUNT);
  drawEditorialClock((320 - cw) / 2, 22, timeStr,
                     din_clk_night_glyphs, DIN_CLK_NIGHT_COUNT, din_clk_night_bitmap,
                     pal.ink, pal.accent);

  // 极简一行明日提示 / 日期（4-bit 抗锯齿苹方 SC）
  std::vector<TodoItem> tasks = getTodoListCopy();
  auto upcoming = collectUpcomingShifts(tasks, timeinfo, 1);
  String subLine;
  if (!upcoming.empty()) {
    subLine = upcoming[0].whenTag + "  " + upcoming[0].title;
  } else if (timeValid) {
    const char* wdays[] = {"周日", "周一", "周二", "周三", "周四", "周五", "周六"};
    char db[28];
    snprintf(db, sizeof(db), "%02d.%02d  %s", timeinfo.tm_mon + 1, timeinfo.tm_mday, wdays[timeinfo.tm_wday % 7]);
    subLine = String(db);
  }
  if (subLine.length() > 0) {
    drawSmoothTextCenter(160, 102, subLine, UI_FONT_PF12M, pal.subInk, 260);
  }

  // 超大 156x94 彻底躺平 3D 水豚噜噜（或休眠像素宠）
  int breath = ((millis() / 1200) % 2 == 0) ? 0 : 1;
  drawDirectionalSheen(160, 224, 66, 11, pal.shadowCol, pal.shadowAlpha);
  if (activeSpec().useCapy3D) {
    const RleAlphaSprite& sp = CAPYLULU_SPRITE_FLAT;
    drawRleAlphaSprite(160 - sp.width / 2, 227 - sp.height + breath, sp);
  } else {
    drawPixelPet(160, 224 + breath, currentPetTheme, POSE_FLAT, 6);
  }

  // 轻声漂浮 z Z
  int zOff = ((millis() / 1200) % 2 == 0) ? 0 : -2;
  drawSmoothText(234, 152 + zOff, "z", UI_FONT_PF12M, pal.accent2);
  drawSmoothText(246, 134 + zOff, "Z", UI_FONT_PF15SB, pal.accent2);

  canvas.pushSprite(0, 0);
}

// ==================== 视图 1B：时钟与桌宠 ====================

static void drawCompanion(int cx, PetPose pose, float energy, bool waking = false) {
  if (currentPetTheme == PET_THEME_ASTRO_DARK) {
    drawAstroPet(cx, pose, energy, waking);
    return;
  }
  const PetPalette& pal = activeSpec().palette;
  const uint32_t now = millis(), elapsed = now - stateEnterTime;
  const bool listening = pose == POSE_LISTENING;
  const bool talking = pose == POSE_HAPPY;
  const bool thinking = pose == POSE_THINKING;
  const bool frog = currentPetTheme == PET_THEME_MATCHA_FROG;
  const bool dog = currentPetTheme == PET_THEME_SHIBA;
  const bool blink = now % 4680 < 185;
  const int level = constrain((int)(energy / (talking ? 20 : 80)), 0, 7);
  int bob = (int)roundf(2 * sinf((now % 3400) * (2 * PI / 3400)));
  if (listening && !waking && elapsed < 500) bob -= (int)(8 * sinf(PI * elapsed / 500));
  if (talking) bob -= level / 2;
  if (pose == POSE_NORMAL && frog && now % 10200 < 560)
    bob -= (int)(10 * sinf(PI * (now % 10200) / 560));
  if (activeSpec().useCapy3D) {
    // 保留原始 RLE 各动作的透明边缘。普通姿态比其它动作高 28 像素。
    drawActivePet(cx, 201, pose, pal.bgBot, pal.isDark, bob);
    if (pose == POSE_NORMAL && blink) {
      for (int side : {-1, 1}) {
        int x = cx + side * 16;
        canvas.fillEllipse(x, 97 + bob, 7, 6, rgb565c(249, 195, 87));
        canvas.drawFastHLine(x - 5, 98 + bob, 11, rgb565c(91, 49, 24));
      }
    }
    if (talking) {
      for (int i = -2; i <= 2; ++i) {
        int h = 2 + level * (3 - abs(i)) / 2;
        canvas.fillRoundRect(cx + i*8 - 2, 70 - h, 4, 2*h, 2, pal.accent);
      }
    }
  } else {
    const int top = 75 + bob;
    drawActivePet(cx, 203, pose, pal.bgBot, pal.isDark, bob, 8);
    uint16_t eye = 0, face = 0;
    lookupPixelPetColor(currentPetTheme, 'K', eye);
    lookupPixelPetColor(currentPetTheme, frog ? 'G' : dog ? 'A' : 'D', face);
    if (!talking) {
      int glance = now % 11700 < 1300 ? ((now / 11700) % 2 ? 3 : -3) : 0;
      for (int side : {-1, 1}) {
        int x = cx + side * (frog || dog ? 28 : 12);
        int y = top + (frog ? 28 : dog ? 52 : 44);
        canvas.fillRect(x - 11, y - 4, 22, 8, face);
        if (blink || (!isWsConnected() && pose == POSE_NORMAL)) {
          canvas.fillRect(x - 6, y, 12, 3, eye);
        } else {
          int ex = x + (listening ? 0 : glance);
          int ey = y - (thinking ? 3 : 0);
          canvas.fillRect(ex - 4, ey - 4, 8, listening ? 12 : 8, eye);
          canvas.fillRect(ex - 3, ey - 3, 3, 3, C_WHITE);
        }
      }
    } else {
      int y = top + (dog ? 72 : frog ? 64 : 56);
      canvas.fillRect(cx - 8, y, 16, 8, dog ? rgb565c(255,245,228) : eye);
      canvas.fillRect(cx - 8, y, 16, 2 + level, eye);
      if (level > 1) canvas.fillRect(cx - 5, y + 2, 10, level - 1, rgb565c(244,128,122));
    }
  }
  if (listening) {
    for (int side : {-1, 1}) {
      for (int i = 0; i < 3; ++i) {
        int h = 3 + level + (i == 1 ? 5 : 0);
        canvas.fillRoundRect(cx + side * (39 + i*7) - 2, 61 - h, 4, 2*h, 2,
                             waking ? pal.accent2 : pal.accent);
      }
    }
  } else if (thinking) {
    for (int i = 0; i < 3; ++i)
      canvas.fillCircle(cx - 13 + 13*i, 61, 3, now / 270 % 3 == i ? pal.accent : pal.border);
  }
}

static void drawStandbyPet(bool waking, float energy) {
  drawCompanion(250, waking ? POSE_LISTENING : POSE_NORMAL, energy, waking);
  if (waking || !isWsConnected()) {
    const char* label = waking ? "识别中" : (isWiFiConnected() ? "服务离线" : "网络离线");
    drawSmoothTextCenter(250, 211, label, UI_FONT_PF15SB, activeSpec().palette.isDark ? (waking ? C_ORANGE : C_AMBER) : activeSpec().palette.accent, 110);
  }
}

void animatePetDashboard(bool waking, float micRms) {
  // 仅恢复右侧角色区域，保持时钟、天气和排班不动。
  if (cachedBgScene == BG_SCENE_DASHBOARD && cachedBgTheme == currentPetTheme &&
      bgCacheReady && canvas.getBuffer() && bgCache.getBuffer() &&
      (!waking || targetStandbyState == STATE_STANDBY_DASHBOARD)) {
    auto dst = static_cast<uint16_t*>(canvas.getBuffer());
    auto src = static_cast<const uint16_t*>(bgCache.getBuffer());
    for (int row = 38; row < 240; ++row) {
      int offset = row * 320 + 186;
      memcpy(dst + offset, src + offset, 134 * sizeof(uint16_t));
    }
    drawStandbyPet(waking, micRms);
    lcd.setClipRect(186, 38, 134, 202);
  } else if (waking) {
    canvas.fillRoundRect(237, 204, 77, 29, 6, activeSpec().palette.bgTop);
    drawSmoothTextCenter(275, 208, "识别中", UI_FONT_PF15SB, activeSpec().palette.accent, 72);
    lcd.setClipRect(237, 204, 77, 29);
  } else return;
  canvas.pushSprite(0, 0);
  lcd.clearClipRect();
}

static void renderEditorialDepthDashboard(const struct tm& timeinfo) {
  const PetPalette& pal = activeSpec().palette;

  // 1. 全出血建筑材质渐变背景 + 定向环境光（从 PSRAM 缓存 1.2ms 瞬时恢复，绝不阻塞音频！）
  restoreCachedSceneBackground(BG_SCENE_DASHBOARD, pal);

  // 2. 顶部极简留白信息栏 (y=11，全 4-bit 抗锯齿苹方 SC)
  bool timeValid = (timeinfo.tm_year >= 120);
  const char* wdays[] = {"周日", "周一", "周二", "周三", "周四", "周五", "周六"};
  char dateLine[28] = "同步时间中";
  if (timeValid) {
    int sw = (timeinfo.tm_wday >= 0 && timeinfo.tm_wday < 7) ? timeinfo.tm_wday : 0;
    snprintf(dateLine, sizeof(dateLine), "%02d.%02d  %s", timeinfo.tm_mon + 1, timeinfo.tm_mday, wdays[sw]);
  }
  // 联网正常时保持纯静留白；仅断网/未连服务端时在左侧边缘轻声提醒
  if (!isWiFiConnected() || !isWsConnected()) {
    canvas.fillCircle(9, 19, 2, !isWiFiConnected() ? C_RED : C_AMBER);
  }
  const auto& headerFont = UI_FONT_PF15SB;
  drawSmoothText(18, 9, dateLine, headerFont, pal.subInk, 128);

  // 右上天气（极简 1px 几何天气标 + 丝滑苹方 SC，严格右对齐 x=302）
  WeatherInfo curW = getWeatherSafe();
  String wStr = "待更新";
  if (curW.valid) {
    String wDesc = curW.text.length() > 0 ? curW.text : "晴";
    wStr = String((int)curW.temp) + "° " + wDesc;
    if (curW.city.length()) {
      String full = curW.city + " " + wStr;
      if (measureSmoothText(full, headerFont) <= 160) wStr = full;
    }
  }
  int wDrawn = drawSmoothTextRight(302, 9, wStr, headerFont, pal.subInk, 160);
  drawMinimalWeatherIcon(302 - wDrawn - 13, 19, curW.valid ? curW.code : 0, pal.accent, pal.subInk);

  // 3. 左侧时钟，右侧独立刷新角色
  char timeStr[16] = "--:--";
  if (timeValid) snprintf(timeStr, sizeof(timeStr), "%02d:%02d", timeinfo.tm_hour, timeinfo.tm_min);
  drawEditorialClock(14, 51, timeStr, din_clk_night_glyphs, DIN_CLK_NIGHT_COUNT,
                     din_clk_night_bitmap, pal.ink, pal.accent);
  canvas.drawFastHLine(18, 145, 134, pal.border);
  auto shifts = collectUpcomingShifts(getTodoListCopy(), timeinfo, 2);
  if (shifts.empty()) drawSmoothText(18, 165, "暂无排班", UI_FONT_PF15SB, pal.subInk);
  for (size_t i = 0; i < shifts.size(); ++i) {
    int y = 158 + 28 * i;
    canvas.fillCircle(20, y + 10, 2, shifts[i].code == "休" ? pal.accent2 : pal.accent);
    drawSmoothText(28, y + 2, shifts[i].whenTag, UI_FONT_PF12M, pal.subInk, 36);
    drawSmoothText(66, y, shifts[i].title, UI_FONT_PF15SB, i ? pal.subInk : pal.ink, 114);
  }
  drawStandbyPet(false, 0);
  canvas.pushSprite(0, 0);
}

bool isNightDashboard(const struct tm& timeinfo) {
  bool timeValid = (timeinfo.tm_year >= 120);
  bool isNightHour = timeValid && (timeinfo.tm_hour >= 23 || timeinfo.tm_hour < 6);
  return forceNightPreview || (nightAutoTheme && isNightHour);
}

void renderStandbyDashboard(const struct tm& timeinfo) {
  if (isNightDashboard(timeinfo)) {
    renderNightSleepDashboard(timeinfo);
    return;
  }
  renderEditorialDepthDashboard(timeinfo);
}

// ==================== 视图 2：语音对话屏 ====================

static void drawReplyCaption(const String& text, size_t playingByte, bool talking) {
  const PetPalette& pal = activeSpec().palette;
  canvas.setFont(&fonts::efontCN_16_b);
  canvas.setTextDatum(textdatum_t::top_left);
  // 只在内容更新时排版。按 UTF-8 的字节位置查找行，不在多字节字符中间切断字幕。
  static String cachedText;
  struct Line { size_t begin, end; };
  static std::vector<Line> lines;
  if (cachedText != text) {
    lines.clear();
    cachedText = text;
    size_t begin = 0, previous = 0;
    int width = 0, previousWidth = 0;
    for (size_t i = 0; i < text.length();) {
      size_t next = i + utf8CharLen((uint8_t)text[i]);
      if (next > text.length() || next <= i) break;
      String ch = text.substring(i, next);
      if (ch == "\n" || ch == "\r") {
        if (i > begin) lines.push_back({begin, i});
        begin = next;
        width = 0;
      } else {
        int advance = canvas.textWidth(ch);
        if (width + advance > 160 && i > begin) {
          bool keepPair = previous > begin && strstr("，。？！、：；）》,.?!", ch.c_str());
          size_t end = keepPair ? previous : i;
          lines.push_back({begin, end});
          begin = end;
          width = keepPair ? previousWidth : 0;
        }
        width += advance;
        previousWidth = advance;
      }
      previous = i;
      i = next;
    }
    if (begin < text.length()) lines.push_back({begin, text.length()});
  }
  int count = (int)lines.size();
  int current = count - 1;
  while (current > 0 && playingByte < lines[current].begin) --current;
  int first = max(0, min(current - 1, count - 4));
  for (int i = first; i < min(count, first + 4); ++i) {
    canvas.setTextColor(talking && i == current ? pal.accent : pal.ink);
    canvas.drawString(text.substring(lines[i].begin, lines[i].end), 18, 84 + (i - first) * 26);
  }
}

static void drawSpeechWave(int x, int y, int bars, int step, float energy, uint16_t color) {
  float amplitude = constrain(energy, 0.0f, 1.0f);
  float phase = (millis() % 1000) * (2 * PI / 1000.0f);
  for (int i = 0; i < bars; ++i) {
    float shape = sinf((i + 1) * PI / (bars + 1));
    int h = 2 + (int)((step == 7 ? 25 : 9) * amplitude * shape *
                      (0.35f + 0.65f * fabsf(sinf(phase + i * 0.82f))));
    canvas.fillRect(x + i * step, y - h, step - 2, h * 2, color);
  }
}

void renderXiaozhiScreen(XiaozhiUIPhase phase, int remainingSec, float rms) {
  const PetPalette& pal = activeSpec().palette;
  restoreCachedSceneBackground(BG_SCENE_XIAOZHI, pal);
  bool talking = phase == UI_TALKING, thinking = phase == UI_THINKING_FOLLOWUP;
  size_t playingByte;
  String reply = getLuluReplyText(&playingByte);
  bool retry = reply == "没听清，请再说一遍吧~";
  bool followup = phase == UI_CONTINUOUS && reply.length() && reply != "请讲，正在听..." && !retry;
  uint16_t color = thinking ? (pal.isDark ? C_AMBER : pal.accent2) : pal.accent;
  String status = talking ? "回复中" : thinking ? "思考中" : followup ? "可以继续问" : "正在听";
  if (remainingSec > 0) status += "  " + String(remainingSec) + "秒";
  canvas.fillCircle(21, 24, 3, color);
  drawSmoothText(32, 13, status, UI_FONT_PF15SB, pal.ink, 170);
  time_t now = time(nullptr);
  struct tm local = {};
  localtime_r(&now, &local);
  char clock[8] = "--:--";
  if (local.tm_year >= 120) strftime(clock, sizeof(clock), "%H:%M", &local);
  drawSmoothTextRight(302, 13, clock, UI_FONT_PF15SB, pal.subInk);
  drawCompanion(246, talking ? POSE_HAPPY : thinking ? POSE_THINKING :
               followup ? POSE_NORMAL : POSE_LISTENING, rms);
  if (talking || followup) {
    drawSmoothText(18, 49, getCurrentUserQuery(), UI_FONT_PF12M, pal.subInk, 158);
    drawReplyCaption(reply, talking ? playingByte : reply.length(), talking);
    drawSpeechWave(90, 214, 15, 5, rms / (talking ? 135.0f : 600.0f), color);
  } else if (thinking) {
    String query = getCurrentUserQuery();
    canvas.setFont(&fonts::efontCN_16_b);
    canvas.setTextDatum(textdatum_t::top_left);
    drawTextWrapped(canvas, fitText(canvas, query, 312), 18, 77, 160, 25, 2, pal.ink);
    for (int i = 0; i < 3; ++i) {
      canvas.fillCircle(22 + 13*i, 151, 3, (millis() / 280) % 3 == i ? color : pal.mutedInk);
    }
  } else {
    drawSpeechWave(18, 104, 19, 7, rms / 600.0f, color);
    drawSmoothText(18, 148, retry ? "没听清，请再说一遍" : "说完停一下即可", UI_FONT_PF15SB, pal.subInk, 160);
  }
  String hint = thinking ? (reply == "..." ? "正在整理回答" : reply) : (talking ? "短按打断" : "短按退出");
  drawSmoothText(18, 205, hint, UI_FONT_PF12M, pal.subInk, 158);
  canvas.pushSprite(0, 0);
}

// ==================== 视图 3：极简 PC 监控屏（同步 World A 建筑画廊美学） ====================

static void drawCleanMeter(int x, int y, const char* label, int percent, const char* rightText,
                           uint16_t litCol, const PetPalette& pal) {
  drawSmoothText(x, y - 8, label, UI_FONT_PF12M, pal.subInk, 72);
  drawSmoothTextRight(x + 156, y - 9, rightText, UI_FONT_PF15SB, pal.ink, 76);

  int barY = y + 14;
  int lit = constrain((percent * 10 + 50) / 100, 0, 10);
  uint16_t unlitCol = pal.isDark ? pal.cardAlt : blend565(pal.bg, pal.border, 190);
  for (int i = 0; i < 10; i++) {
    canvas.fillRect(x + i * 16, barY, 12, 7, (i < lit) ? litCol : unlitCol);
  }
}

void renderPcMonitorScreen(const PcStats& stats) {
  const PetPalette& pal = activeSpec().palette;
  restoreCachedSceneBackground(BG_SCENE_PC, pal);

  bool fresh = stats.valid && isWsConnected() && (millis() - stats.lastUpdateTime <= 10000);
  bool cpuAvail = fresh && stats.cpu >= 0;
  bool memAvail = fresh && stats.mem >= 0;
  int cpuVal = cpuAvail ? constrain(stats.cpu, 0, 100) : 0;
  int memVal = memAvail ? constrain(stats.mem, 0, 100) : 0;
  int tmpVal = (fresh && stats.temp > 0) ? constrain(stats.temp, 0, 110) : 0;

  // 右侧极客盯盘水豚（无边框无硬色块）
  drawActivePet(256, 166, POSE_GEEK, pal.bgBot, pal.isDark, 0, 6);

  // 左侧清爽 3 行精密刻度 (x=18..174)
  char cpuTxt[16], memTxt[16], tmpTxt[16];
  if (cpuAvail) snprintf(cpuTxt, sizeof(cpuTxt), "%d%%", cpuVal); else strcpy(cpuTxt, "--");
  if (memAvail) snprintf(memTxt, sizeof(memTxt), "%d%%", memVal); else strcpy(memTxt, "--");
  if (tmpVal > 0) snprintf(tmpTxt, sizeof(tmpTxt), "%d°", tmpVal); else strcpy(tmpTxt, "--");

  drawCleanMeter(18, 28,  "CPU", cpuVal, cpuTxt, (cpuVal >= 85) ? C_RED : pal.accent2, pal);
  drawCleanMeter(18, 82,  "内存", memVal, memTxt, (memVal >= 90) ? C_RED : pal.accent, pal);
  drawCleanMeter(18, 136, "温度", tmpVal, tmpTxt, (tmpVal >= 75) ? C_RED : C_ORANGE, pal);

  // 底部极简网络速率条 (0..320, y=186..240)
  canvas.fillRect(0, 186, 320, 54, pal.waveBg);
  canvas.drawFastHLine(0, 186, 320, pal.border);

  char downBuf[24], upBuf[24];
  if (!fresh || stats.netDown < 0) strcpy(downBuf, "↓ --");
  else if (stats.netDown >= 1024) snprintf(downBuf, sizeof(downBuf), "↓ %.1f MB/s", (float)stats.netDown / 1024.0f);
  else snprintf(downBuf, sizeof(downBuf), "↓ %d KB/s", stats.netDown);

  if (!fresh || stats.netUp < 0) strcpy(upBuf, "↑ --");
  else if (stats.netUp >= 1024) snprintf(upBuf, sizeof(upBuf), "↑ %.1f MB/s", (float)stats.netUp / 1024.0f);
  else snprintf(upBuf, sizeof(upBuf), "↑ %d KB/s", stats.netUp);

  drawSmoothTextCenter(82, 205, downBuf, UI_FONT_PF12M, pal.waveLo, 146);
  canvas.drawFastVLine(160, 200, 26, blend565(pal.waveBg, pal.ink, 55));
  drawSmoothTextCenter(238, 205, upBuf, UI_FONT_PF12M, pal.waveHi, 146);

  canvas.pushSprite(0, 0);
}

// ==================== 视图 4：清爽全月 30 天排班日历 ====================

void renderFullMonthCalendar() {
  const PetPalette& pal = activeSpec().palette;
  canvas.fillScreen(pal.bg);

  time_t rawtime;
  time(&rawtime);
  struct tm curTmBuf;
  struct tm* curTm = localtime_r(&rawtime, &curTmBuf);
  int curYear = curTm ? (curTm->tm_year + 1900) : 2026;
  int curMonth = curTm ? (curTm->tm_mon + 1) : 12;
  int todayDay = curTm ? curTm->tm_mday : 1;

  int daysInMonth = 31;
  if (curMonth == 2) {
    bool leap = (curYear % 4 == 0 && curYear % 100 != 0) || (curYear % 400 == 0);
    daysInMonth = leap ? 29 : 28;
  } else if (curMonth == 4 || curMonth == 6 || curMonth == 9 || curMonth == 11) {
    daysInMonth = 30;
  }

  int workShiftCount = 0;
  int restDayCount = 0;
  std::vector<TodoItem> tasksSnapshot = getTodoListCopy();
  for (int d = 1; d <= daysInMonth; d++) {
    DayShiftInfo info = getShiftForDayFromList(tasksSnapshot, d, curMonth, curYear);
    if (info.hasShift) {
      if (info.code == "休" || info.badgeColor == C_GREEN) restDayCount++;
      else workShiftCount++;
    }
  }

  char monthTitle[32];
  snprintf(monthTitle, sizeof(monthTitle), "%d年%d月", curYear, curMonth);
  canvas.setFont(&fonts::efontCN_14_b);
  canvas.setTextColor(pal.ink);
  canvas.setTextDatum(textdatum_t::middle_left);
  canvas.drawString(monthTitle, 12, 14);

  char countBuf[32];
  if (restDayCount > 0) snprintf(countBuf, sizeof(countBuf), "%d班 %d休", workShiftCount, restDayCount);
  else snprintf(countBuf, sizeof(countBuf), "%d班", workShiftCount);
  canvas.setFont(&fonts::efontCN_12_b);
  canvas.setTextColor(pal.accent);
  canvas.setTextDatum(textdatum_t::middle_right);
  canvas.drawString(countBuf, 308, 14);

  canvas.setFont(&fonts::efontCN_12_b);
  const char* weekNames[7] = {"日", "一", "二", "三", "四", "五", "六"};
  for (int c = 0; c < 7; c++) {
    canvas.setTextDatum(textdatum_t::middle_center);
    canvas.setTextColor((c == 0 || c == 6) ? pal.accent : pal.subInk);
    canvas.drawString(weekNames[c], 11 + c * 43 + 20, 32);
  }

  struct tm firstTm = {0};
  firstTm.tm_year = curYear - 1900;
  firstTm.tm_mon  = curMonth - 1;
  firstTm.tm_mday = 1;
  mktime(&firstTm);
  int startWday = firstTm.tm_wday;

  int prevMonth = (curMonth == 1) ? 12 : (curMonth - 1);
  int prevYear = (curMonth == 1) ? (curYear - 1) : curYear;
  int prevMonthDays = 31;
  if (prevMonth == 2) {
    bool leap = (prevYear % 4 == 0 && prevYear % 100 != 0) || (prevYear % 400 == 0);
    prevMonthDays = leap ? 29 : 28;
  } else if (prevMonth == 4 || prevMonth == 6 || prevMonth == 9 || prevMonth == 11) {
    prevMonthDays = 30;
  }

  int totalRows = (startWday + daysInMonth + 6) / 7;
  int startY = (totalRows >= 6) ? 42 : 44;
  int rowSpacing = (totalRows >= 6) ? 32 : 38;
  int cellH = (totalRows >= 6) ? 30 : 35;
  int badgeH = (totalRows >= 6) ? 13 : 14;
  int badgeOffsetY = (totalRows >= 6) ? 15 : 18;
  int cellW = 40;
  uint16_t dimText = blend565(pal.bg, pal.subInk, 95);

  for (int s = 0; s < startWday; s++) {
    int col = s % 7, row = s / 7;
    int cellX = 11 + col * 43, cellY = startY + row * rowSpacing;
    int prevDay = prevMonthDays - (startWday - 1 - s);
    canvas.setFont(&fonts::efontCN_12_b);
    canvas.setTextColor(dimText);
    canvas.setTextDatum(textdatum_t::top_center);
    canvas.drawString(String(prevDay), cellX + cellW / 2, cellY + 2);
  }

  for (int day = 1; day <= daysInMonth; day++) {
    int slot = startWday + (day - 1);
    int col = slot % 7, row = slot / 7;
    int cellX = 11 + col * 43, cellY = startY + row * rowSpacing;

    DayShiftInfo shift = getShiftForDayFromList(tasksSnapshot, day, curMonth, curYear);
    bool isToday = (day == todayDay);
    uint16_t cellBg = isToday ? pal.accentSoft : pal.cardBg;

    canvas.fillRoundRect(cellX, cellY, cellW, cellH, 6, cellBg);
    canvas.drawRoundRect(cellX, cellY, cellW, cellH, 6, isToday ? pal.accent : pal.border);

    canvas.setFont(&fonts::efontCN_12_b);
    canvas.setTextColor(isToday ? pal.accent : pal.ink);
    canvas.setTextDatum(textdatum_t::top_center);
    canvas.drawString(String(day), cellX + cellW / 2, cellY + 2);

    if (shift.hasShift) {
      int bY = cellY + badgeOffsetY;
      uint16_t baseCol = shift.isDone ? pal.subInk : shift.badgeColor;
      uint16_t pillBg = shift.isDone ? pal.cardAlt : baseCol;
      uint16_t pillFg = shift.isDone ? pal.subInk : rgb565c(255, 255, 255);
      canvas.fillRoundRect(cellX + 3, bY, cellW - 6, badgeH, 3, pillBg);
      canvas.setFont(&fonts::efontCN_12_b);
      canvas.setTextColor(pillFg);
      canvas.setTextDatum(textdatum_t::middle_center);
      canvas.drawString(shift.code, cellX + cellW / 2, bY + badgeH / 2 + 1);
    }
  }

  int totalSlots = totalRows * 7;
  for (int s = startWday + daysInMonth; s < totalSlots; s++) {
    int col = s % 7, row = s / 7;
    int cellX = 11 + col * 43, cellY = startY + row * rowSpacing;
    int nextDay = s - (startWday + daysInMonth) + 1;
    canvas.setFont(&fonts::efontCN_12_b);
    canvas.setTextColor(dimText);
    canvas.setTextDatum(textdatum_t::top_center);
    canvas.drawString(String(nextDay), cellX + cellW / 2, cellY + 2);
  }

  canvas.pushSprite(0, 0);
}

// ==================== 启动、配网、激活、OTA 与诊断视图 ====================

void renderBootMascot(int frame, const char* statusText) {
  const PetPalette& pal = activeSpec().palette;
  restoreCachedSceneBackground(BG_SCENE_BOOT, pal);

  int yOff = (int)(2.5f * sinf(frame * 0.45f));
  drawActivePet(160, 154, POSE_HAPPY, pal.bgBot, pal.isDark, yOff, 6);

  int barW = 128, barH = 3;
  int barX = 160 - barW / 2, barY = 180;
  canvas.fillRoundRect(barX, barY, barW, barH, 1, pal.border);
  int progress = max(16, (frame * 18) % barW);
  canvas.fillRoundRect(barX, barY, progress, barH, 1, pal.accent);

  if (statusText && statusText[0]) {
    drawSmoothTextCenter(160, 198, statusText, UI_FONT_PF12M, pal.subInk, 260);
  }
  canvas.pushSprite(0, 0);
}

void renderWifiConfigScreen(const String& apSsid, const String& apPassword, const String& apIp, int animFrame) {
  (void)animFrame;
  const PetPalette& pal = activeSpec().palette;
  canvas.fillScreen(pal.bg);

  canvas.setFont(&fonts::efontCN_14_b);
  canvas.setTextColor(pal.ink);
  canvas.setTextDatum(textdatum_t::middle_left);
  canvas.drawString("扫码连接配网", 14, 16);

  canvas.fillRoundRect(12, 34, 136, 162, 10, rgb565c(255, 255, 255));
  canvas.drawRoundRect(12, 34, 136, 162, 10, pal.border);
  String wifiQr = "WIFI:T:WPA;S:" + apSsid + ";P:" + apPassword + ";;";
  canvas.qrcode(wifiQr.c_str(), 20, 42, 120, 1);
  canvas.setFont(&fonts::efontCN_12_b);
  canvas.setTextColor(rgb565c(40, 40, 40));
  canvas.setTextDatum(textdatum_t::middle_center);
  canvas.drawString("扫码连热点", 80, 180);

  canvas.fillRoundRect(156, 34, 152, 162, 10, pal.cardBg);
  canvas.drawRoundRect(156, 34, 152, 162, 10, pal.border);
  canvas.setFont(&fonts::efontCN_12_b);
  canvas.setTextColor(pal.subInk);
  canvas.setTextDatum(textdatum_t::top_left);
  canvas.drawString("热点", 168, 46);
  canvas.setFont(&fonts::Font2);
  canvas.setTextColor(pal.ink);
  canvas.drawString(apSsid.c_str(), 168, 62);

  canvas.setFont(&fonts::efontCN_12_b);
  canvas.setTextColor(pal.subInk);
  canvas.drawString("密码", 168, 94);
  canvas.setFont(&fonts::Font2);
  canvas.setTextColor(pal.accent2);
  canvas.drawString(apPassword.c_str(), 168, 110);

  canvas.setFont(&fonts::efontCN_12_b);
  canvas.setTextColor(pal.subInk);
  canvas.drawString("地址", 168, 142);
  canvas.setFont(&fonts::Font2);
  canvas.setTextColor(pal.accent);
  canvas.drawString(("http://" + apIp).c_str(), 168, 158);

  canvas.setFont(&fonts::efontCN_12_b);
  canvas.setTextColor(pal.subInk);
  canvas.setTextDatum(textdatum_t::middle_center);
  canvas.drawString(isConfigPortalAutoFallback() ? "后台重连原网中" : "短按跳过", 160, 218);

  canvas.pushSprite(0, 0);
}

void renderActivationScreen(const String& code, const String& consoleUrl, const String& activateUrl,
                            const String& statusText, bool serverFound, int animFrame) {
  (void)animFrame;
  const PetPalette& pal = activeSpec().palette;
  canvas.fillScreen(pal.bg);

  canvas.setFont(&fonts::efontCN_14_b);
  canvas.setTextColor(pal.ink);
  canvas.setTextDatum(textdatum_t::middle_left);
  canvas.drawString(serverFound ? "绑定桌面屏" : "寻找服务端", 14, 16);

  if (serverFound && code.length() == 6) {
    canvas.fillRoundRect(12, 34, 136, 162, 10, rgb565c(255, 255, 255));
    canvas.drawRoundRect(12, 34, 136, 162, 10, pal.border);
    String qrTarget = activateUrl.length() > 0 ? activateUrl : consoleUrl;
    canvas.qrcode(qrTarget.c_str(), 20, 42, 120, 1);
    canvas.setFont(&fonts::efontCN_12_b);
    canvas.setTextColor(rgb565c(40, 40, 40));
    canvas.setTextDatum(textdatum_t::middle_center);
    canvas.drawString("扫码绑定", 80, 180);

    canvas.fillRoundRect(156, 34, 152, 162, 10, pal.cardBg);
    canvas.drawRoundRect(156, 34, 152, 162, 10, pal.border);
    canvas.setFont(&fonts::efontCN_12_b);
    canvas.setTextColor(pal.subInk);
    canvas.setTextDatum(textdatum_t::middle_center);
    canvas.drawString("激活码", 232, 56);

    String spaced = code.substring(0, 3) + " " + code.substring(3, 6);
    canvas.fillRoundRect(166, 74, 132, 44, 8, pal.accentSoft);
    canvas.setFont(&fonts::Font4);
    canvas.setTextColor(pal.accent);
    canvas.drawString(spaced.c_str(), 232, 97);

    canvas.setFont(&fonts::Font0);
    canvas.setTextColor(pal.subInk);
    String shortUrl = consoleUrl;
    shortUrl.replace("http://", "");
    shortUrl.replace("https://", "");
    canvas.drawString(shortUrl.c_str(), 232, 146);
  } else {
    drawActivePet(160, 152, POSE_THINKING, pal.bg, pal.isDark, 0, 6);
    canvas.setFont(&fonts::efontCN_14_b);
    canvas.setTextColor(pal.ink);
    canvas.setTextDatum(textdatum_t::middle_center);
    canvas.drawString(statusText.length() > 0 ? statusText : "等待服务端上线...", 160, 186);
  }

  canvas.pushSprite(0, 0);
}

void renderOtaProgressScreen(const String& version, int percent, const String& statusText) {
  const PetPalette& pal = activeSpec().palette;
  canvas.fillScreen(pal.bg);
  canvas.fillRoundRect(24, 30, 272, 180, 14, pal.cardBg);
  canvas.drawRoundRect(24, 30, 272, 180, 14, pal.border);

  canvas.setFont(&fonts::efontCN_14_b);
  canvas.setTextColor(pal.ink);
  canvas.setTextDatum(textdatum_t::middle_center);
  canvas.drawString("固件升级", 160, 62);

  canvas.setFont(&fonts::Font2);
  canvas.setTextColor(pal.accent);
  canvas.drawString((String("v") + FIRMWARE_VERSION + " -> v" + version).c_str(), 160, 90);

  int barX = 48, barY = 116, barW = 224, barH = 14;
  canvas.fillRoundRect(barX, barY, barW, barH, 7, pal.cardAlt);
  int fillW = constrain((barW * percent) / 100, 8, barW);
  canvas.fillRoundRect(barX, barY, fillW, barH, 7, pal.accent2);

  canvas.setFont(&fonts::Font4);
  canvas.setTextColor(pal.ink);
  canvas.drawString((String(percent) + "%").c_str(), 160, 156);

  if (statusText.length() > 0) {
    canvas.setFont(&fonts::efontCN_12_b);
    canvas.setTextColor(pal.subInk);
    canvas.drawString(statusText, 160, 188);
  }
  canvas.pushSprite(0, 0);
}

void renderScreenDiagnosticFrame(int frameIndex) {
  if (frameIndex % 10 == 0) {
    lcd.init();
    lcd.setRotation(1);
  }
  setBacklightBrightness(255);
  digitalWrite(LCD_BL_PIN_ALT, HIGH);

  uint16_t cols[] = {0xF800, 0x07E0, 0x001F, 0xFFFF, 0xFFE0, 0x07FF};
  uint16_t c = cols[frameIndex % 6];

  canvas.fillScreen(c);
  canvas.setFont(&fonts::Font4);
  canvas.setTextColor((c == 0xFFFF || c == 0xFFE0) ? 0x0000 : 0xFFFF);
  canvas.setTextDatum(textdatum_t::middle_center);
  canvas.drawString("HARDWARE TEST", 160, 110);
  canvas.pushSprite(0, 0);
}
