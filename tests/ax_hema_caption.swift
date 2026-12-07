// Synthetic button artwork in memory. No desktop, account, or actual checkout.
let captionDisplay = CGRect(x:-1440,y:80,width:1440,height:900)
let captionWindow = CGRect(x:-1000,y:140,width:500,height:650)
let captionButton = CGRect(x:-916,y:570,width:212,height:38)
precondition(hemaCaptionCrop(button:captionButton,window:captionWindow,display:captionDisplay) ==
             CGRect(x:524,y:490,width:212,height:38))
precondition(hemaCaptionCrop(button:captionWindow,window:captionWindow,display:captionDisplay) == nil)
precondition(hemaCaptionCrop(button:captionButton.offsetBy(dx:1000,dy:0),window:captionWindow,display:captionDisplay) == nil)
#if canImport(ScreenCaptureKit) && canImport(Vision)
func syntheticHemaButton(_ word: String) -> CGImage {
    let w = 540, h = 100
    let ctx = CGContext(data:nil,width:w,height:h,bitsPerComponent:8,bytesPerRow:w*4,
                        space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.setFillColor(red:0.03,green:0.23,blue:0.68,alpha:1)
    ctx.fill(CGRect(x:0,y:0,width:w,height:h))
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(cgContext:ctx,flipped:false)
    let s = word as NSString
    let font = NSFont(name:"PingFangSC-Semibold",size:44) ?? .systemFont(ofSize:44)
    let attrs: [NSAttributedString.Key:Any] = [.font:font,.foregroundColor:NSColor.white]
    let size = s.size(withAttributes:attrs)
    s.draw(at:CGPoint(x:(CGFloat(w)-size.width)/2,y:(CGFloat(h)-size.height)/2),withAttributes:attrs)
    NSGraphicsContext.restoreGraphicsState()
    return ctx.makeImage()!
}
for label in ["确认付款","确认支付","极速付款"] {
    precondition(hemaReadPayCaption(syntheticHemaButton(label)) == label, "positive caption fixture failed")
}
for label in ["取消付款","支付金额37.30元","免密设置","开通极速付款","无需密码，极速完成付款",""] {
    precondition(hemaReadPayCaption(syntheticHemaButton(label)) == nil, "non-action caption accepted")
}
print("Hema button-only crop and on-device OCR: synthetic confirm/cancel/amount/settings/empty tests passed")
#endif
