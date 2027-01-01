import SwiftUI
import AppKit
import PDFKit
import UniformTypeIdentifiers

/// Treat engine output as untrusted. Page numbers and source ordinals are
/// one-based and must address the same set of files passed to the engine.
private struct DocumentReview: Decodable, Sendable {
    struct Source: Decodable, Identifiable, Sendable {
        let id, pages, textPages: Int
        let name, sha256: String
    }
    struct Citation: Decodable, Sendable {
        let document, page, line: Int
        let text: String
    }
    struct Row: Decodable, Identifiable, Sendable {
        let id: Int
        let topic, title, level, note: String
        let source: Citation
        let other: Citation?
        let date, period, amount, reference, delta: String?
    }
    let schema: Int
    let review_required: Bool
    let query, receipt: String
    let documents: [Source]
    let rows: [Row]

    static let sections = [
        ("summary", "Resumo"), ("contract", "Cláusulas e obrigações"),
        ("deadline", "Datas e prazos"), ("amount", "Valores"),
        ("statement", "Demonstrativos"), ("ledger", "Extratos"),
        ("check", "Conferências"), ("comparison", "Comparação"),
        ("sensitive", "Dados pessoais"), ("search", "Pesquisa"), ("coverage", "Cobertura")
    ]
    static let levels = ["info": "Referência", "review": "Revisar", "different": "Diferença", "matched": "Confere na amostra"]

    static func error(_ message: String = "A análise recebida está incompleta ou contém referências inválidas.") -> NSError {
        NSError(domain: "PDF.DocumentAnalysis", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
    }
    static func number(_ text: String) throws -> Decimal {
        guard text.utf8.count <= 30,
              text.range(of: #"^-?[0-9]{1,25}\.[0-9]{2}\z"#, options: .regularExpression) != nil,
              let value = Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")) else { throw error() }
        return value
    }
    static func display(_ text: String) -> String {
        guard (try? number(text)) != nil else { return text }
        let unsigned = text.hasPrefix("-") ? String(text.dropFirst()) : text
        let pieces = unsigned.split(separator: ".")
        guard pieces.count == 2 else { return text }
        let digits = Array(pieces[0])
        var whole = text.hasPrefix("-") ? "−" : ""
        for (index, digit) in digits.enumerated() {
            if index != 0 && (digits.count - index) % 3 == 0 { whole.append(".") }
            whole.append(digit)
        }
        return whole + "," + String(pieces[1])
    }
    func validate(expected: Int) throws {
        guard schema == 1, review_required, (1...25).contains(expected), documents.count == expected,
              query.utf8.count <= 1024, LibraryFiles.validHash(receipt), rows.count <= 40_000,
              Set(documents.map(\.sha256)).count == documents.count else { throw Self.error() }
        var count = 0
        for (index, file) in documents.enumerated() {
            guard file.id == index + 1, (1...10_000).contains(file.pages), (0...file.pages).contains(file.textPages),
                  !file.name.isEmpty, file.name.utf8.count <= 1024, LibraryFiles.validHash(file.sha256) else {
                throw Self.error()
            }
            count += file.pages
        }
        guard count <= 10_000 else { throw Self.error() }
        func valid(_ item: Citation) -> Bool {
            guard (1...documents.count).contains(item.document),
                  (1...documents[item.document-1].pages).contains(item.page),
                  (0...10_000).contains(item.line), item.text.utf8.count <= 16_384 else { return false }
            return item.line == 0 ? item.text.isEmpty : !item.text.isEmpty
        }
        let topics = Set(Self.sections.map { $0.0 })
        for (index, row) in rows.enumerated() {
            guard row.id == index + 1, topics.contains(row.topic), Self.levels[row.level] != nil,
                  !row.title.isEmpty, row.title.utf8.count <= 512, row.note.utf8.count <= 2048,
                  valid(row.source), row.source.line > 0 || row.topic == "coverage",
                  row.other.map(valid) ?? true, (row.period?.count ?? 0) <= 50,
                  (row.date?.count ?? 0) <= 10 else { throw Self.error() }
            if let amount = row.amount { _ = try Self.number(amount) }
            if row.reference != nil || row.delta != nil {
                guard let a = row.amount, let b = row.reference, let c = row.delta else { throw Self.error() }
                let difference = try Self.number(a) - Self.number(b)
                guard try Self.number(c) == difference else { throw Self.error() }
            }
        }
    }
    static func load(_ url: URL, expected: Int) throws -> Self {
        let data = try LibraryFiles.read(url, maximum: 24 * 1024 * 1024)
        let report = try JSONDecoder().decode(Self.self, from: data)
        try report.validate(expected: expected)
        return report
    }
}

private struct EvidencePage: Identifiable {
    let id = UUID()
    let title: String
    let image: NSImage
}

struct DocumentAnalysisView: View {
    @EnvironmentObject private var model: Workspace
    @State private var files: [URL] = []
    @State private var query = ""
    @State private var report: DocumentReview?
    @State private var expanded = true
    @State private var topic = "all"
    @State private var flagged = false
    @State private var offset = 0
    @State private var running = false
    @State private var reading = false
    @State private var issue = ""
    @State private var exported: URL?
    @State private var preview: EvidencePage?
    @State private var confirmExport = false
    private let batch = 40
    private var busy: Bool { running || reading || model.busy }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Label("Análise financeira e jurídica", systemImage: "doc.text.magnifyingglass")
                .font(.largeTitle.bold()).accessibilityAddTraits(.isHeader)
            Text("Confira cláusulas, datas, extratos e demonstrativos com referências às páginas. Esta triagem local usa regras e exige revisão do original.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            inputs.disabled(busy)
            actions
            if !issue.isEmpty { Text(issue).foregroundStyle(.red).textSelection(.enabled) }
            if let exported {
                Button("Mostrar planilha no Finder") { NSWorkspace.shared.activateFileViewerSelecting([exported]) }
            }
            Divider()
            if let report { results(report) }
            else if !running && !reading { emptyResults }
            Spacer(minLength: 0)
        }
        .padding(24).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .onAppear {
            if files.isEmpty, !model.hasUnsavedChanges, let file = model.savedDocumentURL ?? model.url, file.isFileURL {
                files = [file]
            }
        }
        .sheet(item: $preview) { page in
            VStack(spacing: 12) {
                HStack {
                    Text(page.title).font(.headline).lineLimit(2)
                    Spacer()
                    Button("Fechar") { preview = nil }.keyboardShortcut(.cancelAction)
                }
                Image(nsImage: page.image).resizable().scaledToFit()
                    .accessibilityLabel(page.title)
            }.padding(18).frame(minWidth: 480, idealWidth: 700, minHeight: 420, idealHeight: 760)
        }
        .confirmationDialog("Salvar a análise em Excel?", isPresented: $confirmExport) {
            Button("Excel sem fórmulas…") { exportReport() }
                .accessibilityIdentifier("pdf.analysis.export.static")
            if report?.rows.contains(where: { ($0.topic == "check" || $0.topic == "comparison") && $0.delta != nil }) == true {
                Button("Excel com conferência dinâmica…") { exportReport(dynamic: true) }
                    .accessibilityIdentifier("pdf.analysis.export.dynamic")
            }
            Button("Cancelar", role: .cancel) {}
        } message: {
            Text("O Excel inclui todas as seções, inclusive as ocultas pelos filtros. Pode conter dados pessoais e texto do OCR. Guarde-o em local privado. A opção dinâmica acrescenta uma aba com fórmulas do aplicativo para cálculos verificáveis. Hipóteses e valores que perderiam precisão ficam sem fórmulas.")
        }
    }

    private var inputs: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Button("Adicionar PDFs…") { chooseFiles() }.accessibilityIdentifier("pdf.analysis.choose")
                Button("Limpar seleção") { files = []; clear() }.disabled(files.isEmpty)
                Spacer()
                Text(PortugueseCount.label(files.count, "documento", "documentos")).foregroundStyle(.secondary)
            }
            if !files.isEmpty {
                DisclosureGroup("Ordem dos documentos", isExpanded: $expanded) {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(Array(files.enumerated()), id: \.element) { index, file in
                                HStack {
                                    Text(index == 0 ? "1 · Base" : String(index + 1))
                                        .font(.caption.bold()).frame(width: 60, alignment: .leading)
                                    Text(file.lastPathComponent).lineLimit(1).truncationMode(.middle).help(file.path)
                                    Spacer()
                                    Button("Usar como base") { selectBase(file) }.disabled(index == 0)
                                        .accessibilityLabel("Usar \(file.lastPathComponent) como base")
                                    Button("Remover") { files.removeAll { $0 == file }; clear() }
                                        .accessibilityLabel("Remover \(file.lastPathComponent)")
                                }
                            }
                        }.padding(6)
                    }.frame(height: min(112, CGFloat(files.count) * 36 + 8))
                }
            }
            TextField("Pesquisa opcional nos PDFs", text: $query).textFieldStyle(.roundedBorder)
                .accessibilityLabel("Termo adicional de pesquisa").onChange(of: query) { _, _ in clear() }
        }
    }
    private var actions: some View {
        HStack {
            Button("Analisar documentos") { analyze() }
                .accessibilityIdentifier("pdf.analysis.execute").buttonStyle(.borderedProminent)
                .disabled(busy || files.isEmpty || query.utf8.count > 320)
            Button("Exportar Excel…") { confirmExport = true }
                .disabled(busy || report == nil).accessibilityIdentifier("pdf.analysis.export")
            if query.utf8.count > 320 { Text("Reduza o termo para até 320 bytes.").font(.caption) }
            if running || reading {
                ProgressView().controlSize(.small)
                Text(reading ? "Conferindo a origem…" : model.message).font(.caption).lineLimit(2)
                if running && model.busy { Button("Cancelar") { model.cancel() } }
            }
        }
    }
    private var emptyResults: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label("De 1 a 25 documentos", systemImage: "doc.on.doc")
                .font(.headline)
            Text("Use PDFs locais com texto, sem proteção, de até 256 MiB cada. O conjunto aceita até 10.000 páginas e 16 MiB de texto. Em digitalizações, aplique e revise o OCR antes de analisar.")
            Label("Comparação com a base", systemImage: "arrow.left.arrow.right")
                .font(.headline)
            Text("O primeiro PDF é a referência. A conferência procura cláusulas com a mesma numeração e indicadores reconhecidos por ano ou coluna.")
            Label("Conferência em português", systemImage: "checklist")
                .font(.headline)
            Text("Os números seguem o padrão brasileiro. Revise sinais, moedas, escalas e o alinhamento das colunas. A extração pode incluir texto invisível e dados pessoais.")
        }.foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private func results(_ report: DocumentReview) -> some View {
        let entries = report.rows.filter { row in
            (topic == "all" || row.topic == topic) && (!flagged || row.level == "review" || row.level == "different")
        }
        let pageCount = report.documents.reduce(0) { $0 + $1.pages }
        let readCount = report.documents.reduce(0) { $0 + $1.textPages }
        HStack {
            Picker("Seção", selection: $topic) {
                Text("Todas").tag("all")
                ForEach(DocumentReview.sections.indices, id: \.self) { index in
                    Text(DocumentReview.sections[index].1).tag(DocumentReview.sections[index].0)
                }
            }.frame(maxWidth: 300)
            Toggle("Somente alertas", isOn: $flagged)
            Spacer()
            Text("\(readCount)/\(pageCount) páginas com texto").font(.caption)
                .foregroundStyle(readCount < pageCount ? Color.orange : Color.secondary)
        }.onChange(of: topic) { _, _ in offset = 0 }.onChange(of: flagged) { _, _ in offset = 0 }
        if entries.isEmpty {
            Text("Nenhum trecho encontrado nesta seleção. Confira as outras seções, os filtros e a cobertura do texto.")
                .foregroundStyle(.secondary)
        } else {
            let start = min(offset, max(0, entries.count - 1))
            let end = min(start + batch, entries.count)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    ForEach(Array(entries[start..<end])) { item in finding(item, report: report) }
                }
            }.id("\(topic)-\(flagged)-\(start)").disabled(busy)
            HStack {
                Text("\(start + 1)–\(end) de \(entries.count)").font(.caption).monospacedDigit()
                Spacer()
                Button("Anteriores") { offset = max(0, start - batch) }.disabled(start == 0)
                Button("Próximos") { offset = end }.disabled(end == entries.count)
            }
        }
    }

    private func finding(_ item: DocumentReview.Row, report: DocumentReview) -> some View {
        let color: Color = item.level == "different" ? .red : item.level == "review" ? .orange : .secondary
        return GroupBox {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(item.title).font(.headline)
                    if let period = item.period ?? item.date { Text(period).font(.callout) }
                    Spacer()
                    Text(DocumentReview.levels[item.level] ?? "").font(.caption.bold()).foregroundStyle(color)
                }
                if let amount = item.amount {
                    HStack {
                        Text("Valor \(DocumentReview.display(amount))")
                        if let reference = item.reference { Text("Referência \(DocumentReview.display(reference))") }
                        if let delta = item.delta { Text("Diferença \(DocumentReview.display(delta))").foregroundStyle(color) }
                    }.font(.callout.bold()).monospacedDigit().textSelection(.enabled)
                }
                Text(item.note).font(.callout).foregroundStyle(.secondary)
                citation(item.source, report: report)
                if let other = item.other { citation(other, report: report) }
            }.frame(maxWidth: .infinity, alignment: .leading).padding(6)
        }
    }
    private func citation(_ source: DocumentReview.Citation, report: DocumentReview) -> some View {
        let file = report.documents[source.document-1]
        let label = "\(file.id) · \(file.name) · página \(source.page)" + (source.line > 0 ? " · linha \(source.line)" : "")
        return VStack(alignment: .leading, spacing: 4) {
            if !source.text.isEmpty { Text(verbatim: source.text).textSelection(.enabled) }
            Button(label) { show(source, file: file) }.buttonStyle(.link)
                .accessibilityLabel("Conferir \(label)")
        }
    }
    private func clear() {
        report = nil; issue = ""; exported = nil; topic = "all"; flagged = false; offset = 0
    }
    private func selectBase(_ file: URL) {
        files.removeAll { $0 == file }; files.insert(file, at: 0); clear()
    }
    private func chooseFiles() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.pdf]; panel.allowsMultipleSelection = true; panel.canChooseDirectories = false
        guard panel.runModal() == .OK else { return }
        var updated = files
        for url in panel.urls where !updated.contains(url) { updated.append(url) }
        guard updated.count <= 25 else { issue = "Selecione até 25 PDFs de cada vez."; return }
        clear(); files = updated; expanded = true
    }

    private func show(_ source: DocumentReview.Citation, file: DocumentReview.Source) {
        guard !busy, files.indices.contains(file.id-1), ApplicationWork.isAcceptingWork else { return }
        let url = files[file.id-1]
        issue = ""; reading = true
        ApplicationTask.start {
            defer { reading = false }
            do {
                let bytes = try await Task.detached(priority: .userInitiated) {
                    let data = try LibraryFiles.read(url, maximum: LibraryFiles.maximumPDF)
                    guard LibraryFiles.hash(data) == file.sha256 else {
                        throw DocumentReview.error("Este PDF mudou após a análise. Analise novamente antes de conferir a página.")
                    }
                    return data
                }.value
                try Task.checkCancellation()
                guard let doc = PDFDocument(data: bytes), !doc.isLocked, doc.pageCount == file.pages,
                      let page = doc.page(at: source.page-1) else { throw DocumentReview.error() }
                let image = page.thumbnail(of: NSSize(width: 1400, height: 1850), for: .cropBox)
                preview = EvidencePage(title: "\(file.name) · página \(source.page)", image: image)
            } catch { issue = error.localizedDescription }
        }
    }

    private func analyze() {
        guard !busy, !files.isEmpty, query.utf8.count <= 320, ApplicationWork.isAcceptingWork else { return }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("PDF-Analysis-\(UUID().uuidString)")
        let output = directory.appendingPathComponent("preview.json")
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false,
                                                    attributes: [.posixPermissions: 0o700])
        } catch { issue = error.localizedDescription; return }
        clear(); running = true
        let count = files.count
        model.execute(operation: "document-analysis", inputs: files, output: output, options: ["query": query],
                      title: "Analisando documentos", completion: { response in
            if model.lastOutput == output { model.lastOutput = nil }
            guard case .success(let file) = response, file == output, ApplicationWork.isAcceptingWork else {
                if case .failure(let error) = response { issue = error.localizedDescription }
                try? FileManager.default.removeItem(at: directory)
                running = false
                return
            }
            ApplicationTask.start {
                defer { running = false; try? FileManager.default.removeItem(at: directory) }
                do {
                    let parsed = try await Task.detached(priority: .userInitiated) {
                        try DocumentReview.load(file, expected: count)
                    }.value
                    try Task.checkCancellation()
                    report = parsed; expanded = false
                    topic = parsed.rows.contains(where: { $0.topic == "summary" }) ? "summary" : "all"
                    if !parsed.query.isEmpty { topic = "search" }
                    model.message = "Análise local concluída."
                } catch { issue = error.localizedDescription }
            }
        })
    }

    private func exportReport(dynamic: Bool = false) {
        guard !busy, let report, ApplicationWork.isAcceptingWork,
              let destination = model.selectOutput(extension: "xlsx",
                  toolName: dynamic ? "Análise com conferência" : "Análise", originalURL: files.first) else { return }
        issue = ""; exported = nil; running = true
        model.execute(operation: "document-analysis", inputs: files, output: destination,
                      options: ["format": dynamic ? "xlsx-dynamic" : "xlsx", "receipt": report.receipt, "query": query],
                      title: "Conferindo as fontes e gerando a planilha", completion: { outcome in
            running = false
            do { exported = try outcome.get() }
            catch { issue = error.localizedDescription }
        })
    }
}

enum DocumentAnalysisAudit {
    @MainActor static func run() throws {
        let hash = String(repeating: "a", count: 64)
        let source: [String: Any] = ["document": 1, "page": 2, "line": 1, "text": "Subtotal 12,35"]
        let item: [String: Any] = ["id": 1, "topic": "check", "level": "different", "source": source,
                                   "title": "Soma", "note": "Amostra", "amount": "12.35", "reference": "12.30", "delta": "0.05"]
        let doc: [String: Any] = ["id": 1, "name": "Amostra", "pages": 2, "textPages": 1, "sha256": hash]
        func check(_ row: [String: Any], expected: Int = 1) throws {
            let object: [String: Any] = ["schema": 1, "review_required": true, "query": "", "documents": [doc],
                                        "receipt": hash, "rows": [row]]
            let data = try JSONSerialization.data(withJSONObject: object)
            let report = try JSONDecoder().decode(DocumentReview.self, from: data)
            try report.validate(expected: expected)
        }
        try check(item)
        for field in ["amount", "reference", "delta", "topic", "level"] {
            var bad = item
            bad[field] = field == "delta" ? "0.04" : "incorreto"
            guard (try? check(bad)) == nil else { throw DocumentReview.error() }
        }
        for field in ["document", "page", "line"] {
            var bad = source
            bad[field] = 0
            var changed = item
            changed["other"] = bad
            guard (try? check(changed)) == nil else { throw DocumentReview.error() }
        }
        guard (try? check(item, expected: 2)) == nil, DocumentReview.display("12.35") == "12,35",
              DocumentReview.display("-1234567890123456.78") == "−1.234.567.890.123.456,78" else {
            throw DocumentReview.error()
        }
        print("PDF document analysis checks passed for page references, decimal amounts, calculations and report integrity.")
    }
}
