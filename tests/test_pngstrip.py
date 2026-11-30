"""验证 PNG 副本的图像数据、元数据清理和已有文件保护。"""

import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from test_sdmeta import chunk

SCRIPT = Path(__file__).resolve().parents[1] / "shell" / "pngstrip.py"
SIGNATURE = b"\x89PNG\r\n\x1a\n"


class StripTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "带空格的 动画.png"
        self.output = self.source.with_suffix(".stripped.png")

    def run_command(self, path=None):
        return subprocess.run([sys.executable, SCRIPT, path or self.source], capture_output=True, text=True)

    def test_批量处理当前层并跳过已有副本(self):
        root = self.source.parent
        header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        pixels = chunk(b"IDAT", zlib.compress(bytes(2))) + chunk(b"IEND", b"")
        original = SIGNATURE + header + chunk(b"tEXt", b"note\0sample") + pixels
        upper = root / "另一 张.PNG"
        nested = root / "子目录"
        nested.mkdir()
        for path in (self.source, upper, nested / "图片.png"):
            path.write_bytes(original)
        (root / "说明.txt").write_text("保留")
        result = self.run_command(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("已生成 2", result.stdout)
        for path in (self.source, upper):
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(path.with_suffix(".stripped.png").read_bytes(), SIGNATURE + header + pixels)
        self.assertEqual(list(nested.iterdir()), [nested / "图片.png"])
        self.output.write_bytes(b"existing")
        result = self.run_command(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("已有副本 2", result.stdout)
        self.assertEqual(self.output.read_bytes(), b"existing")
        self.assertFalse(list(root.glob("*.stripped.stripped.png")))

    def test_坏图单独报错且继续处理其余图片(self):
        root = self.source.parent
        (root / "0.png").write_bytes(b"invalid")
        header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        self.source.write_bytes(SIGNATURE + header + chunk(b"IDAT", zlib.compress(bytes(2))) + chunk(b"IEND", b""))
        result = self.run_command(root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("0.png", result.stderr)
        self.assertIn("已生成 1，已有副本 0，失败 1", result.stdout)
        self.assertFalse((root / "0.stripped.png").exists())
        self.assertTrue(self.output.is_file())

    def test_only_keeps_image_transparency_and_animation(self):
        header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 3, 0, 0, 0))
        pixels = zlib.compress(bytes(2))
        frame = struct.pack(">IIIIHHBB", 1, 1, 0, 0, 1, 10, 0, 0)
        picture = b"".join((
            chunk(b"PLTE", bytes(3)), chunk(b"tRNS", b"\x80"),
            chunk(b"acTL", struct.pack(">II", 2, 0)),
            chunk(b"fcTL", struct.pack(">I", 0) + frame), chunk(b"IDAT", pixels),
            chunk(b"fcTL", struct.pack(">I", 1) + frame),
            chunk(b"fdAT", struct.pack(">I", 2) + pixels),
        ))
        end = chunk(b"IEND", b"")
        records = (chunk(b"tEXt", b"prompt\0test") + chunk(b"zTXt", b"workflow\0\0" + zlib.compress(b"{}"))
                   + chunk(b"iTXt", b"parameters\0\0\0\0\0test") + chunk(b"eXIf", b"private"))
        original = SIGNATURE + header + records + picture + chunk(b"vpAg", b"private") + end + b"trailer"
        self.source.write_bytes(original)
        result = self.run_command()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_bytes(), SIGNATURE + header + picture + end)
        self.assertEqual(self.source.read_bytes(), original)

    def test_existing_copy_is_preserved(self):
        self.source.write_bytes(b"original")
        self.output.write_bytes(b"existing")
        result = self.run_command()
        self.assertEqual(result.returncode, 1)
        self.assertIn("副本已存在", result.stderr)
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertEqual(self.output.read_bytes(), b"existing")

    def test_invalid_input_leaves_no_partial_copy(self):
        header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        for invalid in (b"hello", SIGNATURE + header[:-1], SIGNATURE + header + chunk(b"IEND", b"")):
            with self.subTest(invalid=invalid):
                self.source.write_bytes(invalid)
                self.assertEqual(self.run_command().returncode, 1)
                self.assertFalse(self.output.exists())
                self.assertEqual(self.source.read_bytes(), invalid)


if __name__ == "__main__":
    unittest.main()
