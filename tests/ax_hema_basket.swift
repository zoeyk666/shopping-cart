// Synthetic AX rows; no shopping application or click.
let fakeCartElement = AXUIElementCreateSystemWide()
func cartNode(_ p:String,_ role:String,_ text:String)-> Item {
    Item(element:fakeCartElement, row:["path":p,"role":role,"desc":text,"enabled":true,"box":[1.0,2.0,30.0,30.0]])
}
let cb = cartNode("w.panel.row.check","AXGenericElement","商品选中按钮,未选中")
let all = cartNode("w.foot.all","AXGenericElement","全选按钮，未选中")
let fruitRows = [cb,all,
    cartNode("w.panel.row.name","AXGenericElement","演示苹果4粒装 约680g"),
    cartNode("w.panel.row.price","AXGenericElement","￥9.9/袋"),
    cartNode("w.panel.row.qty","AXTextField","购买数量1"),
    cartNode("w.foot.sum","AXStaticText","合计: ¥6.5"),
    cartNode("w.foot.go","AXGenericElement","结算按钮")]
let toggleReq:Object = ["action":"hema_cart_toggle","cart_row_path":"w.panel.row","expected_product":"演示苹果4粒装 约680g",
    "expected_quantity":1,"expected_sales_unit":"袋","expected_unit_price_cents":990,"expected_footer_cents":650]
try verifyHemaBasketTarget(toggleReq,fruitRows,cb)
var badTarget = toggleReq; badTarget["expected_product"] = "另一种苹果"
precondition((try? verifyHemaBasketTarget(badTarget,fruitRows,cb)) == nil)
badTarget = toggleReq; badTarget["expected_footer_cents"] = 1990
precondition((try? verifyHemaBasketTarget(badTarget,fruitRows,cb)) == nil)
try verifyHemaBasketTarget(["action":"hema_cart_all","expected_footer_cents":650],fruitRows,all)
print("Hema basket selection: bound checkout total, row, count, sales unit and price passed")
