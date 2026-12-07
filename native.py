"""Mac-local AX transport. The full window tree stays in process memory on the Mac."""
from __future__ import annotations

import json
from pathlib import Path
import plistlib
import re
import select
import subprocess
import time

from model import HandError, NotDispatched

ROOT = Path(__file__).resolve().parent
APPS = {"jd": "/Applications/京东外卖.app", "taobao": "/Applications/淘宝桌面版.app",
        "hema": "/Applications/盒马.app"}
FIELDS = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}


def strings(row):
    return [v.strip() for k in ("title", "desc", "value", "placeholder")
            if isinstance((v := row.get(k)), str) and v.strip()]


def visible(row):
    return row.get("hit") and row.get("enabled", True)


def unique(rows, predicate, message):
    matches = [r for r in rows if visible(r) and predicate(r)]
    if len(matches) == 1:
        return matches[0]
    raise HandError("ambiguous_control" if matches else "control_unavailable", message)


class Native:
    supports_hema_visual_cart = True

    def __init__(self, platform):
        self.platform = platform
        self.app = APPS[platform]
        self.client = None
        self.detail_only = False
        self.purchase_mode = False
        if platform == "hema":
            app = Path(self.app)
            for plist in (app / "Contents/Info.plist", *(app / "Wrapper").glob("*.app/Info.plist")):
                try:
                    with plist.open("rb") as handle:
                        info = plistlib.load(handle)
                except (OSError, ValueError, plistlib.InvalidFileException):
                    continue
                if info.get("CFBundleIdentifier") == "com.wdk.hmxs":
                    self.client = dict(name=app.name, bundle=info["CFBundleIdentifier"],
                                       version=info.get("CFBundleShortVersionString"))
                    break
        if platform == "taobao":
            # These are two independently installed official desktop clients.
            # The older bundle has a known working native public search surface.
            for path in (Path("/Applications/淘宝桌面版 2.app"), Path(self.app)):
                try:
                    with (path / "Contents" / "Info.plist").open("rb") as handle:
                        info = plistlib.load(handle)
                except (OSError, ValueError, plistlib.InvalidFileException):
                    continue
                if info.get("CFBundleIdentifier") in {"com.taobao.pcdesktop", "com.taobao.desktop"}:
                    self.app = str(path)
                    self.client = dict(name=path.name, version=info.get("CFBundleShortVersionString"))
                    break

    def call(self, op, **args):
        helper = ROOT / "build" / "shopping-ax"
        if not helper.is_file():
            raise HandError("build_required", "请在 Mac 正式目录运行 make。")
        if self.detail_only:
            args["detailOnly"] = True
        if self.purchase_mode:
            args["purchase"] = True
        try:
            result = subprocess.run([str(helper)], input=json.dumps(dict(app=self.app, op=op, **args)),
                                    text=True, capture_output=True, timeout=45)
            data = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise HandError("native_io_error", "无法完成 Mac 辅助功能请求。") from exc
        if isinstance(data, dict) and data.get("error"):
            error = (NotDispatched if op in {"purchase_press", "taobao_detail_add"}
                     and data.get("dispatched") is False else HandError)
            message = {"authentication_required": "请由本人在原生界面完成认证。",
                       "unsupported_cashier": "当前独立收银台界面不受支持。"
                       }.get(data["error"], "Mac 辅助功能未完成该操作。")
            if op in ("hema_visual_cart_row", "hema_visual_cart_toggle"):
                if data["error"] == "visual_cart_not_available":
                    slot = data.get("restock_time")
                    message = ("盒马显示该商品预计今日 " + slot + " 可售，本次未勾选。"
                               if isinstance(slot, str) and re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", slot)
                               else "盒马显示该商品当前不可选购，本次未勾选。")
                elif data["error"].startswith("visual_cart_"):
                    message = "未能在盒马可见购物车中核实同一款商品和对应控件，请保留购物车。"
            if op == "hema_quick_inspect" and data["error"] == "confirmation_caption_unavailable":
                message = "已找到独立按钮，但盒马未提供其名称，当前进程也没有读取屏幕文字的权限。"
            elif op == "hema_quick_inspect" and data["error"] == "final_control_unconfirmed":
                message = "盒马金额栏不能付款；未能认出独立确认键的文字。"
            raise error(data["error"], message)
        if result.returncode:
            raise HandError("native_io_error", "Mac 辅助功能进程异常退出。")
        return data

    def commit_hema_detail_add(self, request, reserve):
        """Reserve before the ambiguous detail footer: some fixed packs add immediately."""
        return self._hema_commit(request, reserve, "add", "--hema-sheet-commit", "hema_detail_add",
                                 op="open_hema_add_sheet")

    def commit_hema_add(self, request, reserve):
        """Continue a reserved detail action on a verified SKU sheet."""
        return self._hema_commit(request, reserve, "add", "--hema-sheet-commit", "hema_sheet_mouse_down")

    def commit_hema_submit(self, request, reserve, refresh):
        return self._hema_commit(request, reserve, "submit", "--hema-order-commit", "hema_order_axpress", refresh)

    def inspect_hema_quick(self, cents):
        return self.call("hema_quick_inspect", expected_total_cents=cents)

    def commit_hema_quick(self, proof, reserve):
        request = dict(action="pay", expected_total_cents=proof["total_cents"],
                       window=proof["window"], signature=proof["signature"])
        return self._hema_commit(request, reserve, "pay", "--hema-quick-pay", "hema_quick_axpress")

    def _hema_commit(self, request, reserve, action, mode, ready, refresh=None, *, op="purchase_press"):
        helper = ROOT / "build" / "shopping-ax"
        if self.platform != "hema" or request.get("action") != action or not self.purchase_mode:
            raise HandError("invalid_request", "操作与盒马原生页面不匹配。")
        payload = dict(request, app=self.app, op=op, purchase=True)

        def reply(proc):
            if not select.select([proc.stdout], [], [], 45)[0]:
                raise HandError("native_io_error", "等待盒马原生动作回执超时。")
            data = json.loads(proc.stdout.readline())
            if data.get("error"):
                error = NotDispatched if data.get("dispatched") is False else HandError
                message = ("未能核实盒马独立确认付款键，未发出本次付款动作。"
                           if action == "pay" and data.get("dispatched") is False and data["error"] in
                           {"confirmation_caption_unavailable", "final_control_unconfirmed"}
                           else "盒马原生动作未完成。")
                raise error(data["error"], message)
            return data

        try:
            with subprocess.Popen([str(helper), mode], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
                try:
                    proc.stdin.write(json.dumps(payload).encode() + b"\n")
                    proc.stdin.flush()
                    if reply(proc) != {"ready": ready}:
                        raise HandError("dispatch_unconfirmed", "没有收到原生动作的准备回执。")
                    reserve()
                    grant = b"reserved"
                    if refresh is not None:
                        try:
                            fresh = refresh()  # opens/closes only the item list; re-reads the packing fee
                            if fresh["binding"] != request["binding"]:
                                raise HandError("quote_changed", "预留后本单事实已变化。")
                            grant = json.dumps(fresh).encode()
                        except HandError as exc:
                            # The native process is still waiting for a grant and cannot dispatch.
                            raise NotDispatched(exc.code, str(exc)) from exc
                    proc.stdin.write(grant + b"\n")
                    proc.stdin.flush()
                    result = reply(proc)
                    if result.get("dispatched") is not True:
                        raise HandError("dispatch_unconfirmed", "盒马原生动作派发结果未知。")
                    return result
                finally:
                    proc.stdin.close()
                    if proc.poll() is None:
                        proc.kill()
        except (OSError, ValueError) as exc:
            raise HandError("native_io_error", "盒马原生回执连接中断。") from exc

    def open(self):
        self.detail_only = False
        # Preserve the current product, picker or browser tab when already in front.
        try:
            rows = self.snapshot()
            if rows:
                return rows
        except HandError as exc:
            if exc.code not in ("app_not_frontmost", "window_unavailable"):
                raise
        self.call("open")
        return self.wait(lambda rows: rows, "window_unavailable")

    def snapshot(self):
        return self.call("snapshot")

    def wait(self, observe, code, seconds=7):
        end = time.monotonic() + seconds
        while True:
            try:
                value = observe(self.snapshot())
                if value:
                    return value
            except HandError as exc:
                if exc.code not in ("app_not_frontmost", "window_unavailable"):
                    raise
            if time.monotonic() >= end:
                raise HandError(code, "应用页面未能读回预期内容。")
            time.sleep(.3)

    def press(self, row):
        if self.platform == "jd" and row.get("role") == "AXButton" and any(
                s.endswith("立即购买") for s in strings(row)):
            raise HandError("use_jd_buy", "立即购买请沿用本次请求的 jd buy 操作号。")
        return self.call("press", ref=row)
