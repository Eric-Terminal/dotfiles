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


def display_input(value):
    if isinstance(value, list) and len(value) == 2:
        return f"节点 #{value[0]} 的输出 {value[1]}"
    return "（空）" if value == "" else str(value)


# 同一编码节点可以同时输出正、负条件，字段取决于采样器连接的输出端口。
TEXT_OUTPUTS = {
    "CLIPTextEncode": ("text",),
    "CLIPTextEncodeSDXLRefiner": ("text",),
    "TextEncodeMOSSImageEdit": ("prompt",),
    "TextEncodeQwenImageEdit": ("prompt",),
    "TextEncodeQwenImageEditPlus": ("prompt",),
    "TextEncodeQwenImage21": ("prompt", "negative_prompt"),
}
DUAL_TEXT = {"CLIPTextEncodeSDXL": ("text_g", "text_l"), "CLIPTextEncodeFlux": ("clip_l", "t5xxl")}
POSITIVE = ("positive", "positive_prompt", "positive_text", "text_positive")
NEGATIVE = ("negative", "negative_prompt", "negative_text", "text_negative")
CONDITIONS = {**dict.fromkeys(POSITIVE, "正向提示词"), **dict.fromkeys(NEGATIVE, "反向提示词"),
              "conditioning": "提示词", "cond1": "条件一", "cond2": "条件二"}
TEXT_KEYS = ("text", "prompt", "string", "text_g", "text_l", "clip_l", "t5xxl", "caption", "content")
STRING_NODES = ("PrimitiveString", "PrimitiveStringMultiline", "PrimitiveNode")


def is_link(value):
    return (isinstance(value, list) and len(value) == 2 and isinstance(value[0], (str, int))
            and type(value[1]) is int and value[1] >= 0)


def graph_from_workflow(workflow, layout):
    # 仅有画布时，按输入插槽的连线编号还原源节点。未命名的控件只读取顺序已知的文本节点。
    links = {}
    for link in workflow.get("links") or []:
        if isinstance(link, list) and len(link) >= 5:
            links[str(link[0])] = link[1:3]
        elif isinstance(link, dict) and "id" in link:
            links[str(link["id"])] = [link.get("origin_id"), link.get("origin_slot")]
    widgets = {**TEXT_OUTPUTS, **dict.fromkeys(STRING_NODES, ("value",)),
               "PrimitiveBoolean": ("value",), "PrimitiveFloat": ("value",),
               "StringConcatenate": ("string_a", "string_b", "delimiter"),
               "ConditioningAverage": ("conditioning_to_strength",), "ComfySwitchNode": ("switch",)}
    graph = {}
    for key, node in layout.items():
        kind = node.get("type")
        if not isinstance(kind, str) or node.get("mode") in (2, 4):
            continue
        values = node.get("widgets_values")
        inputs = {}
        if isinstance(values, list):
            inputs.update(zip(widgets.get(kind, ()), values))
        elif isinstance(values, dict):
            inputs.update(values)
        if isinstance(node.get("widgets_values_named"), dict):
            inputs.update(node["widgets_values_named"])
        for slot in node.get("inputs") or []:
            if not isinstance(slot, dict) or slot.get("link") is None:
                continue
            name = slot.get("name")
            source = links.get(str(slot["link"]))
            # 断开的连线也不能退回控件里可能过时的旧值。
            if isinstance(name, str):
                inputs[name] = source if is_link(source) else "（画布连线缺失）"
        graph[key] = {"class_type": kind, "inputs": inputs}
    return graph


class PromptReader:
    """沿实际输入端口回溯。画布只提供端口名称和类型，不覆盖运行时的值。"""

    def __init__(self, graph, layout):
        self.graph = graph
        self.layout = layout

    def read(self, value):
        # 不可信的 PNG 可能有环，或把同一段子图反复拼接到指数级大小。
        self.steps = 256
        return display_input(self.resolve(value, ()))

    def setting(self, value, kind):
        if not is_link(value):
            return value
        source = self.graph.get(str(value[0]))
        if value[1] == 0 and isinstance(source, dict) and source.get("class_type") == kind:
            inputs = source.get("inputs")
            if isinstance(inputs, dict):
                return inputs.get("value")

    def candidate_fields(self, inputs, layout):
        # 陌生插件只追踪相关字段和有类型依据的连线，避免把名字、路径或备注当成正文。
        names = {*TEXT_KEYS, *CONDITIONS, "string_a", "string_b", "on_true", "on_false", "value"}
        for slot in layout.get("inputs") or []:
            if not isinstance(slot, dict) or not isinstance(slot.get("name"), str):
                continue
            field = slot["name"]
            if slot.get("type") == "CONDITIONING" or (
                    slot.get("type") == "STRING" and is_link(inputs.get(field))):
                names.add(field.lower())
        for field, source in inputs.items():
            if field.lower() in names and (isinstance(source, str) or is_link(source)):
                yield field
            elif is_link(source):
                # 只有执行图、没有画布时，也能从上游编码器识别非常规命名的输入。
                upstream = self.graph.get(str(source[0]))
                kind = upstream.get("class_type") if isinstance(upstream, dict) else None
                if isinstance(kind, str) and (kind in TEXT_OUTPUTS or kind in DUAL_TEXT or kind in STRING_NODES):
                    yield field

    def resolve(self, value, path):
        if isinstance(value, str):
            return value
        if not is_link(value):
            return display_input(value)
        key, port = str(value[0]), value[1]
        node = self.graph.get(key)
        if not isinstance(node, dict) or key in path or len(path) >= 64 or self.steps <= 0:
            return display_input(value)
        self.steps -= 1
        kind = node.get("class_type", "")
        inputs = node.get("inputs", {})
        if not isinstance(kind, str) or not isinstance(inputs, dict):
            return display_input(value)

        def follow(field):
            return self.resolve(inputs[field], path + (key,)) if field in inputs else display_input(value)

        def branches(fields):
            return "\n".join(f"【{label}】\n{display_input(follow(field))}" for field, label in fields)

        if kind in TEXT_OUTPUTS:
            fields = TEXT_OUTPUTS[kind]
            return follow(fields[port]) if port < len(fields) else display_input(value)
        if kind in ("ControlNetApplyAdvanced", "ControlNetApplySD3", "InpaintModelConditioning"):
            return follow(("positive", "negative")[port]) if port < 2 else display_input(value)

        # 插件的第二个输出未必是负向。优先按同一节点在画布声明的端口配对。
        layout = self.layout.get(key, {})
        if layout.get("type") != kind:
            layout = {}
        outputs = layout.get("outputs")
        if isinstance(outputs, list) and port < len(outputs) and isinstance(outputs[port], dict):
            name = str(outputs[port].get("name", "")).lower()
            if name in POSITIVE + NEGATIVE:
                choices = (*POSITIVE, "prompt") if name in POSITIVE else NEGATIVE
                for field in (name, *choices):
                    if field in inputs:
                        return follow(field)
                return display_input(value)
        if port:
            return display_input(value)

        if kind in STRING_NODES:
            return follow("value")
        if kind == "Reroute" and len(inputs) == 1:
            return follow(next(iter(inputs)))
        if kind == "ComfySwitchNode":
            switch = self.setting(inputs.get("switch"), "PrimitiveBoolean")
            if isinstance(switch, bool):
                return follow("on_true" if switch else "on_false")
        if kind == "StringConcatenate":
            delimiter = follow("delimiter") if "delimiter" in inputs else ""
            return delimiter.join((follow("string_a"), follow("string_b")))
        if kind in DUAL_TEXT:
            return branches((field, field) for field in DUAL_TEXT[kind])
        if kind == "ConditioningZeroOut":
            return "（条件已清零）"
        if kind == "ConditioningAverage":
            strength = self.setting(inputs.get("conditioning_to_strength"), "PrimitiveFloat")
            labels = ("A", "B")
            if isinstance(strength, (int, float)) and 0 <= strength <= 1:
                labels = (f"A · {strength:.6g}", f"B · {1-strength:.6g}")
            return branches(zip(("conditioning_to", "conditioning_from"), labels))
        if kind in ("ConditioningCombine", "ConditioningConcat"):
            fields = ("conditioning_1", "conditioning_2") if kind == "ConditioningCombine" else (
                "conditioning_to", "conditioning_from")
            return branches(zip(fields, ("条件 A", "条件 B")))
        if "conditioning" in inputs and kind.startswith(("ConditioningSet", "Reference", "FluxGuidance",
                                                         "ControlNetApply", "CLIPSet", "SetLatent")):
            return follow("conditioning")

        details = branches((field, field) for field in self.candidate_fields(inputs, layout))
        if details:
            return f"{display_input(value)}（{kind}，仅列出候选输入）\n{details}"
        return display_input(value)


def print_comfy_graph(graph, layout):
    reader = PromptReader(graph, layout)
    samplers = []
    consumers = []
    encoders = []
    for node_id, node in graph.items():
        if not isinstance(node, dict):
            continue
        kind = node.get("class_type", "")
        inputs = node.get("inputs", {})
        if not isinstance(kind, str) or not isinstance(inputs, dict):
            continue
        if kind in ("KSampler", "KSamplerAdvanced", "SamplerCustom") or (
                ("sampl" in kind.lower() or "guider" in kind.lower())
                and ("prompt" in inputs or CONDITIONS.keys() & inputs.keys())):
            samplers.append((node_id, kind, inputs))
        elif any(k in inputs for k in POSITIVE) and any(k in inputs for k in NEGATIVE):
            consumers.append((node_id, kind, inputs))
        if kind in TEXT_OUTPUTS or kind in DUAL_TEXT or "textencode" in kind.lower():
            encoders.append((node_id, kind, inputs))
        # 列出各加载节点及其编号，多模型工作流可以和采样器的模型输入对应。
        for key, label in (("unet_name", "扩散模型"), ("ckpt_name", "Checkpoint"),
                           ("clip_name", "文本编码器"), ("vae_name", "VAE"),
                           ("lora_name", "LoRA")):
            if key in inputs:
                print(f"{label}（#{node_id}）  {display_input(inputs[key])}")

    for node_id, kind, inputs in samplers or consumers:
        print(f"\n{kind} #{node_id}")
        for key, label in (("model", "模型输入"), ("seed", "采样种子"), ("noise_seed", "噪声种子"),
                           ("steps", "步数"), ("cfg", "CFG"), ("sampler_name", "采样器"),
                           ("scheduler", "调度器"), ("denoise", "降噪强度"),
                           ("start_at_step", "起始步"), ("end_at_step", "结束步")):
            if key in inputs:
                print(f"{label}  {display_input(inputs[key])}")
        for key, label in CONDITIONS.items():
            if key in inputs:
                print(f"\n{label}\n{reader.read(inputs[key])}")
        if "prompt" in inputs and not any(key in inputs for key in POSITIVE):
            print(f"\n提示词\n{reader.read(inputs['prompt'])}")

    if not samplers and not consumers:
        # 没有可识别的采样器时，只标注文本的来源，不推断正反用途。
        for node_id, kind, inputs in encoders:
            for field in TEXT_OUTPUTS.get(kind, DUAL_TEXT.get(kind, TEXT_KEYS)):
                if field in inputs:
                    print(f"\n{kind} #{node_id} · {field}\n{reader.read(inputs[field])}")
        print("\n使用 --json 查看完整节点记录。")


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
    has_prompts = isinstance(data, dict) and ("prompt" in data or "negativePrompt" in data)
    if "parameters" not in metadata and not has_prompts:
        workflow = metadata.get("workflow")
        nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
        layout = {str(n["id"]): n for n in nodes if isinstance(n, dict) and "id" in n} if isinstance(nodes, list) else {}
        if isinstance(graph, dict) and graph:
            print_comfy_graph(graph, layout)
            return
        if layout and not graph:
            print("\n只有画布记录，以下内容可能与实际运行时不同。")
            print_comfy_graph(graph_from_workflow(workflow, layout), layout)
            return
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
        if isinstance(graph, str):
            print(f"\n提示词\n{graph}")
        if "workflow" in metadata:
            print("\n使用 --json 查看完整工作流。")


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
