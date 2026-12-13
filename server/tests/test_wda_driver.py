import asyncio
import pathlib
import sys
import unittest
from unittest.mock import AsyncMock, patch

SERVER_DIR = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_DIR))

import wda_driver as wda
import vision_controller as vision


SAMPLE_WECHAT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<AppiumAUT>
  <XCUIElementTypeApplication type="XCUIElementTypeApplication" name="微信" label="微信" enabled="true" visible="true" accessible="false" x="0" y="0" width="393" height="852">
    <XCUIElementTypeWindow enabled="true" visible="true" accessible="false" x="0" y="0" width="393" height="852">
      <XCUIElementTypeNavigationBar enabled="true" visible="true" accessible="false" x="0" y="44" width="393" height="44">
        <XCUIElementTypeButton name="返回" label="返回" enabled="true" visible="true" accessible="true" x="8" y="48" width="40" height="36" />
        <XCUIElementTypeStaticText name="张三" label="张三" enabled="true" visible="true" accessible="true" x="160" y="54" width="73" height="24" />
      </XCUIElementTypeNavigationBar>
      <XCUIElementTypeButton name="切换键盘" label="切换键盘" enabled="true" visible="true" accessible="true" x="12" y="772" width="36" height="36" />
      <XCUIElementTypeTextView name="" label="" value="" enabled="true" visible="true" accessible="true" x="56" y="770" width="260" height="40" />
      <XCUIElementTypeButton name="发送" label="发送" enabled="true" visible="true" accessible="true" x="324" y="772" width="58" height="36" />
      <XCUIElementTypeButton name="隐藏按钮" label="隐藏按钮" enabled="true" visible="false" accessible="true" x="10" y="10" width="50" height="30" />
    </XCUIElementTypeWindow>
  </XCUIElementTypeApplication>
</AppiumAUT>
"""


class WDADriverTests(unittest.TestCase):
    def test_bundle_id_resolution(self):
        self.assertEqual(wda.resolve_bundle_id("微信"), "com.tencent.xin")
        self.assertEqual(wda.resolve_bundle_id("美团"), "com.meituan.imeituan")
        self.assertEqual(wda.resolve_bundle_id("饿了么"), "me.ele.ios.eleme")
        self.assertEqual(wda.resolve_bundle_id("高德地图"), "com.autonavi.amap")
        self.assertEqual(wda.resolve_bundle_id("com.custom.app"), "com.custom.app")
        self.assertEqual(wda.resolve_bundle_id("不存在的未知App"), "")

    def test_parse_wda_xml_extracts_buttons_icons_and_blank_inputs(self):
        elements = wda.parse_wda_xml_source(SAMPLE_WECHAT_XML, screen_w=393, screen_h=852)
        labels = [el.label for el in elements]
        self.assertIn("返回", labels)
        self.assertIn("张三", labels)
        self.assertIn("切换键盘", labels)
        self.assertIn("输入框", labels)  # 微信空白聊天输入框即使无文字也会被保留！
        self.assertIn("发送", labels)
        self.assertNotIn("隐藏按钮", labels)

        send_btn = next(el for el in elements if el.label == "发送")
        self.assertEqual(send_btn.short_type, "Btn")
        self.assertAlmostEqual(send_btn.cx_pt, 353.0)
        self.assertAlmostEqual(send_btn.cy_pt, 790.0)

    def test_auto_driver_prefers_wda_when_online(self):
        orig_mode = vision.CONTROL_MODE

        async def run():
            vision.CONTROL_MODE = "auto"
            with patch.object(vision.WDA, "is_available", AsyncMock(return_value=True)):
                return await vision.resolve_active_driver(None, allow_auto_open=False)

        try:
            self.assertEqual(asyncio.run(run()), "wda")
        finally:
            vision.CONTROL_MODE = orig_mode

    def test_wda_mode_never_uses_mirror(self):
        orig_mode = vision.CONTROL_MODE
        try:
            vision.CONTROL_MODE = "wda"
            self.assertFalse(vision.should_use_mirror(allow_auto_open=True))
        finally:
            vision.CONTROL_MODE = orig_mode


if __name__ == "__main__":
    unittest.main()
