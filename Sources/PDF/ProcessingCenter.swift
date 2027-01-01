import AppKit
import Foundation
import SwiftUI
import PDFKit

/// In-memory event summaries. No file names, URLs, options, credentials,
/// document excerpts or worker diagnostics are written into this history.
@MainActor final class ProcessingLog: ObservableObject {
    enum Outcome: String { case finished = "Concluído", cancelled = "Cancelado", failed = "Falha", review = "Conferir saída" }
    struct Job: Identifiable {
        var id: UUID
        let name: String
        let count: Int
        let started: Date
        var fraction: Double?
        var outcome: Outcome?
        var duration: TimeInterval?
    }
    @Published private(set) var active: Job?
    @Published private(set) var recent = [Job]()
    func begin(_ token: UUID, operation: String, count: Int) {
        let title = tools.first { $0.id == operation }?.name ?? [
            "privacy-review":"Revisão de privacidade", "translate-layout":"Tradução de layout",
            "office":"Conversão do Office", "properties-inspect":"Inspeção de propriedades",
            "properties-edit":"Propriedades", "visual-copy":"Cópia visual"
        ][operation] ?? "Processamento local"
        active = Job(id: token, name: title, count: count, started: Date())
    }
    func progress(_ token:UUID, done:Int, total:Int) {
        guard active?.id == token, total > 0, done >= 0, done <= total else { return }
        active?.fraction = Double(done) / Double(total)
    }
    func end(_ token: UUID, _ result: Outcome) {
        guard var event = active, event.id == token else { return }
        event.outcome = result
        event.duration = max(0,Date().timeIntervalSince(event.started))
        recent = [event] + Array(recent.prefix(99))
        active = nil
    }
    func clear() { recent = [] }
    static func audit() throws {
        let log = ProcessingLog()
        let key = UUID()
        log.begin(key, operation: "input-document@example.invalid", count: 3)
        log.progress(key, done: 2, total: 4)
        log.progress(UUID(), done: 4, total: 4)
        log.end(UUID(), .cancelled)
        guard log.active?.name == "Processamento local", log.active?.fraction == 0.5 else { throw PreferenceError.invalid("Um evento de outra tarefa alterou o progresso.") }
        log.end(key, .review)
        guard log.active == nil, log.recent.first?.outcome == .review else { throw PreferenceError.invalid("O resultado de revisão foi perdido.") }
        for _ in 0...100 { log.begin(key,operation:"merge",count:2);log.end(key,.finished) }
        guard log.recent.count == 100 else { throw PreferenceError.invalid("Histórico de execução fora do limite.") }
        log.clear()
        guard log.recent.isEmpty else { throw PreferenceError.invalid("O histórico não foi limpo.") }
    }
}

struct ProcessingCenterView: View {
    @EnvironmentObject var model: Workspace
    @ObservedObject var log: ProcessingLog
    @ObservedObject var automation: AutomationCoordinator
    @MainActor init(log: ProcessingLog, automation: AutomationCoordinator? = nil) {
        self.log = log
        self.automation = automation ?? .shared
    }
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                Label("Central de processamento", systemImage: "list.bullet.rectangle").font(.largeTitle.bold())
                Text("Acompanhe o motor de PDF e as pastas monitoradas enquanto o aplicativo estiver aberto. O histórico desta tela dura apenas nesta sessão.").foregroundStyle(.secondary)
                GroupBox("Motor local") {
                    VStack(alignment:.leading,spacing:10) {
                        if let current=log.active {
                            HStack {
                                Text(current.name).font(.headline)
                                Spacer()
                                Text(current.started, style: .timer).monospacedDigit()
                                Button("Cancelar tarefa") { model.cancel() }
                            }
                            if let f=current.fraction { ProgressView(value:f) }
                            else { ProgressView().controlSize(.small) }
                        } else {
                            Text(model.busy ? "Outra operação do leitor está em curso." : "Disponível para uma nova tarefa.")
                        }
                    }.frame(maxWidth:.infinity,alignment:.leading).padding(10)
                }
                GroupBox("Fila de automação") {
                    VStack(alignment:.leading,spacing:10) {
                        HStack {
                            Text(PortugueseCount.label(automation.pendingCount,"arquivo aguardando","arquivos aguardando"))
                            Spacer()
                            Button(automation.dispatchPaused ? "Retomar fila" : "Pausar fila") { automation.togglePause() }
                                .accessibilityIdentifier("pdf.processing.pause")
                            Button("Ver regras") { model.section = "Automação" }
                        }
                        if automation.dispatchPaused { Text("A tarefa atual continua. Novos arquivos aguardam na fila até você retomá-la.").font(.callout) }
                        ForEach(automation.pendingItems) { item in
                            HStack {
                                Text(item.rule).fontWeight(.medium)
                                Text(item.file).lineLimit(1).truncationMode(.middle)
                                Spacer()
                                Button("Priorizar") { automation.reorder(item, remove:false) }
                                Button("Retirar da fila") { automation.reorder(item, remove:true) }
                            }
                        }
                    }.padding(10)
                }
                HStack {
                    Text("Execuções recentes").font(.title2.bold())
                    Spacer()
                    Button("Limpar histórico") { log.clear() }.disabled(log.recent.isEmpty)
                }
                if log.recent.isEmpty { Text("As tarefas do motor aparecerão aqui.").foregroundStyle(.secondary) }
                ForEach(log.recent) { event in
                    HStack {
                        Text(event.started, style:.time).monospacedDigit()
                        Text(event.name).fontWeight(.medium)
                        Spacer()
                        Text(event.outcome?.rawValue ?? "")
                        Text(String(format:"%.1f s",event.duration ?? 0)).monospacedDigit()
                    }
                    Divider()
                }
            }.padding(28)
        }
    }
}

/// A separate in-memory snapshot allows a reference to stay on another
/// display when the reader switches tabs. Never share editable PDFPage
/// instances with another PDFView, or silently persist changes made there.
@MainActor final class PDFReferenceWindow: NSObject, NSWindowDelegate {
    private static var windows: [UUID:PDFReferenceWindow] = [:]
    private let id = UUID()
    private let window: NSWindow
    private let view = PDFView()
    private let page = NSTextField(labelWithString:"")
    private var observer: NSObjectProtocol?
    private init(document:PDFDocument, title:String, selected:Int) {
        let display = NSScreen.screens.first { $0 != NSApp.keyWindow?.screen } ?? NSScreen.main
        let frame = display?.visibleFrame ?? NSRect(x:0,y:0,width:1024,height:768)
        let w = min(1040,frame.width*0.87), h = min(1180,frame.height*0.85)
        window = NSWindow(contentRect:NSRect(x:frame.midX-w/2,y:frame.midY-h/2,width:w,height:h),
                        styleMask:[.closable,.resizable,.miniaturizable,.titled],backing:.buffered,defer:false)
        super.init()
        window.title = title + " · Cópia de referência"
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.isRestorable = false
        window.tabbingMode = .disallowed
        window.minSize = NSSize(width:500,height:300)
        let controls = NSStackView()
        controls.orientation = .horizontal
        for (title,selector) in [("Anterior",#selector(previousPage)),("Próxima",#selector(nextPage)),
                                 ("Reduzir",#selector(reduceZoom)),("Ampliar",#selector(increaseZoom)),("Ajustar",#selector(fit))] {
            controls.addArrangedSubview(NSButton(title:title, target:self,action:selector))
        }
        controls.addArrangedSubview(page)
        guard let root = window.contentView else { return }
        root.addSubview(controls)
        root.addSubview(view)
        controls.translatesAutoresizingMaskIntoConstraints=false
        view.translatesAutoresizingMaskIntoConstraints=false
        NSLayoutConstraint.activate([
            controls.leadingAnchor.constraint(equalTo:root.leadingAnchor,constant:10),
            controls.topAnchor.constraint(equalTo:root.topAnchor,constant:10),
            view.topAnchor.constraint(equalTo:controls.bottomAnchor,constant:10),
            view.bottomAnchor.constraint(equalTo:root.bottomAnchor),
            view.leadingAnchor.constraint(equalTo:root.leadingAnchor),
            view.trailingAnchor.constraint(equalTo:root.trailingAnchor)
        ])
        view.document=document
        view.autoScales=true
        view.displayMode = .singlePageContinuous
        if let p=document.page(at:max(0,min(selected-1,document.pageCount-1))) { view.go(to:p) }
        observer=NotificationCenter.default.addObserver(forName:.PDFViewPageChanged,object:view,queue:.main) { [weak self] _ in
            MainActor.assumeIsolated { self?.updatePage() }
        }
        updatePage()
    }
    private func updatePage() {
        if let doc=view.document, let current=view.currentPage {
            page.stringValue="\(doc.index(for:current)+1) de \(doc.pageCount)"
        }
    }
    @objc private func nextPage() { view.goToNextPage(nil) }
    @objc private func previousPage() { view.goToPreviousPage(nil) }
    @objc private func reduceZoom() { view.zoomOut(nil) }
    @objc private func increaseZoom() { view.zoomIn(nil) }
    @objc private func fit() { view.autoScales=true }
    func windowWillClose(_ notification: Notification) {
        if let observer { NotificationCenter.default.removeObserver(observer) }
        observer=nil
        view.document=nil
        Self.windows.removeValue(forKey:id)
    }
    static func show(_ model:Workspace) {
        guard let session = model.activeSession, !model.busy, ApplicationWork.isAcceptingWork else { return }
        let doc = session.document
        guard !doc.isEncrypted && !doc.isLocked && !session.usedCompatibilityCopy && doc.allowsCopying else {
            model.message = "Para abrir uma referência independente, use um PDF não protegido que permita cópia."
            return
        }
        guard windows.count<8 else { model.message="Feche uma das oito janelas de referência antes de abrir outra.";return }
        let page=session.page, title=session.title
        let cancellation=NativeCancellation()
        do {
            let prepared = try NativePDFSerialization.prepare(document:doc)
            model.message = "Preparando cópia de referência…"
            ApplicationTask.start(cancel:{cancellation.cancel()}) {
                do {
                    let bytes = try await Task.detached(priority:.userInitiated) {
                        try NativePDFSerialization.finish(prepared,cancellation:cancellation)
                    }.value
                    try Task.checkCancellation()
                    guard ApplicationWork.isAcceptingWork, windows.count<8, model.sessions.contains(where:{$0.id==session.id}),
                          let clone = PDFDocument(data:bytes), clone.pageCount>0 else { throw CancellationError() }
                    let snapshot = PDFReferenceWindow(document:clone,title:title,selected:page)
                    windows[snapshot.id]=snapshot
                    snapshot.window.makeKeyAndOrderFront(nil)
                    model.message = "Janela independente aberta. A cópia não acompanha edições posteriores."
                } catch { model.message = "Não foi possível abrir a referência. " + error.localizedDescription }
            }
        } catch { model.message = error.localizedDescription }
    }
}
