import Foundation
import CoreGraphics
import CryptoKit

struct OCRPageGeometry {
    let bounds: CGRect
    let transform: CGAffineTransform
    let width: Int
    let height: Int

    init(page: CGPDFPage) throws {
        let crop = page.getBoxRect(.cropBox)
        let rotated = abs(Int(page.rotationAngle)) % 180 == 90
        let size = rotated ? CGSize(width: crop.height, height: crop.width) : crop.size
        guard size.width.isFinite, size.height.isFinite, size.width > 0, size.height > 0,
              size.width <= 100_000, size.height <= 100_000 else { throw OCRPagePipeline.failure() }
        let scale = min(2.5, 3200 / max(size.width, size.height))
        width = max(1, Int(ceil(size.width * scale)))
        height = max(1, Int(ceil(size.height * scale)))
        let rect = CGRect(origin: .zero, size: size)
        bounds = rect
        transform = page.getDrawingTransform(.cropBox, rect: rect, rotate: 0, preserveAspectRatio: true)
    }
}

/// One key space per operation. Language, contrast choice and OCR policy stay
/// fixed for the entire operation. Only observations and a digest of the exact
/// rendered pixels are eligible for reuse. Nothing is written to a disk cache.
struct OCRPageKey: Hashable {
    let width: Int
    let height: Int
    let fingerprint: SHA256.Digest
}

struct OCRCachedPage {
    let sourcePage: Int
    let result: PageOCRResult
    let contrastRenderer: String?
    var cost: Int {
        result.observations.reduce(512 + (result.fallbackReason?.utf8.count ?? 0)) {
            $0 + 160 + $1.string.utf8.count
        }
    }
}

struct OCRPageRaster {
    let index: Int
    let image: CGImage
    let key: OCRPageKey?
    let preparedAhead: Bool
}

/// The single serial producer owns a separate CGPDFDocument. PDF pages are
/// never used by two threads, and only the consumer calls the recognizer and
/// writes PDF output, preserving order and keeping Vision cancellation unique.
final class OCRPagePipeline: @unchecked Sendable {
    private let queue = DispatchQueue(label: "PDF.OCR.private-raster", qos: .userInitiated)
    private let data: Data
    private let cancellation: NativeCancellation
    // These two fields are accessed only on 'queue'.
    private var document: CGPDFDocument?
    private var pending: Result<OCRPageRaster, Error>?

    init(data: Data, cancellation: NativeCancellation) {
        self.data = data
        self.cancellation = cancellation
    }

    static func failure() -> NSError {
        NSError(domain: "PDF.OCRPipeline", code: 1, userInfo: [
            NSLocalizedDescriptionKey: "Não foi possível preparar a página para o reconhecimento local."
        ])
    }

    private func draw(_ page: CGPDFPage, index: Int, ahead: Bool, cache: Bool) throws -> OCRPageRaster {
        try cancellation.check()
        let geometry = try OCRPageGeometry(page: page)
        let width = geometry.width, height = geometry.height
        let format = CGImageAlphaInfo.premultipliedLast.rawValue | CGBitmapInfo.byteOrder32Big.rawValue
        guard let bitmap = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                     bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                                     bitmapInfo: format) else { throw Self.failure() }
        bitmap.setFillColor(CGColor(gray: 1, alpha: 1))
        bitmap.fill(CGRect(x: 0, y: 0, width: width, height: height))
        bitmap.scaleBy(x: CGFloat(width) / geometry.bounds.width, y: CGFloat(height) / geometry.bounds.height)
        bitmap.concatenate(geometry.transform)
        bitmap.drawPDFPage(page)
        try cancellation.check()
        var key: OCRPageKey?
        if cache, let bytes = bitmap.data {
            var digest = SHA256()
            let raw = UnsafeRawBufferPointer(start: bytes, count: bitmap.bytesPerRow * height)
            digest.update(bufferPointer: raw)
            key = OCRPageKey(width: width, height: height, fingerprint: digest.finalize())
        }
        guard let image = bitmap.makeImage() else { throw Self.failure() }
        try cancellation.check()
        return OCRPageRaster(index: index, image: image, key: key, preparedAhead: ahead)
    }

    func take(_ index: Int, page: CGPDFPage, cache: Bool) throws -> OCRPageRaster {
        try cancellation.check()
        let previous: Result<OCRPageRaster, Error>? = queue.sync {
            defer { pending = nil }
            return pending
        }
        if let previous {
            let raster = try previous.get()
            guard raster.index == index else { throw Self.failure() }
            return raster
        }
        return try draw(page, index: index, ahead: false, cache: cache)
    }

    func prepare(_ index: Int, cache: Bool) {
        queue.async { [self] in
            pending = Result {
                try autoreleasepool {
                    try cancellation.check()
                    if document == nil {
                        guard let provider = CGDataProvider(data: data as CFData),
                              let opened = CGPDFDocument(provider), !opened.isEncrypted else { throw Self.failure() }
                        document = opened
                    }
                    guard let owner = document, let page = owner.page(at: index) else { throw Self.failure() }
                    defer { withExtendedLifetime(owner) {} }
                    return try draw(page, index: index, ahead: true, cache: cache)
                }
            }
        }
    }

    func drain() {
        queue.sync {
            pending = nil
            document = nil
        }
    }
}
