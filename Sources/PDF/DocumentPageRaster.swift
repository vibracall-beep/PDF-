import Foundation
import CoreGraphics

/// Render one displayed CropBox. Geometry stays in PDF points until the
/// final scale so that rotation never changes the scale or adds a border.
enum DocumentPageRaster {
    enum Failure: Error { case page, geometry, bitmap }

    static func image(document: CGPDFDocument, page number: Int,
                      scaleLimit: CGFloat, longestSide: CGFloat) throws -> CGImage {
        defer { withExtendedLifetime(document) {} }
        guard number > 0, number <= document.numberOfPages,
              let page = document.page(at: number) else { throw Failure.page }
        let crop = page.getBoxRect(.cropBox).standardized.intersection(page.getBoxRect(.mediaBox).standardized)
        guard crop.minX.isFinite, crop.minY.isFinite, crop.maxX.isFinite, crop.maxY.isFinite,
              crop.width >= 1, crop.height >= 1, max(crop.width,crop.height) <= 100_000,
              page.rotationAngle % 90 == 0, scaleLimit.isFinite, (1...4).contains(scaleLimit),
              longestSide.isFinite, (1...3840).contains(longestSide) else { throw Failure.geometry }
        let landscape = page.rotationAngle % 180 != 0
        let display = landscape ? CGSize(width:crop.height,height:crop.width) : crop.size
        let factor = min(scaleLimit, longestSide / max(display.width,display.height))
        let w = Int((display.width * factor).rounded()), h = Int((display.height * factor).rounded())
        let format = CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue
        guard w > 0, h > 0, let bitmap = CGContext(data:nil,width:w,height:h,bitsPerComponent:8,
            bytesPerRow:w*4,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:format) else { throw Failure.bitmap }
        bitmap.setFillColor(CGColor(gray:1,alpha:1))
        bitmap.fill(CGRect(x:0,y:0,width:w,height:h))
        bitmap.scaleBy(x:CGFloat(w)/display.width,y:CGFloat(h)/display.height)
        let target = CGRect(origin:.zero,size:display)
        bitmap.clip(to:target)
        bitmap.concatenate(page.getDrawingTransform(.cropBox,rect:target,rotate:0,preserveAspectRatio:true))
        try Task.checkCancellation()
        bitmap.drawPDFPage(page)
        bitmap.flush()
        try Task.checkCancellation()
        guard let result = bitmap.makeImage() else { throw Failure.bitmap }
        return result
    }
}
