#pragma once
#include <Arduino.h>
#include <LovyanGFX.hpp>

int utf8CharLen(uint8_t ch);
int utf8CountChars(const String& s);
String utf8SubstrChars(const String& s, int charCount);
String cleanChineseText(const String& s);
String escapeJson(const String& s);

void drawTextWrapped(LGFX_Sprite& spr, const String& text, int startX, int startY, int maxW, int lineH, int maxLines, uint16_t color, bool isTalking = false);
String fitText(LGFX_Sprite& spr, const String& str, int maxW);
