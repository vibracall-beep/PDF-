import SwiftUI
import Foundation

/// Exact ranges from one immutable text object at a time. A prepared edit,
/// including all the members of a prepared paragraph, remains out of scope.
struct ContentReplacement: Sendable {
    struct Row: Identifiable, Sendable {
        let item: ContentObjectDescriptor
        let before, after: String
        let hits: Int
        var id: String { item.id }
    }
    struct Query: Equatable, Sendable {
        var find = ""
        var replacement = ""
        var matchCase = true
        var thisPage = false
        var wholeWords = true
        var allowFallback = false
    }
    let source: String
    let query: Query
    var rows = [Row]()
    var skipped = 0
    var occurrences = 0

    private static func isWord(_ character: Character) -> Bool {
        character.isLetter || character.isNumber || character == "_"
    }

    static func preview(_ content: ContentInspection, page: Int, ignoring ids: Set<String>, query: Query) throws -> Self {
        try AdvancedDocumentValidation.text(query.find, maximum: 512)
        guard query.replacement.utf8.count <= 4096, !query.replacement.contains("\0"),
              !query.replacement.contains(where: \.isNewline), !query.find.contains(where: \.isNewline) else {
            throw AdvancedDocumentValidation.failure("Use uma linha de texto por vez e até 4.096 bytes na substituição.")
        }
        var excluded = ids
        for item in content.objects where item.kind == "paragraph" && ids.contains(item.id) {
            excluded.formUnion(item.member_ids ?? [])
        }
        let options: String.CompareOptions = query.matchCase ? [] : [.caseInsensitive]
        var result = Self(source: content.source_sha256, query: query)
        var total = 0
        for item in content.objects where item.kind == "text" && (!query.thisPage || item.page == page) {
            try Task.checkCancellation()
            guard let before = item.text, !before.isEmpty else { continue }
            var index = before.startIndex, start = index
            var after = "", hits = 0
            while index < before.endIndex,
                  let match = before.range(of: query.find, options: options, range: index..<before.endIndex, locale: nil) {
                guard match.upperBound > index else { break }
                index = match.upperBound
                if query.wholeWords {
                    if match.lowerBound != before.startIndex && isWord(before[before.index(before:match.lowerBound)]) { continue }
                    if index < before.endIndex && isWord(before[index]) { continue }
                }
                hits += 1
                after += before[start..<match.lowerBound]
                after += query.replacement
                start = index
                guard after.utf8.count <= 65_536 else { throw AdvancedDocumentValidation.failure("A substituição ultrapassa o tamanho de um trecho. Reduza o texto.") }
            }
            guard hits > 0 else { continue }
            after += before[start...]
            guard !excluded.contains(item.id), item.editable, item.supportedActions.contains("replace"),
                  query.allowFallback || item.font_status == "original",
                  !before.utf8.elementsEqual(after.utf8), !after.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty else {
                result.skipped += 1
                continue
            }
            try AdvancedDocumentValidation.text(after, maximum: 65_536)
            total += before.utf8.count + after.utf8.count
            guard result.rows.count < 1000, total <= 4_194_304 else {
                throw AdvancedDocumentValidation.failure("A busca ultrapassou 1.000 trechos ou 4 MiB. Restrinja à página atual ou refine o termo.")
            }
            result.rows.append(Row(item:item,before:before,after:after,hits:hits))
            result.occurrences += hits
        }
        return result
    }

    func applying(_ selected: Set<String>, to previous: ContentEditBuffer, content: ContentInspection) throws -> ContentEditBuffer {
        guard source == content.source_sha256, !selected.isEmpty, previous.drafts.isEmpty,
              selected.isSubset(of: Set(rows.map(\.id))), selected.isDisjoint(with: previous.prepared.keys) else {
            throw AdvancedDocumentValidation.failure("A revisão foi alterada. Feche a busca e confira os rascunhos.")
        }
        var next = previous
        for row in rows where selected.contains(row.id) {
            var draft = ContentEditDraft(row.item)
            draft.action = "replace"
            draft.text = row.after
            draft.allowFontSubstitution = query.allowFallback
            next.update(draft, for: row.item)
        }
        try next.prepareAll(in: content)
        return next
    }

    static func audit() throws {
        let pages = (1...2).map { ContentPageDescriptor(page:$0,width:600,height:800,rotation:0) }
        func line(_ id:String, _ text:String, _ number:Int) -> ContentObjectDescriptor {
            ContentObjectDescriptor(id:id,kind:"text",page:number,rect:[10,20,400,42],text:text,font:"Helvetica",
                font_size:12,color:"#000000",editable:true,limitations:[],font_status:"original",substitution_font:nil)
        }
        let a = line("a","Ano 1, ano 2. Anos",1), b = line("b","ano",2)
        let content = ContentInspection(version:1,source_sha256:String(repeating:"a",count:64),page_count:2,pages:pages,objects:[a,b])
        var q = Query(find:"ano",replacement:"ciclo",matchCase:false)
        let preview = try Self.preview(content,page:1,ignoring:[],query:q)
        let base = ContentEditBuffer()
        let result = try preview.applying(["a"],to:base,content:content)
        guard preview.occurrences == 3, preview.rows.count == 2, base.prepared.isEmpty,
              result.prepared["a"]?.text == "ciclo 1, ciclo 2. Anos", result.prepared["b"] == nil,
              (try? preview.applying(["a","b"],to:result,content:content)) == nil else { throw RecoveryError.invalidRecord }
        q.thisPage = true
        let filtered = try Self.preview(content,page:1,ignoring:["a"],query:q)
        guard filtered.skipped == 1, filtered.rows.isEmpty else { throw RecoveryError.invalidRecord }
        q.find = ""
        guard (try? Self.preview(content,page:1,ignoring:[],query:q)) == nil else { throw RecoveryError.invalidRecord }
    }
}

struct ContentReplacementSheet: View {
    let content: ContentInspection
    let page: Int
    let original: ContentEditBuffer
    let apply: (ContentEditBuffer) throws -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var query = ContentReplacement.Query()
    @State private var plan: ContentReplacement?
    @State private var selected = Set<String>()
    @State private var warning = ""
    @State private var worker: Task<Void,Never>?

    var body: some View {
        VStack(alignment:.leading,spacing:14) {
            Text("Localizar e substituir").font(.title.bold())
            Text("O PDF original permanece intacto. A busca percorre cada trecho de texto separadamente. Imagens, parágrafos já preparados e trechos protegidos ficam de fora.").foregroundStyle(.secondary)
            HStack {
                TextField("Localizar",text:$query.find).accessibilityIdentifier("pdf.editor.find")
                TextField("Substituir por",text:$query.replacement).accessibilityIdentifier("pdf.editor.replace")
                Button("Buscar") { search() }.disabled(query.find.isEmpty || worker != nil)
            }
            HStack {
                Toggle("Diferenciar maiúsculas",isOn:$query.matchCase)
                Toggle("Palavras inteiras",isOn:$query.wholeWords)
                Toggle("Só a página \(page)",isOn:$query.thisPage)
            }
            Toggle("Permitir troca de fonte se a original estiver indisponível",isOn:$query.allowFallback)
            if let plan {
                HStack {
                    Text("\(plan.occurrences) ocorrências disponíveis · \(plan.skipped) trechos ignorados")
                    Spacer()
                    Button("Marcar todos") { selected = Set(plan.rows.map(\.id)) }
                    Button("Limpar") { selected.removeAll() }
                }
                List(plan.rows) { row in
                    HStack(alignment:.top,spacing:12) {
                        Toggle("Pág. \(row.item.page) · \(row.hits)×",isOn:Binding(get:{selected.contains(row.id)},set:{ value in
                            if value { selected.insert(row.id) } else { selected.remove(row.id) }
                        })).frame(width:130,alignment:.leading)
                        VStack(alignment:.leading,spacing:4) {
                            Text("Antes   " + row.before).foregroundStyle(.secondary)
                            Text("Depois   " + row.after)
                        }.textSelection(.enabled)
                    }.padding(.vertical,4)
                }
            } else if worker != nil { ProgressView("Examinando o texto…").frame(maxHeight:.infinity) }
            else { Spacer() }
            Text(warning.isEmpty ? "A troca vale para todas as ocorrências nos trechos marcados. Confira o ajuste visual depois de exportar a cópia. Para ocultar dados, use a ferramenta Ocultar." : warning)
                .font(.callout).foregroundStyle(warning.isEmpty ? Color.secondary : Color.orange)
            HStack {
                Button("Cancelar",role:.cancel) { dismiss() }
                Spacer()
                Button("Preparar seleção (\(selected.count))") {
                    do {
                        guard let plan, plan.query == query else { return }
                        try apply(plan.applying(selected,to:original,content:content))
                        dismiss()
                    } catch { warning = error.localizedDescription }
                }.buttonStyle(.borderedProminent).disabled(selected.isEmpty || plan == nil)
            }
        }.padding(24).frame(width:760,height:550)
            .onChange(of:query) { _,_ in reset() }
            .onDisappear { worker?.cancel() }
    }
    private func reset() {
        worker?.cancel()
        worker = nil
        warning = ""
        plan = nil
        selected.removeAll()
    }
    private func search() {
        reset()
        let request = query, input = content, pageNumber = page, excluded = Set(original.prepared.keys)
        worker = Task { @MainActor in
            let task = Task.detached(priority:.userInitiated) {
                try ContentReplacement.preview(input,page:pageNumber,ignoring:excluded,query:request)
            }
            let result = await withTaskCancellationHandler(operation: { await task.result }, onCancel: { task.cancel() })
            guard !Task.isCancelled, query == request else { return }
            worker = nil
            switch result {
            case .success(let value): plan = value
            case .failure(let error): warning = error.localizedDescription
            }
        }
    }
}
