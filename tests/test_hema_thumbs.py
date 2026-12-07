"""Offline CLI tests; fixture is a gray 16x28 JPEG, never a screenshot."""
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import cli
import hema_thumbs
from model import HandError

JPEG = ("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAsICAoIBwsKCQoNDAsNERwSEQ8PESIZGhQcKSQrKigkJyctMkA3"
        "LTA9MCcnOEw5PUNFSElIKzZPVU5GVEBHSEX/wAALCAAcABABAREA/8QAFQABAQAAAAAAAAAAAAAAAAAAAAH/"
        "xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAA/AIAAP//Z")
NAMES = ["例子苹果乙", "例子苹果甲"]


class Shelf:
    platform = "hema"
    purchase_mode = False
    detail_only = False

    def __init__(self):
        self.calls = []
        self.reply = dict(tile_count=2, products=NAMES.copy(), mime="image/jpeg",
                          jpeg_b64=JPEG, width=16, height=28)

    def call(self, op, **args):
        self.calls.append((op, args))
        return self.reply


class ThumbnailTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # macOS's default system temporary directory may use the /var -> /private/var alias.
        self.folder = Path(tmp.name).resolve()
        self.dest = self.folder / "棚.jpg"
        self.shelf = Shelf()

    def invoke(self, names=NAMES, platform="hema", dest=None):
        args = [platform, "thumbnails", "--query", "例子苹果", "--output", str(dest or self.dest)]
        for name in names:
            args.extend(["--product", name])
        std, err = io.StringIO(), io.StringIO()
        with patch.object(cli, "Native", return_value=self.shelf), contextlib.redirect_stdout(std), \
                contextlib.redirect_stderr(err):
            rc = cli.main(args)
        self.assertNotIn("jpeg_b64", std.getvalue() + err.getvalue())
        self.assertNotIn(JPEG, std.getvalue() + err.getvalue())
        return rc, json.loads(std.getvalue() or err.getvalue())

    def fails(self, code, **kwargs):
        rc, doc = self.invoke(**kwargs)
        self.assertEqual((rc, doc.get("error")), (2, code))

    def test_single_native_call_exact_order_private_file(self):
        with patch("hema_thumbs.time.monotonic_ns", side_effect=[17_000_000, 42_999_000]):
            rc, doc = self.invoke()
        self.assertEqual(rc, 0)
        self.assertEqual(self.shelf.calls, [("hema_shelf_thumbnails", dict(query="例子苹果", products=NAMES))])
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o600)
        self.assertEqual(self.dest.read_bytes(), base64.b64decode(JPEG))
        self.assertEqual(doc["result"], dict(output=str(self.dest), mime="image/jpeg", bytes=162,
                         width=16, height=28, tile_count=2,
                         products=[dict(number=i, title=p) for i, p in enumerate(NAMES, 1)], native_elapsed_ms=25))

    def test_only_explicit_command_and_hema(self):
        for platform in ("eleme", "taobao", "jd"):
            with patch.object(cli, "Eleme", side_effect=AssertionError("should not create driver")):
                self.fails("platform_unsupported", platform=platform)
        with patch.object(cli, "Native", return_value=self.shelf), patch.object(cli, "search", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["hema", "search", "例子苹果"]), 0)
        self.assertEqual(self.shelf.calls, [])

    def test_one_to_three_distinct_full_names_only(self):
        for names in ([""], [" "], ["a", "a"], ["a", "b", "c", "d"], ["a\nb"], [" apple"], ["a" * 161]):
            with self.subTest(names=names):
                self.fails("invalid_products", names=names)
        with self.assertRaises(HandError):
            hema_thumbs.thumbnails(self.shelf, "例子苹果", [], self.dest)
        self.assertEqual(self.shelf.calls, [])

    def test_valid_one_and_three_tile_strips(self):
        raw = base64.b64decode(JPEG)
        sof = raw.index(b"\xff\xc0")
        # Real JPEG fixtures share the header up to the SOF width and differ in scan size.
        for count, tail in ((1, b"\x80\x3f"), (3, b"\x80\x00\x00\x3f")):
            names = ["例子苹果甲", "例子苹果乙", "例子苹果丙"][:count]
            strip = raw[:sof+7] + (8 * count).to_bytes(2, "big") + raw[sof+9:-5] + tail + b"\xff\xd9"
            dest = self.folder / f"{count}.jpg"
            with patch.dict(self.shelf.reply, products=names, tile_count=count, width=count * 8,
                            jpeg_b64=base64.b64encode(strip).decode("ascii")):
                rc, doc = self.invoke(names, dest=dest)
            self.assertEqual(rc, 0, doc)
            self.assertEqual(dest.read_bytes(), strip)

    def test_metadata_signature_contents_and_hard_bounds(self):
        raw = base64.b64decode(JPEG)
        enc = lambda b: base64.b64encode(b).decode("ascii")
        soa = raw.index(b"\xff\xc0")
        # Dimension-looking bytes in APP metadata must not replace the actual SOF.
        forged = raw[:2] + b"\xff\xe1\x00\x0f" + raw[soa:soa+13] + raw[2:]
        invalid = [dict(products=NAMES[::-1]), dict(products=[NAMES[0]] * 2), dict(products=None),
                   dict(tile_count=True), dict(tile_count=3), dict(width=16.0), dict(height=0), dict(width=12),
                   dict(height=277, width=514), dict(width=18, height=29), dict(mime="image/png"),
                   dict(jpeg_b64=""), dict(jpeg_b64=JPEG + "\n"), dict(jpeg_b64="*"),
                   dict(jpeg_b64=enc(raw[:-1])), dict(jpeg_b64=enc(raw + b"x\xff\xd9")),
                   dict(jpeg_b64=enc(b"not jpeg")), dict(jpeg_b64=enc(b"\xff\xd8\xff\xd9")),
                   dict(jpeg_b64=enc(raw[:raw.index(b"\xff\xda")] + b"\xff\xd9")),
                   dict(jpeg_b64=enc(forged[:soa+17+5] + b"\x00\x0a" + forged[soa+17+7:])),
                   dict(jpeg_b64=enc(b"x" * (hema_thumbs.MAX_BYTES + 1)))]
        for changes in invalid:
            with self.subTest(keys=list(changes)), patch.dict(self.shelf.reply, changes):
                self.fails("thumbnail_invalid")
                self.assertEqual(list(self.folder.iterdir()), [])
        with patch.object(self.shelf, "call", side_effect=HandError("shelf_changed", "货架已变化。")):
            self.fails("shelf_changed")
            self.assertFalse(self.dest.exists())

    def test_new_path_only_with_no_symlinks(self):
        self.dest.write_bytes(b"keep")
        self.fails("thumbnail_output_exists")
        self.assertEqual(self.dest.read_bytes(), b"keep")
        for i, target in enumerate((self.dest, self.folder / "missing")):
            link = self.folder / f"alias{i}"
            link.symlink_to(target)
            self.fails("thumbnail_output_exists", dest=link)
            self.assertTrue(link.is_symlink())
        sub = self.folder / "alias-dir"
        sub.symlink_to(self.folder, target_is_directory=True)
        self.fails("thumbnail_output_unavailable", dest=sub / "unused")
        self.fails("thumbnail_output_unavailable", dest=self.folder / "no-dir" / "image.jpg")
        self.assertEqual(self.shelf.calls, [])

    def test_name_race_and_write_failure_leave_no_partial_image(self):
        real_link = os.link

        def race(src, dst, **kwargs):
            self.dest.write_bytes(b"other process")
            return real_link(src, dst, **kwargs)

        with patch("hema_thumbs.os.link", side_effect=race):
            self.fails("thumbnail_output_exists")
        self.assertEqual(list(self.folder.iterdir()), [self.dest])
        self.assertEqual(self.dest.read_bytes(), b"other process")
        with patch("hema_thumbs.os.fsync", side_effect=OSError("disk full")):
            self.fails("thumbnail_output_unavailable", dest=self.folder / "unwritable.jpg")
        self.assertEqual(list(self.folder.iterdir()), [self.dest])


if __name__ == "__main__":
    unittest.main()
