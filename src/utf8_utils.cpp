#include "utf8_utils.h"
#include <vector>
#include <algorithm>

int utf8CharLen(uint8_t ch) {
  if ((ch & 0x80) == 0) return 1;
  if ((ch & 0xE0) == 0xC0) return 2;
  if ((ch & 0xF0) == 0xE0) return 3;
  if ((ch & 0xF8) == 0xF0) return 4;
  return 1;
}

int utf8CountChars(const String& s) {
  int count = 0;
  int len = s.length();
  for (int i = 0; i < len; ) {
    i += utf8CharLen((uint8_t)s[i]);
    count++;
  }
  return count;
}

String utf8SubstrChars(const String& s, int charCount) {
  int byteIdx = 0;
  int count = 0;
  int totalBytes = s.length();
  while (byteIdx < totalBytes && count < charCount) {
    byteIdx += utf8CharLen((uint8_t)s[byteIdx]);
    count++;
  }
  return s.substring(0, byteIdx);
}

// 彻底过滤 Emoji (3字节 & 4字节)、变音/选择符，并将特殊标点规范化为 efont 完美兼容字符，彻底消除正方形框 (Tofu Box)
String cleanChineseText(const String& s) {
  String out = "";
  int len = s.length();
  int i = 0;
  while (i < len) {
    uint8_t b0 = (uint8_t)s[i];
    int clen = 1;
    uint32_t cp = b0;

    // 检查非法或孤立的 UTF-8 Continuation Byte (0x80~0xBF)，直接丢弃，防止乱码框
    if ((b0 & 0xC0) == 0x80) {
      i++;
      continue;
    }

    if ((b0 & 0x80) == 0) {
      clen = 1;
      cp = b0;
    } else if ((b0 & 0xE0) == 0xC0 && i + 1 < len) {
      clen = 2;
      cp = ((b0 & 0x1F) << 6) | ((uint8_t)s[i+1] & 0x3F);
    } else if ((b0 & 0xF0) == 0xE0 && i + 2 < len) {
      clen = 3;
      cp = ((b0 & 0x0F) << 12) | (((uint8_t)s[i+1] & 0x3F) << 6) | ((uint8_t)s[i+2] & 0x3F);
    } else if ((b0 & 0xF8) == 0xF0 && i + 3 < len) {
      clen = 4;
      cp = ((b0 & 0x07) << 18) | (((uint8_t)s[i+1] & 0x3F) << 12) | (((uint8_t)s[i+2] & 0x3F) << 6) | ((uint8_t)s[i+3] & 0x3F);
    } else {
      i++;
      continue;
    }

    // 1. 所有 4 字节字符（全是 Emoji，U+10000 及以上）直接过滤跳过
    if (clen >= 4) {
      i += clen;
      continue;
    }

    // 2. 过滤回车符、不可见零宽字符、BOM、零宽连接符
    if (cp == 0x0D || cp == 0x200B || cp == 0xFEFF || cp == 0x200D) {
      i += clen;
      continue;
    }

    // 3. 过滤 Emoji 变体选择符 (U+FE00 ~ U+FE0F)
    if (cp >= 0xFE00 && cp <= 0xFE0F) {
      i += clen;
      continue;
    }

    // 4. 过滤 3 字节常见 Emoji 与杂项符号（天气/杂项/箭头/丁贝符：U+2300~U+23FF, U+2600~U+27BF, U+2B00~U+2BFF）
    if ((cp >= 0x2300 && cp <= 0x23FF) || (cp >= 0x2600 && cp <= 0x27BF) || (cp >= 0x2B00 && cp <= 0x2BFF)) {
      i += clen;
      continue;
    }

    // 5. 替换中文/Unicode 特殊标点符号为 100% 兼容的点阵字符
    if (cp == 0x2026) { // 省略号 …
      out += "...";
    } else if (cp == 0x2014 || cp == 0x2013) { // 破折号 — 或 –
      out += "-";
    } else if (cp == 0x201C || cp == 0x201D || cp == 0x300C || cp == 0x300D || cp == 0x300E || cp == 0x300F) { // 引号 “ ” 「 」 『 』
      out += "\"";
    } else if (cp == 0x2018 || cp == 0x2019) { // 单引号 ‘ ’
      out += "'";
    } else if (cp == 0xFF5E || cp == 0x301C) { // 全角波浪号 ～ 或 波浪音 〜
      out += "~";
    } else if (cp == 0x2103 || cp == 0x00B0) { // 摄氏度 ℃ 或 度数 °
      // efontCN 原生完整包含 U+2103 (℃) 与 U+00B0 (°) 字形，直接保留原始字符完美显示
      out += s.substring(i, i + clen);
    } else if (cp == 0x2022 || cp == 0x00B7 || cp == 0x30FB) { // 项目符号 • 或 间隔号 ·
      out += " ";
    } else if (cp >= 0x25A0 && cp <= 0x25FF) { // 几何形状符号 (●, ■, ▲, ◆ 等)
      out += " ";
    } else if (cp >= 0x2000 && cp <= 0x200A) { // 各种 Unicode 特殊空格
      out += " ";
    } else if (cp == '*' || cp == '#') { // 过滤 Markdown 语法加粗与标题符
      // 忽略 Markdown 格式符
    } else {
      out += s.substring(i, i + clen);
    }

    i += clen;
  }
  return out;
}

String escapeJson(const String& s) {
  String out = "";
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '"') out += "\\\"";
    else if (c == '\\') out += "\\\\";
    else if (c == '\n') out += "\\n";
    else if (c == '\r') out += "\\r";
    else if (c == '\t') out += "\\t";
    else out += c;
  }
  return out;
}

void drawTextWrapped(LGFX_Sprite& spr, const String& text, int startX, int startY, int maxW, int lineH, int maxLines, uint16_t color, bool isTalking) {
  if (text.length() == 0 || maxLines <= 0) return;

  std::vector<String> lines;
  String currentLine = "";
  int len = text.length();
  int i = 0;

  while (i < len) {
    int clen = utf8CharLen((uint8_t)text[i]);
    if (i + clen > len) break;
    String ch = text.substring(i, i + clen);
    i += clen;

    if (ch == "\n" || ch == "\r") {
      if (currentLine.length() > 0) {
        lines.push_back(currentLine);
        currentLine = "";
      }
      continue;
    }

    if (spr.textWidth(currentLine + ch) > maxW) {
      if (currentLine.length() > 0) {
        lines.push_back(currentLine);
        currentLine = ch;
      } else {
        lines.push_back(ch);
        currentLine = "";
      }
    } else {
      currentLine += ch;
    }
  }

  if (currentLine.length() > 0) {
    lines.push_back(currentLine);
  }

  int totalLines = (int)lines.size();
  if (totalLines == 0) return;

  spr.setTextColor(color);

  int startLine = 0;
  int numLinesToDraw = min(totalLines, maxLines);

  if (totalLines <= maxLines) {
    startLine = 0;
    numLinesToDraw = totalLines;
  } else {
    // 超过一屏最大行数
    if (isTalking) {
      // 播报打字机进行中：窗口自动跟随语音滚动至最底部，使最新念出的句子与光标始终清晰可见
      startLine = totalLines - maxLines;
      numLinesToDraw = maxLines;

      // 字幕下方留出提示位置，避免遮挡首行文字。
      int centerX = startX + maxW / 2;
      int y = startY + maxLines * lineH + 4;
      spr.fillTriangle(centerX, y - 2, centerX - 3, y + 1, centerX + 3, y + 1, color);
    } else {
      // 播报完毕/多轮等待中：卡片多页轮播翻阅机制 (每 3.5 秒平滑翻一页)
      int totalPages = (totalLines + maxLines - 1) / maxLines;
      int curPage = (millis() / 3500) % totalPages;
      startLine = curPage * maxLines;
      numLinesToDraw = min(maxLines, totalLines - startLine);

      // 在卡片底部居中绘制现代极简圆点分页指示器
      if (totalPages > 1) {
        int dotCount = min(totalPages, 9);
        int firstDotPage = constrain(curPage - dotCount / 2, 0, totalPages - dotCount);
        int dotSpacing = 8;
        int totalDotsW = (dotCount - 1) * dotSpacing;
        int dotStartX = startX + (maxW / 2) - (totalDotsW / 2);
        int dotY = startY + maxLines * lineH + 4;

        for (int p = 0; p < dotCount; p++) {
          int dx = dotStartX + p * dotSpacing;
          if (firstDotPage + p == curPage) {
            spr.fillCircle(dx, dotY, 2, color);
          } else {
            spr.drawCircle(dx, dotY, 2, color);
          }
        }
      }
    }
  }

  int curY = startY;
  for (int l = 0; l < numLinesToDraw; l++) {
    int lineIdx = startLine + l;
    if (lineIdx >= 0 && lineIdx < totalLines) {
      spr.drawString(lines[lineIdx], startX, curY);
      curY += lineH;
    }
  }
}

String fitText(LGFX_Sprite& spr, const String& str, int maxW) {
  if (spr.textWidth(str) <= maxW) return str;
  String s = str;
  while (s.length() > 0 && spr.textWidth(s + "...") > maxW) {
    int len = s.length();
    int i = len - 1;
    while (i > 0 && ((uint8_t)s[i] & 0xC0) == 0x80) {
      i--;
    }
    s.remove(i);
  }
  return s + "...";
}
