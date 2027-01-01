import AppKit
import PDFKit
import CryptoKit

@MainActor enum PageAccelerationAudit {
    static func run() throws {
        let regular = PerformanceBudget.make(mode: "balanced", processors: 10, memory: 24 * 1_073_741_824,
                                              lowPower: false, thermalLevel: 0, pressure: .normal)
        let critical = PerformanceBudget.make(mode: "throughput", processors: 16, memory: 64 * 1_073_741_824,
                                               lowPower: false, thermalLevel: 0, pressure: .critical)
        let fixture = try sample()
        try ReaderThumbnailStore.audit(fixture, budget: regular, critical: critical)
        try OCRContrastProfile.audit()
        try pipeline(fixture, regular: regular, critical: critical)
        try stream()
        try adaptivePreset()
        try StabilityAudit.verifyShortRun()
    }

    private static func adaptivePreset() throws {
        var options = ToolStyleOptions()
        options.recompressImages = true
        let previous = try JSONEncoder().encode(options)
        let legacy = try JSONDecoder().decode(ToolStyleOptions.self, from: previous)
        try legacy.validate(toolID: "compress")
        guard legacy.adaptiveCompression == nil else { throw ToolPresetError.invalid }
        options.adaptiveCompression = true
        let restored = try JSONDecoder().decode(ToolStyleOptions.self, from: JSONEncoder().encode(options))
        try restored.validate(toolID: "compress")
        guard restored == options else { throw ToolPresetError.invalid }
        options.recompressImages = false
        do {
            try options.validate(toolID: "compress")
            throw SemanticEvidence.failure("O perfil adaptativo precisa da redução de imagens ativa.")
        } catch ToolPresetError.invalid { }
    }

    private static func sample() throws -> Data {
        var media = CGRect(x: 0, y: 0, width: 200, height: 124)
        let buffer = NSMutableData()
        guard let sink = CGDataConsumer(data: buffer as CFMutableData),
              let context = CGContext(consumer: sink, mediaBox: &media, nil) else { throw RecoveryError.invalidRecord }
        for x in [18, 84, 18, 18, 18] {
            context.beginPDFPage(nil)
            context.setFillColor(gray: 0.35, alpha: 1)
            context.fill(CGRect(x: x, y: 15, width: 60, height: 82))
            context.endPDFPage()
        }
        context.closePDF()
        return buffer as Data
    }

    private static func pipeline(_ input: Data, regular: PerformanceBudget, critical: PerformanceBudget) throws {
        var calls = 0, scheduled = 0
        // A deterministic recognizer fixture tests orchestration only. The
        // separate product test invokes the real Apple or Tesseract engine.
        let output = try SearchablePDFRenderer.create(data: input, enhanceContrast: true, adaptiveContrast: true,
                                                      cancellation: NativeCancellation(), progress: { _, _ in },
                                                      policy: {
            scheduled += 1
            return scheduled == 4 ? critical : regular
        }) { _ in
            calls += 1
            let value = VisionTextObservation(string: "AMOSTRA", boundingBox: CGRect(x: 0.1, y: 0.1, width: 0.6, height: 0.2), confidence: 1)
            return PageOCRResult(observations: [value], backend: "synthetic-audit", fallbackReason: nil)
        }
        guard output.pages.count == 5, calls == 4, scheduled == 5, output.pages[2].reusedFrom == 1,
              output.pages.map(\.page) == [1, 2, 3, 4, 5],
              output.pages.compactMap(\.preparedAhead) == [false, true, true, true, false],
              output.pages.compactMap(\.reusedFrom) == [1],
              output.pages.allSatisfy({ ["cpu", "metal"].contains($0.contrastRenderer ?? "") }),
              let parsed = PDFDocument(data: output.data), parsed.pageCount == 5 else {
            throw SemanticEvidence.failure("A preparação antecipada ou a reutilização de páginas não preservou o documento.")
        }
        for index in 0..<5 {
            guard parsed.page(at: index)?.string?.contains("AMOSTRA") == true else { throw RecoveryError.invalidRecord }
        }
        let cancelled = NativeCancellation()
        do {
            _ = try SearchablePDFRenderer.create(data: input, enhanceContrast: false, cancellation: cancelled,
                                                  progress: { _, _ in }, policy: { regular }) { _ in
                cancelled.cancel()
                return PageOCRResult(observations: [], backend: "synthetic-audit", fallbackReason: nil)
            }
            throw SemanticEvidence.failure("O teste de cancelamento devolveu um PDF parcial.")
        } catch is CancellationError { }
        print("Synthetic OCR pipeline passed for exact raster reuse, changed pages, cancellation and pressure recovery.")
    }

    private static func stream() throws {
        let files = FileManager.default
        let folder = files.temporaryDirectory.appendingPathComponent("PDF-stream-check-" + UUID().uuidString)
        try files.createDirectory(at: folder, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? files.removeItem(at: folder) }
        let source = folder.appendingPathComponent("input")
        let target = folder.appendingPathComponent("copy")
        let link = folder.appendingPathComponent("alias")
        let data = Data(repeating: 0x57, count: BenchmarkSource.blockBytes + 29)
        try NativeOutput.write(data, to: source)
        let identity = try BenchmarkSource.read(source, copyTo: target, cancellation: NativeCancellation())
        let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        guard identity.bytes == data.count, identity.fingerprint == digest, try Data(contentsOf: target) == data else {
            throw RecoveryError.invalidRecord
        }
        try files.createSymbolicLink(at: link, withDestinationURL: source)
        guard (try? BenchmarkSource.read(link, cancellation: NativeCancellation())) == nil,
              (try? BenchmarkSource.read(source, copyTo: target, cancellation: NativeCancellation())) == nil,
              try Data(contentsOf: target) == data else { throw RecoveryError.invalidRecord }
        let pages = folder.appendingPathComponent("fixture.pdf")
        try MacBenchmark.fixture(pages: 3, to: pages)
        guard let document = PDFDocument(url: pages),
              try BenchmarkSource.walk(document, search: true, cancellation: NativeCancellation()) == 3,
              try BenchmarkSource.walk(document, search: false, cancellation: NativeCancellation()) > 0 else {
            throw RecoveryError.invalidRecord
        }
    }
}
