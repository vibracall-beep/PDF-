import Foundation
import Translation

/// One route per document. Never change models, download a pack or send text
/// to another service partway through a translation.
@MainActor final class InstalledTranslation {
    struct Language: Hashable, Identifiable {
        let id: String
        let title: String
        init(_ id: String, _ title: String) { self.id = id; self.title = title }
    }
    static let languages = [
        Language("pt-BR","Português (Brasil)"), Language("en-US","Inglês"),
        Language("es-ES","Espanhol"), Language("fr-FR","Francês"),
        Language("de-DE","Alemão"), Language("it-IT","Italiano"),
        Language("ja-JP","Japonês"), Language("ko-KR","Coreano"),
        Language("zh-Hans","Chinês simplificado"), Language("nl-NL","Holandês"),
        Language("ru-RU","Russo"), Language("ar","Árabe")
    ]
    private let session: TranslationSession
    private static func failure(_ reason: String) -> NSError {
        NSError(domain: "PDF.InstalledTranslation", code: 1, userInfo: [NSLocalizedDescriptionKey: reason])
    }
    static func pair(_ source: String, _ destination: String) throws -> (Locale.Language, Locale.Language) {
        guard source != destination, languages.contains(where: { $0.id == source }),
              languages.contains(where: { $0.id == destination }) else {
            throw failure("Escolha dois idiomas diferentes na lista.")
        }
        return (Locale.Language(identifier: source), Locale.Language(identifier: destination))
    }
    private init(source: Locale.Language, target: Locale.Language) {
        session = TranslationSession(installedSource: source, target: target)
    }
    static func open(from: String, to: String) async throws -> InstalledTranslation {
        let (source, target) = try pair(from, to)
        let availability = await LanguageAvailability().status(from: source, to: target)
        try Task.checkCancellation()
        switch availability {
        case .installed: return InstalledTranslation(source: source, target: target)
        case .supported: throw failure("Baixe os dois idiomas de tradução no macOS e tente novamente. O PDF não baixa idiomas automaticamente.")
        case .unsupported: throw failure("O macOS não oferece este par de idiomas. Escolha outro par ou o Apple Intelligence, se disponível.")
        @unknown default: throw failure("Não foi possível verificar os idiomas de tradução no Mac.")
        }
    }

    func translate(_ original: String) async throws -> String {
        try Task.checkCancellation()
        guard original.contains(where: \.isLetter) else { return original }
        let response = try await session.translate(original)
        try Task.checkCancellation()
        return try IntelligenceText.validatedResponse(response.targetText)
    }

    // A change to a number, sign or percentage deserves review. Compare
    // tokens, including separators, so financial or legal text isn't silently
    // changed by either route. Localized number formats may also be flagged.
    static func valuesDiffer(source: String, target: String) -> Bool {
        func numbers(_ text: String) -> [String] {
            let tokens = text.matches(of: #/[+\-−]?\p{Nd}+(?:[.,:\/]\p{Nd}+)*(?:[ \u{00A0}]?%)?/#)
            return tokens.map { String($0.output).filter { !$0.isWhitespace } }.sorted()
        }
        return numbers(source) != numbers(target)
    }

    struct Probe: Codable, Sendable {
        let status: String
        let detail: String
        let output: String?
    }

    /// The synthetic sentence uses no private document data. A missing
    /// translation pack and an actual translation failure are distinct.
    static func probe() async throws -> Probe {
        let engine: InstalledTranslation
        do {
            engine = try await open(from: "en-US", to: "pt-BR")
        } catch {
            try Task.checkCancellation()
            return Probe(status: "unavailable", detail: error.localizedDescription, output: nil)
        }
        let sample = "The library has 24 books."
        do {
            let answer = try await engine.translate(sample)
            try Task.checkCancellation()
            let words = Set(answer.lowercased().split { !$0.isLetter }.map(String.init))
            guard words.contains("biblioteca"), words.contains("livros"),
                  !valuesDiffer(source: sample, target: answer) else {
                return Probe(status: "review", detail: "Confira a tradução e o número de livros.", output: answer)
            }
            return Probe(status: "passed", detail: "Uma frase do inglês para o português preservou 24 e as palavras esperadas.", output: answer)
        } catch {
            try Task.checkCancellation()
            return Probe(status: "failed", detail: "O macOS indicou idiomas instalados, mas a tradução da amostra falhou.", output: nil)
        }
    }

    static func audit() throws {
        _ = try pair("pt-BR","en-US")
        guard (try? pair("pt-BR","pt-BR")) == nil, (try? pair("pt-BR","arbitrary")) == nil,
              !valuesDiffer(source: "Taxa 4% em 2026.", target: "In 2026, rate 4 %"),
              valuesDiffer(source: "1.000,30", target: "1.000,03"),
              valuesDiffer(source: "1 e 1", target: "1"),
              valuesDiffer(source: "−32", target: "32"),
              valuesDiffer(source: "2,5%", target: "25%") else {
            throw failure("A conferência de valores ou idiomas de tradução falhou.")
        }
    }
}
