import CoreML
import Foundation

/// An additional local ranking signal, never a source of facts. The network
/// sees only the presence of known words, not file names, paths or numbers.
final class DocumentTopicModel: @unchecked Sendable {
    struct Prediction: Sendable {
        let title: String
        let vector: [Double]
    }
    private let model: MLModel
    private let terms: [String]
    private let topics: [String]
    private let lock = NSLock()
    static let installed = Result { try DocumentTopicModel() }
    private init() throws {
        guard let url = Bundle.main.url(forResource: "DocumentTopic", withExtension: "mlmodelc") else {
            throw SemanticEvidence.failure("O modelo temático local não acompanha este aplicativo.")
        }
        let config = MLModelConfiguration()
        config.computeUnits = .all
        let loaded = try MLModel(contentsOf: url, configuration: config)
        guard let meta = loaded.modelDescription.metadata[.creatorDefinedKey] as? [String: String],
              let words = meta["terms"], let labels = meta["topics"] else {
            throw SemanticEvidence.failure("O vocabulário do modelo local está ausente.")
        }
        let tokens = words.split(separator: " ").map(String.init)
        let classes = labels.split(separator: "|").map(String.init)
        guard tokens.count == 187, classes.count == 8, Set(tokens).count == tokens.count,
              Set(classes).count == classes.count else {
            throw SemanticEvidence.failure("O modelo e seu vocabulário são incompatíveis.")
        }
        model = loaded
        terms = tokens
        topics = classes
    }

    func predict(_ text: String) throws -> Prediction? {
        let input = Set(String(text.prefix(4_000)).folding(options: [.caseInsensitive, .diacriticInsensitive],
            locale: Locale(identifier: "pt_BR")).split { !$0.isLetter && !$0.isNumber }.map(String.init))
        let hits = terms.indices.filter { input.contains(terms[$0]) }
        guard hits.count >= 2 else { return nil }
        let array = try MLMultiArray(shape: [NSNumber(value: terms.count)], dataType: .double)
        for i in terms.indices { array[i] = 0 }
        for i in hits { array[i] = 1 }
        let features = try MLDictionaryFeatureProvider(dictionary: ["terms": MLFeatureValue(multiArray: array)])
        lock.lock()
        defer { lock.unlock() }
        let output = try model.prediction(from: features)
        guard let scores = output.featureValue(for: "probabilities")?.multiArrayValue, scores.count == topics.count,
              let embedding = output.featureValue(for: "embedding")?.multiArrayValue, embedding.count == 24 else {
            throw SemanticEvidence.failure("Saída inesperada do modelo local.")
        }
        let probabilities = (0..<scores.count).map { scores[$0].doubleValue }
        let hidden = (0..<embedding.count).map { embedding[$0].doubleValue }
        guard probabilities.allSatisfy({ $0.isFinite && $0 >= 0 && $0 <= 1.001 }),
              abs(probabilities.reduce(0,+) - 1) < 0.01, hidden.allSatisfy({ $0.isFinite }),
              let index = probabilities.indices.max(by: { probabilities[$0] < probabilities[$1] }) else {
            throw SemanticEvidence.failure("O modelo local produziu uma pontuação inválida.")
        }
        guard probabilities[index] >= 0.70 else { return nil }
        return Prediction(title: topics[index], vector: hidden)
    }

    /// Limit reranking to existing candidates and preserve the full original
    /// tail. If the model cannot be used the entire old ranking survives.
    static func refine(_ matches: [SourceExcerpt], question: String) throws -> ([SourceExcerpt], String?) {
        guard matches.count > 1, case .success(let classifier) = installed else { return (matches, nil) }
        do {
            guard let intent = try classifier.predict(question) else { return (matches, nil) }
            var scored: [(Int, Double, SourceExcerpt)] = []
            var found = false
            for (index, excerpt) in matches.prefix(32).enumerated() {
                try Task.checkCancellation()
                var bonus = 0.0
                if let predicted = try classifier.predict(excerpt.text), predicted.title == intent.title,
                   let similar = SemanticRanking.cosine(predicted.vector, intent.vector), similar > 0.4 {
                    bonus = similar * 1.7
                    found = true
                }
                scored.append((index, Double(index) - bonus, excerpt))
            }
            guard found else { return (matches, nil) }
            scored.sort { $0.1 == $1.1 ? $0.0 < $1.0 : $0.1 < $1.1 }
            return (scored.map { $0.2 } + Array(matches.dropFirst(scored.count)), intent.title)
        } catch is CancellationError { throw CancellationError() }
        catch { return (matches, nil) }
    }

    static func verifyInstalled() throws {
        let classifier = try installed.get()
        let examples = [
            ("contrato cláusula rescisão", "Contrato"), ("quórum da assembleia votação", "Ata"),
            ("boleto pagamento vencimento", "Cobrança"), ("ativo circulante e passivo", "Balanço"),
            ("emissão de nota fiscal", "Nota fiscal"), ("poderes do outorgante procurador", "Procuração"),
            ("laudo de inspeção engenheiro", "Laudo técnico"), ("descontos de INSS e FGTS", "Folha de pagamento")
        ]
        for (query, topic) in examples {
            guard let value = try classifier.predict(query), value.title == topic, value.vector.count == 24 else {
                throw SemanticEvidence.failure("Falha na verificação local do tema " + topic)
            }
        }
        let input = (0..<40).map { n in
            SourceExcerpt(id: "test-\(n)", page: n+1, text: n == 1 ? examples[0].0 : "Sem tema")
        }
        let result = try refine(input, question: examples[0].0)
        let unrelated = try classifier.predict("Jardim de flores silvestres")
        guard unrelated == nil, result.1 == examples[0].1, result.0.first == input[1],
              result.0.count == input.count,
              result.0.sorted(by: { $0.page < $1.page }) == input else {
            throw SemanticEvidence.failure("A ordenação temática perdeu evidências ou inventou um tema.")
        }
        print("Core ML document ranking verified: eight topics, abstention, 24 dimensions and 40 intact sources.")
    }
}
