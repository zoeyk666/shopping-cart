"""Save only a bounded, numbered JPEG strip returned by the read-only Hema shelf op."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import time

from model import HandError

MAX_BYTES = 256 * 1024
SIDE_LIMIT = 256
CAPTION_HEIGHT = 20


def _bad_image():
    return HandError("thumbnail_invalid", "盒马缩略图的内容、尺寸或商品顺序未通过核对。")


def _jpeg_size(data):
    """Walk segment boundaries, not marker-looking bytes inside metadata or a scan."""
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise _bad_image()
    i = 2
    size = None
    scanned = False
    while i < len(data):
        if data[i] != 0xff:
            raise _bad_image()
        while i < len(data) and data[i] == 0xff:
            i += 1
        if i >= len(data):
            raise _bad_image()
        marker = data[i]
        i += 1
        if marker == 0xd9:
            if i == len(data) and size and scanned:
                return size
            raise _bad_image()
        # ImageIO encodes ordinary 8-bit JPEGs: reject extra frame types and DNL
        # rather than accepting conflicting dimension information in the stream.
        if ((marker not in (0xc0, 0xc1, 0xc2, 0xc4, 0xda, 0xdb, 0xdd, 0xfe) and
             not 0xe0 <= marker <= 0xef) or i + 2 > len(data)):
            raise _bad_image()
        length = int.from_bytes(data[i:i+2], "big")
        end = i + length
        if length < 2 or end > len(data):
            raise _bad_image()
        if marker in (0xc0, 0xc1, 0xc2):  # baseline, extended sequential, progressive
            if size or length < 11 or data[i+2] != 8 or length != 8 + 3 * data[i+7]:
                raise _bad_image()
            size = (int.from_bytes(data[i+5:i+7], "big"), int.from_bytes(data[i+3:i+5], "big"))
        if marker == 0xda:  # skip escaped FF and restart markers inside the entropy-coded data
            if not size or length < 8 or length != 6 + 2 * data[i+2]:
                raise _bad_image()
            i = end
            while True:
                j = data.find(b"\xff", i)
                if j < 0:
                    raise _bad_image()
                k = j + 1
                while k < len(data) and data[k] == 0xff:
                    k += 1
                if k >= len(data):
                    raise _bad_image()
                if data[k] == 0 or 0xd0 <= data[k] <= 0xd7:
                    i = k + 1
                    continue
                if j == end:  # empty scan
                    raise _bad_image()
                scanned = True
                i = j
                break
        else:
            i = end
    raise _bad_image()


def _validate(reply, products):
    count = len(products)
    if (not isinstance(reply, dict) or reply.get("mime") != "image/jpeg" or
            reply.get("products") != products or type(reply.get("tile_count")) is not int or
            reply["tile_count"] != count):
        raise _bad_image()
    w, h, encoded = (reply.get(key) for key in ("width", "height", "jpeg_b64"))
    if (type(w) is not int or type(h) is not int or not 0 < h - CAPTION_HEIGHT <= SIDE_LIMIT or
            w != count * (h - CAPTION_HEIGHT) or not isinstance(encoded, str) or
            not 0 < len(encoded) <= ((MAX_BYTES + 2) // 3) * 4):
        raise _bad_image()
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise _bad_image() from None
    if not 0 < len(data) <= MAX_BYTES or _jpeg_size(data) != (w, h):
        raise _bad_image()
    return data, w, h


@contextmanager
def _new_destination(output):
    # Pin the parent and reject symlinks anywhere along the path, including dangling ones.
    if not output or os.path.basename(output) in ("", ".", ".."):
        raise HandError("thumbnail_output_unavailable", "请指定一个新的 JPEG 文件路径。")
    path = Path(output).absolute()
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, directory)
    try:
        for component in path.parent.parts[1:]:
            child = os.open(component, directory, dir_fd=fd)
            os.close(fd)
            fd = child
        try:
            os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError
        yield fd, path
    finally:
        os.close(fd)


def _publish(parent, filename, data):
    # link() publishes only a fully written file and fails atomically if the name now exists.
    temp = ".hema-thumbs-" + secrets.token_hex(16)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.link(temp, filename, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
    finally:
        os.unlink(temp, dir_fd=parent)


def thumbnails(driver, query, products, output):
    if driver.platform != "hema" or driver.purchase_mode or driver.detail_only:
        raise HandError("platform_unsupported", "缩略图只读取盒马当前搜索货架。")
    if (not isinstance(products, list) or not 1 <= len(products) <= 3 or
            any(not isinstance(p, str) or not 1 <= len(p) <= 160 or p != p.strip() or
                not p.isprintable() for p in products) or len(set(products)) != len(products)):
        raise HandError("invalid_products", "请传 1 至 3 个不同的精确商品全名。")
    try:
        with _new_destination(output) as (parent, path):
            start = time.monotonic_ns()
            reply = driver.call("hema_shelf_thumbnails", query=query, products=products)
            elapsed = (time.monotonic_ns() - start) // 1_000_000
            data, width, height = _validate(reply, products)
            _publish(parent, path.name, data)
    except FileExistsError:
        raise HandError("thumbnail_output_exists", "目标已存在，请换一个新文件名。") from None
    except (OSError, ValueError):
        raise HandError("thumbnail_output_unavailable", "无法安全保存缩略图，请使用已有目录中的新文件路径，避开符号链接。") from None
    return dict(output=str(path), mime="image/jpeg", bytes=len(data), width=width, height=height,
                tile_count=len(products), products=[dict(number=i, title=p) for i, p in enumerate(products, 1)],
                native_elapsed_ms=elapsed)
