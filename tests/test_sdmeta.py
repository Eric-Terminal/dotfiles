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

    def test_qwen_edit_reads_both_output_ports(self):
        graph = {
            "3": {"class_type": "KSampler", "inputs": {
                "positive": ["8", 0], "negative": ["8", 1], "seed": 1034019934533940,
                "model": ["6", 0], "steps": 25, "cfg": 1, "sampler_name": "euler",
                "scheduler": "simple", "denoise": 1,
            }},
            "6": {"class_type": "UNETLoader", "inputs": {"unet_name": "diffusion.safetensors"}},
            "7": {"class_type": "VAELoader", "inputs": {"vae_name": "vae.safetensors"}},
            "8": {"class_type": "TextEncodeQwenImage21", "inputs": {
                "prompt": "把椅子往左挪", "negative_prompt": "",
                "clip": ["9", 0], "vae": ["7", 0],
            }},
            "9": {"class_type": "CLIPLoader", "inputs": {"clip_name": "encoder.safetensors"}},
        }
        workflow = {"nodes": [{"widgets_values": ["画布上的文字"]}]}
        fields = {"prompt": json.dumps(graph), "workflow": json.dumps(workflow)}
        result = self.run_command(fields)
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in ("正向提示词\n把椅子往左挪", "反向提示词\n（空）",
                     "采样种子  1034019934533940", "步数  25", "CFG  1", "降噪强度  1",
                     "采样器  euler", "调度器  simple", "扩散模型（#6）  diffusion.safetensors",
                     "VAE（#7）  vae.safetensors", "文本编码器（#9）  encoder.safetensors"):
            self.assertIn(line, result.stdout)
        self.assertNotIn("widgets_values", result.stdout)
        raw = self.run_command(fields, "--json")
        self.assertEqual(json.loads(raw.stdout), {"prompt": graph, "workflow": workflow})

    def test_multiple_samplers_follow_links(self):
        graph = {
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "山间"}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "雾"}},
            "5": {"class_type": "KSampler", "inputs": {
                "positive": ["3", 0], "negative": ["4", 0], "seed": 0,
            }},
            "6": {"class_type": "KSamplerAdvanced", "inputs": {
                "positive": ["4", 0], "negative": ["7", 1], "noise_seed": 12,
            }},
            "7": {"class_type": "CustomConditioning", "inputs": {"text": "内部备注"}},
        }
        result = self.run_command({"prompt": json.dumps(graph)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("采样种子  0\n\n正向提示词\n山间\n\n反向提示词\n雾", result.stdout)
        self.assertIn("噪声种子  12\n\n正向提示词\n雾\n\n反向提示词\n节点 #7 的输出 1", result.stdout)

    def test_separate_prompt_nodes_and_shared_samplers(self):
        """不同编号的采样器可以共用外接文本，改接条件后按实际端口重新判断正负。"""
        graph = {
            "8:3": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "海边\n日出 ☀"}},
            "9": {"class_type": "PrimitiveString", "inputs": {"value": "水印"}},
            "12": {"class_type": "CLIPTextEncode", "inputs": {"text": ["8:3", 0]}},
            "13": {"class_type": "CLIPTextEncode", "inputs": {"text": [9, 0]}},
            "29": {"class_type": "KSamplerAdvanced", "inputs": {"positive": ["12", 0], "negative": ["13", 0]}},
            "38": {"class_type": "KSamplerAdvanced", "inputs": {"positive": ["13", 0], "negative": ["12", 0]}},
            "55": {"class_type": "PrimitiveString", "inputs": {"value": "未连接的文字"}},
        }
        result = self.run_command({"prompt": json.dumps(graph)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("#29\n\n正向提示词\n海边\n日出 ☀\n\n反向提示词\n水印", result.stdout)
        self.assertIn("#38\n\n正向提示词\n水印\n\n反向提示词\n海边\n日出 ☀", result.stdout)
        self.assertNotIn("未连接的文字", result.stdout)

    def test_nested_strings_switch_and_reference(self):
        """沿开关已选分支和参考条件追溯，保留连接符、原换行与空字符串。"""
        graph = {
            "1": {"class_type": "PrimitiveBoolean", "inputs": {"value": False}},
            "2": {"class_type": "ComfySwitchNode", "inputs": {
                "on_false": "雪山", "on_true": "闲置分支", "switch": ["1", 0]}},
            "3": {"class_type": "PrimitiveString", "inputs": {"value": "\n"}},
            "4": {"class_type": "StringConcatenate", "inputs": {
                "string_a": ["2", 0], "string_b": "初晴", "delimiter": ["3", 0]}},
            "5": {"class_type": "StringConcatenate", "inputs": {"string_a": "", "string_b": ["4", 0]}},
            "6": {"class_type": "TextEncodeMOSSImageEdit", "inputs": {"prompt": ["5", 0], "images": ["8", 0]}},
            "7": {"class_type": "ReferenceLatent", "inputs": {"conditioning": ["6", 0], "latent": ["8", 0]}},
            "8": {"class_type": "LoadImage", "inputs": {"image": "不应出现.png"}},
            "9": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["7", 0]}},
            "10": {"class_type": "SamplerCustom", "inputs": {"positive": ["7", 0], "negative": ["9", 0]}},
        }
        result = self.run_command({"prompt": json.dumps(graph)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("正向提示词\n雪山\n初晴\n\n反向提示词\n（条件已清零）", result.stdout)
        self.assertNotIn("闲置分支", result.stdout)
        self.assertNotIn("不应出现", result.stdout)

    def test_average_and_multi_output_conditioning(self):
        """混合显示两路及权重，ControlNet 之后仍按输出端口区分条件。"""
        graph = {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "水彩"}},
            "2": {"class_type": "TextEncodeQwenImage21", "inputs": {"prompt": "工笔", "negative_prompt": "模糊"}},
            "3": {"class_type": "ConditioningAverage", "inputs": {
                "conditioning_to": ["1", 0], "conditioning_from": ["2", 0], "conditioning_to_strength": 0.7}},
            "4": {"class_type": "ControlNetApplyAdvanced", "inputs": {"positive": ["3", 0], "negative": ["2", 1]}},
            "5": {"class_type": "CFGGuider", "inputs": {"positive": ["4", 0], "negative": ["4", 1]}},
            "6": {"class_type": "SamplerCustomAdvanced", "inputs": {"guider": ["5", 0]}},
        }
        result = self.run_command({"prompt": json.dumps(graph)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("正向提示词\n【A · 0.7】\n水彩\n【B · 0.3】\n工笔", result.stdout)
        self.assertIn("反向提示词\n模糊", result.stdout)

    def test_custom_ports_use_layout_but_never_widget_text(self):
        """陌生节点可从同名画布端口解析，画布内的残留文本不能覆盖真实运行图。"""
        graph = {
            "3": {"class_type": "DualEncoder", "inputs": {"positive": "春分", "negative": "文字"}},
            "4": {"class_type": "PaintEngine", "inputs": {"positive": ["3", 1], "negative": ["3", 0]}},
        }
        workflow = {"nodes": [{"id": 3, "type": "DualEncoder", "widgets_values": ["过期"],
                               "outputs": [{"name": "negative"}, {"name": "positive"}]}]}
        result = self.run_command({"prompt": json.dumps(graph), "workflow": json.dumps(workflow)})
        self.assertIn("正向提示词\n春分\n\n反向提示词\n文字", result.stdout)
        self.assertNotIn("过期", result.stdout)

    def test_custom_candidates_and_cycles(self):
        """未知变换只列候选输入，循环、错误端口和缺失节点均保留引用。"""
        graph = {
            "a": {"class_type": "CustomTransform", "inputs": {
                "source": ["b", 0], "extra_note": "无关备注", "filename": "x.png"}},
            "b": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "花园"}},
            "c": {"class_type": "Reroute", "inputs": {"": ["d", 0]}},
            "d": {"class_type": "Reroute", "inputs": {"": ["c", 0]}},
            "e": {"class_type": "KSampler", "inputs": {"positive": ["a", 0], "negative": ["c", 0]}},
            "f": {"class_type": "KSampler", "inputs": {"positive": ["b", 2], "negative": ["missing", 0]}},
        }
        workflow = {"nodes": [{"id": "a", "type": "CustomTransform", "inputs": [
            {"name": "source", "type": "STRING"}, {"name": "extra_note", "type": "STRING"}]}]}
        result = self.run_command({"prompt": json.dumps(graph), "workflow": json.dumps(workflow)})
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("候选输入", "花园", "节点 #c 的输出 0", "节点 #b 的输出 2", "节点 #missing 的输出 0"):
            self.assertIn(text, result.stdout)
        self.assertNotIn("无关备注", result.stdout)
        self.assertNotIn("x.png", result.stdout)

    def test_custom_chain_without_canvas(self):
        """没有画布也能通过上游类型辨认非标准输入，保留两个编码通道的来源。"""
        graph = {
            "a": {"class_type": "CLIPTextEncodeFlux", "inputs": {"clip_l": "短句", "t5xxl": "长句"}},
            "b": {"class_type": "OtherPlugin", "inputs": {"branch_x": ["a", 0], "tag": "备注"}},
            "c": {"class_type": "BasicGuider", "inputs": {"conditioning": ["b", 0]}},
        }
        result = self.run_command({"prompt": json.dumps(graph)})
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("候选输入", "branch_x", "【clip_l】\n短句", "【t5xxl】\n长句"):
            self.assertIn(text, result.stdout)
        self.assertNotIn("备注", result.stdout)

    def test_canvas_only_reconstructs_links(self):
        """只有画布时标明来源，支持两种连线格式，连线优先于控件默认值。"""
        workflow = {"nodes": [
            {"id": 1, "type": "PrimitiveStringMultiline", "widgets_values": ["湖泊"]},
            {"id": 2, "type": "CLIPTextEncode", "widgets_values": ["旧词"], "inputs": [{"name": "text", "link": 7}]},
            {"id": 3, "type": "KSampler", "inputs": [{"name": "positive", "link": 8}]},
        ], "links": [[7, 1, 0, 2, 0, "STRING"], {"id": 8, "origin_id": 2, "origin_slot": 0}]}
        result = self.run_command({"workflow": json.dumps(workflow)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("只有画布记录", result.stdout)
        self.assertIn("正向提示词\n湖泊", result.stdout)
        self.assertNotIn("旧词", result.stdout)

    def test_png_without_metadata(self):
        result = self.run_command({})
        self.assertEqual(result.returncode, 1)
        self.assertIn("没有找到", result.stderr)


if __name__ == "__main__":
    unittest.main()
