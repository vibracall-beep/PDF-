import AppKit
import PDFKit
import Darwin

/// Synthetic data only. The single page in the size probe has its visible
/// content *after* 5 GiB. Its private zero-filled streams occupy sparse
/// extents where the volume permits it. This does not model 5 GiB of images.
@MainActor enum LargePDFAudit {
    private static func require(_ valid: Bool, _ detail: String) throws {
        guard valid else { throw NSError(domain: "PDF.LargeAudit", code: 1, userInfo: [NSLocalizedDescriptionKey: detail]) }
    }

    private static func makeSparse(_ destination: URL) throws {
        let fd = Darwin.open(destination.path, O_CREAT | O_WRONLY | O_CLOEXEC | O_EXCL | O_NOFOLLOW, mode_t(0o600))
        guard fd >= 0 else { throw POSIXError(.EIO) }
        let output = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? output.close() }
        func emit(_ text: String) throws { try output.write(contentsOf: Data(text.utf8)) }
        var offsets: [UInt64] = []
        func begin() throws {
            offsets.append(try output.offset())
            try emit("\(offsets.count) 0 obj\n")
        }
        try emit("%PDF-1.7\n")
        try output.write(contentsOf: Data([37, 209, 213, 215, 210, 10]))
        try begin()
        try emit("<< /Type /Catalog /Pages 2 0 R /PDFStressPayload [5 0 R 6 0 R 7 0 R 8 0 R 9 0 R] >>\nendobj\n")
        try begin()
        try emit("<< /Type /Pages /Count 1 /Kids [3 0 R] >>\nendobj\n")
        try begin()
        try emit("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 480 280] /Resources << /Font << /F1 4 0 R >> >> /Contents 10 0 R >>\nendobj\n")
        try begin()
        try emit("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")
        for _ in 0..<5 {
            try begin()
            try emit("<< /Length 1073741824 >>\nstream\n")
            let next = try output.offset() + 1_073_741_824
            try output.seek(toOffset: next)
            try emit("\nendstream\nendobj\n")
        }
        let content = "0 g 160 80 160 120 re f\nBT /F1 18 Tf 20 230 Td (benchmark large PDF) Tj ET\n"
        try begin()
        try emit("<< /Length \(content.utf8.count) >>\nstream\n\(content)\nendstream\nendobj\n")
        let xref = try output.offset()
        try emit("xref\n0 \(offsets.count + 1)\n0000000000 65535 f \n")
        for index in offsets { try emit(String(format: "%010llu 00000 n \n", index)) }
        try emit("trailer\n<< /Size \(offsets.count + 1) /Root 1 0 R >>\nstartxref\n\(xref)\n%%EOF\n")
        try output.synchronize()
    }

    private static func check(_ folder: URL, token: NativeCancellation) throws -> [String: Any] {
        let stress = folder.appendingPathComponent("large.pdf")
        try makeSparse(stress)
        let large = try LargePDFBook(input: stress, parent: folder, cancellation: token)
        try require(large.pageCount == 1 && large.identity.bytes > 5 * 1_073_741_824, "A amostra grande não atingiu o volume mínimo.")
        let text = try large.firstMatch(term: "benchmark large PDF", from: 1, backwards: false, cancellation: token)
        try require(text == 1, "Falhou a busca no conteúdo localizado após 5 GiB.")
        let image = try large.image(page: 1, scale: 1, cancellation: token)
        guard let gray = CGContext(data: nil, width: 100, height: 100, bitsPerComponent: 8, bytesPerRow: 100,
                                   space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else {
            throw OCRPagePipeline.failure()
        }
        gray.draw(image, in: CGRect(x: 0, y: 0, width: 100, height: 100))
        guard let values = gray.data?.assumingMemoryBound(to: UInt8.self) else { throw OCRPagePipeline.failure() }
        try require(values[50 * gray.bytesPerRow + 50] < 40 && values[10 * gray.bytesPerRow + 90] > 220,
                    "O conteúdo gráfico acima de 5 GiB não corresponde à amostra.")
        let fixture = folder.appendingPathComponent("pages.pdf")
        try MacBenchmark.fixture(pages: 10_000, to: fixture, cancellation: token)
        let many = try LargePDFBook(input: fixture, parent: folder, cancellation: token)
        let matches = try many.benchmarkMatches(cancellation: token)
        try require(many.pageCount == 10_000 && matches == 10_000, "A busca perdeu páginas da amostra de 10.000 páginas.")
        let selected = [1, 5_001, 10_000]
        for page in selected {
            try autoreleasepool {
                let sample = try many.image(page: page, scale: 1, cancellation: token)
                let analysis = try OCRContrastProfile.sample(sample)
                try require(sample.height == 1_280 && analysis.blackPoint < analysis.whitePoint,
                            "A amostra de página não renderizou o texto esperado.")
            }
        }
        let last = try many.firstMatch(term: "benchmark", from: many.pageCount, backwards: true, cancellation: token)
        try require(last == many.pageCount, "Falhou a busca na última página.")
        return [
            "schemaVersion": 1, "pageCount": many.pageCount, "searchMatches": matches, "renderedPages": selected,
            "largeFileBytes": large.identity.bytes, "largeFileSHA256": large.identity.fingerprint, "largeFileRead": true,
            "largeFileTextMatched": true, "largeFileRendered": true, "sourceBlockBytes": BenchmarkSource.blockBytes,
            "pagesSHA256": many.identity.fingerprint, "processor": MacBenchmark.processorName(),
            "scope": "Leitor somente leitura. Amostras independentes de 10.000 páginas e PDF esparso acima de 5 GiB. Conteúdo desenhado após os blocos de zeros. Sem avaliação de edição, OCR integral ou carga contínua."
        ]
    }

    static func run(directory: URL) throws {
        let started = ProcessInfo.processInfo.systemUptime
        let token = NativeCancellation()
        let files = FileManager.default
        var info = stat()
        try require(directory.isFileURL && lstat(directory.path, &info) == 0 && info.st_mode & S_IFMT == S_IFDIR,
                    "Use uma pasta existente, sem link simbólico.")
        let proof = directory.appendingPathComponent("PDF-stress.json")
        try require(lstat(proof.path, &info) != 0 && errno == ENOENT, "O relatório de carga já existe ou está inacessível.")
        let temporary = directory.appendingPathComponent(".pdf-stress-" + UUID().uuidString, isDirectory: true)
        try files.createDirectory(at: temporary, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        var removed = false
        defer { if !removed { try? files.removeItem(at: temporary) } }
        var record = try autoreleasepool { try check(temporary, token: token) }
        try files.removeItem(at: temporary)
        removed = true
        try require(!files.fileExists(atPath: temporary.path), "Não foi possível remover a amostra de carga.")
        var usage = rusage()
        try require(getrusage(RUSAGE_SELF, &usage) == 0 && usage.ru_maxrss > 0, "Não foi possível verificar a memória do processo.")
        record["generatedFilesRemoved"] = true
        record["peakRSSBytes"] = Int64(usage.ru_maxrss)
        record["elapsedSeconds"] = ProcessInfo.processInfo.systemUptime - started
        let data = try JSONSerialization.data(withJSONObject: record, options: [.prettyPrinted, .sortedKeys])
        try NativeOutput.write(data, to: proof)
        print("Read-only viewer verified on 10000 pages and a distinct sparse file with visible content after 5 GiB.")
    }
}
