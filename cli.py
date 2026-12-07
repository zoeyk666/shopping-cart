from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from model import HandError
from native import APPS, Native
from shop import inspect, search
from commerce import preview as food_preview, switch_destination
from eleme import Eleme, inspect_web, search_web
from hema_thumbs import thumbnails
from market import preview as market_preview
from purchase import Purchase
from purchase_ax import PurchaseAX
from jd_direct import JDDirect


def purchase_command(args, driver):
    payload = None
    if args.command in {"add", "checkout"}:
        try:
            payload = json.load(sys.stdin)
        except (ValueError, UnicodeError) as exc:
            raise HandError("invalid_json", "请从标准输入传入一个 JSON 对象。") from exc
        if not isinstance(payload, dict):
            raise HandError("invalid_json", "商品或订单意图必须是 JSON 对象。")
    driver.purchase_mode = True
    with Purchase(PurchaseAX(driver)) as purchase:
        if args.command == "cart":
            return purchase.cart()
        if args.command == "add":
            return purchase.add(args.operation_id, payload)
        if args.command == "checkout":
            return purchase.checkout(args.operation_id, payload.get("items"), payload.get("address_alias"),
                                     payload.get("delivery"), use_current=payload.get("use_current", False))
        if args.command == "submit":
            return purchase.submit(args.operation_id)
        if args.command == "pay":
            return purchase.pay(args.operation_id)
        return purchase.receipt(args.operation_id)


def search_term(raw):
    query = raw.strip()
    if not query or not query.isprintable() or len(query.encode("utf-16-le")) > 240:
        raise argparse.ArgumentTypeError("搜索词长度应在 1 到 120 个 UTF-16 单元内")
    return query


def main(argv=None):
    p = argparse.ArgumentParser(prog="shopping-cart", description="读取当前平台的商品与规格")
    p.add_argument("platform", choices=[*APPS, "eleme"])
    sub = p.add_subparsers(dest="command", required=True)
    diagnostic = sub.add_parser("inspect", help="读取当前窗口角色与导航控件")
    diagnostic.add_argument("--match", default="")
    sub.add_parser("search", help="搜索商品并读回匹配结果").add_argument("query", type=search_term)
    thumbs = sub.add_parser("thumbnails", help="只读取盒马当前货架上已筛选商品的缩略图")
    thumbs.add_argument("--query", required=True, type=search_term, help="当前搜索词")
    thumbs.add_argument("--product", action="append", required=True, help="精确商品全名，可指定 1 至 3 个")
    thumbs.add_argument("--output", required=True, help="新的私有 JPEG 文件路径")
    address = sub.add_parser("address", help="切换本次配送地址或自提门店并读回")
    address.add_argument("alias", help="已保存的唯一短别名")
    address.add_argument("--mode", choices=("delivery", "pickup"), default="delivery")
    address.add_argument("--search", dest="query", type=search_term, help="切换并核对地点后，重新搜门店或商品")
    preview = sub.add_parser("preview", help="读取指定商品、规格和当前报价")
    preview.add_argument("product", help="商品完整名称；淘宝也可传搜索结果的 item_id")
    preview.add_argument("--spec", action="append", default=[], help="可多次指定")
    preview.add_argument("--quantity", type=int, default=1)
    preview.add_argument("--destination", help="核对当前配送地址或自提门店的别名（外卖）")
    preview.add_argument("--mode", choices=("delivery", "pickup"), default="delivery")
    sub.add_parser("cart", help="读取当前购物车")
    sub.add_parser("buy", help="京东单品立即购买，同一请求只派发一次").add_argument("operation_id")
    for cmd, help_text in (
        ("add", "按 stdin 商品行补足目标数量并读回购物车"),
        ("checkout", "从 stdin 读取商品、地址别名和配送选择，生成实际结算预览"),
        ("submit", "按已绑定的结算预览单次提交真实订单"),
        ("receipt", "只读核对该操作的购物车或订单回执"),
        ("pay", "在已核实订单的独立原生付款页单次确认付款"),
    ):
        sub.add_parser(cmd, help=help_text).add_argument("operation_id")
    args = p.parse_args(argv)
    context = dict(platform=args.platform)
    try:
        if args.command == "thumbnails" and args.platform != "hema":
            raise HandError("platform_unsupported", "货架缩略图仅支持盒马。")
        web = args.platform == "eleme"
        driver = Eleme() if web else Native(args.platform)
        client = getattr(driver, "client", None)
        if client:
            context["client"] = client
        find_items = search_web if web else search
        if args.platform == "jd" and args.command in {"buy", "receipt"}:
            with JDDirect(driver) as jd:
                result = (jd.buy(args.operation_id, sys.stdin) if args.command == "buy"
                          else jd.receipt(args.operation_id))
        elif args.command == "buy":
            raise HandError("platform_unsupported", "单品立即购买仅适用于京东。")
        elif args.command in {"add", "cart", "checkout", "submit", "receipt", "pay"}:
            if args.platform not in {"taobao", "hema"}:
                raise HandError("platform_unsupported", "订单操作支持淘宝与盒马。")
            result = purchase_command(args, driver)
        elif args.command == "thumbnails":
            result = thumbnails(driver, args.query, args.product, args.output)
        elif args.command == "inspect":
            result = inspect_web(driver, args.match) if web else inspect(driver.open(), args.match, args.platform)
        elif args.command == "address":
            result = switch_destination(driver, args.alias, args.mode)
            if args.query:
                try:
                    result["search"] = dict(query=args.query, results=find_items(driver, args.query))
                except HandError as exc:
                    # Preserve the completed destination change if the subsequent search fails.
                    print(json.dumps(dict(context, result=result, error=exc.code,
                                          message=str(exc)), ensure_ascii=False), file=sys.stderr)
                    return 2
        elif args.command == "preview":
            if args.platform in {"taobao", "hema"}:
                if args.destination or args.mode != "delivery":
                    p.error("商城预览只核对商品和规格；切换地点请使用 address。")
                result = market_preview(driver, args.product, args.spec, args.quantity)
            else:
                result = food_preview(driver, args.product, args.spec, args.quantity,
                                      args.destination, args.mode)
        else:
            result = find_items(driver, args.query)
        print(json.dumps(dict(context, observed_at=datetime.now(timezone.utc).isoformat(),
                              result=result), ensure_ascii=False))
        return 0
    except HandError as exc:
        print(json.dumps(dict(context, error=exc.code, message=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2
