"""Build the shareable source archive from named distribution files."""
from pathlib import Path
import os
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
SOURCES = (
    "Makefile", "shopping-cart", "shopping-hand", ".gitignore", "ax.swift", "native.py", "model.py", "cli.py",
    "shop.py", "market.py", "commerce.py", "eleme.py", "hema.py", "purchase.py", "jd_direct.py",
    "purchase_ax.py", "hema_confirm.py", "taobao_cart.py", "pack_friends.py", "README.md", "LICENSE",
    "tests/test_jd.py", "tests/test_jd_direct.py", "tests/test_hema.py", "tests/test_eleme.py", "tests/test_market.py",
    "tests/test_commerce.py", "tests/test_purchase.py", "tests/test_purchase_ax.py", "tests/test_purchase_cli.py",
    "tests/ax_purchase_checks.swift", "tests/ax_hema_sheet.swift", "tests/ax_hema_confirm.swift", "tests/test_hema_confirm.py", "tests/test_purchase_review.py",
    "tests/ax_hema_quick.swift", "tests/ax_hema_caption.swift", "tests/test_hema_quick.py",
    "tests/ax_hema_basket.swift", "tests/test_hema_catalog_flow.py",
    "tests/ax_hema_visual_cart.swift", "tests/test_hema_visual_basket.py",
    "hema_thumbs.py", "tests/test_hema_thumbs.py", "tests/ax_hema_thumbs.swift",
    "tests/test_hema_fruit_flow.py", "tests/test_hema_final_flow.py", "hema_basket.py",
)


def build():
    dest = ROOT / "build" / "shopping-cart-source.zip"
    dest.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".zip", delete=False) as temp:
        tmp = Path(temp.name)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in SOURCES:
                archive.write(ROOT / name, "shopping-cart/" + name)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


if __name__ == "__main__":
    print(build())
