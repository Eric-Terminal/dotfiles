"""检验命令行在不同 PNG 文本记录下的输出。"""

import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "shell" / "sdmeta.py"


def chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


class MetadataTest(unittest.TestCase):
    def run_command(self, fields, *options, kind=b"tEXt"):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "带空格的 测试图.png"
            with path.open("wb") as image:
                image.write(b"\x89PNG\r\n\x1a\n")
                image.write(chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)))
                image.write(chunk(b"IDAT", zlib.compress(bytes(4))))
                for key, value in fields.items():
                    data = value.encode()
                    if kind == b"zTXt":
                        data = b"\0" + zlib.compress(data)
                    elif kind == b"iTXt":
                        data = b"\1\0zh\0\0" + zlib.compress(data)
                    image.write(chunk(kind, key.encode() + b"\0" + data))
                image.write(chunk(b"IEND", b""))
            return subprocess.run(
                [sys.executable, SCRIPT, *options, path], capture_output=True, text=True
            )

    def test_generation_settings_and_sampler_seed(self):
        settings = {"prompt": "雨后", "negativePrompt": "模糊", "seed": "-1"}
        graph = {"3": {"class_type": "KSampler", "inputs": {"seed": 0}}}
        fields = {"generation_data": json.dumps(settings) + "\0", "prompt": json.dumps(graph)}
        result = self.run_command(fields)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("正向提示词\n雨后", result.stdout)
        self.assertIn("反向提示词\n模糊", result.stdout)
        self.assertIn("生成设置中的种子  -1", result.stdout)
        self.assertIn("采样种子（KSampler #3）  0", result.stdout)
        raw = self.run_command(fields, "--json")
        self.assertEqual(json.loads(raw.stdout), {"generation_data": settings, "prompt": graph})

    def test_automatic1111_text(self):
        parameters = "原野\nNegative prompt: 雾\nSteps: 20, Seed: 42"
        for kind in (b"tEXt", b"zTXt", b"iTXt"):
            with self.subTest(kind=kind):
                result = self.run_command({"parameters": parameters}, kind=kind)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(parameters, result.stdout)

    def test_comfyui_graph_without_generation_data(self):
        graph = {"4": {"class_type": "CLIPTextEncode", "inputs": {"text": "日出"}}}
        result = self.run_command({"prompt": json.dumps(graph)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("日出", result.stdout)

    def test_png_without_metadata(self):
        result = self.run_command({})
        self.assertEqual(result.returncode, 1)
        self.assertIn("没有找到", result.stderr)


if __name__ == "__main__":
    unittest.main()
