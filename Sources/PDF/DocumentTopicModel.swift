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

    struct BatchResult {
        let predictions: [Prediction?]
        let distinctInputs: Int
        let duplicateInputs: Int
        let batchCalls: Int
        let individualCalls: Int
        let batchFallbacks: Int
    }

    // The model receives a binary vocabulary vector. Identical hit lists always
    // produce identical inputs, even when their original source texts differ.
    // Cache only within one request, never across documents or sessions.
    private func key(_ text: String) -> [Int] {
        let input = Set(String(text.prefix(4_000)).folding(options: [.caseInsensitive, .diacriticInsensitive],
            locale: Locale(identifier: "pt_BR")).split { !$0.isLetter && !$0.isNumber }.map(String.init))
        return terms.indices.filter { input.contains(terms[$0]) }
    }

    private func features(_ hits: [Int]) throws -> MLDictionaryFeatureProvider {
        let array = try MLMultiArray(shape: [NSNumber(value: terms.count)], dataType: .double)
        for i in terms.indices { array[i] = 0 }
        for i in hits { array[i] = 1 }
        return try MLDictionaryFeatureProvider(dictionary: ["terms": MLFeatureValue(multiArray: array)])
    }

    private func decode(_ output: any MLFeatureProvider) throws -> Prediction? {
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

    private func individual(_ input: MLDictionaryFeatureProvider) throws -> Prediction? {
        lock.lock()
        defer { lock.unlock() }
        return try decode(model.prediction(from: input))
    }

    func predict(_ text: String) throws -> Prediction? {
        let hits = key(text)
        guard hits.count >= 2 else { return nil }
        return try individual(features(hits))
    }

    private func batch(_ inputs: [MLDictionaryFeatureProvider]) throws -> [Prediction?] {
        let provider = MLArrayBatchProvider(array: inputs)
        lock.lock()
        defer { lock.unlock() }
        let response = try model.predictions(fromBatch: provider)
        guard response.count == inputs.count else {
            throw SemanticEvidence.failure("O lote do Core ML perdeu resultados.")
        }
        return try (0..<response.count).map { try decode(response.features(at: $0)) }
    }

    func predictMany(_ texts: [String], check: () throws -> Void) throws -> BatchResult {
        try grouped(texts, check: check, groupLimit: { AdaptivePerformance.current.inferenceBatchSize ?? 1 },
                    execute: { try self.batch($0) })
    }

    private func grouped(_ texts: [String], check: () throws -> Void, groupLimit: () -> Int,
                         execute: ([MLDictionaryFeatureProvider]) throws -> [Prediction?]) throws -> BatchResult {
        guard texts.count <= 32 else {
            throw SemanticEvidence.failure("O lote de inferência excede 32 trechos.")
        }
        try check()
        var distinct: [[Int]] = []
        var lookup: [[Int]: Int] = [:]
        var positions: [Int?] = []
        var repeats = 0
        for text in texts {
            try check()
            let hits = key(text)
            guard hits.count >= 2 else { positions.append(nil); continue }
            if let index = lookup[hits] {
                positions.append(index)
                repeats += 1
            } else {
                lookup[hits] = distinct.count
                positions.append(distinct.count)
                distinct.append(hits)
            }
        }
        var outputs: [Prediction?] = []
        var batchCalls = 0, individualCalls = 0, fallbacks = 0
        while outputs.count < distinct.count {
            try check()
            let width = fallbacks > 0 ? 1 : min(32, max(1, groupLimit()))
            let end = min(outputs.count + width, distinct.count)
            let inputs = try distinct[outputs.count..<end].map { try features($0) }
            if inputs.count > 1 {
                do {
                    let predictions = try execute(inputs)
                    guard predictions.count == inputs.count else {
                        throw SemanticEvidence.failure("A resposta do lote tem tamanho inesperado.")
                    }
                    outputs.append(contentsOf: predictions)
                    batchCalls += 1
                    continue
                } catch is CancellationError {
                    throw CancellationError()
                } catch {
                    // Drivers may reject a grouped request. Keep the validated
                    // single-input path and stop submitting batches for this run.
                    fallbacks += 1
                }
            }
            for input in inputs {
                try check()
                outputs.append(try individual(input))
                individualCalls += 1
            }
        }
        try check()
        return BatchResult(predictions: positions.map { slot in slot.flatMap { outputs[$0] } },
                           distinctInputs: distinct.count, duplicateInputs: repeats, batchCalls: batchCalls,
                           individualCalls: individualCalls, batchFallbacks: fallbacks)
    }

    /// Limit reranking to existing candidates and preserve the full original
    /// tail. If the model cannot be used the entire old ranking survives.
    static func refine(_ matches: [SourceExcerpt], question: String) throws -> ([SourceExcerpt], String?) {
        guard matches.count > 1, case .success(let classifier) = installed else { return (matches, nil) }
        do {
            guard let intent = try classifier.predict(question) else { return (matches, nil) }
            var scored: [(Int, Double, SourceExcerpt)] = []
            var found = false
            let first = matches.prefix(32)
            let result = try classifier.predictMany(first.map(\.text)) { try Task.checkCancellation() }
            for (index, excerpt) in first.enumerated() {
                try Task.checkCancellation()
                var bonus = 0.0
                if let predicted = result.predictions[index], predicted.title == intent.title,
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

    static let examples: [(String, String)] = [
        ("contrato cláusula rescisão", "Contrato"), ("quórum da assembleia votação", "Ata"),
        ("boleto pagamento vencimento", "Cobrança"), ("ativo circulante e passivo", "Balanço"),
        ("emissão de nota fiscal", "Nota fiscal"), ("poderes do outorgante procurador", "Procuração"),
        ("laudo de inspeção engenheiro", "Laudo técnico"), ("descontos de INSS e FGTS", "Folha de pagamento")
    ]

    static func verifyInstalled() throws {
        let classifier = try installed.get()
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
        let texts = examples.map { $0.0 } + ["Sem tema", examples[0].0, examples[2].0]
        let reference = try texts.map { try classifier.predict($0)?.title }
        let normal = try classifier.predictMany(texts) {}
        guard normal.predictions.map({ $0?.title }) == reference,
              normal.distinctInputs == 8, normal.duplicateInputs == 2 else {
            throw SemanticEvidence.failure("A inferência em lote alterou a ordem ou as categorias esperadas.")
        }
        // Exercise a real transition to serial execution without manufacturing
        // any model output, and a transport error before accepting any scores.
        var limits = [3, 1]
        let changed = try classifier.grouped(texts, check: {}, groupLimit: {
            limits.count > 1 ? limits.removeFirst() : 1
        }, execute: { try classifier.batch($0) })
        let failed = try classifier.grouped(texts, check: {}, groupLimit: { 4 }, execute: { _ in
            throw SemanticEvidence.failure("Falha de lote simulada.")
        })
        guard changed.predictions.map({ $0?.title }) == reference, changed.individualCalls >= 5,
              failed.predictions.map({ $0?.title }) == reference, failed.individualCalls == 8,
              failed.batchCalls == 0, failed.batchFallbacks == 1 else {
            throw SemanticEvidence.failure("A retomada da classificação individual não preservou os resultados.")
        }
        do {
            _ = try classifier.grouped(texts, check: {}, groupLimit: { 8 }, execute: { _ in throw CancellationError() })
            throw SemanticEvidence.failure("O classificador ignorou um cancelamento.")
        } catch is CancellationError {}
        print("Core ML grouped inference verified. Unique inputs \(normal.distinctInputs), reused \(normal.duplicateInputs), batches \(normal.batchCalls), individual \(normal.individualCalls), fallbacks \(normal.batchFallbacks).")
        print("Core ML document ranking verified: eight topics, abstention, 24 dimensions and 40 intact sources.")
    }
}
