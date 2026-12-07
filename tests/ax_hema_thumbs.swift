// Append to ax.swift with -D SHOPPING_HAND_TEST. Synthetic public merchandise;
// no live AX lookup, pixels, app launch, network, permission prompt or event.
private let shE = AXUIElementCreateSystemWide()
private let win = CGRect(x:1465,y:637,width:288,height:815)
private let names = ["演示 奶盐味苏打饼干 680g","演示 奇亚籽三色藜麦苏打饼干 228g",
                     "演示 黑芝麻苏打饼干 350g","演示 牛乳苏打饼干 250g"]
private func sn(_ p:String,_ role:String,_ title:String,_ x:CGFloat,_ y:CGFloat,_ w:CGFloat,_ h:CGFloat)->Item {
    Item(element:shE,row:["path":p,"role":role,"desc":title,"box":[Double(win.minX+x),Double(win.minY+y),Double(w),Double(h)]])
}
private let hdr = [sn("w.page.list","AXGroup","",1,175,286,633),
                   sn("w.page.q","AXTextField","苏打饼干",35,40,138,23),
                   sn("w.page.sort","AXButton","销量",156,92,25,16)]
private func sc(_ j:Int,_ label:String?=nil)->[Item] {
    let scope="w.page.list."+String(j), x:CGFloat=j%2==0 ? 9.25:147.75, y=187.75+CGFloat(j/2)*220
    return [sn(scope,"AXGroup","",x,y,131.5,216.9),
        sn(scope+".badge","AXStaticText","独立包装",x+32,y+113,50,12),
        sn(scope+".title","AXGenericElement","\u{fffc} "+(label ?? names[j]),x+7,y+138.5,117.67,24.6),
        sn(scope+".p","AXStaticText","￥9.9每袋",x+6,y+190,45,15),
        sn(scope+".b","AXButton","购物车,0",x+100,y+185,22,22)]
}
private let shelf = hdr + sc(0) + sc(1) + sc(2) + sc(3)
private func make(_ ns:[String],on rows:[Item]=shelf,q:String="苏打饼干") throws ->ShelfPlan {
    try shelfPlan(rows,ShelfRequest(["query":q,"products":ns]),window:win)
}
private func code(_ ns:[String],on rows:[Item]=shelf,q:String="苏打饼干")->String? {
    do {_=try make(ns,on:rows,q:q); return nil} catch let e as Failure {return e.code} catch {fatalError("unexpected")}
}
private let plan = try make([names[2],names[0],names[1]])
precondition(plan.tiles.map{shPath($0.card.name)} == ["w.page.list.2.title","w.page.list.0.title","w.page.list.1.title"])
for t in plan.tiles {
    precondition(t.card.box.contains(t.picture) && t.card.box.contains(t.source))
    precondition(t.picture.maxY<t.caption.minY && t.picture.width>120)
    precondition(!t.source.intersects(vcBox(t.card.price)!) && !t.source.intersects(vcBox(t.card.add)!))
    precondition(t.bareGrid.map(shPath) == "w.page.list")
}
precondition(code([names[0]])==nil && code([names[0],names[1]])==nil)
precondition(code([])=="shelf_invalid_request" && code(names)=="shelf_invalid_request")
precondition(code([names[0],names[0]])=="shelf_invalid_request")
precondition(code([names[0]],q:"饼干")=="shelf_query_unconfirmed" && code(["错误商品"])=="shelf_product_unconfirmed")
precondition(code([names[0]],on:hdr+sc(0)+sc(1,names[0]))=="shelf_product_unconfirmed")
precondition(code([names[0]],on:hdr+sc(0))=="shelf_grid_unconfirmed")
precondition(code([names[0]],on:shelf.filter{shPath($0) != "w.page.list.0.p"})=="shelf_product_unconfirmed")
precondition(code([names[0]],on:shelf+[sn("w.dialog","AXSheet","",10,20,208,246)])=="shelf_page_unconfirmed")
precondition(code([names[0]],on:shelf+[sn("w.bubble","AXStaticText","收货地址",27,231,35,12)])=="shelf_obscured")
private let displaced=shelf.filter{shPath($0) != "w.page.list.0.title"} +
    [sn("w.page.list.0.title","AXGenericElement",names[0],15,217,118,25)]
precondition(code([names[0]],on:displaced)=="shelf_picture_unbound")
private let explicit=sn("w.page.list.0.photo","AXImage","商品图片",12,190,125,125)
private let realImagePlan = try make([names[0]],on:hdr+sc(0)+[explicit])
precondition(realImagePlan.tiles[0].picture == vcBox(explicit)!)
precondition(realImagePlan.tiles[0].bareGrid == nil)
private func allows(_ hit:String,_ t:ShelfTile)->Bool {
    shelfPhotoHit(hit,card:shPath(t.card.owner),bareGrid:t.bareGrid.map(shPath),owned:{inScope($1,$0)},same:==)
}
private let g=plan.tiles[1], ax=realImagePlan.tiles[0]
precondition(allows("w.page.list",g) && allows("w.page.list.0.badge",g))
precondition(!allows("w.page.list.1",g) && !allows("w.page.list.overlay",g) && !allows("w.page",g))
precondition(!allows("w.page.list",ax) && allows("w.page.list.0.photo",ax))
precondition(code([names[0]],on:shelf+[explicit,sn("w.page.list.0.pic2","AXImage","",13,191,123,123)])=="shelf_picture_unbound")
private func sw(_ s:String,_ y:CGFloat)->VCWord { VCWord(text:s,rect:CGRect(x:0,y:y,width:100,height:13),confidence:0.84) }
private func verified(_ texts:[String],_ idx:Int,_ others:[String]=[])->Bool {
    shelfCaptionOK(texts.enumerated().map{sw($0.element,CGFloat($0.offset)*14)},name:names[idx],
        rivals:others.isEmpty ? names.enumerated().filter{$0.offset != idx}.map(\.element) : others,query:"苏打饼干")
}
precondition(verified(["演示 奶盐缽苏打饼干","680g"],0))
precondition(verified(["演示 奇亚籽三色酸","麦苏打","干228g"],1))
precondition(!verified(["演示 奶盐缽苏打饼干","228g"],0) && !verified(["680g"],0))
precondition(!verified(["演示 苏打饼干 680g"],0) && !verified([names[1]],0))
precondition(!verified(["演示 奶盐苏打饼干 680g"],0,["演示 奶盐苏打饼干 680g",names[1]]))
#if canImport(ScreenCaptureKit) && canImport(Vision)
private func tile(_ n:Int,_ solid:Bool=false)->CGImage {
    let c=shelfRaster(n,n)!
    c.setFillColor(gray:1,alpha:1); c.fill(CGRect(x:0,y:0,width:n,height:n))
    if !solid {
        for j in 0..<16 {for k in 0..<16 {
            c.setFillColor(red:CGFloat(k%7)/7,green:CGFloat(j%5)/5,blue:CGFloat((j+k)%8)/8,alpha:1)
            c.fill(CGRect(x:k*n/16,y:j*n/16,width:n/16,height:n/16))
        }}
    }
    return c.makeImage()!
}
private let t1=tile(128), t2=tile(96)
precondition(shelfSignature(tile(128,true))==nil)
private let sig=shelfSignature(t1)!
precondition(shelfSimilar(sig,sig) && !shelfSimilar(sig,sig.map{255-$0}))
private let sheet=try shelfSheet([t2,t1],products:[names[1],names[0]])
private let jpeg=Data(base64Encoded:sheet["jpeg_b64"] as! String)!
private let decoded=NSBitmapImageRep(data:jpeg)!
precondition(Array(jpeg.prefix(2)) == [255,216] && decoded.pixelsWide==256 && decoded.pixelsHigh==148)
precondition(sheet["tile_count"] as? Int == 2 && sheet["products"] as? [String] == [names[1],names[0]])
// A 96px source stays 96px, centered in its 128px square. Top-left padding
// therefore survives JPEG with white pixels even next to the darker second tile.
private let padding=decoded.colorAt(x:4,y:30)!.usingColorSpace(.deviceRGB)!
precondition(padding.redComponent > 0.94 && padding.blueComponent > 0.94)
#endif
print("Hema shelf: request order, card-owned native/grid crops, SKU OCR, blank/ambiguous/privacy rejection and JPEG geometry verified")
