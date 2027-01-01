import AppKit
import CoreImage
import Metal

enum AppleHardware {
    static let metalDevice = MTLCreateSystemDefaultDevice()
    static var graphicsDevice: String { metalDevice?.name ?? "Renderização do sistema" }
    static var processorCount: Int { ProcessInfo.processInfo.activeProcessorCount }
    static var memoryGiB: Int { Int(ProcessInfo.processInfo.physicalMemory / 1_073_741_824) }
    static var summary: String {
        "\(graphicsDevice) · \(PortugueseCount.label(processorCount, "núcleo disponível", "núcleos disponíveis")) · \(memoryGiB) GB de memória"
    }
}

/// A rendering path identifies the requested CIContext, never GPU occupancy.
struct ContrastEvidence: Codable, Sendable {
    let renderer: String
    let reason: String?
}

struct ContrastFrame {
    let image: CGImage
    let evidence: ContrastEvidence
}

/// Core Image schedules these filters on Metal when a compatible GPU is present.
/// Vision/Foundation Models independently choose their supported execution devices.
enum GPUImageProcessor {
    private static let accelerated = AppleHardware.metalDevice.map {
        CIContext(mtlDevice: $0, options: [.cacheIntermediates: false])
    }
    private static let software = CIContext(options: [.useSoftwareRenderer: true, .cacheIntermediates: false])

    /// Reserve headroom for the source, destination and temporary surfaces.
    /// This is a scheduling estimate, not a hard limit or an allocation claim.
    static func gpuEligible(width: Int, height: Int, budget: PerformanceBudget,
                            recommendedBytes: UInt64, allocatedBytes: UInt64) -> Bool {
        guard width > 0, height > 0, budget.memoryPressure != .critical else { return false }
        let (pixels, sizeOverflow) = UInt64(width).multipliedReportingOverflow(by: UInt64(height))
        let (estimated, byteOverflow) = pixels.multipliedReportingOverflow(by: 16)
        guard !sizeOverflow, !byteOverflow, estimated <= budget.memoryBudgetBytes / 2 else { return false }
        guard recommendedBytes != 0 else { return true }
        return allocatedBytes < recommendedBytes && estimated <= (recommendedBytes - allocatedBytes) / 2
    }

    static func enhance(_ image: CGImage, contrast: Double = 1.12) throws -> CGImage {
        try render(image, contrast: contrast).image
    }

    static func render(_ image: CGImage, contrast: Double = 1.12, brightness: Double = 0.01,
                       budget: PerformanceBudget = AdaptivePerformance.current) throws -> ContrastFrame {
        guard brightness.isFinite, (-1...1).contains(brightness) else {
            throw NSError(domain: "PDF.ImageProcessing", code: 4,
                          userInfo: [NSLocalizedDescriptionKey: "O brilho precisa estar entre −1 e 1."])
        }
        guard contrast.isFinite, (0...4).contains(contrast) else {
            throw NSError(domain: "PDF.ImageProcessing", code: 3,
                          userInfo: [NSLocalizedDescriptionKey: "O contraste precisa estar entre 0 e 4."])
        }
        let input = CIImage(cgImage: image)
        guard let filter = CIFilter(name: "CIColorControls") else {
            throw NSError(domain: "PDF.ImageProcessing", code: 1,
                          userInfo: [NSLocalizedDescriptionKey: "Filtro de imagem indisponível."])
        }
        filter.setValue(input, forKey: kCIInputImageKey)
        filter.setValue(contrast, forKey: kCIInputContrastKey)
        filter.setValue(0.0, forKey: kCIInputSaturationKey)
        filter.setValue(brightness, forKey: kCIInputBrightnessKey)
        // OCR receives a defined interleaved 8-bit RGB image rather than a
        // context-dependent floating-point or extended-range output format.
        guard let result = filter.outputImage, let outputSpace = CGColorSpace(name: CGColorSpace.sRGB) else {
            throw NSError(domain: "PDF.ImageProcessing", code: 2,
                          userInfo: [NSLocalizedDescriptionKey: "Não foi possível preparar a digitalização."])
        }
        func draw(_ context: CIContext) -> CGImage? {
            context.createCGImage(result, from: input.extent, format: .RGBA8, colorSpace: outputSpace)
        }
        var reason = "Dispositivo Metal indisponível."
        if let device = AppleHardware.metalDevice {
            let room = gpuEligible(width: image.width, height: image.height, budget: budget,
                                   recommendedBytes: device.recommendedMaxWorkingSetSize,
                                   allocatedBytes: UInt64(max(0, device.currentAllocatedSize)))
            if room, let context = accelerated {
                if let rendered = draw(context) {
                    return ContrastFrame(image: rendered, evidence: ContrastEvidence(renderer: "metal", reason: nil))
                }
                reason = "O contexto Metal não retornou a imagem."
            } else {
                reason = "O orçamento de memória para a imagem ou o limite recomendado pelo Metal foi atingido."
            }
        }
        // Keep the same color space, dimensions, filter and pixel format.
        guard let rendered = draw(software) else {
            throw NSError(domain: "PDF.ImageProcessing", code: 2,
                          userInfo: [NSLocalizedDescriptionKey: "Não foi possível melhorar a digitalização."])
        }
        return ContrastFrame(image: rendered, evidence: ContrastEvidence(renderer: "cpu", reason: reason))
    }

    static func verifyFallback() throws {
        let normal = PerformanceBudget.make(mode: "balanced", processors: 10, memory: 24 * 1_073_741_824,
                                            lowPower: false, thermalLevel: 0, pressure: .normal)
        let critical = PerformanceBudget.make(mode: "balanced", processors: 10, memory: 24 * 1_073_741_824,
                                              lowPower: false, thermalLevel: 0, pressure: .critical)
        guard gpuEligible(width: 1024, height: 1024, budget: normal, recommendedBytes: 64 * 1_048_576, allocatedBytes: 0),
              !gpuEligible(width: .max, height: .max, budget: normal, recommendedBytes: .max, allocatedBytes: 0),
              !gpuEligible(width: 1024, height: 1024, budget: normal, recommendedBytes: 64 * 1_048_576, allocatedBytes: 62 * 1_048_576),
              !gpuEligible(width: 32, height: 32, budget: critical, recommendedBytes: 0, allocatedBytes: 0),
              let colorSpace = CGColorSpace(name: CGColorSpace.sRGB),
              let context = CGContext(data: nil, width: 32, height: 32, bitsPerComponent: 8, bytesPerRow: 32 * 4,
                                      space: colorSpace, bitmapInfo: CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue) else {
            throw SemanticEvidence.failure("Falha na verificação da política de memória gráfica.")
        }
        let rect = CGRect(x: 0, y: 0, width: 32, height: 32)
        context.setFillColor(red: 0.72, green: 0.28, blue: 0.18, alpha: 1)
        context.fill(rect)
        guard let image = context.makeImage() else { throw SemanticEvidence.failure("A imagem de teste ficou vazia.") }
        let output = try render(image, budget: critical)
        guard output.evidence.renderer == "cpu", output.evidence.reason != nil,
              output.image.width == image.width, output.image.height == image.height,
              output.image.bitsPerPixel == 32, output.image.bitsPerComponent == 8 else {
            throw SemanticEvidence.failure("A rota alternativa de contraste mudou o formato de saída.")
        }
        context.clear(rect)
        context.draw(output.image, in: rect)
        guard let bytes = context.data?.assumingMemoryBound(to: UInt8.self),
              bytes[3] == 255, bytes[0] > 5, bytes[0] < 250, abs(Int(bytes[0]) - Int(bytes[1])) <= 2,
              abs(Int(bytes[1]) - Int(bytes[2])) <= 2 else {
            throw SemanticEvidence.failure("A rota alternativa de contraste não gerou a imagem esperada.")
        }
    }
}
