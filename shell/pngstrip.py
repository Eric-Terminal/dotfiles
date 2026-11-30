"""将去除元数据的 PNG 另存为同目录下的 .stripped.png 副本。"""

import argparse
import struct
import sys
import zlib
from pathlib import Path

SIGNATURE = b"\x89PNG\r\n\x1a\n"
CRITICAL = {b"IHDR", b"PLTE", b"IDAT", b"IEND"}
# 透明色和动画帧也属于附加块，但会直接影响画面内容。
KEEP = CRITICAL | {b"tRNS", b"acTL", b"fcTL", b"fdAT"}


def copy_image(source, target):
    if source.read(8) != SIGNATURE:
        raise ValueError("请选择 PNG 图片")
    target.write(SIGNATURE)
    seen_header = False
    seen_pixels = False
    while True:
        header = source.read(8)
        if len(header) != 8:
            raise ValueError("PNG 文件不完整")
        length, kind = struct.unpack(">I4s", header)
        if not seen_header and kind != b"IHDR":
            raise ValueError("PNG 缺少图像头")
        if kind == b"IHDR":
            if seen_header or length != 13:
                raise ValueError("PNG 图像头无效")
            seen_header = True
        if kind[:1].isupper() and kind not in CRITICAL:
            raise ValueError(f"遇到无法识别的 PNG 关键块 {kind!r}")
        if kind == b"IDAT":
            seen_pixels = True
        if kind == b"IEND" and (length or not seen_pixels):
            raise ValueError("PNG 图像数据或结束块无效")

        keep = kind in KEEP
        if keep:
            target.write(header)
        checksum = zlib.crc32(kind)
        remaining = length
        while remaining:
            data = source.read(min(remaining, 64 * 1024))
            if not data:
                raise ValueError("PNG 数据块不完整")
            checksum = zlib.crc32(data, checksum)
            if keep:
                target.write(data)
            remaining -= len(data)
        crc = source.read(4)
        if crc != struct.pack(">I", checksum):
            raise ValueError(f"PNG 数据块 {kind!r} 校验失败")
        if keep:
            target.write(crc)
        if kind == b"IEND":
            return  # 文件尾部还可能附带私有数据，只复制 PNG 数据流。


def strip_file(image, output):
    with image.open("rb") as source:
        target = output.open("xb")
        try:
            with target:
                copy_image(source, target)
        except BaseException:
            # 只有独占创建成功后才清理，以免删掉原有副本。
            output.unlink()
            raise


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="示例：pngstrip .  批量处理当前目录，已有副本会跳过。"
    )
    parser.add_argument("image", metavar="图片或目录", type=Path,
                        help="单张 PNG 或包含 PNG 的目录，只处理指定目录这一层")
    path = parser.parse_args().image
    batch = path.is_dir()
    if batch:
        try:
            images = sorted(
                p for p in path.iterdir()
                if p.suffix.lower() == ".png" and not p.name.lower().endswith(".stripped.png")
                and p.is_file()
            )
        except OSError as error:
            parser.exit(1, f"pngstrip：{error}\n")
    else:
        images = [path]

    written = skipped = failed = 0
    for image in images:
        output = image.with_name(image.stem + ".stripped.png")
        try:
            strip_file(image, output)
        except FileExistsError:
            if not batch:
                parser.exit(1, f"pngstrip：副本已存在：{output}\n")
            if output.is_file():
                skipped += 1
            else:
                print(f"pngstrip：副本路径已被占用：{output}", file=sys.stderr)
                failed += 1
        except (OSError, ValueError) as error:
            print(f"pngstrip：{image}：{error}", file=sys.stderr)
            failed += 1
        else:
            print(output)
            written += 1
    if batch:
        print(f"已生成 {written}，已有副本 {skipped}，失败 {failed}")
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())
