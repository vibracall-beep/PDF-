import Foundation
import CoreGraphics
import Darwin

/// Controlled macOS smoke test. Every source is synthetic and remains beneath
/// its own private temporary directory. No keychain item or biometric prompt.
enum DocumentVaultAudit {
    static func run() async throws {
        var count = 0
        func expect(_ valid: Bool, _ detail: String) throws {
            count += 1
            guard valid else {
                throw NSError(domain: "PDF.VaultAudit", code: count, userInfo: [NSLocalizedDescriptionKey: detail])
            }
        }
        func rejected(_ action: () throws -> Void) -> Bool {
            do { try action(); return false } catch is VaultFailure { return true } catch { return false }
        }
        func sample(_ pages: Int) throws -> Data {
            let bytes = NSMutableData()
            var bounds = CGRect(x: 0, y: 0, width: 160, height: 240)
            guard let consumer = CGDataConsumer(data: bytes as CFMutableData),
                  let pdf = CGContext(consumer: consumer, mediaBox: &bounds, nil) else { throw VaultFailure.invalidPDF }
            for index in 0..<pages {
                pdf.beginPDFPage(nil)
                pdf.setFillColor(gray: CGFloat(index) / 3, alpha: 1)
                pdf.fill(CGRect(x: 22, y: 62, width: 90, height: 45))
                pdf.endPDFPage()
            }
            pdf.closePDF()
            return bytes as Data
        }
        let files = FileManager.default
        let root = files.temporaryDirectory.appendingPathComponent("PDF-vault-audit-\(UUID().uuidString)", isDirectory: true)
        try files.createDirectory(at: root, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? files.removeItem(at: root) }
        let first = root.appendingPathComponent("Integração privada 01.pdf")
        let second = root.appendingPathComponent("Private source number two.pdf")
        let a = try sample(1), b = try sample(2)
        try NativeOutput.write(a, to: first)
        try NativeOutput.write(b, to: second)
        let one = root.appendingPathComponent("Primeiro.pdfcofre")
        let two = root.appendingPathComponent("Segundo.pdfcofre")
        let exported = root.appendingPathComponent("Export.pdf")
        let temporaryPhrase = "Auditoria \(UUID().uuidString) á"
        let newPhrase = "Revisão \(UUID().uuidString) ✓"
        let short = rejected {
            _ = try LocalDocumentVault.create(adding: [first], password: "curta", destination: one)
        }
        try expect(short && !files.fileExists(atPath: one.path), "Senha insuficiente criou um cofre.")
        let tooMany = rejected {
            _ = try LocalDocumentVault.create(adding: Array(repeating: first, count: 101),
                                               password: temporaryPhrase, destination: one)
        }
        try expect(tooMany && !files.fileExists(atPath: one.path), "Quantidade acima do limite não foi recusada.")
        try expect(rejected { _ = try LocalDocumentVault.read(first, maximum: 1) }, "O limite de bytes foi ignorado.")
        let linked = root.appendingPathComponent("Link.pdf")
        try files.createSymbolicLink(at: linked, withDestinationURL: first)
        try expect(rejected { _ = try LocalDocumentVault.read(linked, maximum: 1_000_000) }, "Link simbólico seguido na leitura.")
        try expect(rejected { _ = try VaultDocument(name: "../arquivo.pdf", data: a) }, "O nome do PDF contém caminho externo.")
        try expect(rejected { _ = try VaultDocument(name: "inválido.pdf", data: Data()) }, "Um PDF vazio foi aceito.")
        let created = try LocalDocumentVault.create(adding: [first, second], password: temporaryPhrase, destination: one)
        let sealed = try Data(contentsOf: one)
        try expect(created.identity == LibraryFiles.hash(sealed), "A impressão da cópia diverge do arquivo gravado.")
        try expect(sealed.range(of: Data(second.lastPathComponent.utf8)) == nil &&
                   sealed.range(of: Data(temporaryPhrase.utf8)) == nil && sealed.range(of: a) == nil,
                   "O arquivo do cofre expôs os nomes, a senha ou uma cópia em claro.")
        let mode = try files.attributesOfItem(atPath: one.path)[.posixPermissions] as? NSNumber
        try expect(mode?.intValue == 0o600, "O arquivo do cofre não ficou restrito ao usuário.")
        let unlocked = try LocalDocumentVault.unlock(one, password: temporaryPhrase.decomposedStringWithCanonicalMapping)
        try expect(unlocked.documents.map(\.pages) == [1, 2], "A abertura perdeu páginas ou documentos.")
        try expect(unlocked.documents.map(\.name) == [first.lastPathComponent, second.lastPathComponent] &&
                   unlocked.documents.map(\.data) == [a, b], "A abertura alterou os nomes ou o conteúdo dos PDFs.")
        let image = try unlocked.documents[1].preview(page: 2)
        try expect(image.width > 100 && image.height > image.width, "A prévia perdeu sua orientação.")
        try expect(rejected { _ = try unlocked.documents[0].preview(page: 2) }, "Uma página inexistente foi exibida.")
        try expect(rejected { _ = try LocalDocumentVault.unlock(one, password: newPhrase) }, "Uma senha incorreta abriu o cofre.")
        let corrupted = root.appendingPathComponent("Incompleto.pdfcofre")
        var changed = sealed
        changed[changed.count - 1] ^= 0x01
        try NativeOutput.write(changed, to: corrupted)
        try expect(rejected { _ = try LocalDocumentVault.unlock(corrupted, password: temporaryPhrase) },
                   "Um cofre modificado foi aceito.")
        let truncated = root.appendingPathComponent("Truncado.pdfcofre")
        try NativeOutput.write(Data(sealed.prefix(16)), to: truncated)
        try expect(rejected { _ = try LocalDocumentVault.unlock(truncated, password: temporaryPhrase) },
                   "Um cofre truncado foi aceito.")
        try unlocked.documents[1].export(to: exported)
        try expect(try Data(contentsOf: exported) == b, "A exportação modificou os bytes originais.")
        try expect(rejected { try unlocked.documents[0].export(to: exported) }, "A exportação sobrescreveu um PDF.")
        try expect(rejected { try unlocked.documents[1].export(to: linked) }, "A exportação seguiu um link simbólico.")
        let cancelled = root.appendingPathComponent("Cancelado.pdf")
        var stopped = false
        do {
            try LibraryWriteAudit.$observer.withValue({ phase, target in
                if phase == "synced" && target == cancelled { throw CancellationError() }
            }) { try unlocked.documents[0].export(to: cancelled) }
        } catch is CancellationError { stopped = true }
        try expect(stopped && !files.fileExists(atPath: cancelled.path), "O cancelamento publicou a saída.")
        let racing = root.appendingPathComponent("Destino simultâneo.pdf")
        let refused = rejected {
            try LibraryWriteAudit.$observer.withValue({ phase, target in
                if phase == "synced" && target == racing { try NativeOutput.write(b, to: target) }
            }) { try unlocked.documents[0].export(to: racing) }
        }
        let raceResult = try Data(contentsOf: racing)
        try expect(refused && raceResult == b, "Uma gravação concorrente foi perdida.")
        let next = try LocalDocumentVault.create(including: unlocked.documents, adding: [first], password: newPhrase, destination: two)
        try expect(next.identity != unlocked.identity && next.documents.map(\.data) == [a, b, a],
                   "A nova versão não preservou todos os PDFs.")
        let reopened = try LocalDocumentVault.unlock(two, password: newPhrase)
        try expect(reopened.identity == next.identity && reopened.documents.map(\.data) == [a, b, a],
                   "A cópia com nova senha não foi reaberta integralmente.")
        let unchanged = try [first, second, one, exported].map { try Data(contentsOf: $0) }
        try expect(unchanged == [a, b, sealed, b], "O histórico, os originais ou a exportação foram substituídos.")
        let remains = try files.contentsOfDirectory(atPath: root.path).filter { $0.hasPrefix(".pending-") }
        try expect(remains.isEmpty, "O cofre deixou uma cópia temporária.")
        try VaultTouchID.auditRecord()
        print("PDF VAULT: \(count) verificações de integridade e teste de registro em memória concluídos. Touch ID físico e Chaves não avaliados.")
    }
}
