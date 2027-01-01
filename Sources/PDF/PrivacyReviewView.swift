import AppKit
import CoreGraphics
import Foundation
import SwiftUI

/// No extracted text or page bitmap is exchanged with the engine. Each
/// suggestion identifies one occurrence on one displayed crop box.
private struct PrivacyOccurrence: Decodable, Identifiable {
    enum Kind: String, Decodable {
        case cpf, cnpj, rg, pis, cnh, passport, email, phone, cpf_phone
        var label: String {
            switch self {
            case .cpf: return "CPF"
            case .cnpj: return "CNPJ"
            case .rg: return "RG"
            case .pis: return "PIS, NIS ou PASEP"
            case .cnh: return "CNH"
            case .passport: return "Passaporte"
            case .email: return "E-mail"
            case .phone: return "Telefone"
            case .cpf_phone: return "CPF ou celular"
            }
        }
    }
    let id: String
    let kind: Kind
    let page: Int
    let region: [Double]

    var label: String { "\(id.split(separator: "r").last ?? ""). \(kind.label)" }

    func frame(in size: CGSize) -> CGRect {
        CGRect(x: CGFloat(region[0]) * size.width, y: CGFloat(region[1]) * size.height,
               width: CGFloat(region[2] - region[0]) * size.width, height: CGFloat(region[3] - region[1]) * size.height)
    }
}

private enum PrivacyFailure: LocalizedError {
    case report, changed, render, approval
    var errorDescription: String? {
        switch self {
        case .report: return "A lista de sugestões é inválida ou incompleta. Refaça a revisão."
        case .changed: return "O arquivo mudou desde a análise. Feche esta janela e revise o documento de novo."
        case .render: return "Não foi possível exibir a página com segurança. Confira a senha e o documento."
        case .approval: return "Selecione e confirme as ocorrências da revisão atual."
        }
    }
}

private struct PrivacyReport: Decodable {
    let version: Int
    let source_sha256: String
    let plan_sha256: String
    let pages: [Int]
    let without_text: [Int]
    let suggestions: [PrivacyOccurrence]

    static func decode(_ bytes: Data) throws -> Self {
        guard let value = try? JSONDecoder().decode(Self.self, from: bytes),
              value.version == 1, LibraryFiles.validHash(value.source_sha256),
              LibraryFiles.validHash(value.plan_sha256), (1...10_000).contains(value.pages.count),
              value.suggestions.count <= 5_000, value.pages.allSatisfy({ $0 > 0 }) else { throw PrivacyFailure.report }
        let scope = Set(value.pages), empty = Set(value.without_text)
        guard scope.count == value.pages.count, empty.count == value.without_text.count,
              empty.isSubset(of: scope) else { throw PrivacyFailure.report }
        var numbers = [Int: Int]()
        for item in value.suggestions {
            numbers[item.page, default: 0] += 1
            guard scope.contains(item.page), !empty.contains(item.page),
                  item.id == "p\(item.page)-r\(numbers[item.page, default: 0])",
                  item.region.count == 4, item.region.allSatisfy({ $0.isFinite && (0...1).contains($0) }),
                  item.region[0] < item.region[2], item.region[1] < item.region[3] else { throw PrivacyFailure.report }
        }
        return value
    }

    func selection(_ ids: Set<String>, approved: Bool) throws -> [String: Any] {
        guard approved, !ids.isEmpty, ids.isSubset(of: Set(suggestions.map(\.id))) else { throw PrivacyFailure.approval }
        // The engine will re-read and match the exact bytes again, verify the
        // plan, resolve each ID and audit the sanitized copy before publishing.
        return ["source_sha256": source_sha256, "plan_sha256": plan_sha256, "approved": true, "ids": ids.sorted()]
    }
}

private enum PrivacyRaster {
    static func image(_ url: URL, digest: String, password: String, page: Int) throws -> CGImage {
        let bytes = try LibraryFiles.read(url, maximum: LibraryFiles.maximumPDF)
        guard LibraryFiles.hash(bytes) == digest else { throw PrivacyFailure.changed }
        try Task.checkCancellation()
        guard page > 0, let provider = CGDataProvider(data: bytes as CFData),
              let document = CGPDFDocument(provider) else { throw PrivacyFailure.render }
        // The page's objects are borrowed from this document. Keeping just
        // CGPDFPage alive is insufficient when the optimizer releases its owner.
        defer { withExtendedLifetime((document,provider,bytes)) {} }
        if !document.isUnlocked {
            guard !password.utf8.contains(0), password.withCString({ document.unlockWithPassword($0) }) else {
                throw PrivacyFailure.render
            }
        }
        guard page <= document.numberOfPages, let source = document.page(at: page) else { throw PrivacyFailure.render }
        let box = source.getBoxRect(.cropBox).standardized.intersection(source.getBoxRect(.mediaBox).standardized)
        guard box.minX.isFinite, box.minY.isFinite, box.width.isFinite, box.height.isFinite,
              box.width >= 1, box.height >= 1, max(box.width, box.height) <= 100_000,
              source.rotationAngle % 90 == 0 else { throw PrivacyFailure.render }
        let scale = min(4, 2400 / max(box.width, box.height))
        let rotated = source.rotationAngle % 180 != 0
        let width = Int(((rotated ? box.height : box.width) * scale).rounded())
        let height = Int(((rotated ? box.width : box.height) * scale).rounded())
        let target = CGRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height))
        guard min(width, height) >= 4, let space = CGColorSpace(name:CGColorSpace.sRGB),
              let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                      bytesPerRow: width * 4, space: space,
                                      bitmapInfo: CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue) else { throw PrivacyFailure.render }
        context.setFillColor(red:1,green:1,blue:1,alpha:1)
        context.fill(target)
        context.concatenate(source.getDrawingTransform(.cropBox, rect: target, rotate: 0, preserveAspectRatio: false))
        context.drawPDFPage(source)
        try Task.checkCancellation()
        guard let output = context.makeImage() else { throw PrivacyFailure.render }
        return output
    }
}

struct PrivacyReviewView: View {
    let source: URL
    let pages: String
    let password: String
    @EnvironmentObject private var model: Workspace
    @Environment(\.dismiss) private var dismiss
    @State private var report: PrivacyReport?
    @State private var selected = Set<String>()
    @State private var page = 1
    @State private var bitmap: CGImage?
    @State private var rendering: Task<Void, Never>?
    @State private var running = false
    @State private var completed: URL?
    @State private var failure = ""
    @State private var confirm = false
    @State private var zoom: CGFloat = 1
    @State private var hidden = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("Revisar dados pessoais", systemImage: "person.text.rectangle").font(.title2.bold())
                Spacer()
                Text(source.lastPathComponent).lineLimit(1).truncationMode(.middle).foregroundStyle(.secondary)
            }
            Text("O PDF procura padrões de documentos brasileiros, telefones e e-mails no texto local. Pode haver enganos e omissões, inclusive em imagens. Confira cada destaque. A revisão não garante anonimato.").font(.callout)
            if let completed {
                VStack(spacing: 12) {
                    Label("Cópia criada e verificada", systemImage: "checkmark.circle").font(.title2)
                    Text("Confira o resultado e as demais páginas antes de compartilhar.")
                    Button("Mostrar no Finder") { NSWorkspace.shared.activateFileViewerSelecting([completed]) }
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let report {
                review(report)
            } else {
                VStack {
                    if running { ProgressView("Procurando ocorrências no Mac…") }
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            if !failure.isEmpty { Text(failure).font(.callout).foregroundStyle(.red).textSelection(.enabled) }
            Divider()
            HStack {
                if running {
                    Button("Cancelar operação") { model.cancel() }
                    ProgressView().controlSize(.small)
                } else {
                    Button("Fechar") { dismiss() }.keyboardShortcut(.cancelAction)
                }
                Spacer()
                if completed == nil && report != nil {
                    Button("Limpar seleção") { selected.removeAll() }.disabled(selected.isEmpty || running)
                    Button("Ocultar na cópia (\(selected.count))…") { confirm = true }
                        .buttonStyle(.borderedProminent).disabled(!canSave).accessibilityIdentifier("pdf.privacy.confirm")
                }
            }
        }
        .padding(18).frame(width: 840, height: 680)
        .interactiveDismissDisabled(running)
        .confirmationDialog("Criar uma cópia com \(selected.count) ocorrências ocultadas?", isPresented: $confirm) {
            Button("Confirmar e escolher destino…") { save() }
            Button("Cancelar", role: .cancel) {}
        } message: {
            Text("O original será preservado. Na cópia, a remoção é permanente e afeta todo o conteúdo dentro das áreas marcadas. A limpeza também remove anexos, metadados, links, texto invisível, estrutura de acessibilidade e OCR de todo o PDF. Campos e anotações ficam estáticos. Assinaturas podem perder a validade.")
        }
        .onAppear {
            hidden = false
            if !running && report == nil && completed == nil { analyze() }
        }
        .onDisappear {
            hidden = true
            rendering?.cancel()
            rendering = nil
            bitmap = nil
            selected.removeAll()
        }
    }

    private var canSave: Bool {
        !running && !model.busy && !selected.isEmpty && bitmap != nil && rendering == nil && completed == nil
    }

    @ViewBuilder private func review(_ report: PrivacyReport) -> some View {
        if !report.without_text.isEmpty {
            let numbers = report.without_text.prefix(8).map(String.init).joined(separator: ", ")
            let suffix = report.without_text.count > 8 ? " e outras" : ""
            Label("Sem texto nas páginas \(numbers)\(suffix). Para incluí-las, use OCR e revise a cópia pesquisável.", systemImage: "exclamationmark.triangle")
                .font(.caption).foregroundStyle(.secondary)
        }
        if report.suggestions.isEmpty {
            ContentUnavailableView("Nenhum padrão encontrado", systemImage: "text.magnifyingglass",
                                   description: Text("Confira o documento visualmente. Volte à ferramenta de ocultação para indicar um texto ou uma área."))
        } else {
            let items = report.suggestions.filter { $0.page == page }
            let choices = Set(report.suggestions.map(\.page))
            HStack {
                Picker("Página", selection: Binding(get: { page }, set: { show($0, in: report) })) {
                    ForEach(report.pages.filter { choices.contains($0) }, id: \.self) { n in Text("\(n)").tag(n) }
                }.frame(width: 140).disabled(rendering != nil || running)
                Text("\(choices.count) páginas com sugestões · \(report.suggestions.count) ocorrências").font(.caption)
                Spacer()
                Slider(value: $zoom, in: 1...4, step: 0.25).frame(width: 110).accessibilityLabel("Ampliação")
                Button("Ajustar") { zoom = 1 }
            }
            HStack(alignment: .top, spacing: 14) {
                ZStack {
                    Color(nsColor: .underPageBackgroundColor)
                    if let bitmap { pageImage(bitmap, items: items) }
                    else if rendering != nil { ProgressView("Exibindo página…") }
                    else { Button("Repetir prévia") { show(page, in: report) } }
                }.clipShape(RoundedRectangle(cornerRadius: 6))
                controls(items).frame(width: 245).disabled(bitmap == nil || running)
            }.frame(maxWidth: .infinity, maxHeight: .infinity)
            Text("Laranja indica uma sugestão. Vermelho marca a área a ocultar, incluindo conteúdo sobreposto. A lista mostra apenas as páginas com sugestões.").font(.caption).foregroundStyle(.secondary)
        }
    }

    private func controls(_ items: [PrivacyOccurrence]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Página \(page)").font(.headline)
            let ids = Set(items.map(\.id))
            let all = ids.isSubset(of: selected)
            Button(all ? "Desmarcar esta página" : "Marcar todas nesta página") {
                if all { selected.subtract(ids) } else { selected.formUnion(ids) }
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 9) {
                    ForEach(items) { item in
                        Toggle(item.label, isOn: Binding(get: { selected.contains(item.id) },
                                                        set: { update(item, chosen: $0) }))
                            .toggleStyle(.checkbox)
                            .help("Centro da área em \(Int((item.region[0]+item.region[2])*50))% da largura e \(Int((item.region[1]+item.region[3])*50))% da altura.")
                    }
                }
            }.id(page)
        }
    }

    private func pageImage(_ image: CGImage, items: [PrivacyOccurrence]) -> some View {
        GeometryReader { frame in
            let factor = zoom * min(frame.size.width / CGFloat(image.width), frame.size.height / CGFloat(image.height))
            let size = CGSize(width: CGFloat(image.width) * factor, height: CGFloat(image.height) * factor)
            ScrollView([.horizontal, .vertical]) {
                ZStack(alignment: .topLeading) {
                    Image(decorative: image, scale: 1).resizable().frame(width: size.width, height: size.height)
                    ForEach(items) { item in
                        let rect = item.frame(in: size)
                        let chosen = selected.contains(item.id)
                        let color: Color = chosen ? .red : .orange
                        Rectangle().fill(color.opacity(chosen ? 0.32 : 0.15))
                            .overlay(Rectangle().strokeBorder(color, lineWidth: chosen ? 2 : 1))
                            .frame(width: rect.width, height: rect.height)
                            .contentShape(Rectangle())
                            .onTapGesture { update(item, chosen: !chosen) }
                            .position(x: rect.midX, y: rect.midY)
                            .accessibilityHidden(true)
                        Text(String(item.id.split(separator: "r").last ?? ""))
                            .font(.caption2.bold()).foregroundStyle(.black)
                            .padding(.horizontal, 3).background(color)
                            .position(x: max(12, rect.minX - 13), y: max(7, rect.minY))
                            .allowsHitTesting(false).accessibilityHidden(true)
                    }
                }
                .frame(width: size.width, height: size.height)
                .frame(minWidth: frame.size.width, minHeight: frame.size.height)
            }.id(page)
        }
    }

    private func update(_ item: PrivacyOccurrence, chosen: Bool) {
        guard bitmap != nil, !running, item.page == page else { return }
        if chosen { selected.insert(item.id) } else { selected.remove(item.id) }
    }

    private func show(_ number: Int, in plan: PrivacyReport) {
        guard !running, rendering == nil, plan.pages.contains(number) else { return }
        bitmap = nil
        page = number
        failure = ""
        let url = source, secret = password, digest = plan.source_sha256
        rendering = ApplicationTask.start {
            let worker = Task.detached(priority: .userInitiated) {
                try PrivacyRaster.image(url, digest: digest, password: secret, page: number)
            }
            do {
                let result = try await withTaskCancellationHandler(operation: { try await worker.value },
                                                                    onCancel: { worker.cancel() })
                try Task.checkCancellation()
                if !hidden && page == number { bitmap = result }
            } catch {
                if !Task.isCancelled { failure = error.localizedDescription }
            }
            if !Task.isCancelled { rendering = nil }
        }
    }

    private func analyze() {
        guard !model.busy else { failure = "Aguarde a operação em andamento e abra a revisão de novo."; return }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("PDF-privacy-\(UUID().uuidString)", isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        } catch { failure = "Não foi possível preparar a revisão local."; return }
        let output = directory.appendingPathComponent("review.json")
        running = true
        model.execute(operation: "privacy-review", inputs: [source], output: output,
                      options: ["pages": pages, "password": password], title: "Revisando dados pessoais", completion: { result in
            running = false
            defer { try? FileManager.default.removeItem(at: directory) }
            if model.lastOutput == output { model.lastOutput = nil }
            guard !hidden else { return }
            do {
                let file = try result.get()
                let plan = try PrivacyReport.decode(LibraryFiles.read(file, maximum: LibraryFiles.maximumManifest))
                report = plan
                model.message = "Revisão local pronta."
                if let first = plan.suggestions.first { show(first.page, in: plan) }
            } catch {
                failure = error.localizedDescription
                model.message = failure
            }
        })
    }

    private func save() {
        guard canSave, let report else { return }
        do {
            let approval = try report.selection(selected, approved: true)
            guard let url = NativeOutput.destination(model: model, toolName: "Ocultar dados pessoais", originalURL: source) else { return }
            running = true
            failure = ""
            model.execute(operation: "redact", inputs: [source], output: url,
                          options: ["pages": pages, "password": password, "privacy_selection": approval],
                          title: "Ocultando dados revisados", completion: { result in
                running = false
                switch result {
                case .failure(let error): failure = error.localizedDescription
                case .success(let output):
                    completed = output
                    bitmap = nil
                    selected.removeAll()
                }
            })
        } catch { failure = error.localizedDescription }
    }
}

/// Exercised by the native smoke suite with a synthetic document.
enum PrivacyReviewAudit {
    static func run() throws {
        let files = FileManager.default
        let directory = files.temporaryDirectory.appendingPathComponent("PDF-privacy-test-\(UUID().uuidString)", isDirectory: true)
        try files.createDirectory(at: directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? files.removeItem(at: directory) }
        let source = directory.appendingPathComponent("Source.pdf")
        let data = NSMutableData()
        var size = CGRect(x: 0, y: 0, width: 160, height: 240)
        guard let consumer = CGDataConsumer(data: data as CFMutableData),
              let ctx = CGContext(consumer: consumer, mediaBox: &size, nil) else { throw PrivacyFailure.render }
        ctx.beginPDFPage(nil)
        ctx.setFillColor(red: 0, green: 0, blue: 0, alpha: 1)
        ctx.fill(CGRect(x: 40, y: 120, width: 80, height: 60))
        ctx.endPDFPage()
        ctx.closePDF()
        let pdf = data as Data, hash = LibraryFiles.hash(pdf)
        try NativeOutput.write(pdf, to: source)
        func build(_ changes: [String: Any] = [:], _ item: [String: Any] = [:]) throws -> PrivacyReport {
            var entry: [String: Any] = ["id": "p1-r1", "page": 1, "kind": "cpf", "region": [0.25, 0.25, 0.75, 0.5]]
            entry.merge(item) { _, new in new }
            var record: [String: Any] = ["version": 1, "source_sha256": hash, "plan_sha256": hash,
                                         "pages": [1], "without_text": [Int](), "suggestions": [entry]]
            record.merge(changes) { _, new in new }
            return try PrivacyReport.decode(JSONSerialization.data(withJSONObject: record))
        }
        let plan = try build()
        guard let item = plan.suggestions.first, item.kind == .cpf,
              item.frame(in: size.size) == CGRect(x: 40, y: 60, width: 80, height: 60),
              (try? build(["version": 2])) == nil, (try? build(["source_sha256": ""])) == nil,
              (try? build(["pages": [1, 1]])) == nil, (try? build(["without_text": [1]])) == nil,
              (try? build([:], ["kind": "unknown"])) == nil, (try? build([:], ["id": "p1-r2"])) == nil,
              (try? build([:], ["page": 2])) == nil, (try? build([:], ["region": [0, 0, 0, 1]])) == nil,
              (try? build([:], ["region": [0, 0, 1, 2]])) == nil, (try? build([:], ["region": [0]])) == nil else {
            throw PrivacyFailure.report
        }
        let approval = try plan.selection([item.id], approved: true)
        guard approval.count == 4, approval["ids"] as? [String] == [item.id], approval["approved"] as? Bool == true,
              (try? plan.selection([], approved: true)) == nil,
              (try? plan.selection([item.id], approved: false)) == nil,
              (try? plan.selection(["p1-r3"], approved: true)) == nil else { throw PrivacyFailure.approval }
        func require(_ flag: Bool, _ detail: String) throws {
            guard flag else { throw NSError(domain:"PDF.PreviewAudit",code:1,userInfo:[NSLocalizedDescriptionKey:detail]) }
        }
        let image = try PrivacyRaster.image(source, digest: hash, password: "", page: 1)
        try require(image.width == 640 && image.height == 960 && image.bitsPerPixel == 32,
                    "Prévia inesperada de \(image.width) × \(image.height), \(image.bitsPerPixel) bits.")
        // Use CGImage's top-left crop coordinates, the same as the displayed
        // bitmap. Materialize an explicit RGBA8 surface before sampling. An
        // optimized provider can have a cropped, padded or deferred backing.
        func sample(_ point: CGPoint) throws -> [UInt8] {
            let rect = CGRect(x:point.x-2,y:point.y-2,width:4,height:4)
            guard let sample = image.cropping(to:rect), let space = CGColorSpace(name:CGColorSpace.sRGB) else {
                throw PrivacyFailure.render
            }
            var rgba = [UInt8](repeating:0,count:4*4*4)
            try rgba.withUnsafeMutableBytes { (buffer:UnsafeMutableRawBufferPointer) in
                guard let surface = CGContext(data:buffer.baseAddress,width:4,height:4,bitsPerComponent:8,
                                              bytesPerRow:16,space:space,bitmapInfo:CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue) else { throw PrivacyFailure.render }
                surface.setBlendMode(.copy)
                surface.draw(sample,in:CGRect(x:0,y:0,width:4,height:4))
                surface.flush()
            }
            return rgba
        }
        let center = try sample(CGPoint(x:320,y:360))
        if center.first != 0 {
            // Diagnostic uses only a synthetic drawing, never document data.
            var grid = [String]()
            for y in stride(from:60,through:900,by:120) {
                let row = try stride(from:80,through:560,by:160).map { x -> String in
                    let patch = try sample(CGPoint(x:x,y:y))
                    return "\(patch[0])"
                }
                grid.append(row.joined(separator:","))
            }
            CIDiagnostics.record("Synthetic preview intensity samples: " + grid.joined(separator:" / "),level:"notice")
        }
        let frame = item.frame(in: CGSize(width:image.width,height:image.height))
        try require(frame == CGRect(x:160,y:240,width:320,height:240), "A marca não corresponde à área proposta.")
        for point in [CGPoint(x:frame.midX,y:frame.midY),CGPoint(x:frame.minX+6,y:frame.minY+6),
                      CGPoint(x:frame.maxX-6,y:frame.maxY-6)] {
            let colors = try sample(point)
            try require(colors.enumerated().allSatisfy { $0.offset % 4 == 3 ? $0.element == 255 : $0.element < 20 },
                        "A marca não cobre o desenho em \(point). Amostra de teste \(Array(colors.prefix(4))).")
        }
        for point in [CGPoint(x:320,y:660),CGPoint(x:frame.minX-6,y:frame.minY+6),CGPoint(x:frame.midX,y:frame.minY-6),
                      CGPoint(x:frame.maxX+6,y:frame.maxY-6),CGPoint(x:frame.midX,y:frame.maxY+6)] {
            let colors = try sample(point)
            try require(colors.allSatisfy { $0 > 230 },
                        "O desenho ultrapassa a marca em \(point). Amostra de teste \(Array(colors.prefix(4))).")
        }
        try require((try? PrivacyRaster.image(source,digest:hash,password:"",page:2)) == nil, "Foi aceita uma página inexistente.")
        try require((try? PrivacyRaster.image(source,digest:LibraryFiles.hash(Data()),password:"",page:1)) == nil,
                    "Foi aceita uma identidade de origem incorreta.")
        let intact = try Data(contentsOf:source) == pdf
        try require(intact, "O original da prévia mudou.")
        let listing = try files.contentsOfDirectory(atPath:directory.path)
        try require(listing == [source.lastPathComponent], "A prévia deixou arquivos adicionais na pasta de teste.")
    }
}
