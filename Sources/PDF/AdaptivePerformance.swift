import Foundation
import Dispatch
import SwiftUI

extension Notification.Name {
    static let pdfPageCachePressure = Notification.Name("PDF.reader.release-optional-page-cache")
}

/// Dispatch reports transitions, not a live free-memory counter. Never label
/// an initial absence of alerts as a measurement of available physical RAM.
enum PDFMemoryPressure: String, Codable, Sendable, CaseIterable {
    case unobserved, normal, warning, critical

    static func decode(_ flags: DispatchSource.MemoryPressureEvent) -> PDFMemoryPressure {
        if flags.contains(.critical) { return .critical }
        if flags.contains(.warning) { return .warning }
        if flags.contains(.normal) { return .normal }
        return .unobserved
    }

    var description: String {
        switch self {
        case .unobserved: return "Sem alerta de memória desde o início da observação"
        case .normal: return "Pressão de memória normal"
        case .warning: return "Pressão de memória elevada"
        case .critical: return "Pressão de memória crítica"
        }
    }
}

private final class PDFPressureMonitor: @unchecked Sendable {
    static let shared = PDFPressureMonitor()
    private let lock = NSLock()
    private var level: PDFMemoryPressure = .unobserved
    private let source: DispatchSourceMemoryPressure

    private init() {
        source = DispatchSource.makeMemoryPressureSource(
            eventMask: [.normal, .warning, .critical],
            queue: DispatchQueue(label: "PDF.resource-pressure", qos: .utility))
        source.setEventHandler { [weak self] in
            guard let self else { return }
            let next = PDFMemoryPressure.decode(self.source.data)
            guard next != .unobserved else { return }
            self.lock.lock()
            self.level = next
            self.lock.unlock()
            if next == .warning || next == .critical {
                DispatchQueue.main.async {
                    NotificationCenter.default.post(name: .pdfPageCachePressure, object: nil)
                }
            }
        }
        source.resume()
    }

    var latest: PDFMemoryPressure {
        lock.lock()
        defer { lock.unlock() }
        return level
    }
}

/// External workers are configured at launch. Native inference and contrast
/// processing reassess this budget at batch and page boundaries.
struct PerformanceBudget: Codable, Equatable, Sendable {
    let mode: String
    let workerCount: Int
    let threadsPerWorker: Int
    let memoryBudgetBytes: UInt64
    let constrained: Bool
    var memoryPressure: PDFMemoryPressure? = nil
    var inferenceBatchSize: Int? = nil

    var readerImageBytes: Int {
        guard memoryPressure != .critical else { return 0 }
        let ceiling = constrained ? 8 : (mode == "responsive" ? 24 : 64)
        return Int(min(memoryBudgetBytes / 64, UInt64(ceiling * 1_048_576)))
    }

    var ocrResultBytes: Int {
        guard !constrained else { return 0 }
        return Int(min(memoryBudgetBytes / 256, 16 * 1_048_576))
    }

    /// At most one next page. Leave room for the PDF source, OCR engine and
    /// two working images, even at the maximum page raster size of 3200².
    var mayPrepareNextPage: Bool {
        !constrained && mode != "responsive" && workerCount >= 2 && memoryBudgetBytes >= 1_073_741_824
    }

    static func make(mode: String, processors: Int, memory: UInt64,
                     lowPower: Bool, thermalLevel: Int,
                     pressure: PDFMemoryPressure = .unobserved) -> PerformanceBudget {
        let mode = ["balanced", "responsive", "throughput"].contains(mode) ? mode : "balanced"
        let cores = max(1, processors)
        let strict = lowPower || thermalLevel >= 2 || pressure == .critical
        let reduced = pressure == .warning || thermalLevel == 1
        let available = max(1, cores - (mode == "throughput" ? 0 : 1))
        let byMemory = max(1, Int(min(UInt64(16), memory / (2 * 1_073_741_824))))
        // Adapt to actual CPU and unified-memory capacity across chip variants.
        let headroom = cores >= 10 && memory >= 24 * 1_073_741_824
        let balanced = headroom ? min(6, available / 2) : 4
        let preferred = mode == "responsive" ? 2 : (mode == "throughput" ? 8 : balanced)
        let ceiling = strict ? 1 : (reduced ? min(preferred, 2) : preferred)
        let workers = min(available, byMemory, ceiling)
        let threads = strict || reduced ? 1 : min(2, max(1, available / workers))
        let normalBudget = min(memory / 3, 8 * 1_073_741_824)
        let bytes = pressure == .critical ? normalBudget / 4 : (pressure == .warning ? normalBudget / 2 : normalBudget)
        let batch = strict ? 1 : (reduced ? 2 : min(32, workers * (headroom ? 4 : 2)))
        return PerformanceBudget(mode: mode, workerCount: workers, threadsPerWorker: threads,
                                 memoryBudgetBytes: bytes, constrained: strict || reduced,
                                 memoryPressure: pressure, inferenceBatchSize: batch)
    }
}

enum AdaptivePerformance {
    static let preferenceKey = "performanceMode"
    static var current: PerformanceBudget {
        budget(mode: UserDefaults.standard.string(forKey: preferenceKey) ?? "balanced")
    }
    static func budget(mode: String) -> PerformanceBudget {
        let process = ProcessInfo.processInfo
        return PerformanceBudget.make(mode: mode, processors: process.activeProcessorCount,
                                      memory: process.physicalMemory, lowPower: process.isLowPowerModeEnabled,
                                      thermalLevel: process.thermalState.rawValue, pressure: PDFPressureMonitor.shared.latest)
    }

    static func apply(to environment: inout [String: String]) {
        let budget = current
        environment["PDF_WORKERS"] = String(budget.workerCount)
        environment["PDF_MEMORY_BUDGET_BYTES"] = String(budget.memoryBudgetBytes)
        environment["OMP_THREAD_LIMIT"] = String(budget.threadsPerWorker)
        environment["OPENBLAS_NUM_THREADS"] = String(budget.threadsPerWorker)
        environment["VECLIB_MAXIMUM_THREADS"] = String(budget.threadsPerWorker)
    }
}

struct PerformancePolicyView: View {
    @AppStorage(AdaptivePerformance.preferenceKey) private var mode = "balanced"
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Picker("Uso do Mac", selection: $mode) {
                Text("Equilibrado").tag("balanced")
                Text("Priorizar resposta do Mac").tag("responsive")
                Text("Priorizar processamento").tag("throughput")
            }.pickerStyle(.segmented).accessibilityLabel("Uso do Mac")
            TimelineView(.periodic(from: .now, by: 3)) { _ in
                let budget = AdaptivePerformance.budget(mode: mode)
                let process = ProcessInfo.processInfo
                let pressure = budget.memoryPressure ?? .unobserved
                VStack(alignment: .leading, spacing: 6) {
                    Text(AppleHardware.summary).font(.callout.bold())
                    Text("Próxima tarefa de OCR em lote").font(.caption).foregroundStyle(.secondary)
                    Text("Até \(PortugueseCount.label(budget.workerCount, "processo", "processos")) e \(PortugueseCount.label(budget.threadsPerWorker, "thread por processo", "threads por processo")) nas bibliotecas compatíveis.")
                    Text("Pesquisa local com Core ML em grupos de até \(PortugueseCount.label(budget.inferenceBatchSize ?? 1, "trecho", "trechos")).")
                    Text("Miniaturas em memória até \(budget.readerImageBytes / 1_048_576) MiB · \(budget.mayPrepareNextPage ? "OCR com preparação antecipada" : "OCR página por página")")
                    Label(pressure.description, systemImage: budget.constrained ? "gauge.with.dots.needle.33percent" : "memorychip")
                    Text("Estado térmico \(thermal(process.thermalState.rawValue)) · Economia de energia \(process.isLowPowerModeEnabled ? "ativa" : "inativa")")
                }
                .font(.callout)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("pdf.performance.limits")
            }
            Text("Os limites são revistos a cada tarefa externa e entre grupos da pesquisa local. A memória e a temperatura podem reduzir o paralelismo sem alterar a resolução escolhida.")
                .font(.caption).foregroundStyle(.secondary)
        }.accessibilityIdentifier("pdf.performance.policy")
    }

    private func thermal(_ level: Int) -> String {
        switch level {
        case 0: return "normal"
        case 1: return "moderado"
        case 2: return "elevado"
        case 3: return "crítico"
        default: return "indisponível"
        }
    }
}

enum PerformancePolicyAuditChecks {
    static func run() throws {
        func require(_ condition: Bool) throws {
            if !condition { throw NSError(domain: "PDF.PerformancePolicy", code: 1,
                                          userInfo: [NSLocalizedDescriptionKey: "A política de recursos ultrapassou o limite seguro."]) }
        }
        let small = PerformanceBudget.make(mode: "throughput", processors: 32, memory: 4 * 1_073_741_824, lowPower: false, thermalLevel: 0)
        try require(small.workerCount <= 2 && small.threadsPerWorker <= 2)
        for level in 2...3 {
            let hot = PerformanceBudget.make(mode: "throughput", processors: 32, memory: 128 * 1_073_741_824, lowPower: false, thermalLevel: level)
            try require(hot.workerCount == 1 && hot.threadsPerWorker == 1 && hot.constrained)
        }
        let battery = PerformanceBudget.make(mode: "throughput", processors: 12, memory: 32 * 1_073_741_824, lowPower: true, thermalLevel: 0)
        try require(battery.workerCount == 1)
        let fallback = PerformanceBudget.make(mode: "unknown", processors: 0, memory: 0, lowPower: false, thermalLevel: 0)
        try require(fallback.workerCount == 1 && fallback.mode == "balanced")
        try require(PDFMemoryPressure.decode([.normal, .warning, .critical]) == .critical)
        try require(PDFMemoryPressure.decode(.normal) == .normal)
        try require(PDFMemoryPressure.decode(.warning) == .warning)
        let full = PerformanceBudget.make(mode: "throughput", processors: 12, memory: 24 * 1_073_741_824,
                                          lowPower: false, thermalLevel: 0, pressure: .normal)
        try require(full.workerCount == 8 && full.inferenceBatchSize == 32)
        var count = 0
        for mode in ["responsive", "balanced", "throughput"] {
            for cores in [1, 3, 8, 10, 12, 16, 32] {
                for gib in [4, 8, 16, 24, 32, 128] {
                    for pressure in PDFMemoryPressure.allCases {
                        for thermal in 0...3 {
                            for lowPower in [false, true] {
                                let bytes = UInt64(gib) * 1_073_741_824
                                let budget = PerformanceBudget.make(mode: mode, processors: cores, memory: bytes,
                                                                    lowPower: lowPower, thermalLevel: thermal, pressure: pressure)
                                try require((1...8).contains(budget.workerCount))
                                try require((1...2).contains(budget.threadsPerWorker))
                                try require(budget.workerCount * budget.threadsPerWorker <= cores)
                                try require(budget.workerCount <= gib / 2)
                                try require((1...32).contains(budget.inferenceBatchSize ?? 0))
                                try require(budget.memoryBudgetBytes <= bytes / 3)
                                if pressure == .critical || lowPower || thermal >= 2 {
                                    try require(budget.workerCount == 1 && budget.threadsPerWorker == 1 && budget.inferenceBatchSize == 1)
                                }
                                if pressure == .warning || thermal == 1 {
                                    try require(budget.workerCount <= 2 && budget.threadsPerWorker == 1 && (budget.inferenceBatchSize ?? 3) <= 2)
                                }
                                try require((0...67_108_864).contains(budget.readerImageBytes))
                                try require((0...16_777_216).contains(budget.ocrResultBytes))
                                if budget.constrained {
                                    try require(!budget.mayPrepareNextPage && budget.ocrResultBytes == 0)
                                }
                                if mode == "responsive" { try require(!budget.mayPrepareNextPage) }
                                if pressure == .critical { try require(budget.readerImageBytes == 0) }
                                count += 1
                            }
                        }
                    }
                }
            }
        }
        print("Adaptive compute limits checked across \(count) CPU, RAM, energy, temperature and pressure combinations.")
    }
}
