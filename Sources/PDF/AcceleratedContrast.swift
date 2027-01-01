import Accelerate
import CoreGraphics
import Foundation

/// A luminance sample fits in 256 KiB even for large scans. The full-resolution
/// source is retained by the renderer and remains the visible output.
struct OCRContrastProfile: Codable, Equatable, Sendable {
    let blackPoint: Int
    let whitePoint: Int
    let gain: Double
    let offset: Double

    static func sample(_ image: CGImage) throws -> OCRContrastProfile {
        guard image.width > 0, image.height > 0 else { throw failure() }
        let scale = min(1.0, 512.0 / Double(max(image.width, image.height)))
        let width = max(1, Int((Double(image.width) * scale).rounded()))
        let height = max(1, Int((Double(image.height) * scale).rounded()))
        guard let surface = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                      bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
                                      bitmapInfo: CGImageAlphaInfo.none.rawValue), let bytes = surface.data else {
            throw failure()
        }
        let area = CGRect(x: 0, y: 0, width: width, height: height)
        surface.setFillColor(gray: 1, alpha: 1)
        surface.fill(area)
        surface.interpolationQuality = .medium
        surface.draw(image, in: area)
        var pixels = vImage_Buffer(data: bytes, height: vImagePixelCount(height),
                                   width: vImagePixelCount(width), rowBytes: surface.bytesPerRow)
        var counts = [vImagePixelCount](repeating: 0, count: 256)
        let status = withExtendedLifetime(surface) {
            vImageHistogramCalculation_Planar8(&pixels, &counts, vImage_Flags(kvImageNoFlags))
        }
        let total = width * height
        guard status == kvImageNoError, counts.reduce(0, +) == vImagePixelCount(total) else { throw failure() }
        func percentile(_ rank: Int) -> Int {
            var accumulated = 0
            for index in counts.indices {
                accumulated += Int(counts[index])
                if accumulated >= rank { return index }
            }
            return 255
        }
        let tail = max(1, total / 200)
        return profile(low: percentile(tail), high: percentile(total - tail + 1))
    }

    static func profile(low: Int, high: Int) -> OCRContrastProfile {
        let range = high - low
        // Flat pages should stay flat. Strong originals need no extra boost.
        // Bound the increase to limit noise and highlight clipping.
        let strength = range < 12 ? 1.0 : min(1.65, max(1.0, 188.0 / Double(range)))
        let lift = range < 12 ? 0.0 : min(0.09, max(0.0, Double(220 - high) / 800.0))
        return OCRContrastProfile(blackPoint: low, whitePoint: high, gain: strength, offset: lift)
    }

    private static func failure() -> NSError {
        NSError(domain: "PDF.Accelerate", code: 1, userInfo: [
            NSLocalizedDescriptionKey: "O Accelerate não conseguiu medir a distribuição de luminosidade desta página."
        ])
    }

    static func audit() throws {
        guard let context = CGContext(data: nil, width: 80, height: 40, bitsPerComponent: 8,
                                      bytesPerRow: 80, space: CGColorSpaceCreateDeviceGray(),
                                      bitmapInfo: CGImageAlphaInfo.none.rawValue) else { throw failure() }
        context.setFillColor(gray: 0.75, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: 80, height: 40))
        guard let flat = context.makeImage() else { throw failure() }
        context.setFillColor(gray: 0.5, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: 40, height: 40))
        guard let twoTones = context.makeImage() else { throw failure() }
        let equal = try sample(flat), faded = try sample(twoTones)
        guard equal.blackPoint == equal.whitePoint, equal.gain == 1, equal.offset == 0,
              faded.blackPoint < faded.whitePoint, faded.gain > 1, faded.gain <= 1.65,
              profile(low: 0, high: 255).gain == 1 else { throw failure() }
    }
}

/// Times the histogram and parameter selection separately from the fixed
/// contrast benchmark. No source pixels, text or file paths enter this report.
struct ContrastSamplingEvidence: Codable, Sendable {
    let algorithm: String
    let profile: OCRContrastProfile
    let milliseconds: [Double]

    static func measure(_ image: CGImage, repetitions: Int,
                        cancellation: NativeCancellation) throws -> ContrastSamplingEvidence {
        let reference = try OCRContrastProfile.sample(image)
        var elapsed: [Double] = []
        for _ in 0..<repetitions {
            try cancellation.check()
            let start = DispatchTime.now().uptimeNanoseconds
            let profile = try OCRContrastProfile.sample(image)
            let duration = Double(DispatchTime.now().uptimeNanoseconds - start) / 1_000_000
            guard duration.isFinite, duration >= 0, reference == profile else {
                throw SemanticEvidence.failure("As medidas de luminância não foram reproduzíveis neste Mac.")
            }
            elapsed.append(duration)
        }
        return ContrastSamplingEvidence(algorithm: "vImage-gray8-512-p005-p995-v1",
                                        profile: reference, milliseconds: elapsed)
    }
}
