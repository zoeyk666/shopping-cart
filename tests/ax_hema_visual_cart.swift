// Append to ax.swift with -D SHOPPING_HAND_TEST. No app, desktop or events.
private let vcReq:Object = ["expected_product":"国产富士苹果4粒装 约680g","expected_unit_price_cents":990,
    "expected_specs":["4粒装","约680g"],"expected_quantity":1,"expected_sales_unit":"袋","expected_footer_cents":0]
private let vcW = try VCCartWant(vcReq)
private let vcEl = AXUIElementCreateSystemWide()
private func vcNode(_ p:String,_ s:String,_ x:Int,_ y:Int,_ w:Int,_ h:Int,role:String = "AXGenericElement") -> Item {
    Item(element:vcEl,row:["path":p,"role":role,"desc":s,"box":[Double(x),Double(y),Double(w),Double(h)]])
}
private let vcPage = [
    vcNode("w.page.manage","管理",256,47,23,29,role:"AXButton"),
    vcNode("w.page.addr","【公司】演示地点",10,45,195,30,role:"AXButton"),
    vcNode("w.page.shop","",1,78,286,450,role:"AXGroup"),
    vcNode("w.page.shop.header.check","演示店，店铺勾选按钮,未选中",9,83,32,32),
    vcNode("w.page.shop.old.check","商品选中按钮,未选中",9,237,32,58),
    vcNode("w.page.shop.old.mark","预计今日 20:00 可售",44,250,45,20),
    vcNode("w.page.shop.old.name","国产富士苹果4粒装 约680g",105,237,140,14),
    vcNode("w.page.shop.old.rec","另一种苹果1.1kg",101,323,135,14),
    vcNode("w.page.shop.sale.check","商品选中按钮,未选中",9,391,32,58),
    vcNode("w.page.shop.sale.name","国产富士苹果4粒装 约680g",106,391,164,12),
    vcNode("w.page.shop.sale.price","￥9.9/袋",106,432,107,17),
    vcNode("w.page.shop.sale.minus","减少, 按钮",217,430,15,15),
    vcNode("w.page.shop.sale.qty","购买数量1",239,430,13,15,role:"AXTextField"),
    vcNode("w.page.shop.sale.plus","增加,按钮",258,430,15,15),
    vcNode("w.page.all","全选按钮，未选中",9,513,40,23),
    vcNode("w.page.sum","合计：￥0",112,515,80,15),
    vcNode("w.page.go","结算按钮",202,510,77,31)]
private let vcArea = try vcCartArea(vcPage,vcW,window:CGRect(x:0,y:0,width:288,height:545))
precondition(vcArea.region.minY == 83 && vcArea.region.maxY == 510 && vcArea.eligibility == nil)
private let rf = CGRect(x:2384.279,y:732.71,width:16.92053973013492,height:16.25)
precondition(vcSameRect(rf,CGRect(x:rf.minX,y:rf.minY,width:16.920539730134806,height:rf.height)))
precondition(!vcSameRect(rf,rf.offsetBy(dx:0.1,dy:0)) && !vcSameRect(nil,rf))
private func word(_ s:String,_ x:Int,_ y:Int,_ width:Int,_ h:Int,_ confidence:Float = 0.8) -> VCWord {
    VCWord(text:s,rect:CGRect(x:x,y:y,width:width,height:h),confidence:confidence)
}
private let exactWord = word("国产富士苹果4粒装 約 680g",105,237,140,14)
private let exactPrice = word("¥9.9/袋",106,281,40,13,0.3)
private let exactQ = word("1",238,281,8,12)
private let vcWords = [exactWord,exactPrice,exactQ]
private let vcRing = VCRing(center:CGPoint(x:19,y:265),diameter:14,selected:false)
private func proofError(_ ws:[VCWord],_ rs:[VCRing],elig:String? = nil) -> Failure? {
    do { _ = try vcLocate(ws,rs,column:vcArea.column,w:vcW,eligibility:elig); return nil }
    catch let e as Failure { return e } catch { fatalError("unexpected") }
}
private let known = try vcLocate(vcWords,[vcRing],column:vcArea.column,w:vcW)
precondition(known.center.y == 265 && !known.selected)  // AX says 391. Ignore it.
precondition(proofError([word("国产富士草果4粒装約680g",105,237,140,14),exactPrice,exactQ],[vcRing])?.code == "visual_cart_name_not_seen")
precondition(proofError(vcWords+[exactWord],[vcRing])?.code == "visual_cart_name_not_unique")
precondition(proofError([exactWord,word("￥9.90/盒",106,281,40,13),exactQ],[vcRing])?.code == "visual_cart_visible_price_unconfirmed")
precondition(proofError([exactWord,word("￥9.90/袋",106,397,40,13),exactQ],[vcRing])?.code == "visual_cart_visible_price_unconfirmed")
precondition(proofError(vcWords,[])?.code == "visual_cart_empty_checkbox_unconfirmed")
precondition(proofError(vcWords,[vcRing,vcRing])?.code == "visual_cart_empty_checkbox_unconfirmed")
precondition(proofError(vcWords+[word("猜你喜欢",100,189,68,14)],[vcRing])?.code == "visual_cart_excluded_area")
precondition(proofError([exactWord,exactPrice],[vcRing])?.code == "visual_cart_visible_quantity_unconfirmed")
private let blocked = [exactWord,exactPrice,word("预计今日",49,249,40,12),word("20:00司",50,261,42,10)]
private let noStock = proofError(blocked,[],elig:"visual_cart_item_not_unique")
precondition(noStock?.code == "visual_cart_not_available" && noStock?.restockTime == "20:00")
precondition(proofError([exactWord,exactPrice,word("预计今日",49,249,40,12),word("20:00",52,393,42,10)],[])?.code == "visual_cart_availability_unconfirmed")
private let removed = vcPage.filter { !($0.row["path"] as! String).hasPrefix("w.page.shop.sale.") }
private let disabledArea = try vcCartArea(removed,vcW,window:CGRect(x:0,y:0,width:288,height:545))
precondition(disabledArea.eligibility == "visual_cart_item_not_unique")
private var bad = vcReq; bad["expected_specs"] = ["2粒装"]
precondition((try? VCCartWant(bad)) == nil)
bad["expected_specs"] = ["约680g"]
precondition((try? VCCartWant(bad)) == nil)
precondition(vcPackSpecs("演示吐司 210g 6片") == ["210g6片"] && vcPackSpecs("酸奶100g*4") == ["100g*4"])
private var wrongF = vcReq; wrongF["expected_footer_cents"] = 500
precondition((try? vcCartArea(vcPage,VCCartWant(wrongF),window:CGRect(x:0,y:0,width:288,height:545))) == nil)
#if canImport(ScreenCaptureKit) && canImport(Vision)
// Construct a raw TOP-down image: a real hollow circle near the top, a filled
// gray disk further down, and a hollow square. This catches mirrored Y reads.
private let syntheticW = 60, syntheticH = 180
private var pix = [UInt8](repeating:255,count:syntheticW*syntheticH*4)
private func segmentDistance(_ x:Double,_ y:Double,_ a:Double,_ b:Double,_ c:Double,_ d:Double) -> Double {
    let vx = c-a, vy = d-b, t = min(1,max(0,((x-a)*vx+(y-b)*vy)/(vx*vx+vy*vy)))
    return hypot(x-a-vx*t,y-b-vy*t)
}
for y in 0..<syntheticH { for x in 0..<syntheticW {
    let rr = hypot(Double(x-12),Double(y-28)), dd = hypot(Double(x-12),Double(y-70))
    let square = max(abs(x-12),abs(y-105))
    if (6.25...7.5).contains(rr) || dd <= 7 || square == 7 {
        for j in 0..<3 { pix[4*(y*syntheticW+x)+j] = 200 }
    }
    let u = Double(x-12), v = Double(y-147), r = 8.0
    if hypot(u,v) <= r && min(segmentDistance(u,v,-0.49*r,-0.02*r,-0.16*r,0.33*r),
                               segmentDistance(u,v,-0.16*r,0.33*r,0.51*r,-0.40*r)) > 1.394 {
        let j = 4*(y*syntheticW+x)
        pix[j] = 10; pix[j+1] = 173; pix[j+2] = 238
    }
} }
private let synth = CGImage(width:syntheticW,height:syntheticH,bitsPerComponent:8,bitsPerPixel:32,bytesPerRow:4*syntheticW,
    space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGBitmapInfo(rawValue:CGImageAlphaInfo.premultipliedLast.rawValue),
    provider:CGDataProvider(data:Data(pix) as CFData)!,decode:nil,shouldInterpolate:false,intent:.defaultIntent)!
private let sig = vcRings(synth,region:CGRect(x:2264,y:299,width:60,height:180),column:CGRect(x:2264,y:299,width:32,height:180))
precondition(sig.count == 2 && abs(sig[0].center.x-2276.5) < 1 && abs(sig[0].center.y-327.5) < 1 && !sig[0].selected)
precondition(abs(sig[1].center.y-446.5) < 1 && sig[1].selected)
#endif
print("Visual Hema cart: exact SKU/unit, stale AX Y, disabled stock overlay/time, duplicate/blank/wrong rows and pixel circle verified")
