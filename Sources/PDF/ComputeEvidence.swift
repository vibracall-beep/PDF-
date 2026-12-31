import Foundation
import CoreImage
import CoreML
import Metal

/// Measurements are separate from PDF operation latency. No percentage of
/// Neural Engine utilization is inferred from availability or elapsed time.
struct ComputeEvidence: Codable, Sendable {
    let gpuMilliseconds: [Double]
    let unavailableReason: String?
    let neuralEngineAvailable: Bool
    let predictionMilliseconds: [Double]
    let neuralEngineUtilizationMeasured: Bool
    let input: String
    var gpuDescription: String {
        guard !gpuMilliseconds.isEmpty else { return unavailableReason ?? "Sem medição Metal." }
        return String(format: "Tempo da GPU no filtro de contraste de 1.024 × 1.024 pixels, média de %.3f ms.", gpuMilliseconds.reduce(0,+) / Double(gpuMilliseconds.count))
    }
    var modelDescription: String {
        let average = predictionMilliseconds.reduce(0,+) / Double(max(1, predictionMilliseconds.count))
        let speed = String(format: "Modelo temático local, média de %.3f ms por consulta. ", average)
        let device = neuralEngineAvailable ? "Neural Engine disponível." : "Neural Engine indisponível."
        return speed + device + " O tempo da consulta inclui a preparação do texto. A ocupação física do Neural Engine não foi medida."
    }

    static func run(repetitions: Int, check: () throws -> Void) throws -> ComputeEvidence {
        let ane = MLComputeDevice.allComputeDevices.contains { device in
            if case .neuralEngine(_) = device { return true }
            return false
        }
        var predictions: [Double] = []
        let classifier = try DocumentTopicModel.installed.get()
        for i in 0...repetitions {
            try check()
            let start = ProcessInfo.processInfo.systemUptime
            let result = try classifier.predict("Ativo circulante e passivo no balanço patrimonial")
            let elapsed = (ProcessInfo.processInfo.systemUptime - start) * 1_000
            guard result?.title == "Balanço", elapsed.isFinite, elapsed >= 0 else {
                throw SemanticEvidence.failure("Falha de inferência no benchmark local.")
            }
            if i > 0 { predictions.append(elapsed) }
        }
        var samples: [Double] = []
        var reason: String?
        if let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue(),
           let space = CGColorSpace(name: CGColorSpace.sRGB) {
            let size = 1024
            let descriptor = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .rgba8Unorm, width: size, height: size, mipmapped: false)
            descriptor.usage = [.shaderRead, .shaderWrite, .renderTarget]
            descriptor.storageMode = .shared
            let context = CIContext(mtlDevice: device, options: [.cacheIntermediates: false])
            let bounds = CGRect(x: 0, y: 0, width: CGFloat(size), height: CGFloat(size))
            if let texture = device.makeTexture(descriptor: descriptor) {
                for i in 0...repetitions {
                    try check()
                    guard let command = queue.makeCommandBuffer() else {
                        reason = "Fila de execução Metal indisponível."
                        break
                    }
                    let color = CIColor(red: 0.72, green: 0.28 + CGFloat(i) * 0.01, blue: 0.18, alpha: 1)
                    let input = CIImage(color: color).cropped(to: bounds)
                    let transformed = input.applyingFilter("CIColorControls", parameters: [
                        kCIInputContrastKey: 1.12, kCIInputSaturationKey: 0.0
                    ])
                    context.render(transformed, to: texture, commandBuffer: command, bounds: bounds, colorSpace: space)
                    command.commit()
                    command.waitUntilCompleted()
                    guard command.status == .completed else {
                        throw SemanticEvidence.failure("O comando Metal não terminou corretamente.")
                    }
                    var rgba = [UInt8](repeating: 0, count: 4)
                    rgba.withUnsafeMutableBytes { buffer in
                        if let ptr = buffer.baseAddress {
                            texture.getBytes(ptr, bytesPerRow: 4, from: MTLRegionMake2D(512, 512, 1, 1), mipmapLevel: 0)
                        }
                    }
                    guard rgba[3] == 255, rgba[0] > 5, rgba[0] < 250,
                          abs(Int(rgba[0])-Int(rgba[1])) <= 2, abs(Int(rgba[1])-Int(rgba[2])) <= 2 else {
                        throw SemanticEvidence.failure("O filtro Metal não produziu o tom de cinza esperado.")
                    }
                    let duration = (command.gpuEndTime - command.gpuStartTime) * 1_000
                    guard command.gpuStartTime > 0, duration.isFinite, duration > 0 else {
                        reason = "O dispositivo não forneceu os tempos de execução da GPU."
                        break
                    }
                    if i > 0 { samples.append(duration) }
                }
            } else { reason = "Não foi possível reservar a textura de medição." }
        } else { reason = "Medição indisponível neste dispositivo Metal." }
        return ComputeEvidence(gpuMilliseconds: reason == nil ? samples : [], unavailableReason: reason,
            neuralEngineAvailable: ane, predictionMilliseconds: predictions, neuralEngineUtilizationMeasured: false,
            input: "CIColorControls 1024x1024 RGBA8 + DocumentTopic v1, uma execução prévia para aquecimento.")
    }
}
