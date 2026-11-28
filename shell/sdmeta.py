"""读取 PNG 中的 Stable Diffusion 生成记录。"""

import argparse
import json
import struct
import zlib
from pathlib import Path

KEYS = {b"parameters", b"generation_data", b"prompt", b"workflow"}
MAX_TEXT = 16 * 1024 * 1024


def decode_text(kind, value):
    compressed = kind == b"zTXt"
    if kind == b"iTXt":
        flag, method = value[:2]
        if flag not in (0, 1) or method != 0:
            raise ValueError("PNG 文本压缩格式无效")
        compressed = bool(flag)
        _, _, value = value[2:].split(b"\0", 2)
    elif compressed:
        if not value.startswith(b"\0"):
            raise ValueError("PNG 文本压缩格式无效")
        value = value[1:]
    if compressed:
        decoder = zlib.decompressobj()
        value = decoder.decompress(value, MAX_TEXT + 1)
        if len(value) > MAX_TEXT or not decoder.eof:
            raise ValueError("PNG 压缩文本不完整或超过 16 MiB")
    # 部分生成器也向传统 tEXt 块写入 UTF-8，优先保留其中的中文。
    try:
        return value.rstrip(b"\0").decode("utf-8")
    except UnicodeDecodeError:
        return value.rstrip(b"\0").decode("latin-1")


def read_metadata(path):
    with path.open("rb") as image:
        if image.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError("请选择 PNG 图片")
        size = None
        metadata = {}
        while True:
            header = image.read(8)
            if len(header) != 8:
                raise ValueError("PNG 文件不完整")
            length, kind = struct.unpack(">I4s", header)
            if kind == b"IHDR" and length == 13:
                size = struct.unpack(">II", image.read(8))
                image.seek(5, 1)
            elif kind in (b"tEXt", b"zTXt", b"iTXt"):
                # PNG 关键字最长 79 字节，可直接跳过无关的文本块。
                prefix = image.read(min(length, 80))
                key, separator, start = prefix.partition(b"\0")
                remaining = length - len(prefix)
                if separator and key in KEYS:
                    if length > MAX_TEXT:
                        raise ValueError("PNG 文本块超过 16 MiB")
                    value = decode_text(kind, start + image.read(remaining))
                    if key != b"parameters":
                        try:
                            value = json.loads(value)
                        except ValueError:
                            pass  # 部分生成器写入纯文本提示词，保留原文。
                    metadata[key.decode("ascii")] = value
                else:
                    image.seek(remaining, 1)
            else:
                image.seek(length, 1)
            if len(image.read(4)) != 4:
                raise ValueError("PNG 文件不完整")
            if kind == b"IEND":
                break
        if size is None:
            raise ValueError("PNG 缺少有效的图像头")
        if not metadata:
            raise ValueError("图片中没有找到 Stable Diffusion 生成记录")
        return size, metadata


def print_summary(size, metadata):
    print(f"分辨率  {size[0]} × {size[1]}")
    if "parameters" in metadata:
        print("\n" + metadata["parameters"])

    data = metadata.get("generation_data")
    if isinstance(data, dict):
        base = data.get("baseModel")
        if isinstance(base, dict):
            base = base.get("modelFileName") or base.get("label")
        if base:
            print(f"底模  {base}")
        for model in data.get("models") or []:
            if isinstance(model, dict):
                print(f"{model.get('type', '模型')}  {model.get('label', '').strip()}  权重 {model.get('weight', '未知')}")
        for key, label in (("samplerName", "采样器"), ("schedule", "调度器"),
                           ("steps", "步数"), ("cfgScale", "CFG"), ("clipSkip", "Clip skip"),
                           ("sdVae", "VAE"), ("seed", "生成设置中的种子")):
            if key in data:
                print(f"{label}  {data[key]}")

    # 每个采样节点单独报告，多次采样时不能用最后一个种子覆盖前面的值。
    graph = metadata.get("prompt")
    if isinstance(graph, dict):
        for node_id, node in graph.items():
            if not isinstance(node, dict):
                continue
            kind = node.get("class_type")
            if kind in ("KSampler", "KSamplerAdvanced"):
                inputs = node.get("inputs", {})
                seed = inputs.get("seed" if kind == "KSampler" else "noise_seed")
                if isinstance(seed, int):
                    print(f"采样种子（{kind} #{node_id}）  {seed}")

    if isinstance(data, dict):
        for key, label in (("prompt", "正向提示词"), ("negativePrompt", "反向提示词")):
            if key in data:
                print(f"\n{label}\n{data[key]}")
    elif "parameters" not in metadata:
        # 纯 ComfyUI 工作流可能含自定义节点，完整展示其原始连接与文本。
        print(json.dumps(metadata, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", metavar="图片.png", type=Path)
    parser.add_argument("--json", action="store_true", help="以 JSON 输出完整的生成记录")
    args = parser.parse_args()
    try:
        size, metadata = read_metadata(args.image)
    except (OSError, ValueError, struct.error, zlib.error) as error:
        parser.exit(1, f"sdmeta：{args.image}：{error}\n")
    if args.json:
        print(json.dumps(metadata, ensure_ascii=False, indent=2))
    else:
        print_summary(size, metadata)


if __name__ == "__main__":
    main()
