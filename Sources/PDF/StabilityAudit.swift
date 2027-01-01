import SwiftUI
import PDFKit
import CoreText

/// Only aggregated measurements and fixed codes leave the process. No device
/// identifier, timestamp, path, text, URL or localized system error is included.
private struct StabilityReport: Encodable, Sendable {
    enum State: String, Encodable, Sendable {
        case preparing, monitoring, paused, cooling, cancelled, failed, shortSample, completed
    }
    enum Stage: String, Encodable, Sendable {
        case preparation, read, search, render, cache, contrast, cleanup
    }
    struct Incident: Encodable, Sendable {
        let stage: Stage
        let cycle: Int
        let code: Int
        let elapsedSeconds: Double
    }
    var schemaVersion = 1
    var state: State = .preparing
    var fullRun = false
    var targetSeconds = 0
    var intervalSeconds = 0
    var elapsedSeconds = 0.0
    var manualPauseSeconds = 0.0
    var resourcePauseSeconds = 0.0
    var unobservedSeconds = 0.0
    var processingSeconds = 0.0
    var longestCycleSeconds = 0.0
    var cycles = 0
    var pagesRead = 0
    var searches = 0
    var renderedPages = 0
    var cacheHits = 0
    var metalContextPages = 0
    var softwareContextPages = 0
    var temporaryFilesRemoved = false
    var completed24Hours = false
    var errors: [Incident] = []
    var scope = "PDFs sintéticos. Tempo monitorado inclui intervalos programados. Exclui repouso, pausas e lacunas acima de 30 segundos. O contexto gráfico registra a rota usada. Ensaio por amostragem, sem certificação de carga contínua."
}

/// Darwin uptime stops during system sleep. Never substitute wall time or
/// extrapolate missing observations when the process has been suspended.
private struct StabilityClock {
    static let second: UInt64 = 1_000_000_000
    var last: UInt64?
    var active: UInt64 = 0
    var manual: UInt64 = 0
    var thermal: UInt64 = 0
    var gaps: UInt64 = 0
    var paused = false
    var cooling = false
    var stopped = false

    mutating func record(_ now: UInt64) {
        guard !stopped else { return }
        defer { self.last = now }
        guard let previous = last, now >= previous else { return }
        let delta = now - previous
        if paused { manual += delta }
        else if cooling { thermal += delta }
        else if delta > 30 * Self.second { gaps += delta }
        else { active += delta }
    }

    static func seconds(_ value: UInt64) -> Double { Double(value) / Double(second) }
    func update(_ report: inout StabilityReport) {
        report.elapsedSeconds = Self.seconds(active)
        report.manualPauseSeconds = Self.seconds(manual)
        report.resourcePauseSeconds = Self.seconds(thermal)
        report.unobservedSeconds = Self.seconds(gaps)
    }
}

/// The worker owns the PDF objects and report. Only clock transitions, the
/// cancellation token and an interruptible wait are shared with the UI.
private final class StabilitySession: @unchecked Sendable {
    private let lock = NSLock()
    private var clock = StabilityClock()
    private let wake = DispatchSemaphore(value: 0)
    private let token = NativeCancellation()
    private static let day = 86_400
    private static let interval = 60

    private func sample(cooling: Bool? = nil, paused: Bool? = nil, stop: Bool = false) -> StabilityClock {
        lock.lock()
        defer { lock.unlock() }
        clock.record(DispatchTime.now().uptimeNanoseconds)
        if let paused { clock.paused = paused }
        if let cooling { clock.cooling = cooling }
        if stop { clock.stopped = true }
        return clock
    }

    func pause(_ value: Bool) {
        _ = sample(paused: value)
        wake.signal()
    }

    func cancel() {
        token.cancel()
        _ = sample(stop: true)
        wake.signal()
    }

    private static func fixture(_ number: Int) throws -> Data {
        let bytes = NSMutableData()
        var box = CGRect(x: 0, y: 0, width: 240, height: 160)
        guard let sink = CGDataConsumer(data: bytes as CFMutableData),
              let pdf = CGContext(consumer: sink, mediaBox: &box, nil) else { throw RecoveryError.invalidRecord }
        let font = CTFontCreateWithName("Helvetica" as CFString, 15, nil)
        for index in 1...2 {
            pdf.beginPDFPage(nil)
            pdf.setFillColor(gray: 0.25, alpha: 1)
            pdf.fill(CGRect(x: CGFloat(16 + number * 24), y: 22, width: CGFloat(52 * index), height: 46))
            pdf.setFillColor(gray: 0, alpha: 1)
            pdf.textPosition = CGPoint(x: 16, y: 110)
            let marker = NSAttributedString(string: "STABILITY\(number)PAGE\(index)",
                                             attributes: [NSAttributedString.Key(kCTFontAttributeName as String): font])
            CTLineDraw(CTLineCreateWithAttributedString(marker as CFAttributedString), pdf)
            pdf.endPDFPage()
        }
        pdf.closePDF()
        return bytes as Data
    }

    private func cycle(url: URL, original: Data, number: Int,
                       stage: inout StabilityReport.Stage) throws -> Int {
        stage = .read
        try token.check()
        let bytes = try Data(contentsOf: url)
        guard bytes == original, let document = PDFDocument(data: bytes), document.pageCount == 2,
              let input = CGDataProvider(data: bytes as CFData), let graphics = CGPDFDocument(input),
              graphics.numberOfPages == 2 else { throw RecoveryError.invalidRecord }
        defer { withExtendedLifetime((graphics,input,bytes)) {} }
        let producer = OCRPagePipeline(data: bytes, cancellation: token)
        defer { producer.drain() }
        var cache = PDFBoundedCache<OCRPageKey, CGImage>()
        cache.setLimits(bytes: 1_048_576, entries: 1)
        var previous: OCRPageKey?
        var metal = 0
        for index in 1...2 {
            stage = .search
            try token.check()
            guard let text = document.page(at: index - 1)?.string,
                  text.contains("STABILITY\(number)PAGE\(index)") else { throw RecoveryError.invalidRecord }
            stage = .render
            try token.check()
            guard let page = graphics.page(at: index) else { throw RecoveryError.invalidRecord }
            let raster = try producer.take(index, page: page, cache: true)
            guard let key = raster.key, key != previous else { throw RecoveryError.invalidRecord }
            stage = .cache
            try token.check()
            cache.insert(raster.image, for: key, cost: raster.image.bytesPerRow * raster.image.height)
            if let previous, cache.lookup(previous) != nil { throw RecoveryError.invalidRecord }
            guard cache.count == 1, let hit = cache.lookup(key), hit === raster.image else {
                throw RecoveryError.invalidRecord
            }
            previous = key
            stage = .contrast
            try token.check()
            let profile = try OCRContrastProfile.sample(hit)
            let output = try GPUImageProcessor.render(hit, contrast: profile.gain, brightness: profile.offset)
            try token.check()
            let rendered = try OCRContrastProfile.sample(output.image)
            guard output.image.width == 600, output.image.height == 400,
                  profile.blackPoint < profile.whitePoint, rendered.blackPoint < rendered.whitePoint,
                  ["metal", "cpu"].contains(output.evidence.renderer) else { throw RecoveryError.invalidRecord }
            if output.evidence.renderer == "metal" { metal += 1 }
        }
        return metal
    }

    func run(full: Bool, progress: (StabilityReport) -> Void) -> StabilityReport {
        var report = StabilityReport()
        report.fullRun = full
        report.targetSeconds = full ? Self.day : 0
        report.intervalSeconds = full ? Self.interval : 0
        var stage = StabilityReport.Stage.preparation
        let files = FileManager.default
        let folder = files.temporaryDirectory.appendingPathComponent("PDF-stability-" + UUID().uuidString, isDirectory: true)
        var created = false
        do {
            try token.check()
            guard !full || MacEligibility.supported else { throw RecoveryError.invalidRecord }
            try files.createDirectory(at: folder, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
            created = true
            let fixtures: [(URL, Data)] = try [0, 1].map { number in
                try token.check()
                let url = folder.appendingPathComponent("sample-\(number).pdf")
                let data = try Self.fixture(number)
                try NativeOutput.write(data, to: url)
                return (url, data)
            }
            var due: UInt64 = 0
            while true {
                try token.check()
                let resourcePause = full && (ProcessInfo.processInfo.thermalState.rawValue >= 2
                    || AdaptivePerformance.current.memoryPressure == .critical)
                var now = sample(cooling: resourcePause)
                now.update(&report)
                report.state = now.paused ? .paused : (now.cooling ? .cooling : .monitoring)
                if !now.paused && !now.cooling && now.active >= due {
                    try token.check()
                    let number = report.cycles % fixtures.count
                    let (url, original) = fixtures[number]
                    let start = now.active
                    let metal = try autoreleasepool {
                        try cycle(url: url, original: original, number: number, stage: &stage)
                    }
                    try token.check()
                    now = sample()
                    now.update(&report)
                    let work = StabilityClock.seconds(now.active - start)
                    report.processingSeconds += work
                    report.longestCycleSeconds = max(report.longestCycleSeconds, work)
                    report.cycles += 1
                    report.pagesRead += 2
                    report.searches += 2
                    report.renderedPages += 2
                    report.cacheHits += 2
                    report.metalContextPages += metal
                    report.softwareContextPages += 2 - metal
                    if !full && report.cycles == 2 {
                        report.state = .shortSample
                        break
                    }
                    let target = UInt64(Self.day) * StabilityClock.second
                    if full && now.active >= target && !now.paused && !now.cooling {
                        report.state = .completed
                        break
                    }
                    due = min(target, now.active + UInt64(report.intervalSeconds) * StabilityClock.second)
                }
                progress(report)
                try token.check()
                // An explicit pause, resume or cancellation signals immediately.
                // No power assertion or sleep-prevention activity is requested.
                if full || now.paused || now.cooling {
                    _ = wake.wait(timeout: .now() + .seconds(5))
                }
            }
        } catch is CancellationError {
            report.state = .cancelled
        } catch {
            report.state = .failed
            sample().update(&report)
            report.errors.append(.init(stage: stage, cycle: report.cycles + 1, code: (error as NSError).code,
                                       elapsedSeconds: report.elapsedSeconds))
        }
        sample(stop: true).update(&report)
        if created {
            do {
                try files.removeItem(at: folder)
                report.temporaryFilesRemoved = !files.fileExists(atPath: folder.path)
                guard report.temporaryFilesRemoved else { throw RecoveryError.invalidRecord }
            } catch {
                report.state = .failed
                report.errors.append(.init(stage: .cleanup, cycle: report.cycles, code: (error as NSError).code,
                                           elapsedSeconds: report.elapsedSeconds))
            }
        }
        do { try token.check() }
        catch { if report.state != .failed { report.state = .cancelled } }
        report.completed24Hours = report.state == .completed && full && report.elapsedSeconds >= Double(Self.day)
            && report.cycles > 1 && report.errors.isEmpty && report.temporaryFilesRemoved
        return report
    }
}

enum StabilityAudit {
    static func verifyShortRun() throws {
        let session = StabilitySession()
        let short = session.run(full: false) { _ in }
        guard short.state == .shortSample, short.cycles == 2, short.pagesRead == 4,
              short.searches == 4, short.renderedPages == 4, short.cacheHits == 4,
              short.metalContextPages + short.softwareContextPages == 4,
              short.errors.isEmpty, !short.fullRun, !short.completed24Hours, short.temporaryFilesRemoved,
              try JSONEncoder().encode(short).count < 8_192 else {
            throw SemanticEvidence.failure("Falha no ensaio breve de estabilidade na etapa \(short.errors.first?.stage.rawValue ?? "final").")
        }
        let cancelled = StabilitySession()
        let stopped = cancelled.run(full: false) { progress in
            if progress.cycles == 1 { cancelled.pause(true); cancelled.cancel() }
        }
        guard stopped.state == .cancelled, stopped.cycles == 1, stopped.errors.isEmpty,
              stopped.temporaryFilesRemoved, !stopped.completed24Hours else { throw RecoveryError.invalidRecord }
        // Exercise only clock accounting with fixed ticks, never the duration
        // or pass/fail status of the production run.
        var clock = StabilityClock()
        let second = StabilityClock.second
        clock.record(0)
        clock.record(2 * second)
        clock.paused = true
        clock.record(10 * second)
        clock.paused = false
        clock.cooling = true
        clock.record(15 * second)
        clock.cooling = false
        clock.record(60 * second)
        clock.record(63 * second)
        guard clock.active == 5 * second, clock.manual == 8 * second,
              clock.thermal == 5 * second, clock.gaps == 45 * second else { throw RecoveryError.invalidRecord }
        print("Short stability probe passed for synthetic cycles, cancellation, cleanup and clock accounting. No 24-hour claim.")
    }
}

// One application-wide session. Switching tools or windows does not throw
// away the report. ApplicationWork still cancels the worker during shutdown.
@MainActor final class StabilityMonitor: ObservableObject {
    static let shared = StabilityMonitor()
    @Published private(set) var busy = false
    @Published fileprivate var report: StabilityReport?
    @Published fileprivate var paused = false
    @Published fileprivate var ending = false
    @Published fileprivate var exporting = false
    @Published fileprivate var notice = ""
    private var session: StabilitySession?
    private init() {}

    fileprivate func start() {
        guard !busy, !exporting, ApplicationWork.isAcceptingWork else { return }
        guard MacEligibility.supported else { notice = MacEligibility.explanation; return }
        let worker = StabilitySession()
        session = worker
        busy = true
        ending = false
        paused = false
        notice = ""
        report = nil
        let ticket = ApplicationWork.begin { worker.cancel() }
        DispatchQueue(label: "PDF.stability.sampler", qos: .utility).async { [self] in
            defer { ticket.finish() }
            let result = worker.run(full: true) { snapshot in
                DispatchQueue.main.async { [self] in
                    if session === worker { report = snapshot }
                }
            }
            DispatchQueue.main.async { [self] in
                guard session === worker else { return }
                report = result
                session = nil
                busy = false
                ending = false
                paused = false
            }
        }
    }

    fileprivate func pause() {
        guard busy, !ending else { return }
        paused.toggle()
        session?.pause(paused)
    }

    fileprivate func cancel() {
        guard busy, !ending else { return }
        ending = true
        session?.cancel()
    }

    fileprivate func export(model: Workspace) {
        guard let report, !exporting, ApplicationWork.isAcceptingWork,
              let path = NativeOutput.destination(model: model, toolName: "Estabilidade", extension: "json",
                                                  originalName: "PDF-estabilidade.json") else { return }
        exporting = true
        notice = ""
        ApplicationTask.start { [self] in
            defer { exporting = false }
            do {
                try Task.checkCancellation()
                try await Task.detached(priority: .utility) {
                    let encoder = JSONEncoder()
                    encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
                    try NativeOutput.write(encoder.encode(report), to: path)
                }.value
                notice = report.completed24Hours ? "Relatório do ensaio completo salvo." : "Relatório parcial salvo."
            } catch { notice = "Não foi possível salvar o relatório. Escolha um novo nome e uma pasta gravável." }
        }
    }
}

struct StabilityPanel: View {
    @EnvironmentObject private var model: Workspace
    @ObservedObject var monitor: StabilityMonitor
    let otherMeasurement: Bool
    @State private var confirmingRestart = false

    var body: some View {
        GroupBox("Estabilidade por 24 horas") {
            VStack(alignment: .leading, spacing: 10) {
                Text("O app lê, busca e renderiza páginas de dois PDFs de teste, verifica o cache e processa imagens a cada minuto. Você pode continuar usando o app. Nenhum documento pessoal participa.")
                    .font(.callout)
                Text("Deixe o app aberto. O Mac pode repousar. O relógio exclui repouso, pausas, temperatura elevada, pressão crítica de memória e lacunas de observação acima de 30 segundos. Os intervalos monitorados contam para as 24 horas.")
                    .font(.caption).foregroundStyle(.secondary)
                if let report = monitor.report {
                    Text(status(report)).font(.headline)
                    ProgressView(value: min(86_400, report.elapsedSeconds), total: 86_400)
                        .accessibilityLabel("Tempo monitorado do ensaio")
                    Text("\(time(report.elapsedSeconds)) de 24:00:00 · \(PortugueseCount.label(report.cycles, "ciclo", "ciclos")) · \(PortugueseCount.label(report.renderedPages, "página processada", "páginas processadas"))")
                        .font(.callout).monospacedDigit()
                    Text("Processamento \(time(report.processingSeconds)) · Pausas \(time(report.manualPauseSeconds + report.resourcePauseSeconds)) · Lacunas \(time(report.unobservedSeconds))")
                        .font(.caption).foregroundStyle(.secondary)
                    if let error = report.errors.first {
                        Text("Falha em \(stageName(error.stage)), ciclo \(error.cycle), código \(error.code). Consulte o relatório.")
                            .font(.callout).foregroundStyle(.orange)
                    }
                    if report.errors.contains(where: { $0.stage == .cleanup }) {
                        Text("A pasta temporária de amostras não pôde ser removida.").font(.caption)
                    }
                } else if monitor.busy {
                    Text("Preparando os arquivos de teste…").font(.callout)
                }
                HStack {
                    if monitor.busy {
                        Button(monitor.paused ? "Retomar" : "Pausar") { monitor.pause() }
                            .disabled(monitor.ending).accessibilityIdentifier("pdf.stability.pause")
                        Button("Cancelar ensaio") { monitor.cancel() }
                            .disabled(monitor.ending).accessibilityIdentifier("pdf.stability.cancel")
                    } else {
                        Button("Iniciar ensaio de 24 horas") {
                            if monitor.report == nil { monitor.start() } else { confirmingRestart = true }
                        }
                        .disabled(otherMeasurement || monitor.exporting)
                        .accessibilityIdentifier("pdf.stability.start")
                    }
                    if monitor.report != nil {
                        Button("Exportar relatório…") { monitor.export(model: model) }
                            .disabled(monitor.exporting || monitor.ending)
                            .accessibilityIdentifier("pdf.stability.export")
                    }
                }
                if !monitor.notice.isEmpty { Text(monitor.notice).font(.callout) }
                Text("O relatório JSON é anônimo. Ao sair do app, o ensaio termina e os resultados que você não exportou são descartados.")
                    .font(.caption).foregroundStyle(.secondary)
            }.padding(10).frame(maxWidth: .infinity, alignment: .leading)
        }
        .alert("Iniciar outro ensaio?", isPresented: $confirmingRestart) {
            Button("Manter resultado", role: .cancel) {}
            Button("Substituir e iniciar", role: .destructive) { monitor.start() }
        } message: {
            Text("O resultado anterior será substituído na memória do app. Os relatórios já exportados continuarão intactos.")
        }
    }

    private func time(_ value: Double) -> String {
        let seconds = Int(value)
        return String(format: "%02d:%02d:%02d", seconds / 3_600, seconds / 60 % 60, seconds % 60)
    }

    private func status(_ report: StabilityReport) -> String {
        if monitor.ending { return "Cancelando e limpando as amostras…" }
        if monitor.paused { return "Ensaio em pausa" }
        switch report.state {
        case .preparing: return "Preparando amostras"
        case .monitoring: return "Monitorando este Mac"
        case .paused: return "Ensaio em pausa"
        case .cooling: return "Aguardando a temperatura ou a memória se normalizar"
        case .cancelled: return "Ensaio cancelado com resultado parcial"
        case .failed: return "Ensaio interrompido por erro"
        case .shortSample: return "Amostra breve"
        case .completed: return report.completed24Hours ? "24 horas monitoradas sem erros detectados" : "Ensaio incompleto"
        }
    }

    private func stageName(_ stage: StabilityReport.Stage) -> String {
        switch stage {
        case .preparation: return "preparação"
        case .read: return "leitura"
        case .search: return "busca"
        case .render: return "renderização"
        case .cache: return "cache"
        case .contrast: return "processamento de imagem"
        case .cleanup: return "limpeza"
        }
    }
}
