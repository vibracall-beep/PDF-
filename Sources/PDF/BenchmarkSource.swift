import Foundation
import CryptoKit
import Darwin
import PDFKit

/// The benchmark consumes a stable private copy of external inputs. Neither
/// staging nor verification loads the entire file into the process heap.
struct BenchmarkSource: Sendable {
    static let maximumBytes = 8 * 1_073_741_824
    static let blockBytes = 1_048_576
    let bytes: Int
    let fingerprint: String

    private static func failure(_ detail: String) -> NSError {
        NSError(domain: "PDF.BenchmarkInput", code: 1, userInfo: [NSLocalizedDescriptionKey: detail])
    }

    static func read(_ source: URL, copyTo destination: URL? = nil,
                     cancellation: NativeCancellation) throws -> BenchmarkSource {
        try cancellation.check()
        guard source.isFileURL else { throw failure("Selecione um PDF local.") }
        let fd = Darwin.open(source.path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK)
        guard fd >= 0 else { throw failure("Não foi possível abrir o arquivo local diretamente.") }
        let input = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? input.close() }
        var start = stat()
        guard fstat(fd, &start) == 0, start.st_mode & S_IFMT == S_IFREG, start.st_size > 0,
              start.st_size <= Int64(maximumBytes) else {
            throw failure("Escolha um PDF regular de até 8 GiB, sem link simbólico.")
        }
        let output: FileHandle?
        if let destination {
            let writeFD = Darwin.open(destination.path, O_WRONLY | O_CLOEXEC | O_CREAT | O_EXCL | O_NOFOLLOW, mode_t(0o600))
            guard writeFD >= 0 else { throw failure("Não foi possível criar a cópia privada da amostra.") }
            output = FileHandle(fileDescriptor: writeFD, closeOnDealloc: true)
        } else {
            output = nil
        }
        var finished = false
        defer {
            if !finished {
                try? output?.close()
                if let destination { try? FileManager.default.removeItem(at: destination) }
            }
        }
        var copied = 0, digest = SHA256()
        // Keep zero runs sparse on APFS when staging an engineering file.
        // The digest still consumes every logical byte, including all holes.
        let zeroes = Data(repeating: 0, count: blockBytes)
        while true {
            try cancellation.check()
            let count = try autoreleasepool { () throws -> Int in
                guard let chunk = try input.read(upToCount: blockBytes), !chunk.isEmpty else { return 0 }
                guard chunk.count <= Int(start.st_size) - copied else {
                    throw failure("O arquivo cresceu durante a leitura. Tente novamente com uma cópia estável.")
                }
                if let output {
                    if chunk == zeroes {
                        try output.seek(toOffset: UInt64(copied + chunk.count))
                    } else {
                        try output.write(contentsOf: chunk)
                    }
                }
                digest.update(data: chunk)
                return chunk.count
            }
            if count == 0 { break }
            copied += count
        }
        try output?.truncate(atOffset: UInt64(copied))
        try output?.synchronize()
        try output?.close()
        try cancellation.check()
        var end = stat(), path = stat()
        guard fstat(fd, &end) == 0, lstat(source.path, &path) == 0,
              start.st_dev == path.st_dev, start.st_ino == path.st_ino,
              start.st_size == end.st_size, start.st_size == Int64(copied),
              start.st_mtimespec.tv_sec == end.st_mtimespec.tv_sec,
              start.st_mtimespec.tv_nsec == end.st_mtimespec.tv_nsec,
              start.st_ctimespec.tv_sec == end.st_ctimespec.tv_sec,
              start.st_ctimespec.tv_nsec == end.st_ctimespec.tv_nsec else {
            throw failure("A origem mudou durante a leitura. Escolha uma cópia estável.")
        }
        finished = true
        return BenchmarkSource(bytes: copied, fingerprint: digest.finalize().map { String(format: "%02x", $0) }.joined())
    }

    /// Count literal, case-insensitive matches without keeping a selection
    /// object per occurrence or a document-wide concatenation in memory.
    @MainActor static func walk(_ document: PDFDocument, search: Bool, cancellation: NativeCancellation) throws -> Int {
        var total = 0
        for index in 0..<document.pageCount {
            try cancellation.check()
            total += try autoreleasepool { () throws -> Int in
                guard let page = document.page(at: index) else { throw failure("Uma página não pôde ser lida.") }
                let text = (page.string ?? "") as NSString
                guard search else { return text.length }
                var position = 0, hits = 0
                while position < text.length {
                    try cancellation.check()
                    let found = text.range(of: "benchmark", options: [.caseInsensitive, .literal],
                                           range: NSRange(location: position, length: text.length - position))
                    if found.location == NSNotFound || found.length < 1 { break }
                    position = NSMaxRange(found)
                    hits += 1
                }
                return hits
            }
        }
        return total
    }
}
