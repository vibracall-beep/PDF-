import Foundation
import SwiftUI

/// In-memory snapshot. Reports are neither persisted nor included in sync.
struct DocumentLibraryDiagnosis: Sendable, Identifiable {
    enum Status: String, Sendable {
        case verified = "Íntegro"
        case missing = "Arquivo ausente"
        case changed = "Dados divergentes"
        case unavailable = "Acesso inseguro ou indisponível"
        case invalidPDF = "PDF inválido"
    }

    struct Row: Sendable, Identifiable {
        let document: UUID
        let revision: LibraryRevision
        let status: Status
        let referenceCount: Int
        let documentCount: Int
        let current: Bool
        let conflict: Bool
        var id: String { document.uuidString + "/" + revision.id.uuidString }
        var shared: Bool { status == .verified && referenceCount > 1 }
    }

    let id = UUID()
    let checkedAt = Date()
    let catalog: LibraryCatalog
    let rows: [Row]
    let documents: Int
    let distinct: Int
    let verified: Int
    let bytes: Int64
    let protectedPDFs: Int
    let shared: Int
    let conflicts: Int
    let affected: Int
    var summary: String {
        let size = ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
        return "Documentos · \(documents)   Versões · \(rows.count)   PDFs distintos · \(distinct)   Íntegros · \(verified) (\(size))   Protegidos e íntegros · \(protectedPDFs)"
    }

    init(catalog: LibraryCatalog, status: [String: Status]) throws {
        var counts = [String: Int](), references = [String: Set<UUID>]()
        var validBytes: Int64 = 0, protectedCount = 0
        for doc in catalog.documents {
            try Task.checkCancellation()
            for revision in doc.revisions {
                let hash = revision.fingerprint
                if counts[hash] == nil && status[hash] == .verified {
                    validBytes += Int64(revision.byteCount)
                    if revision.encrypted { protectedCount += 1 }
                }
                counts[hash, default: 0] += 1
                references[hash, default: []].insert(doc.id)
            }
        }
        var entries = [Row](), conflicting = 0
        for doc in catalog.documents {
            try Task.checkCancellation()
            let heads = Set(doc.heads.map(\.id))
            if heads.count > 1 { conflicting += 1 }
            for rev in doc.revisions.sorted(by: { $0.created > $1.created }) {
                let hash = rev.fingerprint
                guard let state = status[hash], let count = counts[hash], let sources = references[hash] else {
                    throw LibraryFailure.corrupt
                }
                entries.append(Row(document: doc.id, revision: rev, status: state, referenceCount: count,
                                   documentCount: sources.count, current: rev.id == doc.preferred,
                                   conflict: heads.count > 1 && heads.contains(rev.id)))
            }
        }
        self.catalog = catalog
        documents = catalog.documents.count
        rows = entries
        distinct = counts.count
        verified = status.values.filter { $0 == .verified }.count
        bytes = validBytes
        protectedPDFs = protectedCount
        shared = counts.filter { $0.value > 1 && status[$0.key] == .verified }.count
        conflicts = conflicting
        affected = entries.filter { $0.status != .verified }.count
    }
}

struct DocumentLibraryDiagnosisView: View {
    let report: DocumentLibraryDiagnosis
    let showDocument: (UUID) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var search = ""
    @State private var filter = Filter.all

    private enum Filter: String, CaseIterable {
        case all = "Todas"
        case problems = "Com falha"
        case duplicates = "PDFs repetidos"
        case conflicts = "Conflitos"
        case protected = "Protegidas"
    }

    private var filtered: [DocumentLibraryDiagnosis.Row] {
        let query = search.trimmingCharacters(in: .whitespacesAndNewlines)
        return report.rows.filter { row in
            switch filter {
            case .all: break
            case .problems: guard row.status != .verified else { return false }
            case .duplicates: guard row.shared else { return false }
            case .conflicts: guard row.conflict else { return false }
            case .protected: guard row.revision.encrypted else { return false }
            }
            return query.isEmpty || row.revision.labels.title.localizedStandardContains(query)
                || row.revision.fingerprint.localizedCaseInsensitiveContains(query)
                || row.revision.id.uuidString.localizedCaseInsensitiveContains(query)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("Integridade das versões", systemImage: "checkmark.shield").font(.title2.bold())
                Spacer()
                Text(report.checkedAt.formatted(date: .abbreviated, time: .shortened)).foregroundStyle(.secondary)
            }
            Text(report.summary).font(.callout)
            if report.affected > 0 {
                Label("\(PortugueseCount.label(report.affected, "versão com falha", "versões com falha")). Confira uma cópia de segurança antes de sincronizar.",
                      systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
            } else if report.rows.isEmpty {
                Text("O catálogo local está vazio.").foregroundStyle(.secondary)
            } else {
                Label("Todos os arquivos das versões conferem com o catálogo.", systemImage: "checkmark.circle")
            }
            Text("\(PortugueseCount.label(report.shared, "PDF repetido", "PDFs repetidos")) · \(PortugueseCount.label(report.conflicts, "documento com conflitos", "documentos com conflitos")). Versões com o mesmo PDF compartilham um arquivo. Isso pode ocorrer após editar etiquetas ou restaurar versões.")
                .font(.caption).foregroundStyle(.secondary)
            Picker("Exibir versões", selection: $filter) {
                ForEach(Filter.allCases, id: \.self) { option in Text(option.rawValue).tag(option) }
            }.pickerStyle(.segmented).labelsHidden()
            HStack {
                TextField("Buscar por título, SHA-256 ou identificador da versão", text: $search)
                    .textFieldStyle(.roundedBorder)
                if !search.isEmpty { Button("Limpar") { search = "" } }
            }
            let entries = filtered
            List(entries) { row in result(row) }
                .listStyle(.inset)
                .overlay {
                    if entries.isEmpty {
                        ContentUnavailableView("Nenhuma versão nesta seleção", systemImage: "doc.text.magnifyingglass")
                    }
                }
            Text("A conferência local compara tamanho, SHA-256, leitura do PDF, páginas disponíveis e proteção com o catálogo. PDFs bloqueados permanecem fechados. O relatório fica nesta janela. Nenhum arquivo foi alterado.")
                .font(.caption).foregroundStyle(.secondary)
            HStack {
                Text(PortugueseCount.label(entries.count, "versão exibida", "versões exibidas")).font(.caption)
                Spacer()
                Button("Fechar") { dismiss() }.keyboardShortcut(.cancelAction)
            }
        }.padding(20).frame(width: 770, height: 620).privacySensitive()
        .onAppear { if report.affected > 0 { filter = .problems } }
        .accessibilityIdentifier("pdf.library.diagnosis")
    }

    private func result(_ row: DocumentLibraryDiagnosis.Row) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack {
                Text(row.revision.labels.title).font(.headline).lineLimit(2)
                if row.current { Text("Atual").font(.caption).foregroundStyle(.secondary) }
                if row.revision.encrypted { Image(systemName: "lock.fill").accessibilityLabel("Protegida") }
                Spacer()
                Button("Histórico") { showDocument(row.document); dismiss() }.buttonStyle(.borderless)
            }
            HStack {
                Label(row.status.rawValue, systemImage: row.status == .verified ? "checkmark.circle" : "exclamationmark.triangle")
                    .foregroundStyle(row.status == .verified ? Color.primary : Color.orange)
                if row.conflict { Label("Em conflito", systemImage: "arrow.triangle.branch") }
                Spacer()
                Text(row.revision.created.formatted(date: .numeric, time: .shortened))
            }.font(.callout)
            if row.shared {
                Text("Mesmo PDF em \(PortugueseCount.label(row.referenceCount, "versão", "versões")) de \(PortugueseCount.label(row.documentCount, "documento", "documentos")).")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Text("Versão · \(row.revision.id.uuidString)").font(.caption.monospaced()).textSelection(.enabled)
            Text("SHA-256 esperado · \(row.revision.fingerprint)").font(.caption.monospaced()).textSelection(.enabled)
        }.padding(.vertical, 5)
    }
}
