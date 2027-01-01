import Foundation
import Darwin
import CoreGraphics

/// Exercises the real read-only store path with a synthetic, isolated catalog.
/// No login items, user library, preferences or synchronization are involved.
enum DocumentLibraryDiagnosisAudit {
    static func run() async throws {
        let files = FileManager.default
        let root = files.temporaryDirectory.appendingPathComponent("PDF-diagnosis-\(UUID().uuidString)", isDirectory: true)
        try files.createDirectory(at: root, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? files.removeItem(at: root) }
        let store = DocumentLibraryStore(directory: root)
        let objects = root.appendingPathComponent("objects", isDirectory: true)
        let catalogs = root.appendingPathComponent("catalogs", isDirectory: true)
        let current = root.appendingPathComponent("current.json")
        let lock = root.appendingPathComponent(".lock")
        for folder in [objects, catalogs] { try files.createDirectory(at: folder, withIntermediateDirectories: false) }
        guard chmod(objects.path, 0o750) == 0 else { throw LibraryFailure.unsafePath }
        try NativeOutput.write(Data(), to: lock)

        let bytes = NSMutableData()
        var bounds = CGRect(x: 0, y: 0, width: 80, height: 120)
        guard let sink = CGDataConsumer(data: bytes as CFMutableData),
              let pdf = CGContext(consumer: sink, mediaBox: &bounds, nil) else { throw LibraryFailure.invalidPDF }
        pdf.beginPDFPage(nil)
        pdf.fill(CGRect(x: 20, y: 20, width: 12, height: 14))
        pdf.endPDFPage()
        pdf.closePDF()
        let valid = bytes as Data
        let labels = try LibraryFiles.labels(title: "Documento de auditoria", collection: "", tags: [])
        func revision(_ data: Data, parent: UUID? = nil) -> LibraryRevision {
            LibraryRevision(id: UUID(), parents: parent.map { [$0] } ?? [], fingerprint: LibraryFiles.hash(data),
                            byteCount: data.count, pages: 1, encrypted: false, created: Date(), note: "", labels: labels)
        }
        func location(_ version: LibraryRevision) -> URL {
            objects.appendingPathComponent(version.fingerprint + ".pdf")
        }
        let first = revision(valid), variant = revision(valid, parent: first.id)
        let modified = revision(valid + Data("1".utf8), parent: first.id)
        let missing = revision(valid + Data("2".utf8))
        let linked = revision(valid + Data("3".utf8))
        let brokenData = Data("non-pdf".utf8)
        let broken = revision(brokenData)
        let duplicate = revision(valid)
        let branches = LibraryDocument(id: UUID(), preferred: variant.id, revisions: [first, variant, modified])
        let others = [missing, linked, broken, duplicate].map { LibraryDocument(id: UUID(), preferred: $0.id, revisions: [$0]) }
        let catalog = LibraryCatalog(device: UUID(), documents: [branches] + others)
        let manifest = try LibraryFiles.encode(catalog)
        let digest = LibraryFiles.hash(manifest)
        let active = catalogs.appendingPathComponent(digest + ".json")
        try NativeOutput.write(manifest, to: active)
        try NativeOutput.write(try JSONSerialization.data(withJSONObject: ["version": 1, "hash": digest]), to: current)
        try NativeOutput.write(valid, to: location(first))
        try NativeOutput.write(valid + Data("9".utf8), to: location(modified))
        try NativeOutput.write(brokenData, to: location(broken))
        try files.createSymbolicLink(at: location(linked), withDestinationURL: location(first))

        func snapshot() throws -> [String: String] {
            var result = [String: String]()
            for folder in [root, objects, catalogs] {
                var status = stat()
                guard lstat(folder.path, &status) == 0 else { throw LibraryFailure.unsafePath }
                result[folder.path] = String(status.st_mode)
                for name in try files.contentsOfDirectory(atPath: folder.path) {
                    let path = folder.appendingPathComponent(name).path
                    guard lstat(path, &status) == 0 else { throw LibraryFailure.unsafePath }
                    if status.st_mode & S_IFMT == S_IFREG {
                        result[path] = "\(status.st_ino)|\(status.st_mode)|" + LibraryFiles.hash(try Data(contentsOf: URL(fileURLWithPath: path)))
                    } else if status.st_mode & S_IFMT == S_IFLNK {
                        result[path] = try files.destinationOfSymbolicLink(atPath: path)
                    } else if status.st_mode & S_IFMT != S_IFDIR { throw LibraryFailure.unsafePath }
                }
            }
            return result
        }

        let before = try snapshot()
        let checked = try await store.diagnoseHistory(cancellation: NativeCancellation())
        guard checked.rows.count == 7, checked.documents == 5, checked.distinct == 5,
              checked.verified == 1, checked.bytes == Int64(valid.count), checked.affected == 4,
              checked.shared == 1, checked.conflicts == 1,
              checked.rows.filter(\.conflict).count == 2,
              checked.rows.filter(\.shared).count == 3,
              checked.rows.first(where: { $0.revision.id == first.id })?.documentCount == 2,
              checked.rows.first(where: { $0.revision.id == missing.id })?.status == .missing,
              checked.rows.first(where: { $0.revision.id == linked.id })?.status == .unavailable,
              checked.rows.first(where: { $0.revision.id == broken.id })?.status == .invalidPDF,
              checked.rows.first(where: { $0.revision.id == modified.id })?.status == .changed else {
            throw LibraryFailure.corrupt
        }
        let cancellation = NativeCancellation()
        cancellation.cancel()
        do {
            _ = try await store.diagnoseHistory(cancellation: cancellation)
            throw LibraryFailure.corrupt
        } catch is CancellationError {}
        guard try snapshot() == before else { throw LibraryFailure.corrupt }
        // Absence of the current pointer must not bootstrap an empty history.
        try files.moveItem(at: current, to: root.appendingPathComponent("saved.json"))
        let incomplete = try snapshot()
        do {
            _ = try await store.diagnoseHistory(cancellation: NativeCancellation())
            throw LibraryFailure.corrupt
        } catch LibraryFailure.missingPointer {}
        guard try snapshot() == incomplete else { throw LibraryFailure.corrupt }
    }
}
