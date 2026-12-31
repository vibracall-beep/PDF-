import Foundation

/// Offline selection of verbatim evidence. This does not call a generative
/// model, executes no embedded instructions, and never synthesizes quotations.
enum LocalReading {
    private struct Candidate {
        let range: Int
        let order: Int
        let quote: String
        let terms: Set<String>
        let source: SourceExcerpt
    }

    static func select(_ excerpts: [SourceExcerpt], limit: Int, question: String = "") throws -> [SourceReference] {
        guard !excerpts.isEmpty, (1...12).contains(limit) else { return [] }
        let required = SemanticRanking.words(question)
        let query = !question.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        if query && required.isEmpty { return [] }
        var frequency = [String: Int]()
        var seen = Set<String>()
        var items = [Candidate]()
        // Sample throughout long documents, never only the opening pages.
        let n = min(1_200, excerpts.count)
        for row in 0..<n {
            try Task.checkCancellation()
            let index = n == 1 ? 0 : row * (excerpts.count - 1) / (n - 1)
            let excerpt = excerpts[index]
            let text = excerpt.text
            var sentences = [String]()
            text.enumerateSubstrings(in: text.startIndex..<text.endIndex, options: .bySentences) { sentence, _, _, stop in
                if let sentence {
                    let quote = SemanticEvidence.normalized(sentence)
                    if !quote.isEmpty { sentences.append(quote) }
                }
                if sentences.count >= 12 { stop = true }
            }
            if sentences.isEmpty { sentences = [SemanticEvidence.normalized(text)] }
            for quote in sentences where (12...900).contains(quote.count) {
                let words = SemanticRanking.words(quote)
                guard words.count >= 2, !query || !words.isDisjoint(with: required),
                      seen.insert(quote).inserted else { continue }
                for word in words { frequency[word, default: 0] += 1 }
                items.append(Candidate(range: row * limit / n, order: items.count,
                                       quote: quote, terms: words, source: excerpt))
            }
        }
        var ranked: [(Candidate, Int)] = []
        for item in items {
            try Task.checkCancellation()
            let hits = item.terms.intersection(required).count
            let reused = item.terms.reduce(0) { $0 + min(10, frequency[$1] ?? 0) }
            let score = hits * 10_000 + min(24, item.terms.count) * 5 +
                reused * 10 / max(1, item.terms.count) - item.quote.count / 6
            ranked.append((item, score))
        }
        ranked.sort { $0.1 == $1.1 ? $0.0.order < $1.0.order : $0.1 > $1.1 }
        var positions = Set<Int>(), selected = [Candidate]()
        for pass in [0, 1] {
            for (item, _) in ranked {
                if selected.count == limit { break }
                if pass == 0 && !query && !positions.insert(item.range).inserted { continue }
                if selected.contains(where: { $0.order == item.order }) { continue }
                selected.append(item)
            }
        }
        if !query { selected.sort { $0.order < $1.order } }
        return try selected.map { item in
            let context = SemanticContext(excerpts: [item.source], method: "Seleção local")
            let citation = ModelCitation(excerpt: item.source.id, quote: item.quote)
            guard let reference = try SemanticEvidence.validate([citation], in: context).first else {
                throw SemanticEvidence.failure("A seleção local não tem uma referência válida.")
            }
            return reference
        }
    }

    static func extract(chunks: [String], count: Int, topic: String = "") async throws -> [SourceReference] {
        let worker = Task.detached(priority: .userInitiated) {
            try Task.checkCancellation()
            return try select(SemanticEvidence.excerpts(from: chunks), limit: count, question: topic)
        }
        return try await withTaskCancellationHandler(operation: { try await worker.value }, onCancel: { worker.cancel() })
    }

    static func exercises(_ sources: [SourceReference], count: Int, multiple: Bool,
                          difficulty: String, key: String) throws -> [PDFQuizQuestion] {
        struct Word {
            let text: String
            let folded: String
        }
        let locale = Locale(identifier: "pt_BR")
        var result = [PDFQuizQuestion]()
        var used = Set<String>()
        for source in sources {
            try Task.checkCancellation()
            var words = [Word]()
            var seen = Set<String>()
            for item in source.quote.split(whereSeparator: { !$0.isLetter }) where item.count >= 4 {
                let text = String(item)
                let folded = text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: locale)
                if seen.insert(folded).inserted { words.append(Word(text: text, folded: folded)) }
            }
            let ordered = words.enumerated().sorted { a, b in
                if a.element.text.count == b.element.text.count { return a.offset < b.offset }
                return a.element.text.count > b.element.text.count
            }.map(\.element)
            guard !ordered.isEmpty, !multiple || ordered.count >= 4 else { continue }
            let offset = difficulty == "Básico" ? 0 : difficulty == "Avançado" ? 2 : 1
            let answer = ordered[min(ordered.count - 1, offset)]
            let regex = try NSRegularExpression(pattern: "(?<!\\p{L})" + NSRegularExpression.escapedPattern(for: answer.text) + "(?!\\p{L})")
            let range = NSRange(source.quote.startIndex..<source.quote.endIndex, in: source.quote)
            let prompt = regex.stringByReplacingMatches(in: source.quote, range: range, withTemplate: "____")
            guard prompt != source.quote, used.insert(prompt).inserted else { continue }
            var choices = [String]()
            var solution = answer.text
            if multiple {
                choices = Array(ordered.filter { $0.folded != answer.folded }.prefix(3).map(\.text))
                let slot = (source.page + result.count + answer.text.count) % 4
                choices.insert(answer.text, at: slot)
                solution = ["A","B","C","D"][slot]
            }
            var exercise = PDFQuizQuestion(question: "Qual palavra completa o trecho da página \(source.page)?\n\n" + prompt,
                options: choices, answer: solution, explanation: "O trecho original usa a palavra “" + answer.text + "”.",
                pages: [source.page])
            exercise.sourceKey = key; exercise.references = [source]
            exercise.citations = [ModelCitation(excerpt: source.excerpt, quote: source.quote)]
            try exercise.validate(allowedPages: [source.page], multipleChoice: multiple)
            result.append(exercise)
            if result.count == count { break }
        }
        return result
    }

    static func audit() throws {
        let first = "A assembleia não autorizou a distribuição de dividendos neste exercício."
        let final = "A data prevista para pagamento do contrato é 31 de agosto."
        let examples = [SourceExcerpt(id: "a", page: 1, text: first), SourceExcerpt(id: "b", page: 2, text: first),
                        SourceExcerpt(id: "c", page: 3, text: final)]
        let notes = try select(examples, limit: 6)
        let hits = try select(examples, limit: 3, question: "Quando acontece o pagamento?")
        let absent = try select(examples, limit: 3, question: "materiais hidráulicos")
        let quiz = try exercises(notes, count: 2, multiple: true, difficulty: "Básico", key: "fixture")
        let open = try exercises(notes, count: 1, multiple: false, difficulty: "Avançado", key: "fixture")
        guard notes.map(\.quote) == [first, final], notes.map(\.page) == [1,3],
              hits.count == 1, hits.first?.page == 3, absent.isEmpty,
              quiz.count == 2, open.count == 1, open[0].options.isEmpty, open[0].references == [notes[0]],
              quiz.allSatisfy({ $0.options.count == 4 && $0.question.contains("____") && $0.sourceKey == "fixture" }) else {
            throw SemanticEvidence.failure("Falha na seleção de fontes e nos exercícios sem geração de texto.")
        }
    }
}
