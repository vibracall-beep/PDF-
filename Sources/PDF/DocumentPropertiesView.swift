import SwiftUI
import UniformTypeIdentifiers
import AppKit

enum DocumentPanel: String, Identifiable {
    case blank, properties
    var id: String { rawValue }
}

struct PrivateFileSummary: Codable {
    let version: Int
    let source_sha256: String
    var fields: [String: String]
    let pages, attachments, links, annotations, forms, signatures: Int
    let invisible_runs, pending_redactions, hidden_annotations, revisions: Int
    let script_tree, actions, layers, xmp, encrypted: Bool
    static let keys = ["title", "author", "subject", "keywords"]
    func validate() throws {
        let values = [attachments, links, annotations, forms, signatures, invisible_runs, pending_redactions, hidden_annotations, revisions]
        guard version == 1, (1...10_000).contains(pages), values.allSatisfy({ $0 >= 0 }),
              source_sha256.utf8.count == 64, source_sha256.range(of: "^[a-f0-9]{64}$", options: .regularExpression) != nil,
              Set(fields.keys) == Set(Self.keys), fields.values.allSatisfy({ $0.utf8.count <= 16_384 }),
              signatures <= forms, pending_redactions <= annotations, hidden_annotations <= annotations else {
            throw AdvancedDocumentValidation.failure("A análise recebida tem dimensões ou propriedades inconsistentes.")
        }
    }
    var permitsVisualCopy: Bool { !encrypted && pending_redactions == 0 }
}

/// All changes are saved to a new file. A second read by the engine is bound
/// to the digest of the reviewed source even if another app replaces the PDF.
struct DocumentPropertiesView: View {
    let panel: DocumentPanel
    @EnvironmentObject private var model: Workspace
    @Environment(\.dismiss) private var dismiss
    @State private var source: URL?
    @State private var password = ""
    @State private var report: PrivateFileSummary?
    @State private var fields: [String: String] = [:]
    @State private var count = 1
    @State private var paper = "a4"
    @State private var landscape = false
    @State private var dpi = 180
    @State private var issue = ""
    @State private var confirmVisual = false
    @State private var result: URL?
    @State private var running = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Label(panel == .blank ? "Novo PDF em branco" : "Propriedades e privacidade",
                      systemImage: panel == .blank ? "doc.badge.plus" : "doc.text.magnifyingglass")
                    .font(.title2.bold()).accessibilityAddTraits(.isHeader)
                Spacer()
                Button("Fechar") { dismiss() }.keyboardShortcut(.cancelAction).disabled(running)
            }.padding(20)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    if panel == .blank { newDocument } else { fileInspection }
                    if !issue.isEmpty { Text(issue).foregroundStyle(.red).textSelection(.enabled) }
                    if let result {
                        GroupBox {
                            HStack {
                                Label(result.lastPathComponent, systemImage: "checkmark.circle.fill")
                                    .lineLimit(2).truncationMode(.middle)
                                Spacer()
                                Button("Abrir cópia") { dismiss(); model.open(url: result) }
                                Button("Mostrar no Finder") { NSWorkspace.shared.activateFileViewerSelecting([result]) }
                            }.padding(6)
                        }
                    }
                }.padding(20).disabled(model.busy || running)
            }
            Divider()
            HStack {
                if running {
                    ProgressView().controlSize(.small)
                    Text(model.message).font(.caption).lineLimit(2)
                    Spacer()
                    Button("Cancelar operação") { model.cancel() }
                } else {
                    Text(panel == .blank ? "Escolha o nome e o destino do novo PDF." : "A análise é local. O documento de origem permanece intacto.")
                        .foregroundStyle(.secondary).font(.callout)
                    Spacer()
                    if panel == .blank {
                        Button("Criar PDF…") { save("blank") }.buttonStyle(.borderedProminent)
                            .disabled(model.busy).accessibilityIdentifier("pdf.blank.create")
                    } else if let report {
                        Button("Salvar propriedades em cópia…") { save("properties-edit") }
                            .buttonStyle(.borderedProminent)
                            .disabled(model.busy || fields == report.fields || report.signatures > 0)
                            .accessibilityIdentifier("pdf.properties.save")
                    }
                }
            }.padding(20)
        }
        .frame(minWidth: 610, idealWidth: 690, minHeight: 430, idealHeight: panel == .blank ? 460 : 710)
        .interactiveDismissDisabled(running)
        .onAppear {
            if panel == .properties && source == nil && !model.hasUnsavedChanges { source = model.savedDocumentURL ?? model.url }
        }
        .onDisappear { password = "" }
        .confirmationDialog("Criar uma cópia somente com a aparência atual das páginas?", isPresented: $confirmVisual) {
            Button("Salvar cópia visual…") { save("visual-copy") }
            Button("Cancelar", role: .cancel) {}
        } message: {
            Text("Todo dado visível continuará legível. A cópia será uma sequência de imagens, sem pesquisa, tags de acessibilidade, assinaturas válidas ou formulários interativos. Alterações nos campos de propriedades não são incluídas.")
        }
    }

    private var newDocument: some View {
        VStack(alignment: .leading, spacing: 18) {
            Picker("Tamanho do papel", selection: $paper) {
                Text("A3").tag("a3"); Text("A4").tag("a4"); Text("A5").tag("a5")
                Text("Carta").tag("letter"); Text("Legal").tag("legal")
            }.pickerStyle(.segmented).accessibilityLabel("Tamanho do papel")
            Picker("Orientação", selection: $landscape) {
                Text("Retrato").tag(false); Text("Paisagem").tag(true)
            }.pickerStyle(.segmented).accessibilityLabel("Orientação")
            HStack {
                TextField("Páginas", value: $count, format: .number).textFieldStyle(.roundedBorder).frame(maxWidth: 200)
                    .accessibilityLabel("Quantidade de páginas")
                Stepper("Número de páginas", value: $count, in: 1...500).labelsHidden()
                    .accessibilityLabel("Ajustar número de páginas")
                Text("De 1 a 500").foregroundStyle(.secondary)
            }
            Text("Depois de criar, abra a cópia para desenhar, inserir texto ou organizar as páginas.")
                .foregroundStyle(.secondary)
        }
    }

    private var fileInspection: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack {
                Button("Escolher PDF…") {
                    let picker = NSOpenPanel()
                    picker.allowedContentTypes = [.pdf]
                    picker.allowsMultipleSelection = false
                    if picker.runModal() == .OK, let file = picker.url {
                        source = file; password = ""; clear()
                    }
                }
                Text(source?.lastPathComponent ?? "Nenhum arquivo escolhido").lineLimit(2).truncationMode(.middle)
            }
            HStack {
                SecureField("Senha, se necessária", text: $password).textFieldStyle(.roundedBorder)
                    .accessibilityLabel("Senha do PDF, se necessária")
                    .onChange(of: password) { _, _ in clear() }
                Button("Analisar") { inspect() }.disabled(source == nil).accessibilityIdentifier("pdf.properties.inspect")
            }
            if let report {
                GroupBox("Propriedades do documento") {
                    VStack(alignment: .leading, spacing: 8) {
                        field("Título", "title"); field("Autor", "author")
                        field("Assunto", "subject"); field("Palavras-chave", "keywords")
                        Text(report.signatures > 0 ? "Há campos de assinatura. Edite o arquivo anterior à assinatura." :
                                "A edição mantém os anexos e as anotações. Revalide a conformidade da nova cópia se usar um padrão profissional.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.padding(6)
                }
                privacy(report)
            } else {
                Text("Revise os dados do arquivo salvo antes de compartilhar. O relatório inclui anexos, anotações, links e traços de texto invisível. A inspeção não identifica todo conteúdo sensível.")
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func field(_ label: String, _ key: String) -> some View {
        LabeledContent(label) {
            TextField(label, text: Binding(get: { fields[key] ?? "" }, set: { fields[key] = $0 }))
                .labelsHidden().accessibilityLabel(label).textFieldStyle(.roundedBorder)
        }
    }

    private func privacy(_ r: PrivateFileSummary) -> some View {
        GroupBox("Dados e recursos encontrados") {
            VStack(alignment: .leading, spacing: 9) {
                LabeledContent("Páginas e revisões", value: "\(r.pages) / \(r.revisions)")
                LabeledContent("Anexos e links", value: "\(r.attachments) / \(r.links)")
                LabeledContent("Anotações, das quais ocultas", value: "\(r.annotations) / \(r.hidden_annotations)")
                LabeledContent("Campos, dos quais de assinatura", value: "\(r.forms) / \(r.signatures)")
                LabeledContent("Trechos de texto invisível", value: "\(r.invisible_runs)")
                LabeledContent("XMP", value: r.xmp ? "Presente" : "Não detectado")
                LabeledContent("Camadas opcionais", value: r.layers ? "Presentes" : "Não detectadas")
                LabeledContent("Ações ou scripts no catálogo", value: r.actions || r.script_tree ? "Detectados" : "Não detectados")
                Divider()
                Text("O texto invisível pode fazer parte do OCR. A cópia visual mantém tudo o que aparece na página, inclusive dados pessoais visíveis. Para removê-los, use Ocultar PDF antes de exportar.")
                    .font(.callout)
                if r.permitsVisualCopy {
                    HStack {
                        Picker("Resolução", selection: $dpi) {
                            ForEach([120,180,240,300], id: \.self) { n in Text("\(n) dpi").tag(n) }
                        }.accessibilityLabel("Resolução").frame(maxWidth: 210)
                        Spacer()
                        Button("Gerar cópia visual…") { confirmVisual = true }
                            .accessibilityIdentifier("pdf.properties.visual")
                    }
                } else {
                    Text(r.encrypted ? "A exportação visual exige uma cópia desbloqueada." :
                        "Conclua as ocultações pendentes antes de exportar.").foregroundStyle(.secondary)
                }
            }.padding(6)
        }
    }

    private func clear() { report = nil; fields = [:]; issue = ""; result = nil }

    private func inspect() {
        guard let source, !running, !model.busy else { return }
        clear()
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("PDF-Review-" + UUID().uuidString)
        let output = directory.appendingPathComponent("dados.json")
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false,
                                                   attributes: [.posixPermissions: 0o700])
        } catch { issue = error.localizedDescription; return }
        running = true
        model.execute(operation: "properties-inspect", inputs: [source], output: output, options: ["password": password],
                      title: "Analisando propriedades", completion: { response in
            defer { running = false; try? FileManager.default.removeItem(at: directory) }
            if model.lastOutput == output { model.lastOutput = nil; model.message = "Análise local concluída." }
            do {
                let file = try response.get()
                let attributes = try file.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey, .isSymbolicLinkKey])
                guard attributes.isRegularFile == true, attributes.isSymbolicLink != true,
                      let size = attributes.fileSize, size > 0 && size <= 512 * 1024 else {
                    throw AdvancedDocumentValidation.failure("Resposta inválida do motor de propriedades.")
                }
                let decoded = try JSONDecoder().decode(PrivateFileSummary.self, from: Data(contentsOf: file))
                try decoded.validate(); fields = decoded.fields; report = decoded
            } catch { issue = error.localizedDescription }
        })
    }

    private func save(_ operation: String) {
        var options: [String: Any] = [:]
        var inputs: [URL] = []
        let title: String
        if operation == "blank" {
            guard (1...500).contains(count) else { issue = "Escolha de 1 a 500 páginas."; return }
            title = "Novo documento"
            options = ["count": count, "landscape": landscape, "paper": paper]
        } else {
            guard let report, let source else { return }
            options = ["source_sha256": report.source_sha256, "password": password]
            inputs = [source]
            if operation == "properties-edit" {
                title = "Propriedades"
                options["fields"] = fields
            } else {
                guard operation == "visual-copy", report.permitsVisualCopy else { return }
                title = "Cópia visual"
                options["dpi"] = dpi; options["confirm_visual_export"] = true
            }
        }
        guard let output = model.selectOutput(toolName: title, originalURL: source) else { return }
        issue = ""; result = nil; running = true
        model.execute(operation: operation, inputs: inputs, output: output, options: options, title: title, completion: { response in
            running = false
            do {
                result = try response.get()
                if operation == "blank" { dismiss(); model.open(url: output) }
                if operation == "properties-edit" { report = nil; fields = [:] }
            } catch { issue = error.localizedDescription }
        })
    }
}
