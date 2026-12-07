// Exercise the real native proof checker with synthetic rows. No UI interaction.
let fakeElement = AXUIElementCreateSystemWide()
func sample(_ path: String, _ role: String, _ label: String) -> Item {
    Item(element: fakeElement, row: ["path":path, "role":role, "title":label, "enabled":true])
}
let win = sample("w", "AXWindow", "样本")
let list = sample("w.0", "AXList", "商品清单")
let line = sample("w.0.0", "AXRow", "测试商品")
let total = sample("w.1", "AXStaticText", "合计：¥6.50")
let button = sample("w.2", "AXButton", "提交订单并支付 ¥6.50")
let rows = [win,list,line,total,button]
let request: Object = ["action":"submit","scope_path":"w","proof":[line.row,total.row,button.row],
                       "material_groups":[["path":"w.0","child_paths":["w.0.0"]]],"expected_total_cents":650]
func mustReject(_ req: Object, _ page: [Item], _ ref: Item, _ code: String) {
    do { try verifyPurchase(req,page,ref); fatalError("unexpected proof acceptance") }
    catch let e as Failure { precondition(e.code == code, "unexpected proof error") }
    catch { fatalError("unexpected error") }
}
try verifyPurchase(request, rows, button)
let instant = Item(element:fakeElement,row:["path":"w.3","role":"AXGroup","enabled":true,
                                            "taobaoCheckoutSubmit":true])
let instantText = sample("w.3.0", "AXStaticText", "立即支付")
let instantYen = sample("w.3.1", "AXStaticText", "￥")
let instantAmount = sample("w.3.2", "AXStaticText", "6.50")
let instantRows = rows + [instant,instantText,instantYen,instantAmount]
let instantRequest: Object = ["action":"submit","scope_path":"w",
    "proof":[line.row,total.row,instant.row,instantText.row,instantYen.row,instantAmount.row],
    "material_groups":[["path":"w.0","child_paths":["w.0.0"]],
                       ["path":"w.3","child_paths":["w.3.0","w.3.1","w.3.2"]]],
    "expected_total_cents":650]
try verifyPurchase(instantRequest,instantRows,instant)
var wrongPrice = request
wrongPrice["expected_total_cents"] = 651
mustReject(wrongPrice,rows,button,"purchase_action_unconfirmed")
mustReject(request,[win,list,line,sample("w.1","AXStaticText","合计：¥9.00"),button],button,"stale_purchase")
mustReject(request,rows+[sample("w.0.1","AXRow","其他商品")],button,"stale_purchase")
var wrongAction = request
wrongAction["action"] = "pay"
mustReject(wrongAction,rows,button,"purchase_action_unconfirmed")
precondition(credentialLabel("one-time-code") && credentialLabel("短信验证码") && challengePrompt("Face ID"))
precondition(!challengePrompt("已选择支付宝") && !credentialLabel("购买数量"))
precondition(!challengePrompt("无需密码，极速完成付款"))
precondition(quantityContextPaths("w.0.2.16.0") == ["w.0.2.16", "w.0.2.17", "w.0.2.18"])
precondition(quantityContextPaths("w.bad") == [])
func taobaoAddRows(quantity:String="1", price:String="24", extraButton:Bool=false) -> [Item] {
    func row(_ path:String,_ role:String,_ label:String="",_ value:String?=nil,_ url:String?=nil,_ box:Bool=false) -> Item {
        var r:Object=["path":path,"role":role,"enabled":true,"hit":true]
        if !label.isEmpty { r["title"]=label }
        if let value { r["value"]=value }
        if let url { r["url"]=url }
        if box || !label.isEmpty { r["box"]=[0.0,0.0,100.0,40.0] }
        return Item(element:fakeElement,row:r)
    }
    var out=[
        row("d","AXWebArea","",nil,"https://item.taobao.com/item.htm?id=71001&skuId=52001",true),
        row("d.name","AXStaticText","演示收纳盒"),
        row("d.price.h","AXStaticText","店铺优惠后"), row("d.price.s","AXStaticText","￥"),
        row("d.price.n","AXStaticText",price), row("d.spec","AXStaticText","蓝色 标准款"),
        row("d.0.0.16.0","AXStaticText","数量"), row("d.0.0.18.0","AXTextField","",quantity,nil,true),
        row("d.add","AXButton","加入购物车",nil,nil,true)
    ]
    if extraButton { out.append(row("d.add2","AXButton","加入购物车",nil,nil,true)) }
    return out
}
let taobaoAddRequest:Object=["action":"add","item_id":"71001","sku_id":"52001",
    "product":"演示收纳盒","specs":["蓝色 标准款"],"quantity":1,"unit_price_cents":2400]
let acceptedTaobaoAdd = try taobaoDetailAddTarget(taobaoAddRequest,taobaoAddRows())
precondition(acceptedTaobaoAdd.row["path"] as? String == "d.add")
var taobaoSheetRequest = taobaoAddRequest
taobaoSheetRequest["require_confirmation_sheet"] = true
var taobaoSheetRows = taobaoAddRows().map { item -> Item in
    var row = item.row
    if row["path"] as? String != "d" { row["hit"] = false }
    return Item(element:item.element,row:row)
}
taobaoSheetRows += [
    Item(element:fakeElement,row:["path":"d.sheet.head.0","role":"AXStaticText","title":"确认商品信息","enabled":true,"hit":true]),
    Item(element:fakeElement,row:["path":"d.sheet.price.h","role":"AXStaticText","title":"店铺优惠后","enabled":true,"hit":true]),
    Item(element:fakeElement,row:["path":"d.sheet.price.s","role":"AXStaticText","title":"￥","enabled":true,"hit":true]),
    Item(element:fakeElement,row:["path":"d.sheet.price.n","role":"AXStaticText","title":"24","enabled":true,"hit":true]),
    Item(element:fakeElement,row:["path":"d.sheet.spec","role":"AXStaticText","title":"蓝色 标准款","enabled":true,"hit":true]),
    Item(element:fakeElement,row:["path":"d.sheet.9.0","role":"AXStaticText","title":"数量","enabled":true,"hit":true]),
    Item(element:fakeElement,row:["path":"d.sheet.11.0","role":"AXTextField","value":"1","enabled":true,"hit":true,"box":[0.0,0.0,40.0,38.0]]),
    Item(element:fakeElement,row:["path":"d.sheet.add","role":"AXButton","title":"加入购物车","enabled":true,"hit":true,"box":[0.0,0.0,100.0,40.0]])
]
taobaoSheetRows = taobaoSheetRows.map { item -> Item in
    var row = item.row
    if (row["path"] as? String)?.hasPrefix("d.sheet.") == true && row["box"] == nil {
        row["box"] = [0.0,0.0,100.0,20.0]
    }
    return Item(element:item.element,row:row)
}
let acceptedTaobaoSheet = try taobaoDetailAddTarget(taobaoSheetRequest,taobaoSheetRows)
precondition(acceptedTaobaoSheet.row["path"] as? String == "d.sheet.add")
do { _ = try taobaoDetailAddTarget(taobaoSheetRequest,taobaoAddRows()); fatalError("missing sheet accepted") }
catch let e as Failure { precondition(e.code == "add_sheet_unconfirmed") }
for (page,code) in [(taobaoAddRows(quantity:"2"),"quantity_unconfirmed"),
                  (taobaoAddRows(price:"23"),"price_unconfirmed"),
                  (taobaoAddRows(extraButton:true),"add_unavailable")] {
    do { _ = try taobaoDetailAddTarget(taobaoAddRequest,page); fatalError("unexpected taobao add acceptance") }
    catch let e as Failure { precondition(e.code == code) }
}
print("native purchase proof and credential marker checks: passed")

// These bundle strings and controls are fixtures; no running application is queried.
let externalRead = try externalCashierRoute(front:"com.alipay.iphoneclient", shop:"com.wdk.hmxs", op:"snapshot", action:nil)
let externalPay = try externalCashierRoute(front:"com.alipay.iphoneclient", shop:"com.taobao.desktop", op:"purchase_press", action:"pay")
precondition(externalRead && externalPay)
for (bundle, op, action, expected) in [
    ("com.alipay.iphoneclient","purchase_press","submit","unsupported_cashier"),
    ("example.alipay.unknown","snapshot","","unsupported_cashier"),
    ("com.apple.CoreAuthUI","snapshot","","authentication_required")
] {
    do { _ = try externalCashierRoute(front:bundle, shop:"com.wdk.hmxs", op:op, action:action)
         fatalError("unexpected cashier action") }
    catch let e as Failure { precondition(e.code == expected) }
}
print("independent cashier routing: passed")
try requireCashierSurface(identified: true, opaqueInput: false)
for (known, opaque) in [(false, false), (true, true)] {
    do { try requireCashierSurface(identified: known, opaqueInput: opaque); fatalError("unrecognized cashier") }
    catch let e as Failure { precondition(e.code == "unsupported_cashier") }
}
