import SwiftUI
import AppKit
import Combine
import UniformTypeIdentifiers

private enum VaultActionResult: Sendable {
    case opened(LocalDocumentVault, created: Bool)
    case preview(CGImage, page: Int)
    case exported(URL)
    case message(String)
}

/// This view deliberately has no persistence, restoration or document history.
/// Only the encrypted container and expressly requested exports reach disk.
@MainActor private final class VaultController: ObservableObject {
    @Published var creating = true
    @Published var vault: LocalDocumentVault?
    @Published var input: URL?
    @Published var additions = [URL]()
    @Published var password = ""
    @Published var confirmation = ""
    @Published var selected = 0
    @Published var page = 1
    @Published var preview: CGImage?
    @Published var status = ""
    @Published var problem = ""
    @Published var busy = false
    @Published var touchAvailable = false
    @Published var creatingCopy = false
    private var ticket: Task<Void, Never>?
    private var generation = UUID()
    private var expires = 0.0

    var document: VaultDocument? {
        guard let vault, vault.documents.indices.contains(selected) else { return nil }
        return vault.documents[selected]
    }

    func touch() { expires = ProcessInfo.processInfo.systemUptime + 300 }

    func lockIfNeeded() {
        if expires > 0 && ProcessInfo.processInfo.systemUptime >= expires { lock() }
    }

    func lock() {
        generation = UUID()
        ticket?.cancel()
        let hadWork = busy
        vault = nil
        input = nil
        preview = nil
        page = 1
        selected = 0
        creatingCopy = false
        additions = []
        password = ""
        confirmation = ""
        expires = 0
        problem = ""
        status = hadWork ? "Cofre bloqueado. Se uma gravação já havia terminado, confira a pasta escolhida." : "Cofre bloqueado."
    }

    func switchMode(to newValue: Bool) {
        guard !busy else { return }
        lock()
        creating = newValue
        status = ""
    }

    func select(_ index: Int) {
        guard !busy, let vault, vault.documents.indices.contains(index) else { return }
        selected = index
        page = 1
        preview = nil
        resetMessages()
    }

    func resetMessages() {
        status = ""
        problem = ""
        touch()
    }

    func toggleCopy() {
        creatingCopy.toggle()
        additions = []
        password = ""
        confirmation = ""
        resetMessages()
    }

    func load(_ index: Int) {
        guard let document, index > 0, index <= document.pages else { return }
        start("Preparando a página em memória…") {
            .preview(try document.preview(page: index), page: index)
        }
    }

    func create(_ destination: URL) {
        let previous = vault?.documents ?? []
        let sources = additions
        guard !previous.isEmpty || !sources.isEmpty else { problem = "Escolha pelo menos um PDF."; return }
        guard !password.isEmpty, password == confirmation else { problem = "Confira a senha e a confirmação."; return }
        let phrase = password
        password = ""
        confirmation = ""
        start("Protegendo e conferindo a cópia antes de gravar…") {
            let result = try LocalDocumentVault.create(including: previous, adding: sources, password: phrase,
                                                        destination: destination)
            return .opened(result, created: true)
        }
    }

    func unlock(usingTouch: Bool) {
        guard let input else { return }
        let phrase = usingTouch ? "" : password
        password = ""
        confirmation = ""
        start("Autenticando o conteúdo do cofre…") {
            let result: LocalDocumentVault
            if usingTouch { result = try await LocalDocumentVault.unlockWithTouchID(input) }
            else { result = try LocalDocumentVault.unlock(input, password: phrase) }
            return .opened(result, created: false)
        }
    }

    func export(_ url: URL, document: VaultDocument) {
        guard self.document?.id == document.id else { return }
        start("Gravando uma cópia fora do cofre…") {
            try document.export(to: url)
            return .exported(url)
        }
    }

    func enroll() {
        guard let vault else { return }
        start("Aguarde o Touch ID…") {
            try await vault.enrollTouchID()
            return .message("Touch ID ativado para esta versão neste Mac. Guarde sua senha em segurança.")
        }
    }

    func remove() {
        guard let vault else { return }
        start("Desativando o acesso rápido neste Mac…") {
            try vault.disableTouchID()
            return .message("Acesso rápido desativado para esta versão neste Mac. A senha permanece válida.")
        }
    }

    private func start(_ message: String, job: @escaping @Sendable () async throws -> VaultActionResult) {
        guard !busy, ApplicationWork.isAcceptingWork else { return }
        let id = UUID()
        generation = id
        busy = true
        problem = ""
        status = message
        touch()
        ticket = ApplicationTask.start {
            defer { self.busy = false; self.ticket = nil }
            do {
                try Task.checkCancellation()
                let worker = Task.detached(priority: .userInitiated) {
                    try Task.checkCancellation()
                    return try await job()
                }
                let result = try await withTaskCancellationHandler(operation: {
                    try await worker.value
                }, onCancel: { worker.cancel() })
                guard id == self.generation else { return }
                self.touch()
                switch result {
                case .opened(let vault, let created):
                    self.vault = vault
                    self.additions = []
                    self.input = nil
                    self.creating = false
                    self.creatingCopy = false
                    self.preview = nil
                    self.page = 1
                    self.selected = 0
                    self.status = created ? "Cofre gravado. Confira a cópia com a senha antes de arquivar os originais." :
                                           "Senha ou Touch ID confirmado. Conteúdo autenticado."
                case .preview(let image, let page):
                    self.preview = image
                    self.page = page
                    self.status = ""
                case .exported(let target): self.status = "Cópia fora do cofre salva como " + target.lastPathComponent + "."
                case .message(let text): self.status = text
                }
            } catch {
                guard id == self.generation else { return }
                self.status = ""
                self.problem = (error as? VaultFailure)?.localizedDescription ??
                    (error is CancellationError ? "Operação cancelada." : "O macOS não concluiu a operação. Confira os arquivos.")
            }
        }
    }
}

struct DocumentVaultView: View {
    @EnvironmentObject private var model: Workspace
    @StateObject private var state = VaultController()
    @State private var confirmExport = false
    @State private var confirmRemove = false
    private let clock = Timer.publish(every: 5, on: .main, in: .common).autoconnect()

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Label("Cofre de PDFs", systemImage: "lock.shield")
                    .font(.title2.bold()).accessibilityAddTraits(.isHeader)
                Spacer()
                if state.vault != nil || state.busy {
                    Button(state.busy ? "Cancelar e bloquear" : "Bloquear") { state.lock() }
                        .accessibilityIdentifier("pdf.vault.lock")
                }
                Button("Fechar") { state.lock(); model.section = "Início" }.keyboardShortcut(.cancelAction)
            }.padding(20)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let vault = state.vault { unlocked(vault) }
                    else { locked }
                }.frame(maxWidth: .infinity, alignment: .leading).padding(20)
                    .disabled(state.busy || model.busy)
            }
            Divider()
            HStack {
                if state.busy { ProgressView().controlSize(.small) }
                if !state.problem.isEmpty { Text(state.problem).foregroundStyle(.red) }
                else if !state.status.isEmpty { Text(state.status) }
                else { Text("O cofre se bloqueia após cinco minutos sem ações. Os originais permanecem intactos.").foregroundStyle(.secondary) }
            }.font(.callout).padding(18)
        }
        .frame(minWidth: 590, idealWidth: 740, minHeight: 480, idealHeight: 670)
        .privacySensitive()
        .onAppear { state.touchAvailable = VaultTouchID.available; state.touch() }
        .onDisappear { state.lock() }
        .onChange(of: state.password) { _, _ in state.touch() }
        .onChange(of: state.confirmation) { _, _ in state.touch() }
        .onReceive(clock) { _ in state.lockIfNeeded() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didHideNotification)) { _ in state.lock() }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.willSleepNotification)) { _ in state.lock() }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.screensDidSleepNotification)) { _ in state.lock() }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.sessionDidResignActiveNotification)) { _ in state.lock() }
        .onReceive(NotificationCenter.default.publisher(for: .applicationWorkStopping)) { _ in state.lock() }
        .confirmationDialog("Salvar uma cópia fora do cofre?", isPresented: $confirmExport) {
            Button("Escolher destino…") { export() }
            Button("Cancelar", role: .cancel) {}
        } message: {
            Text("A cópia será um PDF comum com as proteções originais do documento. O cofre não protegerá esse arquivo. Confira se a pasta é privada.")
        }
        .confirmationDialog("Desativar o Touch ID para este cofre neste Mac?", isPresented: $confirmRemove) {
            Button("Desativar acesso rápido", role: .destructive) { state.remove() }
            Button("Cancelar", role: .cancel) {}
        } message: {
            Text("Confirme que conhece a senha de abertura. Este comando remove apenas a credencial local desta versão.")
        }
    }

    private var locked: some View {
        VStack(alignment: .leading, spacing: 16) {
            Picker("Operação do cofre", selection: Binding(get: { state.creating }, set: { state.switchMode(to: $0) })) {
                Text("Criar cofre").tag(true)
                Text("Abrir cofre").tag(false)
            }.pickerStyle(.segmented)
            Text("O arquivo .pdfcofre reúne os PDFs e seus nomes com criptografia autenticada AES de 256 bits. Escolha uma pasta local se quiser evitar a sincronização em nuvem.")
                .foregroundStyle(.secondary)
            if state.creating { createForm }
            else {
                HStack {
                    Button("Escolher cofre…") { pickArchive() }.accessibilityIdentifier("pdf.vault.select")
                    Text(state.input?.lastPathComponent ?? "Nenhum cofre selecionado")
                        .lineLimit(2).truncationMode(.middle)
                }
                SecureField("Senha do cofre", text: $state.password)
                    .textFieldStyle(.roundedBorder).accessibilityLabel("Senha do cofre")
                HStack {
                    Button("Abrir com senha") { state.unlock(usingTouch: false) }
                        .buttonStyle(.borderedProminent).disabled(state.input == nil || state.password.isEmpty)
                        .accessibilityIdentifier("pdf.vault.unlock")
                    Button("Abrir com Touch ID") { state.unlock(usingTouch: true) }
                        .disabled(state.input == nil || !state.touchAvailable)
                }
                Text(state.touchAvailable ? "Ative o Touch ID depois de abrir com senha neste Mac." :
                    "Touch ID indisponível. Use a senha definida ao criar o cofre.")
                    .font(.callout).foregroundStyle(.secondary)
            }
        }
    }

    private var createForm: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Button("Escolher PDFs…") { pickPDFs() }.accessibilityIdentifier("pdf.vault.choose")
                Text(state.additions.isEmpty ? (state.vault == nil ? "Nenhum PDF selecionado" : "Sem novos PDFs") :
                     PortugueseCount.label(state.additions.count, "PDF selecionado", "PDFs selecionados"))
                if !state.additions.isEmpty { Button("Limpar seleção") { state.additions = []; state.resetMessages() } }
            }
            if !state.additions.isEmpty {
                DisclosureGroup("Ver arquivos selecionados") {
                    ForEach(state.additions, id: \.self) { file in
                        Text(file.lastPathComponent).frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
            Text("Até 100 PDFs e 256 MiB no total. O cofre protege as cópias guardadas nele. Cada arquivo original continua na pasta de origem.")
                .font(.callout).foregroundStyle(.secondary)
            SecureField("Nova senha do cofre", text: $state.password)
                .textFieldStyle(.roundedBorder).accessibilityLabel("Nova senha do cofre")
            SecureField("Repita a nova senha", text: $state.confirmation)
                .textFieldStyle(.roundedBorder).accessibilityLabel("Confirmação da nova senha")
            Text("Crie uma frase exclusiva de 16 a 256 caracteres e guarde-a em local seguro. Você precisará dela em outros Macs. O aplicativo não recupera senhas esquecidas.")
                .font(.callout).foregroundStyle(.secondary)
            Button(state.vault == nil ? "Criar cofre…" : "Salvar nova versão…") { saveArchive() }
                .buttonStyle(.borderedProminent)
                .disabled((state.additions.isEmpty && state.vault == nil) || state.password.isEmpty || state.confirmation.isEmpty)
                .accessibilityIdentifier("pdf.vault.create")
        }
    }

    @ViewBuilder private func unlocked(_ vault: LocalDocumentVault) -> some View {
        HStack {
            Label(vault.location.lastPathComponent, systemImage: "lock.open")
                .font(.headline).lineLimit(2).truncationMode(.middle)
            Spacer()
            Button("Mostrar no Finder") { NSWorkspace.shared.activateFileViewerSelecting([vault.location]) }
        }
        if let document = state.document {
            Picker("Documento", selection: Binding(get: { state.selected }, set: { state.select($0) })) {
                ForEach(vault.documents.indices, id: \.self) { index in
                    Text("\(index + 1) · \(vault.documents[index].name)").tag(index)
                }
            }
            Text(ByteCountFormatter.string(fromByteCount: Int64(document.data.count), countStyle: .file) +
                 (document.pages > 0 ? " · " + PortugueseCount.label(document.pages, "página", "páginas") :
                    " · PDF com senha própria"))
                .font(.callout)
            Text("SHA-256 do PDF original").font(.caption).foregroundStyle(.secondary)
            Text(document.digest).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
            HStack {
                Button("Ver prévia") { state.load(1) }.disabled(document.pages == 0)
                Button("Exportar PDF…") { confirmExport = true }
                Spacer()
                Button(state.creatingCopy ? "Cancelar nova versão" : "Criar nova versão") { state.toggleCopy() }
            }
            if state.creatingCopy {
                GroupBox("Incluir outros PDFs ou trocar a senha") {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("A cópia incluirá todos os documentos deste cofre e os novos PDFs selecionados. A versão anterior manterá a senha e o acesso rápido anteriores.")
                            .font(.callout)
                        createForm
                    }.padding(8)
                }
            }
            if let image = state.preview {
                HStack {
                    Button("Anterior") { state.load(state.page - 1) }.disabled(state.page <= 1)
                    Text("Página \(state.page) de \(document.pages)")
                    Button("Próxima") { state.load(state.page + 1) }.disabled(state.page >= document.pages)
                    Spacer()
                    Button("Fechar prévia") { state.preview = nil; state.touch() }
                }
                Image(decorative: image, scale: 1).resizable().scaledToFit()
                    .accessibilityElement().accessibilityLabel("Prévia da página \(state.page)")
                Text("A prévia mostra o conteúdo básico da página. Alguns formulários e anotações podem não aparecer.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        Divider()
        Text("Acesso neste Mac").font(.headline)
        Text("O Touch ID permite que as digitais cadastradas neste usuário abram esta versão. Alterar as digitais pode exigir a senha do cofre. Cada Mac precisa de ativação própria.")
            .font(.callout).foregroundStyle(.secondary)
        HStack {
            Button("Ativar Touch ID") { state.enroll() }.disabled(!state.touchAvailable)
            Button("Desativar Touch ID…") { confirmRemove = true }
        }
    }

    private func pickPDFs() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.pdf]
        panel.allowsMultipleSelection = true
        panel.resolvesAliases = false
        let session = state.vault?.identity
        guard panel.runModal() == .OK, session == state.vault?.identity else { return }
        state.resetMessages()
        guard panel.urls.count + (state.vault?.documents.count ?? 0) <= LocalDocumentVault.maxCount else {
            state.problem = VaultFailure.tooLarge.localizedDescription
            return
        }
        state.additions = panel.urls
    }

    private func pickArchive() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [UTType(filenameExtension: LocalDocumentVault.suffix) ?? .data]
        panel.resolvesAliases = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        state.input = url
        state.password = ""
        state.resetMessages()
    }

    private func saveArchive() {
        guard state.password == state.confirmation else { state.problem = "Confira a confirmação da senha."; return }
        let session = state.vault?.identity
        guard let target = NativeOutput.destination(model: model, toolName: "Cofre", extension: LocalDocumentVault.suffix,
                                                     originalName: "Cofre.pdf"), session == state.vault?.identity else { return }
        state.create(target)
    }

    private func export() {
        guard let document = state.document,
              let target = NativeOutput.destination(model: model, toolName: "Cópia do cofre", originalName: document.name),
              state.document?.id == document.id else { return }
        state.export(target, document: document)
    }
}
