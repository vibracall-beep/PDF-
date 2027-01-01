import Foundation
import CoreGraphics
import Darwin

/// Controlled macOS smoke test. Every source is synthetic and remains beneath
/// its own private temporary directory. No keychain item or biometric prompt.
enum DocumentVaultAudit {
    private static func phase(_ name: StaticString) {
        // Synchronous and restricted to literal phase names. A hard crash
        // cannot leave buffered progress or disclose user paths / secrets.
        let message = "PDF vault audit · " + String(describing: name)
        FileHandle.standardError.write(Data((message + "\n").utf8))
        CIDiagnostics.record(message)
    }

    private enum PublicationResult: Sendable, Equatable {
        case written, cancelled, occupied, unexpectedFailure
    }

    /// Execute the real publisher on an actor, on the same task that holds
    /// the observer. Catch expected errors before leaving its dynamic scope.
    /// Neither an error nor a reference to the observer escapes that scope.
    private actor PublicationProbe {
        func export(_ document: VaultDocument, to destination: URL) -> PublicationResult {
            do {
                try document.export(to: destination)
                return .written
            } catch is CancellationError { return .cancelled }
            catch VaultFailure.occupied { return .occupied }
            catch { return .unexpectedFailure }
        }
    }

    private static func noStagingFiles(in folder: URL) throws -> Bool {
        let names = try FileManager.default.contentsOfDirectory(atPath: folder.path)
        return !names.contains { $0.hasPrefix(".pending-") || ($0.hasPrefix(".pdf-") && $0.hasSuffix(".tmp")) }
    }

    private static func cancelledExport(_ document: VaultDocument, in folder: URL) async throws -> Bool {
        phase("cancellation probe setup")
        try Task.checkCancellation()
        guard LibraryWriteAudit.observer == nil else { return false }
        let destination = folder.appendingPathComponent("Cancelado.pdf")
        let probe = PublicationProbe()
        let stop: @Sendable (String, URL) throws -> Void = { stage, target in
            guard stage == "synced", target == destination else { return }
            DocumentVaultAudit.phase("cancellation checkpoint reached before publication")
            throw CancellationError()
        }
        let result = await LibraryWriteAudit.$observer.withValue(stop) { () async -> PublicationResult in
            DocumentVaultAudit.phase("cancellation observer installed")
            let outcome = await probe.export(document, to: destination)
            DocumentVaultAudit.phase("cancellation export returned")
            return outcome
        }
        phase("cancellation observer restored")
        try Task.checkCancellation()
        var metadata = stat()
        guard result == .cancelled, LibraryWriteAudit.observer == nil,
              lstat(destination.path, &metadata) != 0, errno == ENOENT else { return false }
        return try noStagingFiles(in: folder)
    }

    private static func contestedExport(_ document: VaultDocument, competing: Data, in folder: URL) async throws -> Bool {
        phase("concurrent publication probe setup")
        try Task.checkCancellation()
        guard LibraryWriteAudit.observer == nil, competing != document.data else { return false }
        let destination = folder.appendingPathComponent("Destino simultâneo.pdf")
        let probe = PublicationProbe()
        let compete: @Sendable (String, URL) throws -> Void = { stage, target in
            guard stage == "synced", target == destination else { return }
            DocumentVaultAudit.phase("concurrent publication checkpoint reached")
            // The independent writer does not call the library observer.
            try NativeOutput.write(competing, to: target)
            DocumentVaultAudit.phase("competing file published")
        }
        let result = await LibraryWriteAudit.$observer.withValue(compete) { () async -> PublicationResult in
            DocumentVaultAudit.phase("concurrent publication observer installed")
            let outcome = await probe.export(document, to: destination)
            DocumentVaultAudit.phase("concurrent publication export returned")
            return outcome
        }
        phase("concurrent publication observer restored")
        try Task.checkCancellation()
        guard result == .occupied, LibraryWriteAudit.observer == nil,
              try Data(contentsOf: destination) == competing else { return false }
        return try noStagingFiles(in: folder)
    }

    static func run() async throws {
        phase("synthetic fixture setup")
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
            defer { withExtendedLifetime((pdf, consumer, bytes)) {} }
            for index in 0..<pages {
                pdf.beginPDFPage(nil)
                pdf.setFillColor(gray: CGFloat(index) / 3, alpha: 1)
                pdf.fill(CGRect(x: 22, y: 62, width: 90, height: 45))
                pdf.endPDFPage()
            }
            pdf.closePDF()
            guard let copy = bytes.copy() as? Data, !copy.isEmpty else { throw VaultFailure.invalidPDF }
            return copy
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
        phase("input bounds and private paths")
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
        phase("archive creation and authenticated read-back")
        let created = try LocalDocumentVault.create(adding: [first, second], password: temporaryPhrase, destination: one)
        phase("archive layout and permissions")
        let sealed = try Data(contentsOf: one)
        let oldHeader = Data("PDF-VAULT-1\n".utf8)
        let lengths = [first.lastPathComponent, second.lastPathComponent].map { $0.utf8.count }
        let expected = oldHeader.count + 16 + 28 + 4 + 16 + lengths[0] + lengths[1] + a.count + b.count
        try expect(sealed.starts(with: oldHeader) && sealed.count == expected, "O formato do cofre diverge da versão 1.")
        try expect(created.identity == LibraryFiles.hash(sealed), "A impressão da cópia diverge do arquivo gravado.")
        try expect(sealed.range(of: Data(second.lastPathComponent.utf8)) == nil &&
                   sealed.range(of: Data(temporaryPhrase.utf8)) == nil && sealed.range(of: a) == nil,
                   "O arquivo do cofre expôs os nomes, a senha ou uma cópia em claro.")
        let mode = try files.attributesOfItem(atPath: one.path)[.posixPermissions] as? NSNumber
        try expect(mode?.intValue == 0o600, "O arquivo do cofre não ficou restrito ao usuário.")
        phase("password and Unicode normalization")
        let unlocked = try LocalDocumentVault.unlock(one, password: temporaryPhrase.decomposedStringWithCanonicalMapping)
        try expect(unlocked.documents.map(\.pages) == [1, 2], "A abertura perdeu páginas ou documentos.")
        try expect(unlocked.documents.map(\.name) == [first.lastPathComponent, second.lastPathComponent] &&
                   unlocked.documents.map(\.data) == [a, b], "A abertura alterou os nomes ou o conteúdo dos PDFs.")
        phase("Core Graphics preview of a second page")
        let image = try unlocked.documents[1].preview(page: 2)
        try expect(image.width > 100 && image.height > image.width, "A prévia perdeu sua orientação.")
        phase("repeated previews across autorelease pools")
        for index in 0..<6 {
            let n = index % 2
            let rendered = try autoreleasepool {
                try unlocked.documents[n].preview(page: n + 1)
            }
            // Read back after all local providers and page objects have died.
            guard let stored = rendered.dataProvider?.data else { throw VaultFailure.unavailablePage }
            try expect(rendered.width == 480 && rendered.height == 720 &&
                       CFDataGetLength(stored) >= rendered.height * rendered.bytesPerRow,
                       "A prévia não manteve os pixels da página após o encerramento do contexto.")
        }
        try expect(rejected { _ = try unlocked.documents[0].preview(page: 2) }, "Uma página inexistente foi exibida.")
        phase("incorrect password refusal")
        try expect(rejected { _ = try LocalDocumentVault.unlock(one, password: newPhrase) }, "Uma senha incorreta abriu o cofre.")
        phase("changed and truncated archive refusal")
        let corrupted = root.appendingPathComponent("Incompleto.pdfcofre")
        var changed = sealed
        let tail = changed.index(before: changed.endIndex)
        changed[tail] ^= 0x01
        try NativeOutput.write(changed, to: corrupted)
        try expect(rejected { _ = try LocalDocumentVault.unlock(corrupted, password: temporaryPhrase) },
                   "Um cofre modificado foi aceito.")
        let truncated = root.appendingPathComponent("Truncado.pdfcofre")
        try NativeOutput.write(Data(sealed.prefix(16)), to: truncated)
        try expect(rejected { _ = try LocalDocumentVault.unlock(truncated, password: temporaryPhrase) },
                   "Um cofre truncado foi aceito.")
        phase("private export and destination checks")
        try unlocked.documents[1].export(to: exported)
        try expect(try Data(contentsOf: exported) == b, "A exportação modificou os bytes originais.")
        try expect(rejected { try unlocked.documents[0].export(to: exported) }, "A exportação sobrescreveu um PDF.")
        try expect(rejected { try unlocked.documents[1].export(to: linked) }, "A exportação seguiu um link simbólico.")
        let stopped = try await cancelledExport(unlocked.documents[0], in: root)
        try expect(stopped, "O cancelamento não foi confirmado ou deixou uma saída.")
        phase("cancellation and cleanup verified")
        let preserved = try await contestedExport(unlocked.documents[0], competing: b, in: root)
        try expect(preserved, "O conflito não foi recusado ou alterou a cópia concorrente.")
        phase("competing output and cleanup verified")
        phase("new archive version")
        let next = try LocalDocumentVault.create(including: unlocked.documents, adding: [first], password: newPhrase, destination: two)
        try expect(next.identity != unlocked.identity && next.documents.map(\.data) == [a, b, a],
                   "A nova versão não preservou todos os PDFs.")
        phase("reopening both document copies")
        let reopened = try LocalDocumentVault.unlock(two, password: newPhrase)
        try expect(reopened.identity == next.identity && reopened.documents.map(\.data) == [a, b, a],
                   "A cópia com nova senha não foi reaberta integralmente.")
        let unchanged = try [first, second, one, exported].map { try Data(contentsOf: $0) }
        try expect(unchanged == [a, b, sealed, b], "O histórico, os originais ou a exportação foram substituídos.")
        let remains = try files.contentsOfDirectory(atPath: root.path).filter { $0.hasPrefix(".pending-") }
        try expect(remains.isEmpty, "O cofre deixou uma cópia temporária.")
        phase("in-memory key record round-trip")
        try VaultTouchID.auditRecord()
        phase("all synthetic checks complete")
        print("PDF VAULT: \(count) verificações de integridade e teste de registro em memória concluídos. Touch ID físico e Chaves não avaliados.")
    }
}
