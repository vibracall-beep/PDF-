import CoreGraphics
import Foundation

@main enum CheckDocumentPageRaster {
    static func sample(_ degrees:Int) -> Data {
        let drawing = "0 0 0 rg 60 150 80 60 re f\n"
        let objects = [
            "<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 220 320] /CropBox [20 30 180 270] /Rotate \(degrees) /Resources << >> /Contents 4 0 R >>",
            "<< /Length \(drawing.utf8.count) >>\nstream\n\(drawing)endstream"
        ]
        var raw = "%PDF-1.7\n", xref = "xref\n0 5\n0000000000 65535 f \n"
        for (i,body) in objects.enumerated() {
            xref += String(format:"%010d 00000 n \n",raw.utf8.count)
            raw += "\(i+1) 0 obj\n\(body)\nendobj\n"
        }
        let offset = raw.utf8.count
        raw += xref + "trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n\(offset)\n%%EOF\n"
        return Data(raw.utf8)
    }
    static func main() throws {
        var failures = 0
        for angle in [0,90,180,270] {
            let bytes = sample(angle)
            guard let provider = CGDataProvider(data:bytes as CFData), let doc = CGPDFDocument(provider) else {
                throw DocumentPageRaster.Failure.page
            }
            defer { withExtendedLifetime((doc,provider,bytes)) {} }
            let image = try DocumentPageRaster.image(document:doc,page:1,scaleLimit:4,longestSide:2400)
            guard let storage = image.dataProvider?.data, let pixels = CFDataGetBytePtr(storage),
                  image.bitsPerPixel == 32, CFDataGetLength(storage) >= image.bytesPerRow * image.height else {
                throw DocumentPageRaster.Failure.bitmap
            }
            defer { withExtendedLifetime((image,storage)) {} }
            let expected = [0:[160,240,480,480],90:[480,160,720,480],180:[160,480,480,720],270:[240,160,480,480]][angle]!
            var x0 = image.width, y0 = image.height, x1 = 0, y1 = 0, count = 0
            for y in 0..<image.height {
                for x in 0..<image.width {
                    let index = image.bytesPerRow*y+x*4
                    if pixels[index] < 20 && pixels[index+1] < 20 && pixels[index+2] < 20 {
                        count += 1
                        x0 = min(x,x0); y0 = min(y,y0)
                        x1 = max(x+1,x1); y1 = max(y+1,y1)
                    }
                }
            }
            let observed = [x0,y0,x1,y1]
            print("PDF sample, angle",angle,"dimensions",image.width,image.height,"ink",count,"bounds",observed,"expected",expected)
            if observed != expected || count != 320*240 || image.width != (angle % 180 == 0 ? 640 : 960) || image.height != (angle % 180 == 0 ? 960 : 640) {
                failures += 1
            }
        }
        if failures != 0 { exit(1) }
    }
}
