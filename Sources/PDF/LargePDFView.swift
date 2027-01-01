import SwiftUI
import PDFKit
import AppKit
import UniformTypeIdentifiers

/// Holds only a verified, read-only source for the large-file viewer. Each
/// operation locks the two private PDF objects and never publishes a PDFPage
/// or a selection across queues. The original is never passed to PDFKit.
final class LargePDFBook: @unchecked Sendable {
    private let lock = NSLock()
    private let folder: URL
    private let quartz: CGPDFDocument
    private let document: PDFDocument
    let name: String
    let pageCount: Int
    let identity: BenchmarkSource

    init(input: URL, parent: URL = FileManager.default.temporaryDirectory, cancellation: NativeCancellation) throws {
        let location = parent.appendingPathComponent("PDF-large-" + UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: location, withIntermediateDirectories: false,
                                                attributes: [.posixPermissions: 0o700])
        var installed = false
        defer { if !installed { try? FileManager.default.removeItem(at: location) } }
        let path = location.appendingPathComponent("snapshot.pdf")
        let original = try BenchmarkSource.read(input, copyTo: path, cancellation: cancellation)
        let copy = try BenchmarkSource.read(path, cancellation: cancellation)
        guard copy.bytes == original.bytes, copy.fingerprint == original.fingerprint else {
            throw SemanticEvidence.failure("A cópia privada difere do documento escolhido.")
        }
        try cancellation.check()
        guard let graphics = CGPDFDocument(path as CFURL), !graphics.isEncrypted,
              let pdf = PDFDocument(url: path), !pdf.isEncrypted, !pdf.isLocked,
              pdf.pageCount > 0, pdf.pageCount == graphics.numberOfPages else {
            throw SemanticEvidence.failure("Escolha um PDF legível sem proteção. Para arquivos protegidos use o leitor principal dentro dos limites dele.")
        }
        try cancellation.check()
        name = input.lastPathComponent
        folder = location
        pageCount = pdf.pageCount
        identity = original
        quartz = graphics
        document = pdf
        installed = true
    }

    deinit { try? FileManager.default.removeItem(at: folder) }

    func image(page number: Int, scale: Double, cancellation: NativeCancellation) throws -> CGImage {
        lock.lock()
        defer { lock.unlock() }
        try cancellation.check()
        guard (1...pageCount).contains(number), scale.isFinite, (0.5...3).contains(scale),
              let page = quartz.page(at: number) else { throw SemanticEvidence.failure("Página ou nível de zoom inválido.") }
        defer { withExtendedLifetime(quartz) {} }
        let geometry = try OCRPageGeometry(page: page)
        let bounds = geometry.bounds
        let ratio = (1_280.0 * scale) / Double(max(bounds.width, bounds.height))
        guard ratio.isFinite, ratio > 0 else { throw OCRPagePipeline.failure() }
        let width = max(1, min(3_840, Int((Double(bounds.width) * ratio).rounded())))
        let height = max(1, min(3_840, Int((Double(bounds.height) * ratio).rounded())))
        guard let surface = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                      bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { throw OCRPagePipeline.failure() }
        surface.setFillColor(gray: 1, alpha: 1)
        surface.fill(CGRect(x: 0, y: 0, width: width, height: height))
        surface.scaleBy(x: CGFloat(width) / bounds.width, y: CGFloat(height) / bounds.height)
        surface.concatenate(geometry.transform)
        surface.drawPDFPage(page)
        try cancellation.check()
        guard let image = surface.makeImage() else { throw OCRPagePipeline.failure() }
        return image
    }

    @MainActor func benchmarkMatches(cancellation: NativeCancellation) throws -> Int {
        lock.lock()
        defer { lock.unlock() }
        return try BenchmarkSource.walk(document, search: true, cancellation: cancellation)
    }

    func firstMatch(term: String, from number: Int, backwards: Bool, cancellation: NativeCancellation) throws -> Int? {
        lock.lock()
        defer { lock.unlock() }
        let query = term.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (1...pageCount).contains(number), !query.isEmpty, query.utf8.count <= 1_024 else {
            throw SemanticEvidence.failure("Digite uma expressão de busca de até 1.024 bytes.")
        }
        var page = number
        for _ in 0..<pageCount {
            try cancellation.check()
            let found = try autoreleasepool { () throws -> Bool in
                guard let item = document.page(at: page - 1) else { throw OCRPagePipeline.failure() }
                return item.string?.range(of: query, options: [.caseInsensitive, .diacriticInsensitive]) != nil
            }
            if found { return page }
            if backwards { page = page == 1 ? pageCount : page - 1 }
            else { page = page == pageCount ? 1 : page + 1 }
        }
        try cancellation.check()
        return nil
    }
}

private struct LargeFrame: @unchecked Sendable {
    let book: LargePDFBook
    let page: Int
    let zoom: Double
    let image: CGImage
    let note: String

    init(book: LargePDFBook, page: Int, zoom: Double, note: String = "", token: NativeCancellation) throws {
        self.book = book
        self.page = page
        self.zoom = zoom
        self.note = note
        image = try book.image(page: page, scale: zoom, cancellation: token)
    }
}

@MainActor private final class LargePDFController: ObservableObject {
    @Published private(set) var current: LargeFrame?
    @Published private(set) var busy = false
    @Published private(set) var message = ""
    @Published var requestedPage = ""
    @Published var query = ""
    private var operation: Task<Void, Never>?
    private var generation = UUID()
    private var lastQuery = ""

    private func perform(_ status: String, searched: String = "",
                         operation work: @escaping @Sendable (NativeCancellation) throws -> LargeFrame) {
        guard !busy, ApplicationWork.isAcceptingWork else { return }
        let token = NativeCancellation(), id = UUID()
        busy = true
        generation = id
        message = status
        operation = ApplicationTask.start(cancel: { token.cancel() }) { [self] in
            defer {
                if generation == id { busy = false; operation = nil }
            }
            do {
                let frame = try await withTaskCancellationHandler(operation: {
                    try await Task.detached(priority: .userInitiated) { try work(token) }.value
                }, onCancel: { token.cancel() })
                try Task.checkCancellation()
                guard id == generation else { return }
                if current?.book !== frame.book { query = "" }
                current = frame
                lastQuery = searched
                requestedPage = String(frame.page)
                message = frame.note
            } catch {
                guard id == generation else { return }
                message = error is CancellationError ? "Leitura cancelada." : error.localizedDescription
            }
        }
    }

    func select() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.pdf]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.resolvesAliases = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        perform("Preparando e verificando a cópia privada…") { token in
            let book = try LargePDFBook(input: url, cancellation: token)
            return try LargeFrame(book: book, page: 1, zoom: 1, token: token)
        }
    }
    func show(page: Int, zoom: Double) {
        guard let current else { return }
        perform("Renderizando página…") { token in
            try LargeFrame(book: current.book, page: page, zoom: zoom, token: token)
        }
    }
    func search(backwards: Bool) {
        guard let current else { return }
        let term = query
        var page = current.page
        if lastQuery == term {
            if backwards { page = page == 1 ? current.book.pageCount : page - 1 }
            else { page = page == current.book.pageCount ? 1 : page + 1 }
        }
        let start = page
        perform("Buscando na camada de texto…", searched: term) { token in
            guard let match = try current.book.firstMatch(term: term, from: start, backwards: backwards, cancellation: token) else {
                throw SemanticEvidence.failure("Não encontrei a expressão. Digitalizações sem camada de texto exigem OCR.")
            }
            return try LargeFrame(book: current.book, page: match, zoom: current.zoom,
                                  note: "Expressão encontrada na página \(match).", token: token)
        }
    }
    func cancel() { operation?.cancel() }
    func close() {
        cancel()
        generation = UUID()
        current = nil
        operation = nil
        busy = false
        message = ""
        lastQuery = ""
        query = ""
        requestedPage = ""
    }
}

struct LargePDFView: View {
    @StateObject private var reader = LargePDFController()
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("Leitor de PDFs grandes", systemImage: "doc.text.magnifyingglass").font(.title.bold())
                Spacer()
                Button("Abrir PDF…") { reader.select() }
                    .accessibilityIdentifier("pdf.large.open")
                    .buttonStyle(.borderedProminent).disabled(reader.busy)
                if reader.current != nil { Button("Fechar") { reader.close() }.disabled(reader.busy) }
            }
            if reader.busy {
                HStack {
                    ProgressView().controlSize(.small)
                    Text(reader.message)
                    Button("Cancelar") { reader.cancel() }
                }
            } else if !reader.message.isEmpty {
                Text(reader.message).textSelection(.enabled)
            }
            if let frame = reader.current {
                Text(frame.book.name).font(.headline).lineLimit(1).truncationMode(.middle)
                Text("Somente leitura · \(ByteCountFormatter.string(fromByteCount: Int64(frame.book.identity.bytes), countStyle: .file)) · SHA-256 \(frame.book.identity.fingerprint.prefix(16))…")
                    .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                controls(frame).disabled(reader.busy)
                ScrollView([.horizontal, .vertical]) {
                    Image(decorative: frame.image, scale: 1.5)
                        .accessibilityLabel("Página \(frame.page) de \(frame.book.pageCount)")
                        .padding(16)
                }.frame(maxWidth: .infinity, maxHeight: .infinity).background(.quaternary)
            } else {
                ContentUnavailableView("Abra um PDF local de até 8 GiB", systemImage: "doc.viewfinder",
                                       description: Text("Leitura, zoom e busca na camada de texto. Cada página é renderizada sob demanda. Reserve espaço para uma cópia privada do arquivo, removida ao fechar. O original permanece intacto. Documentos protegidos exigem o leitor principal."))
            }
        }.padding(24).onDisappear { reader.close() }
    }

    private func controls(_ frame: LargeFrame) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Button("Anterior") { reader.show(page: frame.page - 1, zoom: frame.zoom) }.disabled(frame.page == 1)
                TextField("Página", text: $reader.requestedPage).frame(width: 68)
                    .onSubmit { reader.show(page: Int(reader.requestedPage) ?? 0, zoom: frame.zoom) }
                    .accessibilityLabel("Número da página")
                Text("de \(frame.book.pageCount)")
                Button("Ir") { reader.show(page: Int(reader.requestedPage) ?? 0, zoom: frame.zoom) }
                Button("Próxima") { reader.show(page: frame.page + 1, zoom: frame.zoom) }.disabled(frame.page == frame.book.pageCount)
                Spacer()
                Picker("Zoom", selection: Binding(get: { frame.zoom }, set: { reader.show(page: frame.page, zoom: $0) })) {
                    ForEach([0.5, 1.0, 1.5, 2.0, 3.0], id: \.self) { zoom in
                        Text("\(Int(zoom * 100))%").tag(zoom)
                    }
                }.frame(width: 135)
            }
            HStack {
                TextField("Buscar no documento…", text: $reader.query)
                    .onSubmit { reader.search(backwards: false) }
                Button("Buscar anterior") { reader.search(backwards: true) }.disabled(reader.query.isEmpty)
                Button("Buscar próxima") { reader.search(backwards: false) }.disabled(reader.query.isEmpty)
            }
        }
    }
}
