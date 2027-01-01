import SwiftUI
import AppKit
import PDFKit
import CoreText
import UniformTypeIdentifiers
#if canImport(FoundationModels)
import FoundationModels
#endif

struct IntelligenceView: View {
    @EnvironmentObject var model: Workspace
    var initialMode = "summary"
    var body: some View {
        #if canImport(FoundationModels)
        if #available(macOS 26.0, *) { LocalIntelligenceView(initialMode: initialMode).environmentObject(model) }
        else { unavailable }
        #else
        unavailable
        #endif
    }
    private var unavailable: some View {
        ContentUnavailableView("IA local indisponível", systemImage: "sparkles", description: Text("Requer macOS 26 ou posterior, Apple Intelligence habilitada e aplicativo compilado com Xcode 26 ou posterior. Os documentos permanecem no Mac."))
    }
}

/// Character bounds limit input size; the model still enforces its token context limit.
/// Each segment gets its own session, and paragraph boundaries are preferred.
enum IntelligenceText {
    static func chunks(_ text: String, limit: Int = 4_500) -> [String] {
        guard limit > 0 else { return [] }
        var result: [String] = []
        var current = ""
        for paragraph in text.components(separatedBy: "\n") {
            let line = paragraph.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !line.isEmpty else { continue }
            var remainder = line[...]
            while let end = remainder.index(remainder.startIndex, offsetBy: limit, limitedBy: remainder.endIndex), end < remainder.endIndex {
                if !current.isEmpty { result.append(current); current = "" }
                result.append(String(remainder[..<end]))
                remainder = remainder[end...]
            }
            let piece = String(remainder)
            if current.count + piece.count + 1 > limit, !current.isEmpty { result.append(current); current = "" }
            current += current.isEmpty ? piece : "\n" + piece
        }
        if !current.isEmpty { result.append(current) }
        return result
    }

    enum DocumentSource: Sendable {
        case file(URL)
        case snapshot(Data)
    }

    /// Uses a fresh PDFDocument exclusively on a worker, never the reader's mutable instance.
    /// The source file is read into immutable memory before extraction; unsaved reader edits
    /// use a captured in-memory representation instead. No decrypted temporary file is made.
    static func documentChunks(from source: DocumentSource,
                               progress: @escaping @Sendable (Int, Int) -> Void) async throws -> [String] {
        let extraction = Task.detached(priority: .userInitiated) { () throws -> [String] in
            try Task.checkCancellation()
            let data: Data
            switch source {
            case .file(let url): data = try Data(contentsOf: url)
            case .snapshot(let snapshot): data = snapshot
            }
            try Task.checkCancellation()
            guard let document = PDFDocument(data: data), document.pageCount > 0 else {
                throw NSError(domain: "PDF", code: 10, userInfo: [NSLocalizedDescriptionKey: "Não foi possível ler o documento para análise."])
            }
            guard !document.isLocked else {
                throw NSError(domain: "PDF", code: 11, userInfo: [NSLocalizedDescriptionKey: "A cópia em memória ainda está protegida. Desbloqueie uma cópia explicitamente antes de usar IA."])
            }
            var result: [String] = []
            for index in 0..<document.pageCount {
                try Task.checkCancellation()
                let pageChunks: [String] = try autoreleasepool {
                    guard let page = document.page(at: index) else {
                        throw NSError(domain: "PDF", code: 12, userInfo: [NSLocalizedDescriptionKey: "Não foi possível ler a página \(index + 1)."])
                    }
                    let fields = page.annotations.compactMap { annotation -> String? in
                        guard let name = annotation.fieldName else { return nil }
                        return "Campo \(name): \(annotation.widgetStringValue ?? "")"
                    }.joined(separator: "\n")
                    let text = (page.string ?? "") + (fields.isEmpty ? "" : "\n" + fields)
                    try Task.checkCancellation()
                    guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return [] }
                    return chunks(text, limit: 4_200).map { "[Página \(index + 1)]\n" + $0 }
                }
                try Task.checkCancellation()
                result.append(contentsOf: pageChunks)
                progress(index + 1, document.pageCount)
            }
            return result
        }
        return try await withTaskCancellationHandler {
            try await extraction.value
        } onCancel: { extraction.cancel() }
    }

    struct RetrievedContext: Sendable {
        let text: String
        let pages: [Int]
    }

    /// Only the first generated line is metadata. A page label inside document text
    /// cannot change the citation assigned by the extractor.
    static func sourcePage(in chunk: String) -> Int? {
        guard let first = chunk.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: false).first,
              first.hasPrefix("[Página "), first.hasSuffix("]") else { return nil }
        let number = first.dropFirst(8).dropLast()
        guard number.count <= 9, number.allSatisfy({ $0.isASCII && $0.isNumber }), let value = Int(number), value > 0 else { return nil }
        return value
    }

    static func validatedResponse(_ text: String) throws -> String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.count <= 60_000, !trimmed.contains("\0") else {
            throw NSError(domain: "PDF.Intelligence", code: 26,
                          userInfo: [NSLocalizedDescriptionKey: "A IA retornou um trecho vazio ou inválido. O trecho de origem foi preservado; tente novamente."])
        }
        return trimmed
    }

    /// Bounded local lexical retrieval. Every excerpt retains its original page label.
    static func retrieve(question: String, chunks: [String], budget: Int = 6_000) -> RetrievedContext {
        let stop = Set("a o as os um uma de da do das dos e é em no na nos nas para por com que qual quais como quando onde foi são the a an is are of to in and what when how where".split(separator: " ").map(String.init))
        func words(_ value: String) -> Set<String> {
            let plain = value.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: Locale(identifier: "pt_BR"))
            return Set(plain.split { !$0.isLetter && !$0.isNumber }.map(String.init).filter { $0.count > 1 && !stop.contains($0) })
        }
        let terms = words(question)
        var ranked: [(Int, Int, String)] = []
        for (index, chunk) in chunks.enumerated() {
            if Task.isCancelled { return RetrievedContext(text: "", pages: []) }
            // Exclude our page marker from lexical scoring.
            let body = chunk.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: false).dropFirst().joined(separator: "\n")
            ranked.append((words(body).intersection(terms).count, index, chunk))
        }
        ranked.sort { $0.0 == $1.0 ? $0.1 < $1.1 : $0.0 > $1.0 }
        let relevant = ranked.filter { $0.0 > 0 }
        if relevant.isEmpty {
            // General questions can use the whole document when it fits. Never silently
            // substitute an arbitrary sample from a longer document with no term matches.
            guard chunks.reduce(0, { $0 + $1.count + 2 }) <= budget else { return RetrievedContext(text: "", pages: []) }
            return context(from: chunks, budget: budget)
        }
        return context(from: relevant.prefix(4).map { $0.2 }, budget: budget)
    }

    static func context(from chunks: [String], budget: Int = 6_000) -> RetrievedContext {
        var output: [String] = [], pages: [Int] = [], remaining = max(0, budget)
        for chunk in chunks {
            guard remaining > 80 else { break }
            guard let page = sourcePage(in: chunk) else { continue }
            let excerpt = String(chunk.prefix(remaining))
            output.append(excerpt); remaining -= excerpt.count + 2
            if !pages.contains(page) { pages.append(page) }
        }
        return RetrievedContext(text: output.joined(separator: "\n\n"), pages: pages.sorted())
    }

    static func decodeJSON<T: Decodable>(_ value: String, as type: T.Type) throws -> T {
        guard let start = value.firstIndex(of: "{"), let end = value.lastIndex(of: "}"), start <= end else {
            throw NSError(domain: "PDF", code: 20, userInfo: [NSLocalizedDescriptionKey: "A IA retornou uma resposta fora do formato esperado. Tente novamente."])
        }
        return try JSONDecoder().decode(type, from: Data(value[start...end].utf8))
    }

    static func PDF(_ text: String, cancellation: NativeCancellation = NativeCancellation()) throws -> Data {
        try cancellation.check()
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw NSError(domain: "PDF.Intelligence", code: 27, userInfo: [NSLocalizedDescriptionKey: "Não há texto para exportar."])
        }
        let buffer = NSMutableData()
        guard let consumer = CGDataConsumer(data: buffer as CFMutableData),
              let context = CGContext(consumer: consumer, mediaBox: nil, nil) else {
            throw NSError(domain: "PDF", code: 1, userInfo: [NSLocalizedDescriptionKey: "Não foi possível criar o PDF."])
        }
        var closed = false
        defer { if !closed { context.closePDF() } }
        let style = NSMutableParagraphStyle(); style.lineSpacing = 4; style.paragraphSpacing = 8
        let attributed = NSAttributedString(string: text, attributes: [.font: NSFont.systemFont(ofSize: 12), .paragraphStyle: style])
        let framesetter = CTFramesetterCreateWithAttributedString(attributed as CFAttributedString)
        var offset = 0
        while offset < attributed.length {
            try cancellation.check()
            var bounds = CGRect(x: 0, y: 0, width: 595, height: 842)
            let media = Data(bytes: &bounds, count: MemoryLayout<CGRect>.size)
            context.beginPDFPage([kCGPDFContextMediaBox as String: media] as CFDictionary)
            let path = CGPath(rect: bounds.insetBy(dx: 42, dy: 42), transform: nil)
            let frame = CTFramesetterCreateFrame(framesetter, CFRange(location: offset, length: 0), path, nil)
            context.textMatrix = .identity
            CTFrameDraw(frame, context)
            let length = CTFrameGetVisibleStringRange(frame).length
            context.endPDFPage()
            guard length > 0 else {
                throw NSError(domain: "PDF", code: 2, userInfo: [NSLocalizedDescriptionKey: "O texto não coube na página de saída."])
            }
            offset += length
        }
        context.closePDF()
        closed = true
        try cancellation.check()
        return try NativePDFSerialization.normalize(data: buffer as Data, cancellation: cancellation)
    }
}

struct PDFChatMessage: Identifiable {
    let id = UUID()
    let user: Bool
    let text: String
    var pages: [Int] = []
    var references: [SourceReference] = []
    var sourceKey = ""
}

struct PDFQuizQuestion: Codable, Identifiable {
    var id: String { question }
    let question: String
    let options: [String]
    let answer: String
    let explanation: String
    let pages: [Int]
    var citations: [ModelCitation]? = nil
    var references: [SourceReference] = []
    var sourceKey = ""
    enum CodingKeys: String, CodingKey { case question, options, answer, explanation, pages, citations }

    /// Structural validation independent of Foundation Models availability.
    func validate(allowedPages: [Int], multipleChoice: Bool) throws {
        func trimmed(_ value: String) -> String { value.trimmingCharacters(in: .whitespacesAndNewlines) }
        func reject(_ message: String) -> NSError {
            NSError(domain: "PDF.Quiz", code: 25, userInfo: [NSLocalizedDescriptionKey: message])
        }
        guard !trimmed(question).isEmpty, !trimmed(answer).isEmpty, !trimmed(explanation).isEmpty else {
            throw reject("A questão precisa de enunciado, resposta e explicação não vazios.")
        }
        guard !pages.isEmpty, pages.allSatisfy({ $0 > 0 }), Set(pages).isSubset(of: Set(allowedPages)) else {
            throw reject("A questão cita páginas que não pertencem às fontes consultadas.")
        }
        if multipleChoice {
            let normalized = options.map { value in
                value.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
                    .folding(options: [.caseInsensitive, .diacriticInsensitive], locale: Locale(identifier: "pt_BR"))
            }
            guard options.count == 4, normalized.allSatisfy({ !$0.isEmpty }), Set(normalized).count == 4 else {
                throw reject("Uma questão de múltipla escolha precisa de quatro alternativas distintas e não vazias.")
            }
            guard ["A", "B", "C", "D"].contains(trimmed(answer)) else {
                throw reject("O gabarito de múltipla escolha precisa indicar A, B, C ou D.")
            }
        } else if !options.isEmpty {
            throw reject("Uma questão aberta não pode conter alternativas de múltipla escolha.")
        }
    }
}

@MainActor final class IntelligenceMemory: ObservableObject {
    static let shared = IntelligenceMemory()
    @Published var messages: [PDFChatMessage] = []
    @Published var quiz: [PDFQuizQuestion] = []
    var sourceKey = ""
    var chunks: [String] = []
    func prepare(key: String) {
        guard sourceKey != key else { return }
        sourceKey = key; chunks = []; messages = []; quiz = []
    }
}

#if canImport(FoundationModels)
@available(macOS 26.0, *)
struct LocalIntelligenceView: View {
    @EnvironmentObject var model: Workspace
    @State private var result = ""
    @State private var status = ""
    @State private var working = false
    @State private var language = "inglês"
    @State private var useInstalled = true
    @State private var fromCode = "en-US"
    @State private var toCode = "pt-BR"
    @State private var protectValues = true
    @State private var guardResultNumbers = true
    private var showingTranslation: Bool {
        (mode == "translate" || mode == "summary") && translation && !result.isEmpty
    }
    private var pendingNumericCheck: Bool {
        showingTranslation && guardResultNumbers && !changedValuePages.isEmpty
    }
    @State private var changedValuePages = Set<Int>()
    @State private var differences: [TranslationDifference] = []
    @State private var review: LayoutReview?
    @State private var resultID = UUID()
    @State private var progress = 0.0
    @State private var operation: Task<Void, Never>?
    @State private var translation = false
    @State private var preserveLayout = true
    @State private var saved: URL?
    @State private var mode: String
    @State private var question = ""
    @State private var preferExtracts = false
    @State private var quizCount = 5
    @State private var quizStyle = "Múltipla escolha"
    @State private var quizDifficulty = "Intermediário"
    @State private var quizTopic = ""
    @State private var retrievalMethod = ""
    @State private var foundSources: [SourceExcerpt] = []
    @State private var foundSourceKey = ""
    @State private var resultReferences: [SourceReference] = []
    @State private var resultSourceKey = ""
    @StateObject private var memory = IntelligenceMemory.shared
    init(initialMode: String = "summary") { _mode = State(initialValue: initialMode) }
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Label("Inteligência no seu Mac", systemImage: "sparkles").font(.largeTitle.bold())
            Text((model.savedDocumentURL ?? model.url)?.lastPathComponent ?? "Nenhum documento aberto").font(.headline)
            Picker("Ferramenta de IA", selection: $mode) {
                Text("Resumo").tag("summary"); Text("Tradução").tag("translate")
                Text("Chat com PDF").tag("chat"); Text("Questões").tag("quiz")
            }.pickerStyle(.segmented).disabled(working)
            Text("Busca e IA locais. As citações são conferidas contra os trechos originais; isso não comprova a interpretação da IA. Confira as fontes.").font(.caption).foregroundStyle(.secondary)
            if mode != "translate" {
                if hasGenerator {
                    Toggle("Usar apenas trechos literais do PDF", isOn: $preferExtracts)
                        .disabled(working).accessibilityIdentifier("pdf.ai.extractive")
                } else {
                    Text("Apple Intelligence indisponível. Resumo, conversa e exercícios usarão trechos literais com páginas de origem.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            if mode == "chat" { chatControls }
            else if mode == "quiz" { quizControls }
            else { documentControls }
            if working {
                HStack { ProgressView(value: progress); Button("Cancelar") { operation?.cancel() } }
            }
            if showingTranslation && !changedValuePages.isEmpty { reviewControls }
            if !status.isEmpty { Text(status).font(.caption).textSelection(.enabled) }
            if !retrievalMethod.isEmpty { Text(retrievalMethod).font(.caption).foregroundStyle(.secondary) }
            if mode == "chat" { chatResults }
            else if mode == "quiz" { quizResults }
            else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        if showingTranslation && !differences.isEmpty { reviewDifferences }
                        if !result.isEmpty { Text(translation ? "Tradução" : "Resumo").font(.headline) }
                        Text(result.isEmpty ? "Abra um PDF no leitor e escolha uma ação." : result).textSelection(.enabled)
                        references(resultReferences, sourceKey: resultSourceKey)
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(18)
                }.background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16))
            }
            HStack {
                Text("O contexto do chat é uma seleção de trechos encontrados por busca local. Perguntas específicas produzem referências mais úteis.").font(.caption).foregroundStyle(.secondary)
                Spacer()
                Menu("Exportar…") {
                    Button("Texto (.txt)") { export(type: .plainText, fileExtension: "txt") }
                    Button("Markdown (.md)") { export(type: .plainText, fileExtension: "md") }
                    Button("PDF (.pdf)") { export(type: .pdf, fileExtension: "pdf") }.disabled(pendingNumericCheck)
                }.disabled(exportText.isEmpty || working)
            }
            if let saved { Button("Mostrar arquivo exportado") { NSWorkspace.shared.activateFileViewerSelecting([saved]) } }
        }.padding(28).onAppear { memory.prepare(key: documentKey) }
            .onChange(of: documentKey) { _, key in operation?.cancel(); memory.prepare(key: key); result = ""; status = ""; foundSources = []; resultReferences = []; retrievalMethod = ""; clearReview(); saved = nil }
            .onDisappear { operation?.cancel(); discardLayout() }
    }

    private var reviewControls: some View {
        VStack(alignment: .leading, spacing: 6) {
            let labels = changedValuePages.sorted().prefix(12).map { String($0) }.joined(separator: ", ")
            Label("Confira os valores nas páginas " + labels +
                  (changedValuePages.count > 12 ? "…" : ".") + " A mudança pode ser apenas de formatação.", systemImage: "exclamationmark.triangle")
                .font(.callout).foregroundStyle(.orange).textSelection(.enabled)
            if pendingNumericCheck && !working {
                if let review {
                    HStack {
                        Button("Conferi e quero gerar o PDF com o layout") { applyReviewedLayout(review) }
                            .disabled(model.busy).accessibilityIdentifier("pdf.translation.review.apply")
                        Button("Descartar layout") {
                            discardLayout()
                            status = "Layout descartado. A tradução em texto continua disponível para revisão."
                        }
                    }
                } else {
                    Button("Conferi e quero liberar a exportação em PDF") {
                        guardResultNumbers = false
                        status = "Revisão confirmada. Use Exportar para salvar o texto."
                    }
                }
            }
        }
    }

    private var reviewDifferences: some View {
        DisclosureGroup("Comparar originais e traduções com divergências (\(differences.count))") {
            LazyVStack(alignment: .leading, spacing: 8) {
                ForEach(differences) { difference in
                    Text("Página \(difference.page) · Original").font(.headline)
                    Text(difference.original)
                    Text("Tradução").font(.headline)
                    Text(difference.translated)
                    Divider()
                }
            }.textSelection(.enabled)
        }
    }

    private func recordDifferences(_ original: String, _ translated: String, page: Int) {
        if InstalledTranslation.valuesDiffer(source: original, target: translated) {
            changedValuePages.insert(page)
            differences.append(TranslationDifference(page: page, original: original, translated: translated))
        }
    }

    private func discardLayout() {
        review?.discard()
        review = nil
    }

    private func clearReview() {
        discardLayout()
        resultID = UUID()
        changedValuePages = []
        differences = []
    }

    private func applyReviewedLayout(_ pending: LayoutReview) {
        guard ApplicationWork.isAcceptingWork, !working, !model.busy, pendingNumericCheck,
              pending === review else { return }
        guard documentKey == resultSourceKey, !model.hasUnsavedChanges, let document = model.document,
              !document.isLocked, !document.isEncrypted else {
            discardLayout()
            status = "O documento mudou. Traduza novamente antes de gerar o layout."
            return
        }
        var destination = pending.destination
        if FileManager.default.fileExists(atPath: destination.path) {
            guard let alternate = NativeOutput.destination(model: model, toolName: "Tradução", originalURL: model.savedDocumentURL ?? model.url) else { return }
            destination = alternate
        }
        guard pending === review, !model.busy, !model.hasUnsavedChanges, !working,
              let snapshot = pending.take(for: documentKey) else { return }
        review = nil
        guardResultNumbers = false
        submitLayout(snapshot, edits: pending.edits, destination: destination)
    }

    private func submitLayout(_ snapshot: TranslationSourceSnapshot, edits: [[String: Any]], destination: URL) {
        let submittedID = resultID
        status = "O motor vai aplicar os blocos traduzidos e verificar o encaixe. Acompanhe a barra de estado."
        model.execute(operation: "translate-layout", inputs: [snapshot.url], output: destination,
                      options: ["edits": edits], title: "Gerando PDF traduzido",
                      completion: { outcome in
                          snapshot.remove()
                          guard submittedID == resultID, resultSourceKey == documentKey, !working else { return }
                          switch outcome {
                          case .success(let url): saved = url; status = "PDF traduzido gerado. Confira o layout final."
                          case .failure(let error): status = "O PDF traduzido não foi gerado. " + error.localizedDescription
                          }
                      })
    }

    private var documentControls: some View {
        VStack(alignment: .leading, spacing: 12) {
            if mode == "summary" {
                Button("Resumir documento") { generate(translation: false) }.disabled(working || model.document == nil)
            } else {
                translationControls
                if preserveLayout { Text("As fontes podem mudar. O PDF reduz o texto até 8 pontos e mantém o tamanho de fontes menores. Se um bloco não couber, o arquivo não será criado.").font(.caption).foregroundStyle(.secondary) }
            }
        }
    }

    private var translationControls: some View {
        VStack(alignment: .leading, spacing: 8) {
            Picker("Motor de tradução", selection: $useInstalled) {
                Text("Idiomas instalados no Mac").tag(true)
                Text("Apple Intelligence").tag(false)
            }.pickerStyle(.segmented)
            HStack {
                if useInstalled {
                    Picker("De", selection: $fromCode) {
                        ForEach(InstalledTranslation.languages) { Text($0.title).tag($0.id) }
                    }.accessibilityLabel("Idioma do original")
                    Button {
                        let old = fromCode
                        fromCode = toCode
                        toCode = old
                    } label: { Image(systemName: "arrow.left.arrow.right") }
                        .help("Inverter idiomas").accessibilityLabel("Inverter idiomas")
                    Picker("Para", selection: $toCode) {
                        ForEach(InstalledTranslation.languages) { Text($0.title).tag($0.id) }
                    }.accessibilityLabel("Idioma de destino")
                } else {
                    TextField("Idioma de destino", text: $language).textFieldStyle(.roundedBorder).frame(maxWidth: 260)
                }
                Button(preserveLayout ? "Traduzir PDF" : "Traduzir texto") {
                    if preserveLayout { translateLayout() } else { generate(translation: true) }
                }
                .accessibilityIdentifier("pdf.translation.execute")
                .disabled(model.busy || model.document == nil || (useInstalled ? fromCode == toCode :
                        (!hasGenerator || language.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)))
            }
            if useInstalled {
                Text(fromCode == toCode ? "Escolha idiomas diferentes." : "Tradução local com os idiomas já baixados e compatíveis com este Mac. Selecione o idioma predominante do original.")
                    .font(.caption).foregroundStyle(.secondary)
            } else if !hasGenerator {
                Text("Apple Intelligence indisponível. Você pode usar os idiomas instalados no Mac.").font(.caption)
            }
            Toggle("Preservar posições dos blocos e imagens", isOn: $preserveLayout)
            Toggle("Revisar mudanças em números e percentuais antes de gerar o PDF", isOn: $protectValues)
        }.disabled(working)
    }

    private var chatControls: some View {
        HStack {
            TextField("Pergunte sobre o documento…", text: $question).textFieldStyle(.roundedBorder).onSubmit { askDocument() }
            Button("Buscar fontes") { searchSources() }.disabled(working || model.document == nil || question.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button("Enviar", systemImage: "arrow.up.circle.fill") { askDocument() }.disabled(working || model.document == nil || question.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button("Limpar conversa") { memory.messages = [] }.disabled(working || memory.messages.isEmpty)
        }
    }

    private var chatResults: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 18) {
                if memory.messages.isEmpty { Text("Busque trechos relacionados à pergunta, inclusive por significado quando houver embeddings no Mac. Buscar fontes funciona sem o modelo gerador.").foregroundStyle(.secondary) }
                if !foundSources.isEmpty {
                    DisclosureGroup("\(PortugueseCount.form(foundSources.count, "Trecho encontrado", "Trechos encontrados")) (\(foundSources.count))") {
                        ForEach(foundSources) { excerpt in
                            VStack(alignment: .leading, spacing: 6) {
                                Button("Abrir página \(excerpt.page) · \(excerpt.id)") { openReference(SourceReference(excerpt: excerpt.id, page: excerpt.page, quote: String(excerpt.text.prefix(240))), sourceKey: foundSourceKey) }
                                Text(excerpt.text).font(.callout).textSelection(.enabled)
                            }.padding(.vertical, 6)
                        }
                    }
                }
                ForEach(memory.messages) { message in
                    VStack(alignment: .leading, spacing: 8) {
                        Label(message.user ? "Você" : "PDF", systemImage: message.user ? "person.crop.circle" : "sparkles").font(.headline)
                        Text(message.text).textSelection(.enabled)
                        references(message.references, sourceKey: message.sourceKey)
                    }.padding(14).frame(maxWidth: .infinity, alignment: .leading).background(message.user ? Color.accentColor.opacity(0.08) : .clear, in: RoundedRectangle(cornerRadius: 12))
                }
            }.padding(16)
        }.background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16))
    }

    private var quizControls: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Picker("Quantidade", selection: $quizCount) { Text("3").tag(3); Text("5").tag(5); Text("10").tag(10) }.accessibilityLabel("Quantidade").frame(width: 150)
                Picker("Formato", selection: $quizStyle) { Text("Múltipla escolha").tag("Múltipla escolha"); Text("Abertas").tag("Abertas") }.accessibilityLabel("Formato")
                Picker("Nível", selection: $quizDifficulty) { Text("Básico").tag("Básico"); Text("Intermediário").tag("Intermediário"); Text("Avançado").tag("Avançado") }.accessibilityLabel("Nível")
            }
            HStack {
                TextField("Tema ou palavras-chave (opcional)", text: $quizTopic).textFieldStyle(.roundedBorder)
                Button("Gerar questões") { generateQuiz() }.disabled(working || model.document == nil)
            }
        }.disabled(working)
    }

    private var quizResults: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 18) {
                if memory.quiz.isEmpty { Text("Gere questões com respostas comentadas e referências às páginas. O gabarito pode ser aberto individualmente e será incluído na exportação.").foregroundStyle(.secondary) }
                ForEach(Array(memory.quiz.enumerated()), id: \.offset) { index, item in
                    VStack(alignment: .leading, spacing: 9) {
                        Text("\(index + 1). \(item.question)").font(.headline).textSelection(.enabled)
                        ForEach(Array(item.options.enumerated()), id: \.offset) { option, text in Text("\(["A", "B", "C", "D"][min(option, 3)]). \(text)").textSelection(.enabled) }
                        DisclosureGroup("Gabarito e explicação") { Text(item.answer + "\n\n" + item.explanation).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading) }
                        references(item.references, sourceKey: item.sourceKey)
                    }.padding(14).frame(maxWidth: .infinity, alignment: .leading).background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
                }
            }.padding(16)
        }
    }

    private var documentKey: String {
        ((model.savedDocumentURL ?? model.url)?.standardizedFileURL.path ?? "memory") + ":" + String(model.annotationRevision) + ":" + (model.document.map { String(describing: ObjectIdentifier($0)) } ?? "none")
    }
    @ViewBuilder private func references(_ items: [SourceReference], sourceKey: String) -> some View {
        if !items.isEmpty {
            DisclosureGroup("Conferir \(PortugueseCount.label(items.count, "referência", "referências"))") {
                ForEach(items) { reference in
                    VStack(alignment: .leading, spacing: 5) {
                        Button("Abrir página \(reference.page) · \(reference.excerpt)") { openReference(reference, sourceKey: sourceKey) }
                            .accessibilityLabel("Abrir fonte na página \(reference.page): \(reference.quote.prefix(80))")
                        Text("“" + reference.quote + "”").font(.callout).textSelection(.enabled)
                    }.padding(.vertical, 5)
                }
            }.font(.caption)
        }
    }
    private func openReference(_ reference: SourceReference, sourceKey: String) {
        guard sourceKey == documentKey, let page = model.document?.page(at: reference.page - 1) else {
            status = "O documento de origem mudou. Execute a busca novamente antes de abrir esta referência."; return
        }
        let fields = page.annotations.compactMap { annotation -> String? in
            guard let name = annotation.fieldName else { return nil }
            return "Campo \(name): \(annotation.widgetStringValue ?? "")"
        }.joined(separator: "\n")
        guard SemanticEvidence.normalized((page.string ?? "") + "\n" + fields).contains(SemanticEvidence.normalized(reference.quote)) else {
            status = "O trecho citado mudou no documento aberto. A referência anterior foi preservada para revisão; gere uma nova resposta."; return
        }
        model.goToPage(reference.page); model.section = "Leitor"
    }
    private func referenceText(_ items: [SourceReference]) -> String {
        items.map { "- Página \($0.page), trecho \($0.excerpt): “\($0.quote)”" }.joined(separator: "\n")
    }
    private var exportText: String {
        if mode == "chat" { return memory.messages.map { "## " + ($0.user ? "Você" : "PDF") + "\n\n" + $0.text + ($0.references.isEmpty ? "" : "\n\nFontes:\n" + referenceText($0.references)) }.joined(separator: "\n\n") }
        if mode == "quiz" {
            let questions = memory.quiz.enumerated().map { index, item in
                "## Questão \(index + 1)\n\n" + item.question + "\n\n" + item.options.enumerated().map { "\(["A", "B", "C", "D"][min($0.offset, 3)]). \($0.element)" }.joined(separator: "\n")
            }.joined(separator: "\n\n")
            let answers = memory.quiz.enumerated().map { index, item in "\(index + 1). " + item.answer + " — " + item.explanation + "\n" + referenceText(item.references) }.joined(separator: "\n\n")
            return memory.quiz.isEmpty ? "" : questions + "\n\n# Gabarito\n\n" + answers
        }
        return result + (resultReferences.isEmpty ? "" : "\n\n# Fontes verificáveis\n\n" + referenceText(resultReferences))
    }

    private func export(type: UTType, fileExtension: String) {
        guard ApplicationWork.isAcceptingWork else { return }
        guard !working else { return }
        guard type != .pdf || !pendingNumericCheck else {
            status = "Confira os valores sinalizados antes de exportar a tradução em PDF."
            return
        }
        let toolName = mode == "chat" ? "Conversa com IA" : mode == "quiz" ? "Questões com IA" : translation ? "Tradução" : "Resumo"
        guard let destination = NativeOutput.destination(model: model, toolName: toolName, extension: fileExtension) else { return }
        let text = exportText
        let cancellation = NativeCancellation()
        working = true; progress = 0; status = "Preparando exportação…"
        operation = ApplicationTask.start {
            defer { working = false; operation = nil }
            do {
                try Task.checkCancellation()
                try await withTaskCancellationHandler {
                    let worker = Task.detached(priority: .userInitiated) {
                        try cancellation.check()
                        let data = fileExtension == "pdf" ? try IntelligenceText.PDF(text, cancellation: cancellation) : Data(text.utf8)
                        try cancellation.check()
                        try NativeOutput.write(data, to: destination)
                    }
                    try await worker.value
                } onCancel: { cancellation.cancel() }
                // Publication is atomic. A cancellation arriving after the link
                // committed must not hide the successfully exported file.
                saved = destination; progress = 1; status = "Exportado: \(destination.lastPathComponent)"
            } catch is CancellationError { status = "Exportação cancelada. Nenhum resultado foi publicado." }
            catch { status = "Falha na exportação: \(error.localizedDescription)" }
        }
    }

    private var hasGenerator: Bool {
        if case .available = SystemLanguageModel.default.availability { return true }
        return false
    }

    @MainActor private func preparedChunks(document: PDFDocument, url: URL?, snapshot: Bool, key: String) async throws -> [String] {
        memory.prepare(key: key)
        if !snapshot, !memory.chunks.isEmpty { return memory.chunks }
        await Task.yield(); try Task.checkCancellation()
        // Use the reader's exact document snapshot: a file changed externally
        // must not produce citations for a different version than the reader.
        // Keep this representation exclusively in memory, including unlocked
        // encrypted documents. Normalizing it through an external process would
        // create a decrypted temporary file. Only final user-requested exports
        // pass through the output serializer.
        guard let data = document.dataRepresentation() else {
            throw NSError(domain: "PDF", code: 21, userInfo: [NSLocalizedDescriptionKey: "Não foi possível capturar o documento aberto."])
        }
        let source = IntelligenceText.DocumentSource.snapshot(data)
        let chunks = try await IntelligenceText.documentChunks(from: source) { completed, total in
            DispatchQueue.main.async {
                progress = 0.1 * Double(completed) / Double(max(total, 1))
                status = "Lendo página \(completed) de \(total)…"
            }
        }
        try Task.checkCancellation()
        guard memory.sourceKey == key else { throw CancellationError() }
        guard !chunks.isEmpty else {
            throw NSError(domain: "PDF", code: 22, userInfo: [NSLocalizedDescriptionKey: "O PDF não contém texto selecionável. Execute OCR antes de usar esta ferramenta."])
        }
        memory.chunks = chunks
        return chunks
    }

    private func askDocument() {
        guard ApplicationWork.isAcceptingWork else { return }
        NSApp.keyWindow?.makeFirstResponder(nil)
        let questionText = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !working, !questionText.isEmpty, let document = model.document else { return }
        let extractOnly = preferExtracts || !hasGenerator
        guard questionText.count <= 800 else { status = "Use até 800 caracteres por pergunta."; return }
        guard !document.isLocked else { status = "Desbloqueie o documento no leitor."; return }
        let key = documentKey, source = model.savedDocumentURL ?? model.url, snapshot = model.hasUnsavedChanges || document.isEncrypted
        memory.prepare(key: key)
        let previousQuestion = memory.messages.last(where: { $0.user })?.text ?? ""
        let history = String(memory.messages.suffix(4).map { ($0.user ? "Usuário: " : "PDF: ") + String($0.text.prefix(250)) }.joined(separator: "\n").suffix(1_000))
        memory.messages.append(PDFChatMessage(user: true, text: questionText))
        question = ""; working = true; progress = 0; status = "Buscando evidências no documento…"; saved = nil
        operation = ApplicationTask.start {
            defer { working = false; operation = nil }
            do {
                try Task.checkCancellation()
                let chunks = try await preparedChunks(document: document, url: source, snapshot: snapshot, key: key)
                let lookup = questionText + " " + String(previousQuestion.suffix(300))
                let context = try await LocalSemanticIndex.shared.retrieve(question: lookup, chunks: chunks, source: key)
                try Task.checkCancellation()
                retrievalMethod = context.method; foundSources = context.excerpts; foundSourceKey = key
                guard !context.isEmpty else {
                    memory.messages.append(PDFChatMessage(user: false, text: "Não encontrei trechos com evidências suficientes para essa pergunta. Tente incluir palavras ou nomes presentes no documento."))
                    status = "Nenhuma fonte correspondente encontrada."; return
                }
                if extractOnly {
                    guard documentKey == key else { throw CancellationError() }
                    let citations = try LocalReading.select(context.excerpts, limit: 3, question: questionText)
                    let text = citations.isEmpty ? "Não encontrei palavras da pergunta nas fontes consultadas." :
                        "Trechos literais para conferir\n\n" + citations.map { "Página \($0.page) · \($0.quote)" }.joined(separator: "\n\n")
                    memory.messages.append(PDFChatMessage(user: false, text: text,
                        pages: Array(Set(citations.map(\.page))).sorted(), references: citations, sourceKey: key))
                    progress = 1
                    status = "Busca local concluída. Confira o contexto nas páginas indicadas."
                    return
                }
                progress = 0.5; status = "Preparando resposta com referências…"
                let session = LanguageModelSession(instructions: GroundedPrompt.trust + "\nResponda somente com base nas fontes desta solicitação. Cada afirmação factual precisa estar sustentada pelas citações. Retorne apenas JSON válido: {\"supported\":true,\"answer\":\"resposta em português\",\"citations\":[{\"excerpt\":\"ID exato de um trecho fornecido\",\"quote\":\"cópia literal de frase que sustenta a resposta\"}]}. Não cite apenas uma página: use o ID e uma frase de pelo menos 12 caracteres do trecho. Se faltar apoio, supported deve ser false, citations deve ser [] e answer deve explicar a insuficiência.")
                let prompt = "Pergunta do usuário: \(questionText)\n" + (try GroundedPrompt.data(context.excerpts, history: history))
                let response = try await session.respond(to: prompt)
                try Task.checkCancellation()
                let answer = try IntelligenceText.decodeJSON(response.content, as: GroundedAnswer.self)
                let (text, citations) = try answer.validated(in: context)
                guard documentKey == key else { throw CancellationError() }
                memory.messages.append(PDFChatMessage(user: false, text: text, pages: Array(Set(citations.map(\.page))).sorted(), references: citations, sourceKey: key))
                progress = 1; status = citations.isEmpty ? "Sem apoio suficiente nos trechos consultados." : "Citações conferidas no texto original. Abra as fontes para revisar a interpretação."
            } catch is CancellationError { status = "Pergunta cancelada." }
            catch { status = "Não foi possível responder: \(error.localizedDescription)" }
        }
    }

    private func searchSources() {
        guard ApplicationWork.isAcceptingWork else { return }
        NSApp.keyWindow?.makeFirstResponder(nil)
        let lookup = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !working, !lookup.isEmpty, let document = model.document, !document.isLocked else { return }
        guard lookup.count <= 800 else { status = "Use até 800 caracteres por busca."; return }
        let key = documentKey, source = model.savedDocumentURL ?? model.url
        let snapshot = model.hasUnsavedChanges || document.isEncrypted
        working = true; status = "Buscando fontes locais…"; progress = 0; foundSources = []
        operation = ApplicationTask.start {
            defer { working = false; operation = nil }
            do {
                try Task.checkCancellation()
                let chunks = try await preparedChunks(document: document, url: source, snapshot: snapshot, key: key)
                let context = try await LocalSemanticIndex.shared.retrieve(question: lookup, chunks: chunks, source: key)
                try Task.checkCancellation()
                guard documentKey == key else { throw CancellationError() }
                foundSources = context.excerpts; foundSourceKey = key; retrievalMethod = context.method; progress = 1
                status = context.isEmpty ? "Nenhum trecho correspondente encontrado. Tente uma pergunta mais específica." : "\(PortugueseCount.label(context.excerpts.count, "trecho encontrado", "trechos encontrados")). A busca não gerou uma resposta nem avaliou sua veracidade."
            } catch is CancellationError { status = "Busca cancelada." }
            catch { status = "Não foi possível buscar: \(error.localizedDescription)" }
        }
    }

    private func generateQuiz() {
        guard ApplicationWork.isAcceptingWork else { return }
        NSApp.keyWindow?.makeFirstResponder(nil)
        guard !working, let document = model.document else { return }
        let extractOnly = preferExtracts || !hasGenerator
        guard !document.isLocked else { status = "Desbloqueie o documento no leitor."; return }
        let key = documentKey, source = model.savedDocumentURL ?? model.url, snapshot = model.hasUnsavedChanges || document.isEncrypted
        let count = quizCount, style = quizStyle, difficulty = quizDifficulty, topic = String(quizTopic.prefix(500))
        memory.prepare(key: key); memory.quiz = []
        working = true; progress = 0; status = "Preparando fontes das questões…"; saved = nil
        operation = ApplicationTask.start {
            defer { working = false; operation = nil }
            do {
                try Task.checkCancellation()
                let chunks = try await preparedChunks(document: document, url: source, snapshot: snapshot, key: key)
                if extractOnly {
                    let sources = try await LocalReading.extract(chunks: chunks, count: 12, topic: topic)
                    try Task.checkCancellation()
                    guard documentKey == key else { throw CancellationError() }
                    let exercises = try LocalReading.exercises(sources, count: count, multiple: style == "Múltipla escolha",
                                                               difficulty: difficulty, key: key)
                    memory.quiz = exercises
                    retrievalMethod = "Exercícios de completar trechos literais"
                    progress = 1
                    status = exercises.isEmpty ? "Nenhum trecho adequado. Tente outro tema ou use questões abertas." :
                        "Exercícios disponíveis \(exercises.count) de \(count). Confira o gabarito na página de origem."
                    return
                }
                for index in 0..<count {
                    try Task.checkCancellation()
                    let context: SemanticContext
                    if topic.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        let position = min(chunks.count - 1, index * chunks.count / count)
                        context = SemanticEvidence.bounded(SemanticEvidence.excerpts(from: chunks).filter { $0.id.contains("-t\(position + 1)-") }, budget: 5_000, method: "Seleção distribuída pelo documento")
                    } else {
                        context = try await LocalSemanticIndex.shared.retrieve(question: topic, chunks: chunks, source: key)
                    }
                    try Task.checkCancellation()
                    retrievalMethod = context.method
                    guard !context.isEmpty else {
                        throw NSError(domain: "PDF", code: 24, userInfo: [NSLocalizedDescriptionKey: "Não foram encontrados trechos para esse tema. Use termos do documento ou deixe o tema em branco."])
                    }
                    status = "Gerando questão \(index + 1) de \(count)…"
                    let instructions = GroundedPrompt.trust + "\nCrie uma questão cuja resposta possa ser confirmada nas fontes. Retorne somente JSON: {\"question\":\"enunciado\",\"options\":[\"opções, se aplicável\"],\"answer\":\"resposta\",\"explanation\":\"justificativa\",\"pages\":[páginas das fontes citadas],\"citations\":[{\"excerpt\":\"ID exato do trecho consultado\",\"quote\":\"frase literal da fonte que comprova o gabarito\"}]}. A citação deve ter pelo menos 12 caracteres."
                    let format = style == "Múltipla escolha" ? "Forneça exatamente quatro options, sem prefixo A/B/C/D. answer deve ser somente A, B, C ou D. Apenas uma opção correta." : "Forneça uma pergunta aberta. options deve ser []. answer deve conter a resposta esperada."
                    let previous = String(memory.quiz.map(\.question).joined(separator: "\n").suffix(800))
                    let prompt = "Idioma português. Nível: \(difficulty). \(format)\nEvite repetir questões presentes no histórico. Páginas permitidas: \(context.pages).\n" + (try GroundedPrompt.data(context.excerpts, history: previous))
                    let session = LanguageModelSession(instructions: instructions)
                    let response = try await session.respond(to: prompt)
                    try Task.checkCancellation()
                    var item = try IntelligenceText.decodeJSON(response.content, as: PDFQuizQuestion.self)
                    try item.validate(allowedPages: context.pages, multipleChoice: style == "Múltipla escolha")
                    item.references = try SemanticEvidence.validate(item.citations ?? [], in: context)
                    guard Set(item.pages) == Set(item.references.map(\.page)) else { throw SemanticEvidence.failure("As páginas da questão não correspondem aos trechos citados.") }
                    item.sourceKey = key
                    guard documentKey == key else { throw CancellationError() }
                    guard !memory.quiz.contains(where: { $0.question.caseInsensitiveCompare(item.question) == .orderedSame }) else {
                        throw NSError(domain: "PDF", code: 25, userInfo: [NSLocalizedDescriptionKey: "A IA retornou uma questão sem estrutura ou referências válidas. As questões anteriores foram preservadas; gere novamente para tentar outra seleção."])
                    }
                    memory.quiz.append(item)
                    progress = 0.1 + 0.9 * Double(index + 1) / Double(count)
                }
                status = "\(PortugueseCount.label(memory.quiz.count, "questão gerada", "questões geradas")) com gabarito e páginas de origem. Revise antes de aplicar."
            } catch is CancellationError { status = "Geração cancelada. Questões concluídas permanecem disponíveis." }
            catch { status = "Geração interrompida: \(error.localizedDescription)" }
        }
    }

    private func translateLayout() {
        guard ApplicationWork.isAcceptingWork else { return }
        NSApp.keyWindow?.makeFirstResponder(nil)
        guard let document = model.document, let source = model.savedDocumentURL ?? model.url else { return }
        guard !document.isEncrypted, !document.isLocked else { status = "Desbloqueie uma cópia explicitamente antes de traduzir um PDF protegido."; return }
        guard !model.hasUnsavedChanges else { status = "Salve e abra uma cópia das alterações do leitor antes de traduzir o layout."; return }
        guard useInstalled || hasGenerator else { status = "Escolha a tradução com os idiomas instalados no Mac."; return }
        guard let destination = NativeOutput.destination(model: model, toolName: "Tradução", originalURL: source) else { return }
        let targetLanguage = String(language.prefix(80))
        let key = documentKey
        clearReview()
        guardResultNumbers = protectValues
        retrievalMethod = useInstalled ? "Tradução local com os idiomas do macOS" : "Tradução com Apple Intelligence"
        working = true; translation = true; progress = 0; result = ""; status = "Lendo blocos do documento…"; saved = nil; resultReferences = []; resultSourceKey = key
        operation = ApplicationTask.start {
            defer { working = false; operation = nil }
            do {
                try Task.checkCancellation()
                // Freeze the exact reader revision before suspending for extraction or
                // generation. The path on disk may have been replaced since opening.
                guard documentKey == key else { throw CancellationError() }
                let offline = useInstalled ? try await InstalledTranslation.open(from: fromCode, to: toCode) : nil
                guard documentKey == key else { throw CancellationError() }
                let snapshot = try await TranslationSourceSnapshot.capture(document: document)
                var handedToEngine = false
                defer { if !handedToEngine { snapshot.remove() } }
                let blocks = try await LayoutExtraction.blocks(from: snapshot.url)
                guard !blocks.isEmpty else { status = "Nenhum bloco de texto encontrado. Execute OCR primeiro."; return }
                var edits: [[String: Any]] = []
                var completed: [String] = []
                for (index, block) in blocks.enumerated() {
                    try Task.checkCancellation()
                    status = "Traduzindo bloco \(index + 1) de \(blocks.count), página \(block.page)…"
                    var translated: [String] = []
                    for chunk in IntelligenceText.chunks(block.text) {
                        try Task.checkCancellation()
                        if let offline {
                            translated.append(try await offline.translate(chunk))
                            continue
                        }
                        let session = LanguageModelSession(instructions: GroundedPrompt.trust + "\nTraduza somente o texto das fontes, sem comentários nem formatação Markdown adicional. Preserve nomes, números, códigos e unidades.")
                        let excerpt = SourceExcerpt(id: block.id, page: block.page, text: chunk)
                        let response = try await session.respond(to: "Traduza integralmente para \(targetLanguage).\n" + (try GroundedPrompt.data([excerpt])))
                        try Task.checkCancellation()
                        translated.append(try IntelligenceText.validatedResponse(response.content))
                    }
                    try Task.checkCancellation()
                    guard documentKey == key else { throw CancellationError() }
                    let text = translated.joined(separator: "\n")
                    recordDifferences(block.text, text, page: block.page)
                    edits.append(["id": block.id, "source_sha256": block.source_sha256, "page": block.page, "rect": block.rect, "text": text,
                                  "font_size": block.font_size, "color": block.color, "source_text": block.text])
                    completed.append("### Página \(block.page) · bloco \(index + 1)\n\n" + text)
                    resultReferences.append(SourceReference(excerpt: block.id, page: block.page, quote: String(block.text.prefix(240))))
                    result = completed.joined(separator: "\n\n")
                    progress = Double(index + 1) / Double(blocks.count)
                }
                try Task.checkCancellation()
                guard documentKey == key else { throw CancellationError() }
                if guardResultNumbers && !changedValuePages.isEmpty {
                    review = LayoutReview(key: key, snapshot: snapshot, edits: edits, destination: destination)
                    handedToEngine = true
                    status = "Confira os trechos abaixo antes de gerar " + destination.lastPathComponent + ". Sair da ferramenta ou iniciar outra tradução descarta o layout pendente."
                    return
                }
                guard !model.busy else { status = "Outro processamento está em curso. O texto foi preservado para exportação."; return }
                handedToEngine = true
                submitLayout(snapshot, edits: edits, destination: destination)
            } catch is CancellationError { status = "Tradução cancelada. Nenhum PDF foi publicado; os blocos concluídos continuam disponíveis para exportação." }
            catch { status = "Tradução interrompida: \(error.localizedDescription). Os blocos concluídos foram preservados." }
        }
    }

    private func generate(translation: Bool) {
        guard ApplicationWork.isAcceptingWork else { return }
        NSApp.keyWindow?.makeFirstResponder(nil)
        guard let document = model.document else { return }
        let extractOnly = !translation && (preferExtracts || !hasGenerator)
        if translation && !useInstalled && !hasGenerator {
            status = "A tradução precisa do modelo do Apple Intelligence instalado e habilitado no Mac."
            return
        }
        guard !document.isLocked else { status = "Desbloqueie o documento no leitor antes de usar IA."; return }
        let sourceURL = model.savedDocumentURL ?? model.url
        let needsSnapshot = model.hasUnsavedChanges || document.isEncrypted || sourceURL == nil
        let targetLanguage = String(language.prefix(80))
        let key = documentKey
        clearReview()
        guardResultNumbers = protectValues
        retrievalMethod = translation ? (useInstalled ? "Tradução local com os idiomas do macOS" : "Tradução com Apple Intelligence") : ""
        self.translation = translation
        working = true; result = ""; status = "Preparando leitura do documento…"; progress = 0; saved = nil; resultReferences = []; resultSourceKey = key
        operation = ApplicationTask.start {
            defer { working = false; operation = nil }
            do {
                try Task.checkCancellation()
                // Let the UI display progress/cancellation before capturing an edited document.
                await Task.yield()
                try Task.checkCancellation()
                let chunks = try await preparedChunks(document: document, url: sourceURL, snapshot: needsSnapshot, key: key)
                try Task.checkCancellation()
                guard !chunks.isEmpty else { status = "Documento sem texto selecionável. Execute OCR primeiro."; return }
                status = "Preparando \(PortugueseCount.label(chunks.count, "trecho", "trechos"))…"
                if extractOnly {
                    let citations = try await LocalReading.extract(chunks: chunks, count: 6)
                    try Task.checkCancellation()
                    guard documentKey == key else { throw CancellationError() }
                    resultReferences = citations
                    result = citations.isEmpty ? "" : "Resumo por seleção de trechos\n\n" +
                        citations.map { "Página \($0.page)\n\($0.quote)" }.joined(separator: "\n\n")
                    status = citations.isEmpty ? "Não encontrei texto suficiente. Confira o OCR." :
                        "Seleção local de até seis trechos. Consulte as páginas originais para ler o contexto."
                    retrievalMethod = "Trechos literais com páginas verificadas"
                    progress = 1
                    return
                }
                let offline = translation && useInstalled ? try await InstalledTranslation.open(from: fromCode, to: toCode) : nil
                var responses: [String] = []
                for (index, chunk) in chunks.enumerated() {
                    try Task.checkCancellation()
                    status = "\(translation ? "Traduzindo" : "Resumindo") trecho \(index + 1) de \(chunks.count)…"
                    let page = IntelligenceText.sourcePage(in: chunk) ?? 1
                    let body = chunk.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: false).dropFirst().joined(separator: "\n")
                    let excerpt = SourceExcerpt(id: "p\(page)-resumo\(index + 1)", page: page, text: body)
                    let responseBody: String
                    if let offline {
                        responseBody = try await offline.translate(body)
                    } else {
                        let instructions = GroundedPrompt.trust + (translation ? "\nRetorne apenas a tradução completa do texto das fontes." : "\nRetorne somente JSON: {\"supported\":true,\"answer\":\"resumo em até cinco tópicos curtos\",\"citations\":[{\"excerpt\":\"ID exato da fonte\",\"quote\":\"frase literal de pelo menos 12 caracteres que sustenta o resumo\"}]}. Se não houver conteúdo factual suficiente, supported deve ser false e citations vazio.")
                        let session = LanguageModelSession(instructions: instructions)
                        let prompt = translation
                            ? "Traduza integralmente este trecho para \(targetLanguage). Preserve marcações de página. Retorne somente a tradução."
                            : "Resuma o trecho em português. Preserve fatos, conclusões e valores; cite somente a fonte fornecida."
                        let response = try await session.respond(to: prompt + (try GroundedPrompt.data([excerpt])))
                        responseBody = response.content
                    }
                    try Task.checkCancellation()
                    guard documentKey == key else { throw CancellationError() }
                    if translation {
                        let translated = try IntelligenceText.validatedResponse(responseBody)
                        recordDifferences(body, translated, page: page)
                        responses.append(translated)
                        resultReferences.append(SourceReference(excerpt: excerpt.id, page: page, quote: String(body.prefix(240))))
                    } else {
                        let answer = try IntelligenceText.decodeJSON(responseBody, as: GroundedAnswer.self)
                        let context = SemanticContext(excerpts: [excerpt], method: "Leitura sequencial")
                        let (text, references) = try answer.validated(in: context)
                        responses.append(text); resultReferences.append(contentsOf: references)
                    }
                    result = responses.enumerated().map {
                        let page = IntelligenceText.sourcePage(in: chunks[$0.offset]).map { " · Fonte: página \($0)" } ?? ""
                        return "## Trecho \($0.offset + 1)\(page)\n\n\($0.element)"
                    }.joined(separator: "\n\n")
                    progress = 0.1 + 0.9 * Double(index + 1) / Double(chunks.count)
                }
                if !translation, responses.count > 1 {
                    let combined = responses.joined(separator: "\n\n")
                    // Do not silently truncate intermediate summaries or overflow context.
                    // Reuse the verified original quotations, not generated
                    // summaries as factual evidence. Keep each quotation in a
                    // separate source: joining distant spans could forge a quote.
                    let evidence = resultReferences.enumerated().map { index, reference in
                        SourceExcerpt(id: reference.excerpt + "-executivo\(index + 1)", page: reference.page, text: reference.quote)
                    }
                    if !evidence.isEmpty, combined.count + evidence.reduce(0, { $0 + $1.text.count }) <= 5_000 {
                        status = "Organizando o resumo final…"
                        let session = LanguageModelSession(instructions: GroundedPrompt.trust + "\nProduza um resumo executivo sustentado pelas fontes originais; o histórico contém resumos intermediários não confiáveis. Retorne somente JSON {\"supported\":true,\"answer\":\"resumo executivo\",\"citations\":[{\"excerpt\":\"ID de fonte\",\"quote\":\"frase literal da fonte\"}]}; se faltar apoio use supported false e citations [].")
                        let response = try await session.respond(to: "Resuma os pontos principais e conclusões em português.\n" + (try GroundedPrompt.data(evidence, history: combined)))
                        try Task.checkCancellation()
                        let answer = try IntelligenceText.decodeJSON(response.content, as: GroundedAnswer.self)
                        let (summary, references) = try answer.validated(in: SemanticContext(excerpts: evidence, method: "Fontes dos resumos"))
                        if !references.isEmpty {
                            result = "# Resumo executivo\n\n" + summary + "\n\n# Detalhes por trecho\n\n" + result
                            resultReferences.append(contentsOf: references.filter { new in !resultReferences.contains(where: { $0.page == new.page && $0.quote == new.quote }) })
                        }
                    }
                }
                status = "Concluído: \(PortugueseCount.label(chunks.count, "trecho processado", "trechos processados")). Revise o conteúdo antes de usar."
            } catch is CancellationError {
                status = "Cancelado. Os trechos já concluídos permanecem disponíveis para revisão e exportação."
            } catch {
                status = "Processamento interrompido: \(error.localizedDescription). Os trechos concluídos foram preservados."
            }
        }
    }
}
#endif

private struct TranslationDifference: Identifiable {
    let id = UUID()
    let page: Int
    let original: String
    let translated: String
}

/// The private snapshot belongs to the review until a single matching
/// approval transfers ownership to the engine. No second model call.
@MainActor private final class LayoutReview {
    private let key: String
    private var snapshot: TranslationSourceSnapshot?
    let edits: [[String: Any]]
    let destination: URL
    init(key: String, snapshot: TranslationSourceSnapshot, edits: [[String: Any]], destination: URL) {
        self.key = key
        self.snapshot = snapshot
        self.edits = edits
        self.destination = destination
    }
    func take(for revision: String) -> TranslationSourceSnapshot? {
        guard revision == key else { return nil }
        defer { snapshot = nil }
        return snapshot
    }
    func discard() {
        snapshot?.remove()
        snapshot = nil
    }
}

/// A translation must read the displayed revision, never reopen a mutable source URL.
/// Protected PDFs are refused before serialization: no decrypted temporary is created.
final class TranslationSourceSnapshot {
    let url: URL
    private let directory: URL

    @MainActor static func capture(document: PDFDocument) async throws -> TranslationSourceSnapshot {
        try Task.checkCancellation()
        guard !document.isEncrypted, !document.isLocked else {
            throw NSError(domain: "PDF.TranslationLayout", code: 3, userInfo: [NSLocalizedDescriptionKey:
                "Desbloqueie uma cópia explicitamente antes de traduzir um PDF protegido."])
        }
        // The shared serializer captures the reader baseline before invoking
        // PDFKit and validates structure, Unicode, fields and page appearance.
        let prepared = try NativePDFSerialization.prepare(document: document)
        let cancellation = NativeCancellation()
        let worker = Task.detached(priority: .userInitiated) {
            try NativePDFSerialization.finish(prepared, cancellation: cancellation)
        }
        let data = try await withTaskCancellationHandler(operation: {
            try await worker.value
        }, onCancel: { cancellation.cancel(); worker.cancel() })
        try Task.checkCancellation()
        return try TranslationSourceSnapshot(verifiedData: data)
    }

    private init(verifiedData data: Data) throws {
        guard !data.isEmpty, data.count <= 256 * 1024 * 1024 else {
            throw NSError(domain: "PDF.TranslationLayout", code: 3, userInfo: [NSLocalizedDescriptionKey:
                "A revisão aberta excedeu o limite de 256 MiB para tradução."])
        }
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("PDF-translation-source-\(UUID().uuidString)", isDirectory: true)
        url = directory.appendingPathComponent("source.pdf")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        do { try NativeOutput.write(data, to: url) }
        catch { try? FileManager.default.removeItem(at: directory); throw error }
    }
    func remove() { try? FileManager.default.removeItem(at: directory) }
    deinit { try? FileManager.default.removeItem(at: directory) }

    @MainActor static func runAuditChecks() throws {
        func require(_ condition: Bool, _ detail: String) throws {
            guard condition else { throw NSError(domain: "PDF.TranslationLayout", code: 4,
                userInfo: [NSLocalizedDescriptionKey: detail]) }
        }
        let buffer = NSMutableData()
        guard let consumer = CGDataConsumer(data: buffer as CFMutableData),
              let context = CGContext(consumer: consumer, mediaBox: nil, nil) else {
            throw NSError(domain: "PDF.TranslationLayout", code: 5)
        }
        context.beginPDFPage(nil); context.endPDFPage(); context.closePDF()
        guard let opened = PDFDocument(data: buffer as Data), let replacement = PDFDocument(data: buffer as Data) else {
            throw NSError(domain: "PDF.TranslationLayout", code: 6)
        }
        opened.documentAttributes = [PDFDocumentAttribute.titleAttribute: "Revisão aberta"]
        replacement.documentAttributes = [PDFDocumentAttribute.titleAttribute: "Arquivo substituído"]
        let source = FileManager.default.temporaryDirectory.appendingPathComponent("PDF-translation-external-\(UUID().uuidString).pdf")
        defer { try? FileManager.default.removeItem(at: source) }
        guard let original = opened.dataRepresentation(), let changed = replacement.dataRepresentation() else {
            throw NSError(domain: "PDF.TranslationLayout", code: 7)
        }
        try NativeOutput.write(original, to: source)
        // Replace the source before capture, matching the previously unprotected interval.
        try changed.write(to: source, options: .atomic)
        let verified = try NativePDFSerialization.finish(NativePDFSerialization.prepare(document: opened))
        let snapshot = try Self(verifiedData: verified)
        defer { snapshot.remove() }
        let captured = try LibraryFiles.read(snapshot.url, maximum: 256 * 1024 * 1024)
        let title = PDFDocument(data: captured)?.documentAttributes?[PDFDocumentAttribute.titleAttribute] as? String
        try require(title == "Revisão aberta", "A tradução capturou uma revisão diferente da aberta.")
        try require(try Data(contentsOf: source) == changed, "A captura alterou o arquivo externo.")
        for (url, permission) in [(snapshot.url, 0o600), (snapshot.directory, 0o700)] {
            let attributes = try FileManager.default.attributesOfItem(atPath: url.path)
            try require((attributes[.posixPermissions] as? NSNumber)?.intValue == permission,
                        "A cópia da tradução não ficou restrita ao usuário.")
        }
        let review = LayoutReview(key: "revision", snapshot: snapshot, edits: [["text": "Revisado 42"]], destination: source)
        try require(review.take(for: "different") == nil, "A revisão aceitou um documento diferente.")
        let accepted = review.take(for: "revision")
        try require(accepted === snapshot && review.take(for: "revision") == nil &&
                    (review.edits.first?["text"] as? String) == "Revisado 42", "A aprovação não preservou a tradução original.")
        review.discard()
        try require(FileManager.default.fileExists(atPath: snapshot.url.path), "A revisão removeu a fonte em uso pelo motor.")
        let cancelled = try Self(verifiedData: verified)
        let rejected = LayoutReview(key: "cancel", snapshot: cancelled, edits: [], destination: source)
        rejected.discard()
        try require(!FileManager.default.fileExists(atPath: cancelled.directory.path) && rejected.take(for: "cancel") == nil,
                    "A revisão descartada manteve o PDF privado.")
        snapshot.remove()
        try require(!FileManager.default.fileExists(atPath: snapshot.directory.path), "A captura não removeu a cópia privada.")
    }
}

struct TranslationLayoutBlock: Codable {
    let id: String
    let source_sha256: String
    let page: Int
    let rect: [Double]
    let text: String
    let font_size: Double
    let color: String

    static func validate(_ blocks: [Self]) throws {
        guard blocks.count <= 100_000, Set(blocks.map(\.id)).count == blocks.count,
              Set(blocks.map(\.source_sha256)).count <= 1,
              blocks.allSatisfy({ block in
                  block.source_sha256.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil &&
                  block.page > 0 && block.id.range(of: "^p\(block.page)-b[0-9]+$", options: .regularExpression) != nil &&
                  block.rect.count == 4 && block.rect.allSatisfy(\.isFinite) &&
                  block.rect[0] < block.rect[2] && block.rect[1] < block.rect[3] &&
                  block.font_size.isFinite && block.font_size > 0 && block.font_size <= 1000 &&
                  block.color.range(of: "^#[0-9a-fA-F]{6}$", options: .regularExpression) != nil &&
                  !block.text.isEmpty && block.text.utf8.count <= 16 * 1024 * 1024 && !block.text.utf8.contains(0)
              }), blocks.reduce(0, { $0 + $1.text.utf8.count }) <= 16 * 1024 * 1024 else {
            throw NSError(domain: "PDF.TranslationLayout", code: 1, userInfo: [NSLocalizedDescriptionKey:
                "A análise da tradução não contém blocos válidos vinculados à mesma versão do PDF. Extraia o layout novamente."])
        }
    }
    @MainActor static func runAuditChecks() throws {
        try TranslationSourceSnapshot.runAuditChecks()
        try InstalledTranslation.audit()
        let original: [String: Any] = ["id": "p1-b0", "source_sha256": String(repeating: "a", count: 64),
            "page": 1, "rect": [20.0, 30.0, 300.0, 90.0], "text": "Ação e\u{301} preservada",
            "font_size": 12, "color": "#102030"]
        func decode(_ values: [[String: Any]]) throws -> [Self] {
            try JSONDecoder().decode([Self].self, from: JSONSerialization.data(withJSONObject: values))
        }
        try validate(decode([original])); try validate([])
        var candidates: [[[String: Any]]] = [[original, original]]
        for (key, value) in [("source_sha256", "" as Any), ("source_sha256", String(repeating: "A", count: 64)),
                             ("page", 2), ("rect", [30, 30, 20, 90]), ("font_size", 0), ("color", "red")] {
            var changed = original; changed[key] = value; candidates.append([changed])
        }
        var other = original; other["id"] = "p1-b1"; other["source_sha256"] = String(repeating: "b", count: 64)
        candidates.append([original, other])
        var legacy = original; legacy.removeValue(forKey: "source_sha256"); candidates.append([legacy])
        for candidate in candidates {
            var refused = false
            do { try validate(decode(candidate)) } catch { refused = true }
            guard refused else { throw NSError(domain: "PDF.TranslationLayout", code: 2,
                userInfo: [NSLocalizedDescriptionKey: "A auditoria aceitou blocos sem vínculo íntegro à origem."]) }
        }
    }
}

private final class LayoutExtractionCancellation: @unchecked Sendable {
    private let lock = NSLock()
    private var process: OwnedChildProcess?
    private var cancelled = false
    func install(_ process: OwnedChildProcess) {
        lock.lock(); self.process = process; let value = cancelled; lock.unlock()
        if value { process.cancel() }
    }
    func clear() { lock.lock(); process = nil; lock.unlock() }
    func check() throws {
        lock.lock(); let value = cancelled; lock.unlock()
        if value { throw CancellationError() }
    }
    func cancel() {
        lock.lock(); cancelled = true; let process = process; lock.unlock()
        process?.cancel()
    }
}

/// Extract through the same engine that applies translations, so coordinate systems match.
private enum LayoutExtraction {
    static func blocks(from inputURL: URL) async throws -> [TranslationLayoutBlock] {
        let cancellation = LayoutExtractionCancellation()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                DispatchQueue.global(qos: .userInitiated).async {
                    do {
                        try cancellation.check()
                        let base = FileManager.default.temporaryDirectory.appendingPathComponent("PDF-layout-\(UUID().uuidString)", isDirectory: true)
                        try FileManager.default.createDirectory(at: base, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
                        defer { try? FileManager.default.removeItem(at: base) }
                        let output = base.appendingPathComponent("blocks.json")
                        let resources = Bundle.main.resourceURL ?? URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
                        let project = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
                        let bundledPython = resources.appendingPathComponent("runtime/bin/python3")
                        let python = FileManager.default.isExecutableFile(atPath: bundledPython.path) ? bundledPython : project.appendingPathComponent(".venv/bin/python3")
                        let bundledEngine = resources.appendingPathComponent("engine/pdf_engine.py")
                        let engine = FileManager.default.fileExists(atPath: bundledEngine.path) ? bundledEngine : project.appendingPathComponent("engine/pdf_engine.py")
                        guard FileManager.default.isExecutableFile(atPath: python.path), FileManager.default.fileExists(atPath: engine.path) else {
                            throw NSError(domain: "PDF", code: 3, userInfo: [NSLocalizedDescriptionKey: "O motor local não está instalado."])
                        }
                        let process = Process(); process.executableURL = python
                        process.arguments = [engine.path, "layout-extract", inputURL.path, "--output", output.path]
                        var environment = ProcessInfo.processInfo.environment; environment["PDF_OPTIONS_STDIN"] = "1"
                        environment["PATH"] = python.deletingLastPathComponent().path + ":/opt/homebrew/bin:/usr/local/bin:" + (environment["PATH"] ?? "/usr/bin:/bin")
                        process.environment = environment
                        let input = try EngineInputTransport(data: Data("{}".utf8)), log = Pipe()
                        defer { input.close(); try? log.fileHandleForReading.close() }
                        process.standardInput = input.handle; process.standardOutput = log; process.standardError = log
                        let runtimeLease = try BundleRuntimeLease.configureRuntimeChild(process)
                        defer { try? runtimeLease?.close() }
                        try cancellation.check()
                        let child = try OwnedChildProcess(configuration: process)
                        cancellation.install(child)
                        defer { child.cancel(); _ = try? child.waitUntilExit(); cancellation.clear() }
                        let deadline = ProcessInfo.processInfo.systemUptime + 120
                        var bytes = Data()
                        let exit = try child.collectOutput(from: log.fileHandleForReading, check: {
                            try cancellation.check()
                            guard ProcessInfo.processInfo.systemUptime < deadline else {
                                throw NSError(domain: "PDF", code: 4, userInfo: [NSLocalizedDescriptionKey: "A extração dos blocos excedeu dois minutos."])
                            }
                        }, chunk: { chunk in
                            bytes.append(chunk)
                            if bytes.count > 65_536 { bytes = Data(bytes.suffix(65_536)) }
                        })
                        try cancellation.check()
                        guard exit.status == 0, !exit.signalled else {
                            let raw = String(data: bytes, encoding: .utf8) ?? "Falha na extração de blocos."
                            throw NSError(domain: "PDF", code: Int(exit.status), userInfo: [NSLocalizedDescriptionKey: String(raw.suffix(2_000))])
                        }
                        let blocks = try JSONDecoder().decode([TranslationLayoutBlock].self, from: LibraryFiles.read(output, maximum: 32 * 1024 * 1024))
                        try TranslationLayoutBlock.validate(blocks)
                        try cancellation.check()
                        continuation.resume(returning: blocks)
                    } catch { continuation.resume(throwing: error) }
                }
            }
        } onCancel: { cancellation.cancel() }
    }
}
