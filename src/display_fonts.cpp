#include "display_fonts.h"

#include <lgfx/v1/LGFXBase.hpp>
#include <lgfx/v1/misc/DataWrapper.hpp>

extern const uint8_t labelStart[] asm("_binary_assets_fonts_desk_label_bin_start");
extern const uint8_t labelEnd[] asm("_binary_assets_fonts_desk_label_bin_end");
extern const uint8_t textStart[] asm("_binary_assets_fonts_desk_text_bin_start");
extern const uint8_t textEnd[] asm("_binary_assets_fonts_desk_text_bin_end");

namespace {

class DisplayFont final : public lgfx::BFFfont {
public:
  explicit DisplayFont(const lgfx::IFont& fallback) : fallback(fallback) {}

  void begin(const uint8_t* start, size_t length) {
    data.set(start, length);
    loadFont(&data);
  }

  void getDefaultMetric(lgfx::FontMetrics* metrics) const override {
    if (_fontLoaded) BFFfont::getDefaultMetric(metrics);
    else fallback.getDefaultMetric(metrics);
  }

  bool updateFontMetric(lgfx::FontMetrics* metrics, uint16_t codepoint) const override {
    if (_fontLoaded && BFFfont::updateFontMetric(metrics, codepoint)) return true;
    return fallback.updateFontMetric(metrics, codepoint);
  }

  size_t drawChar(lgfx::LGFXBase* gfx, int32_t x, int32_t y, uint16_t codepoint,
                  const lgfx::TextStyle* style, lgfx::FontMetrics* metrics,
                  int32_t& filledX) const override {
    if (_fontLoaded && BFFfont::updateFontMetric(metrics, codepoint)) {
      return BFFfont::drawChar(gfx, x, y, codepoint, style, metrics, filledX);
    }
    // U8g2 and BFF both use the baseline supplied by LovyanGFX.
    return fallback.drawChar(gfx, x, y, codepoint, style, metrics, filledX);
  }

  ~DisplayFont() override { unloadFont(); }

private:
  lgfx::PointerWrapper data;
  const lgfx::IFont& fallback;
};

DisplayFont labelFont(fonts::efontCN_12_b);
DisplayFont textFont(fonts::efontCN_14_b);

}  // namespace

void initDisplayFonts() {
  labelFont.begin(labelStart, labelEnd - labelStart);
  textFont.begin(textStart, textEnd - textStart);
}

const lgfx::IFont* displayLabelFont() { return &labelFont; }
const lgfx::IFont* displayTextFont() { return &textFont; }
