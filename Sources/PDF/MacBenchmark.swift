import AppKit
import PDFKit
import CryptoKit
import Darwin

/// The CLI remains alive long enough to cancel and reap OCR subprocesses before
/// the UI removes its private job directory. Signal handlers run off the main actor.
private final class BenchmarkSignalCancellation {
    private var sources: [DispatchSourceSignal] = []
    private var previous: [(Int32, sig_t?)] = []
    init(cancellation: NativeCancellation) {
        for number in [SIGINT, SIGTERM] {
            previous.append((number, Darwin.signal(number, SIG_IGN)))
            let source = DispatchSource.makeSignalSource(signal: number, queue: .global(qos: .utility))
            source.setEventHandler { cancellation.cancel() }
            source.resume()
            sources.append(source)
        }
    }
    deinit {
        for source in sources { source.cancel() }
        for (number, handler) in previous { Darwin.signal(number, handler) }
    }
}

struct OCRBenchmarkEvidence: Codable, Sendable {
    let backend: String
    let fallbackReason: String?
}

struct BenchmarkMetric: Codable, Identifiable, Sendable {
    let id:String
    let name:String
    let samplesMilliseconds:[Double]
    let detail:String
    let error:String?
    var contrastWarmup: ContrastEvidence? = nil
    var contrastSamples: [ContrastEvidence]? = nil
    var ocrWarmup: OCRBenchmarkEvidence? = nil
    var ocrSamples: [OCRBenchmarkEvidence]? = nil
    var processCPUMilliseconds: [Double]? = nil
    var reapedChildrenCPUMilliseconds: [Double]? = nil
    var medianMilliseconds:Double? {
        let sorted = samplesMilliseconds.sorted()
        guard !sorted.isEmpty else { return nil }
        return sorted.count % 2 == 0 ? (sorted[sorted.count/2-1]+sorted[sorted.count/2])/2 : sorted[sorted.count/2]
    }
}

struct BenchmarkReport: Codable, Sendable {
    let schemaVersion:Int
    let createdAt:Date
    let applicationVersion:String
    let processor:String
    let virtualization:String
    let architecture:String
    let operatingSystem:String
    let graphicsDevice:String
    let activeProcessorCount:Int
    let physicalMemoryBytes:UInt64
    let processPeakMemoryBytes:UInt64
    let sourceName:String
    let sourceSHA256:String
    let sourceBytes:Int
    let pageCount:Int
    let fixture:String?
    let repetitions:Int
    let metrics:[BenchmarkMetric]
    let methodology:String
    var resourcePolicy: PerformanceBudget? = nil
    var resourcePolicyAtStart: PerformanceBudget? = nil
    var thermalLevelAtStart: Int? = nil
    var thermalLevelAtEnd: Int? = nil
    var lowPowerMode: Bool? = nil
    var lowPowerModeAtStart: Bool? = nil
    var lowPowerModeAtEnd: Bool? = nil
    var energyMeasurement: String? = nil
    var computeEvidence: ComputeEvidence? = nil
    var contrastSampling: ContrastSamplingEvidence? = nil
    var readerMode: String? = nil
    var ioBlockBytes: Int? = nil
    var processorIdentifiesM4OrLater:Bool {
        guard let range = processor.range(of:"Apple M[0-9]+",options:.regularExpression),
              let generation = Int(processor[range].dropFirst(7)) else { return false }
        return generation >= 4
    }
}

@MainActor enum MacBenchmark {
    static func run(input:URL?,output:URL,pages:Int = 100) throws {
        // In-app runs place the report inside a parent-managed private job
        // directory. Its parent process can remove all copies even after SIGTERM.
        let cancellation = NativeCancellation()
        let signals = BenchmarkSignalCancellation(cancellation: cancellation)
        let report = try withExtendedLifetime(signals) {
            try measure(input:input,pages:pages,workDirectory:output.deletingLastPathComponent(),cancellation:cancellation)
        }
        try cancellation.check()
        let encoder = JSONEncoder(); encoder.outputFormatting = [.prettyPrinted,.sortedKeys]; encoder.dateEncodingStrategy = .iso8601
        try NativeOutput.write(encoder.encode(report),to:output)
        print("PDF benchmark saved: \(report.pageCount) pages; \(report.processor); processor identifies M4+=\(report.processorIdentifiesM4OrLater); \(report.virtualization)")
    }

    static func measure(input:URL?,pages:Int = 100,repetitions:Int = 3,includeOCR:Bool = true,workDirectory:URL? = nil,cancellation:NativeCancellation = NativeCancellation()) throws -> BenchmarkReport {
        try cancellation.check()
        guard (1...10_000).contains(pages),(1...10).contains(repetitions) else { throw failure("Escolha entre 1 e 10.000 páginas e entre 1 e 10 repetições.") }
        let folder = (workDirectory ?? FileManager.default.temporaryDirectory).appendingPathComponent("PDF-benchmark-" + UUID().uuidString,isDirectory:true)
        try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        defer { try? FileManager.default.removeItem(at:folder) }
        let source: URL
        let identity: BenchmarkSource
        if let input {
            source = folder.appendingPathComponent("benchmark-input.pdf")
            identity = try BenchmarkSource.read(input, copyTo: source, cancellation: cancellation)
            let copied = try BenchmarkSource.read(source, cancellation: cancellation)
            guard copied.bytes == identity.bytes, copied.fingerprint == identity.fingerprint else {
                throw failure("A cópia da medição difere do PDF original.")
            }
        } else {
            source = folder.appendingPathComponent("PDF-benchmark-v1.pdf")
            try fixture(pages: pages, to: source, cancellation: cancellation)
            identity = try BenchmarkSource.read(source, cancellation: cancellation)
        }
        guard let document = PDFDocument(url:source),!document.isLocked,document.pageCount > 0 else { throw failure("Escolha um PDF legível e desbloqueado, ou use o documento de amostra.") }
        let streaming = identity.bytes > 1_073_741_824 || document.pageCount > 2_000
        var sampling: ContrastSamplingEvidence?
        var metrics:[BenchmarkMetric] = []
        let thermalStart = ProcessInfo.processInfo.thermalState.rawValue
        let lowPowerStart = ProcessInfo.processInfo.isLowPowerModeEnabled
        let policyAtStart = AdaptivePerformance.current
        func cpuMilliseconds(_ who: Int32) -> Double {
            var usage = rusage()
            guard getrusage(who, &usage) == 0 else { return 0 }
            return Double(usage.ru_utime.tv_sec + usage.ru_stime.tv_sec) * 1000 +
                Double(usage.ru_utime.tv_usec + usage.ru_stime.tv_usec) / 1000
        }
        func record(_ id:String,_ name:String,_ detail:String,_ body:() throws -> Void) throws {
            var durations:[Double] = []
            var cpu: [Double] = [], children: [Double] = []
            do {
                // Warm the requested operation once; the report does not call
                // these results cold-cache or compare them to another machine.
                try cancellation.check()
                try autoreleasepool(invoking:body)
                try cancellation.check()
                for _ in 0..<repetitions {
                    try cancellation.check()
                    let start = DispatchTime.now().uptimeNanoseconds
                    let cpuStart = cpuMilliseconds(RUSAGE_SELF), childrenStart = cpuMilliseconds(RUSAGE_CHILDREN)
                    try autoreleasepool(invoking:body)
                    try cancellation.check()
                    durations.append(Double(DispatchTime.now().uptimeNanoseconds-start)/1_000_000)
                    cpu.append(max(0, cpuMilliseconds(RUSAGE_SELF) - cpuStart))
                    children.append(max(0, cpuMilliseconds(RUSAGE_CHILDREN) - childrenStart))
                }
                metrics.append(BenchmarkMetric(id:id,name:name,samplesMilliseconds:durations,detail:detail,error:nil,
                                               processCPUMilliseconds:cpu, reapedChildrenCPUMilliseconds:children))
            } catch {
                if error is CancellationError { throw error }
                metrics.append(BenchmarkMetric(id:id,name:name,samplesMilliseconds:durations,detail:detail,error:error.localizedDescription))
            }
        }
        try record("open","Abrir documento","Abrir o arquivo e resolver primeira e última página; cache do sistema preservado.") {
            guard let opened = PDFDocument(url:source),opened.pageCount == document.pageCount,
                  opened.page(at:0) != nil,opened.page(at:opened.pageCount-1) != nil else { throw failure("Abertura ou acesso às páginas falhou.") }
        }
        let extractDetail = streaming ? "Extrair o texto de cada página sem concatenar o documento." : "Percorrer o texto de todas as páginas."
        try record("extract","Extrair texto",extractDetail) {
            if streaming {
                let length = try BenchmarkSource.walk(document, search: false, cancellation: cancellation)
                if input == nil, length == 0 || document.page(at: pages - 1)?.string?.contains("página \(pages)") != true {
                    throw failure("A extração por página não recuperou a última página da amostra.")
                }
            } else {
                let text = document.string ?? ""
                if input == nil, !text.contains("página \(pages)") { throw failure("A extração não recuperou o conteúdo conhecido da última página da amostra.") }
            }
        }
        func matches() throws -> Int {
            if streaming { return try BenchmarkSource.walk(document, search: true, cancellation: cancellation) }
            return document.findString("benchmark", withOptions: .caseInsensitive).count
        }
        let expectedHits = try matches()
        let term = streaming ? "Busca literal por página sem distinguir maiúsculas e minúsculas." : "Termo fixo:"
        try record("search","Buscar no documento","\(term) benchmark; \(PortugueseCount.label(expectedHits, "ocorrência", "ocorrências")) na amostra selecionada.") {
            let count = try matches()
            guard count == expectedHits, input != nil || count == pages else {
                throw failure("A busca não reproduziu a quantidade de ocorrências do documento.")
            }
        }
        let indexes = Array(Set([0,document.pageCount/2,document.pageCount-1])).sorted()
        try record("render","Renderizar páginas","Primeira, central e última página; miniatura de até 1.200 × 1.600 pontos.") {
            for index in indexes {
                guard let page = document.page(at:index) else { throw failure("Página indisponível.") }
                let thumbnail = page.thumbnail(of:NSSize(width:1200,height:1600),for:.cropBox)
                guard thumbnail.cgImage(forProposedRect:nil,context:nil,hints:nil) != nil else { throw failure("Renderização indisponível.") }
            }
        }
        if let first = document.page(at:0) {
            let raster = first.thumbnail(of:NSSize(width:1200,height:1600),for:.cropBox)
            if let image = raster.cgImage(forProposedRect:nil,context:nil,hints:nil) {
                var paths: [ContrastEvidence] = []
                try record("contrast","Processar imagem","Core Image na primeira página com contexto Metal ou CPU, conforme os recursos disponíveis.") {
                    let frame = try GPUImageProcessor.render(image)
                    guard frame.image.width == image.width,frame.image.height == image.height else { throw failure("O processamento alterou as dimensões.") }
                    paths.append(frame.evidence)
                }
                if let index = metrics.lastIndex(where: { $0.id == "contrast" }) {
                    metrics[index].contrastWarmup = paths.first
                    metrics[index].contrastSamples = Array(paths.dropFirst())
                }
                sampling = try ContrastSamplingEvidence.measure(image, repetitions: repetitions, cancellation: cancellation)
                if includeOCR {
                    var evidence: [OCRBenchmarkEvidence] = []
                    try record("ocr","Reconhecer texto","OCR local na primeira página, inglês. Cada amostra identifica o motor usado. O tempo inclui tentativas e processos auxiliares; a memória é somente do processo principal, sem somar os filhos. Não mede utilização da NPU.") {
                        let result = try LocalOCR.recognize(image,language:"en",cancellation:cancellation)
                        if input == nil, !result.observations.contains(where:{ $0.string.localizedCaseInsensitiveContains("benchmark") }) {
                            throw failure("O OCR não reconheceu o texto conhecido da amostra.")
                        }
                        evidence.append(OCRBenchmarkEvidence(backend:result.backend,fallbackReason:result.fallbackReason))
                    }
                    if let index = metrics.lastIndex(where: { $0.id == "ocr" }) {
                        metrics[index].ocrWarmup = evidence.first
                        metrics[index].ocrSamples = Array(evidence.dropFirst())
                    }
                }
            }
        }
        try cancellation.check()
        let compute = try ComputeEvidence.run(repetitions: repetitions) { try cancellation.check() }
        var usage = rusage()
        let peak = getrusage(RUSAGE_SELF,&usage) == 0 ? UInt64(max(0,usage.ru_maxrss)) : 0
        #if arch(arm64)
        let architecture = "arm64"
        #else
        let architecture = "other"
        #endif
        var report = BenchmarkReport(schemaVersion:1,createdAt:Date(),applicationVersion:Bundle.main.object(forInfoDictionaryKey:"CFBundleShortVersionString") as? String ?? "development",
                               processor:processorName(),virtualization:virtualizationStatus(),architecture:architecture,operatingSystem:ProcessInfo.processInfo.operatingSystemVersionString,
                               graphicsDevice:AppleHardware.graphicsDevice,activeProcessorCount:ProcessInfo.processInfo.activeProcessorCount,
                               physicalMemoryBytes:ProcessInfo.processInfo.physicalMemory,processPeakMemoryBytes:peak,
                               sourceName:input?.lastPathComponent ?? "Amostra sintética PDF v1",sourceSHA256:identity.fingerprint,sourceBytes:identity.bytes,pageCount:document.pageCount,
                               fixture:input == nil ? "text-and-vector-v1" : nil,repetitions:repetitions,metrics:metrics,
                               methodology:"Processo dedicado pelo aplicativo; arquivo de entrada copiado para pasta privada e removido ao terminar; uma execução de aquecimento e repetições sequenciais. Não limpa caches. Pico de RSS inclui geração/leitura da amostra, aquecimento e todas as operações. A amostra sintética contém texto e vetores; use o mesmo arquivo e SHA-256 para comparações entre Macs. O nome da GPU identifica disponibilidade, não mede ocupação nem uso do Neural Engine. Erros de uma operação são registrados, não convertidos em tempos zero.")
        report.computeEvidence = compute
        report.contrastSampling = sampling
        report.readerMode = streaming ? "pagewise" : "pdfkit"
        report.ioBlockBytes = BenchmarkSource.blockBytes
        report.resourcePolicy = AdaptivePerformance.current
        report.resourcePolicyAtStart = policyAtStart
        report.thermalLevelAtStart = thermalStart
        report.thermalLevelAtEnd = ProcessInfo.processInfo.thermalState.rawValue
        report.lowPowerMode = ProcessInfo.processInfo.isLowPowerModeEnabled
        report.lowPowerModeAtStart = lowPowerStart
        report.lowPowerModeAtEnd = report.lowPowerMode
        report.energyMeasurement = "Não coletada. Tempo de CPU é medido por getrusage; filhos incluem somente processos já recolhidos. CPU não equivale a energia, ocupação da GPU ou uso do Neural Engine."
        return report
    }
    static func processorName() -> String {
        systemString("machdep.cpu.brand_string") ?? "Processador não identificado"
    }
    private static func systemString(_ key:String) -> String? {
        var size = 0
        guard sysctlbyname(key,nil,&size,nil,0) == 0,size > 0 else { return nil }
        var bytes = [UInt8](repeating:0,count:size)
        let result = bytes.withUnsafeMutableBytes { sysctlbyname(key,$0.baseAddress,&size,nil,0) }
        return result == 0 ? String(decoding:bytes.prefix(while:{$0 != 0}),as:UTF8.self) : nil
    }
    private static func virtualizationStatus() -> String {
        var flag:Int32 = 0, size = MemoryLayout<Int32>.size
        let detected = sysctlbyname("kern.hv_vmm_present",&flag,&size,nil,0) == 0 && flag != 0
        if detected || processorName().localizedCaseInsensitiveContains("virtual") || (systemString("hw.model") ?? "").localizedCaseInsensitiveContains("virtual") { return "Virtualização detectada nos indicadores do sistema." }
        return "Virtualização não detectada pelos indicadores disponíveis; isso não certifica execução em hardware físico."
    }
    static func fixture(pages:Int,to destination:URL, cancellation: NativeCancellation = NativeCancellation()) throws {
        var bounds = CGRect(x:0,y:0,width:595,height:842)
        guard let context = CGContext(destination as CFURL,mediaBox:&bounds,nil) else { throw failure("Não foi possível preparar a amostra.") }
        defer { context.closePDF() }
        for page in 1...pages {
            try cancellation.check()
            autoreleasepool {
            context.beginPDFPage(nil)
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current = NSGraphicsContext(cgContext:context,flipped:false)
            ("PDF benchmark · página \(page)" as NSString).draw(at:NSPoint(x:42,y:775),withAttributes:[.font:NSFont.systemFont(ofSize:22,weight:.semibold),.foregroundColor:NSColor.systemBlue])
            for row in 0..<25 {
                ("Document reading, search and rendering sample — row \(row+1)." as NSString).draw(at:NSPoint(x:42,y:CGFloat(725-row*22)),withAttributes:[.font:NSFont.systemFont(ofSize:12),.foregroundColor:NSColor.black])
            }
            context.setFillColor(NSColor.systemBlue.cgColor)
            context.fill(CGRect(x:42,y:80,width:CGFloat(180+page%150),height:28))
            NSGraphicsContext.restoreGraphicsState()
            context.endPDFPage()
            }
        }
    }
    private static func failure(_ message:String) -> NSError { NSError(domain:"PDF.Benchmark",code:1,userInfo:[NSLocalizedDescriptionKey:message]) }
}

@MainActor enum BenchmarkAuditChecks {
    static func run() throws {
        let report = try MacBenchmark.measure(input:nil,pages:4,repetitions:2,includeOCR:false)
        guard report.pageCount == 4,report.sourceBytes > 0,report.sourceSHA256.count == 64,
              report.metrics.count == 5,report.metrics.allSatisfy({ $0.error == nil && $0.samplesMilliseconds.count == 2 && $0.samplesMilliseconds.allSatisfy({ $0.isFinite && $0 >= 0 }) }) else {
            throw NSError(domain:"PDF.BenchmarkAudit",code:1,userInfo:[NSLocalizedDescriptionKey:"O benchmark não executou medições válidas das operações esperadas."])
        }
        let encoder = JSONEncoder(); let decoded = try JSONDecoder().decode(BenchmarkReport.self,from:encoder.encode(report))
        guard decoded.sourceSHA256 == report.sourceSHA256, decoded.metrics.count == report.metrics.count else { throw RecoveryError.invalidRecord }
        guard let evidence = decoded.computeEvidence, evidence.predictionMilliseconds.count == 2,
              !evidence.neuralEngineUtilizationMeasured,
              (evidence.gpuMilliseconds.count == 2 && evidence.unavailableReason == nil)
              || (evidence.gpuMilliseconds.isEmpty && evidence.unavailableReason != nil) else { throw RecoveryError.invalidRecord }
        guard decoded.readerMode == "pdfkit", decoded.ioBlockBytes == 1_048_576,
              decoded.contrastSampling?.milliseconds.count == 2,
              evidence.metal4Supported != nil, evidence.metal4QueueCreated != nil,
              evidence.metal4QueueCreated != true || evidence.metal4Supported == true else {
            throw RecoveryError.invalidRecord
        }
        try PageAccelerationAudit.run()
        print("Benchmark harness audit passed; processor: \(report.processor); \(report.virtualization)")
    }
}
