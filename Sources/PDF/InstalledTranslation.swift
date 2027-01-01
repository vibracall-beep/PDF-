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

    // Keep the sign on either side of the currency, accounting parentheses,
    // percentages and the separators in dates and amounts. Restrict affixes
    // to the vicinity of a number so punctuation in prose is not a value.
    private static let valuePattern: NSRegularExpression? = {
        let codes = Locale.Currency.isoCurrencies.map {
            NSRegularExpression.escapedPattern(for: $0.identifier)
        }.joined(separator: "|")
        let currency = #"(?=[A-Z])(?<!\p{L})(?:[A-Z]{1,3}\p{Sc}|(?:\#(codes))(?!\p{L}))"#
        let marker = #"(?:[\p{Sc}+\-−±‒–﹣－＋()（）%％٪‰‱]|\#(currency))"#
        let gap = #"[\s\u200E\u200F\u061C]*+"#
        let number = #"[.,٫]?\p{Nd}++(?:[.,:/٫٬'’⁄]\p{Nd}++)*+"#
        let pattern = #"(?:\#(marker)\#(gap)){0,4}\#(number)(?:\#(gap)\#(marker)){0,4}"#
        return try? NSRegularExpression(pattern: pattern)
    }()

    static func valuesDiffer(source: String, target: String) -> Bool {
        if source == target { return false }
        // A layout block can span many model requests. Avoid allocating
        // millions of match objects on the main actor for unusual inputs.
        guard source.utf8.count <= 131_072, target.utf8.count <= 131_072 else { return true }
        guard let valuePattern else { return true }
        func numbers(_ text: String) -> [String] {
            let original = text as NSString
            return valuePattern.matches(in: text, range: NSRange(location: 0, length: original.length)).map {
                original.substring(with: $0.range).filter { !$0.isWhitespace }
            }
        }
        // Ordering matters. Swapped amounts and legitimate changes of word
        // order both warrant manual review before exporting a financial PDF.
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
        guard (try? pair("pt-BR","pt-BR")) == nil, (try? pair("pt-BR","arbitrary")) == nil else {
            throw failure("A conferência dos idiomas de tradução falhou.")
        }
        let checks: [(String, String, Bool)] = [
            ("Taxa 4% em 2026.", "Rate 4 % in 2026.", false),
            ("Valor − R$ 1.000,30", "Amount −R$\u{00A0}1.000,30", false),
            ("Total ( USD 72 )", "Sum (USD 72)", false),
            ("🏦 Taxa 4\u{202F}%", "Rate 4%", false),
            ("Sem números (a)", "No numbers", false),
            ("Taxa 4% em 2026.", "In 2026, rate 4 %", true),
            ("A 100 B 200", "A 200 B 100", true),
            ("1.000,30", "1.000,03", true),
            ("1 e 1", "1", true),
            ("1 234", "1234", true),
            ("−32", "32", true),
            ("− R$ 200", "R$ 200", true),
            ("R$ - 200", "R$ 200", true),
            ("USD +\u{00A0}200", "USD 200", true),
            ("−\n€ 10", "€ 10", true),
            ("R$ 200", "US$ 200", true),
            ("200 BRL", "200 USD", true),
            ("200 € −", "200 €", true),
            ("(1.500,30)", "1.500,30", true),
            ("( R$ 200 )", "R$ 200", true),
            ("2,5%", "25%", true),
            ("2,5 %", "2,5", true),
            ("٣٫٥٪", "٣٫٥", true),
            ("0,5‰", "0,5%", true),
            ("31/12/2026", "12/31/2026", true)
        ]
        for (index, check) in checks.enumerated() {
            guard valuesDiffer(source: check.0, target: check.1) == check.2 else {
                throw failure("A conferência de valores da tradução falhou no caso \(index + 1).")
            }
        }
    }
}
