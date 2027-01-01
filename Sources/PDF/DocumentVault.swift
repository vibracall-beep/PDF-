import Foundation
import CryptoKit
import CommonCrypto
import Security
import CoreGraphics
import Darwin

enum VaultFailure: LocalizedError {
    case invalidPassword, invalidFile, invalidPDF, format, unlock, unavailable, tooLarge
    case biometric, keychain, notEnrolled, unavailablePage, output, occupied, changed
    var errorDescription: String? {
        switch self {
        case .invalidPassword: return "Use de 16 a 256 caracteres. Combine pelo menos seis caracteres diferentes numa frase exclusiva, sem espaços nas pontas."
        case .invalidFile: return "Escolha um arquivo local regular, sem links, e confira as permissões."
        case .invalidPDF: return "Só são aceitos PDFs legíveis e não vazios. O original foi preservado."
        case .format: return "Arquivo incompleto ou em formato incompatível com este cofre."
        case .unlock: return "Não foi possível autenticar o cofre. Confira a senha e a integridade do arquivo."
        case .unavailable: return "Não foi possível usar a proteção do macOS."
        case .tooLarge: return "Use até 100 PDFs com no máximo 256 MiB no total, incluindo os nomes."
        case .biometric: return "O Touch ID não está disponível ou não autorizou esta operação. Você pode usar a senha do cofre."
        case .keychain: return "O macOS não autorizou o acesso ao Chaves. A senha do cofre continua válida."
        case .notEnrolled: return "Não há acesso rápido para esta versão neste Mac. Abra com a senha para ativar o Touch ID."
        case .unavailablePage: return "Prévia indisponível. Se o PDF tiver senha própria, exporte uma cópia e abra no leitor."
        case .output: return "Não foi possível confirmar a gravação. Confira a pasta de destino e o espaço livre. O original foi preservado."
        case .occupied: return "Esse nome já está em uso. Escolha outro destino."
        case .changed: return "O arquivo mudou durante a operação. Selecione-o novamente."
        }
    }
}

struct VaultDocument: Identifiable, Sendable {
    let id = UUID()
    let name: String
    let data: Data
    let pages: Int
    let digest: String

    init(name: String, data: Data) throws {
        guard !name.isEmpty, name.utf8.count <= 1024, name.lowercased().hasSuffix(".pdf"),
              !name.contains("/"), !name.contains("\\"), !name.contains(":"),
              !name.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else {
            throw VaultFailure.invalidFile
        }
        guard !data.isEmpty, data.count <= LocalDocumentVault.maximum,
              let provider = CGDataProvider(data: data as CFData),
              let doc = CGPDFDocument(provider) else { throw VaultFailure.invalidPDF }
        defer { withExtendedLifetime((doc, provider, data)) {} }
        let unlocked = doc.isUnlocked
        let count = unlocked ? doc.numberOfPages : 0
        guard !unlocked || count > 0 else { throw VaultFailure.invalidPDF }
        self.name = name
        self.data = data
        self.pages = count
        self.digest = LibraryFiles.hash(data)
    }

    /// Rasterize in memory. Never enter the reader's recent-items, recovery
    /// or indexing pipelines and never activate embedded PDF links or scripts.
    func preview(page: Int) throws -> CGImage {
        try Task.checkCancellation()
        guard page > 0, page <= pages,
              let provider = CGDataProvider(data: data as CFData),
              let doc = CGPDFDocument(provider) else { throw VaultFailure.unavailablePage }
        // A page can lazily resolve objects via its parent *during* drawing.
        // ARC may otherwise end the document lifetime after page(at:).
        defer { withExtendedLifetime((doc, provider, data)) {} }
        guard doc.isUnlocked, doc.numberOfPages == pages,
              let source = doc.page(at: page) else { throw VaultFailure.unavailablePage }
        let rect = source.getBoxRect(.cropBox).standardized
        guard rect.minX.isFinite, rect.minY.isFinite, rect.width.isFinite, rect.height.isFinite,
              rect.width >= 1, rect.height >= 1, max(rect.width, rect.height) <= 100_000 else {
            throw VaultFailure.unavailablePage
        }
        let ratio = min(3, 1800 / max(rect.width, rect.height))
        let rotated = source.rotationAngle % 180 != 0
        let width = max(1, Int(((rotated ? rect.height : rect.width) * ratio).rounded()))
        let height = max(1, Int(((rotated ? rect.width : rect.height) * ratio).rounded()))
        let frame = CGRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height))
        guard let image = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
                                    space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
        else { throw VaultFailure.unavailablePage }
        image.setFillColor(gray: 1, alpha: 1)
        image.fill(frame)
        image.concatenate(source.getDrawingTransform(.cropBox, rect: frame, rotate: 0, preserveAspectRatio: true))
        image.drawPDFPage(source)
        image.flush()
        try Task.checkCancellation()
        guard let output = image.makeImage() else { throw VaultFailure.unavailablePage }
        return output
    }

    func export(to url: URL) throws {
        guard url.pathExtension.lowercased() == "pdf", LibraryFiles.hash(data) == digest else { throw VaultFailure.changed }
        try LocalDocumentVault.publish(data, to: url)
    }
}

/// Version 1 stores only a magic/version, a fresh 16-byte salt and one
/// authenticated CryptoKit combined box. Inside the box are length-prefixed
/// names and the exact original PDF bytes. No path, count or plain hash is
/// published separately. The key remains local to an unlocked session.
struct LocalDocumentVault: Sendable {
    static let maximum = 256 * 1024 * 1024
    static let maxCount = 100
    static let suffix = "pdfcofre"
    private static let magic = Data("PDF-VAULT-1\n".utf8)
    private static let headerLength = magic.count + 16
    let location: URL
    let identity: String
    let documents: [VaultDocument]
    private let key: SymmetricKey

    private static func derive(_ password: String, salt: Data) throws -> SymmetricKey {
        let normalized = password.precomposedStringWithCanonicalMapping
        guard normalized.utf8.count <= 1024, (16...256).contains(normalized.count),
              normalized.trimmingCharacters(in: .whitespacesAndNewlines) == normalized,
              !normalized.utf8.contains(0), Set(normalized.filter { !$0.isWhitespace }).count >= 6 else {
            throw VaultFailure.invalidPassword
        }
        // CommonCrypto consumes the normalized UTF-8 byte count, excluding
        // the C terminator. Keep the version 1 parameters and byte order.
        guard salt.count == 16 else { throw VaultFailure.format }
        let saltBytes = [UInt8](salt)
        var material = Data(count: 32)
        defer { material.resetBytes(in: material.startIndex..<material.endIndex) }
        try Task.checkCancellation()
        let byteCount = normalized.utf8.count
        let status = try normalized.withCString { passwordBytes in
            try saltBytes.withUnsafeBufferPointer { saltBuffer in
                try material.withUnsafeMutableBytes { (raw: UnsafeMutableRawBufferPointer) in
                    let output = raw.bindMemory(to: UInt8.self)
                    guard let saltPointer = saltBuffer.baseAddress, let keyPointer = output.baseAddress,
                          output.count == 32 else { throw VaultFailure.unavailable }
                    return CCKeyDerivationPBKDF(CCPBKDFAlgorithm(kCCPBKDF2),
                        passwordBytes, byteCount, saltPointer, saltBuffer.count,
                        CCPseudoRandomAlgorithm(kCCPRFHmacAlgSHA256), 600_000,
                        keyPointer, output.count)
                }
            }
        }
        guard status == kCCSuccess else { throw VaultFailure.unavailable }
        try Task.checkCancellation()
        return SymmetricKey(data: material)
    }

    private static func randomSalt() throws -> Data {
        var bytes = [UInt8](repeating: 0, count: 16)
        let status = try bytes.withUnsafeMutableBufferPointer { buffer in
            guard let pointer = buffer.baseAddress else { throw VaultFailure.unavailable }
            return SecRandomCopyBytes(kSecRandomDefault, buffer.count, pointer)
        }
        guard status == errSecSuccess else { throw VaultFailure.unavailable }
        return Data(bytes)
    }

    private static func encode(_ documents: [VaultDocument]) throws -> Data {
        guard (1...maxCount).contains(documents.count) else { throw VaultFailure.tooLarge }
        var payload = Data()
        func appendLength(_ length: Int) {
            payload.append(UInt8(truncatingIfNeeded: length >> 24))
            payload.append(UInt8(truncatingIfNeeded: length >> 16))
            payload.append(UInt8(truncatingIfNeeded: length >> 8))
            payload.append(UInt8(truncatingIfNeeded: length))
        }
        appendLength(documents.count)
        for item in documents {
            try Task.checkCancellation()
            let name = Data(item.name.utf8)
            guard payload.count + 8 + name.count + item.data.count <= maximum else { throw VaultFailure.tooLarge }
            appendLength(name.count)
            appendLength(item.data.count)
            payload.append(name)
            payload.append(item.data)
        }
        return payload
    }

    private static func decode(_ payload: Data) throws -> [VaultDocument] {
        guard payload.count <= maximum else { throw VaultFailure.tooLarge }
        var cursor = payload.startIndex
        func length() throws -> Int {
            guard payload.endIndex - cursor >= 4 else { throw VaultFailure.format }
            defer { cursor += 4 }
            return payload[cursor..<(cursor + 4)].reduce(0) { $0 * 256 + Int($1) }
        }
        func slice(_ size: Int) throws -> Data {
            guard size > 0, size <= payload.endIndex - cursor else { throw VaultFailure.format }
            defer { cursor += size }
            return payload.subdata(in: cursor..<(cursor + size))
        }
        let count = try length()
        guard (1...maxCount).contains(count) else { throw VaultFailure.format }
        var documents = [VaultDocument]()
        for _ in 0..<count {
            try Task.checkCancellation()
            let nameLength = try length(), size = try length()
            guard nameLength <= 1024, let name = String(data: try slice(nameLength), encoding: .utf8) else {
                throw VaultFailure.format
            }
            documents.append(try VaultDocument(name: name, data: slice(size)))
        }
        guard cursor == payload.endIndex else { throw VaultFailure.format }
        return documents
    }

    static func read(_ url: URL, maximum: Int) throws -> Data {
        guard url.isFileURL else { throw VaultFailure.invalidFile }
        var before = stat(), after = stat()
        guard lstat(url.path, &before) == 0, before.st_mode & S_IFMT == S_IFREG, before.st_size > 0 else {
            throw VaultFailure.invalidFile
        }
        guard before.st_size <= maximum else { throw VaultFailure.tooLarge }
        let data: Data
        do { data = try LibraryFiles.read(url, maximum: maximum) }
        catch is CancellationError { throw CancellationError() }
        catch { throw VaultFailure.invalidFile }
        guard lstat(url.path, &after) == 0, before.st_dev == after.st_dev, before.st_ino == after.st_ino,
              before.st_mtimespec.tv_sec == after.st_mtimespec.tv_sec,
              before.st_mtimespec.tv_nsec == after.st_mtimespec.tv_nsec,
              before.st_size == after.st_size, data.count == before.st_size else { throw VaultFailure.changed }
        return data
    }

    static func publish(_ bytes: Data, to destination: URL) throws {
        guard destination.isFileURL else { throw VaultFailure.output }
        do {
            try LibraryFiles.directory(destination.deletingLastPathComponent(), create: false)
            try Task.checkCancellation()
            try LibraryFiles.publish(bytes, to: destination)
        } catch is CancellationError { throw CancellationError() }
        catch LibraryFailure.destinationExists { throw VaultFailure.occupied }
        catch { throw VaultFailure.output }
    }

    /// New versions use their own salt and password. Existing versions are
    /// independent backups and are never silently modified or removed.
    static func create(including previous: [VaultDocument] = [], adding sources: [URL], password: String,
                       destination: URL) throws -> Self {
        guard destination.pathExtension.lowercased() == suffix else { throw VaultFailure.output }
        guard (1...maxCount).contains(previous.count + sources.count) else { throw VaultFailure.tooLarge }
        let salt = try randomSalt(), header = magic + salt
        let key = try derive(password, salt: salt)
        var documents = previous
        var remaining = maximum - 4 - previous.reduce(0) { $0 + 8 + $1.name.utf8.count + $1.data.count }
        for input in sources {
            try Task.checkCancellation()
            remaining -= 8 + input.lastPathComponent.utf8.count
            guard remaining > 0 else { throw VaultFailure.tooLarge }
            let data = try read(input, maximum: remaining)
            let item = try VaultDocument(name: input.lastPathComponent, data: data)
            documents.append(item)
            remaining -= data.count
        }
        let payload = try encode(documents)
        try Task.checkCancellation()
        let sealed = try AES.GCM.seal(payload, using: key, authenticating: header)
        guard let combined = sealed.combined else { throw VaultFailure.unavailable }
        let encoded = header + combined
        try Task.checkCancellation()
        // Re-read exactly the bytes we are about to publish, including the
        // header and every length field. Reject a changed file before linking.
        let result = try open(encoded, using: key, location: destination)
        guard result.documents.count == documents.count,
              zip(documents, result.documents).allSatisfy({ pair in pair.0.name == pair.1.name && pair.0.data == pair.1.data }) else {
            throw VaultFailure.changed
        }
        try publish(encoded, to: destination)
        return result
    }

    private static func authenticatedFile(at location: URL) throws -> Data {
        let data = try read(location, maximum: maximum + headerLength + 28)
        guard data.count > headerLength + 28, data.starts(with: magic) else { throw VaultFailure.format }
        return data
    }

    private static func open(_ data: Data, using key: SymmetricKey, location: URL) throws -> Self {
        try Task.checkCancellation()
        guard data.count > headerLength + 28, data.count <= maximum + headerLength + 28,
              data.starts(with: magic) else { throw VaultFailure.format }
        let header = Data(data.prefix(headerLength))
        let combined = Data(data.dropFirst(headerLength))
        let payload: Data
        do {
            let box = try AES.GCM.SealedBox(combined: combined)
            payload = try AES.GCM.open(box, using: key, authenticating: header)
        } catch { throw VaultFailure.unlock }
        try Task.checkCancellation()
        let documents = try decode(payload)
        return Self(location: location, identity: LibraryFiles.hash(data), documents: documents, key: key)
    }

    static func unlock(_ url: URL, password: String) throws -> Self {
        let file = try authenticatedFile(at: url)
        let salt = Data(file.dropFirst(magic.count).prefix(16))
        return try open(file, using: derive(password, salt: salt), location: url)
    }

    static func unlockWithTouchID(_ url: URL) async throws -> Self {
        let file = try authenticatedFile(at: url)
        let identity = LibraryFiles.hash(file)
        let material = try await VaultTouchID.retrieve(identity: identity)
        return try open(file, using: material, location: url)
    }

    func enrollTouchID() async throws {
        guard try LibraryFiles.hash(Self.authenticatedFile(at: location)) == identity else { throw VaultFailure.changed }
        try await VaultTouchID.store(key: key, identity: identity)
    }

    func disableTouchID() throws {
        try VaultTouchID.remove(identity: identity)
    }
}
