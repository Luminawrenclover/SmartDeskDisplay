import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import vision_controller as vision


class PassiveCaptureTests(unittest.TestCase):
    def test_failed_frame_cannot_reuse_old_screen_or_trigger_screenshot_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'frame.png'
            path.write_bytes(b'stale screen')
            with patch.object(vision, 'run_helper', return_value={'status': 'error'}) as helper, \
                 patch.object(vision.subprocess, 'run') as shell:
                with self.assertRaises(vision.VisionError):
                    vision.capture_window_frame(42, path)
                self.assertFalse(path.exists())
                helper.assert_called_once_with('--window-frame', '42', str(path), timeout=12.0)
                shell.assert_not_called()

    def test_success_requires_a_new_frame_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'frame.png'
            with patch.object(vision, 'run_helper', return_value={'status': 'ok'}):
                with self.assertRaises(vision.VisionError):
                    vision.capture_window_frame(42, path)
            def new_frame(*args, **kwargs):
                path.write_bytes(b'new frame')
                return {'status': 'ok'}
            with patch.object(vision, 'run_helper', side_effect=new_frame):
                vision.capture_window_frame(42, path)
                self.assertEqual(path.read_bytes(), b'new frame')
