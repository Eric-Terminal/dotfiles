"""将去除元数据的 PNG 另存为同目录下的 .stripped.png 副本。"""

import argparse
import struct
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", metavar="图片.png", type=Path)
    args = parser.parse_args()
    try:
        with args.image.open("rb") as source:
            output = args.image.with_name(args.image.stem + ".stripped.png")
            target = output.open("xb")
            try:
                with target:
                    copy_image(source, target)
            except BaseException:
                # 只有独占创建成功后才清理，以免删掉原有副本。
                output.unlink()
                raise
    except FileExistsError:
        parser.exit(1, f"pngstrip：副本已存在：{output}\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"pngstrip：{error}\n")
    print(output)


if __name__ == "__main__":
    main()
