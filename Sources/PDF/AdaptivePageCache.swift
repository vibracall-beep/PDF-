import AppKit
import PDFKit

/// Limits apply to the retained payload estimate. Array/dictionary capacity,
/// PDFKit's own caches and graphics driver allocations are separate.
struct PDFBoundedCache<Key: Hashable, Value> {
    private struct Entry {
        let value: Value
        let cost: Int
    }
    private var values: [Key: Entry] = [:]
    private var order: [Key] = []
    private(set) var byteLimit = 0
    private(set) var retainedBytes = 0
    private(set) var entryLimit = 0
    var count: Int { values.count }

    mutating func setLimits(bytes: Int, entries: Int) {
        byteLimit = max(0, bytes)
        entryLimit = max(0, entries)
        while retainedBytes > byteLimit || values.count > entryLimit {
            evictFirst()
        }
    }

    private mutating func evictFirst() {
        let key = order.removeFirst()
        if let entry = values.removeValue(forKey: key) { retainedBytes -= entry.cost }
    }

    mutating func removeAll() {
        values.removeAll()
        order.removeAll()
        retainedBytes = 0
    }

    mutating func lookup(_ key: Key) -> Value? {
        guard let entry = values[key] else { return nil }
        if order.last != key {
            order.removeAll { $0 == key }
            order.append(key)
        }
        return entry.value
    }

    mutating func insert(_ value: Value, for key: Key, cost: Int) {
        if let replaced = values.removeValue(forKey: key) {
            order.removeAll { $0 == key }
            retainedBytes -= replaced.cost
        }
        guard cost > 0, cost <= byteLimit, entryLimit > 0 else { return }
        while retainedBytes > byteLimit - cost || values.count >= entryLimit { evictFirst() }
        values[key] = Entry(value: value, cost: cost)
        order.append(key)
        retainedBytes += cost
    }
}

/// A thumbnail is never reused across a tab switch, a document replacement or
/// a change to the page's annotation revision, crop, orientation or identity.
@MainActor final class ReaderThumbnailStore {
    private final class Entry {
        weak var source: PDFPage?
        let crop: CGRect
        let rotation: Int
        let image: NSImage
        init(_ page: PDFPage, _ image: NSImage) {
            source = page
            crop = page.bounds(for: .cropBox)
            rotation = page.rotation
            self.image = image
        }
        func matches(_ page: PDFPage) -> Bool {
            source === page && crop == page.bounds(for: .cropBox) && rotation == page.rotation
        }
    }

    private var cache = PDFBoundedCache<Int, Entry>()
    private weak var source: PDFDocument?
    private var session: UUID?
    private var revision = 0
    private var rendered = 0
    private var pressureListener: NSObjectProtocol?

    init() {
        pressureListener = NotificationCenter.default.addObserver(
            forName: .pdfPageCachePressure, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.removeAllObjects() }
        }
    }

    deinit {
        if let pressureListener { NotificationCenter.default.removeObserver(pressureListener) }
    }

    func removeAllObjects() {
        cache.removeAll()
        source = nil
        session = nil
    }

    private static func cost(_ image: NSImage) -> Int {
        var bytes = 0
        for rep in image.representations {
            let width = max(120, rep.pixelsWide)
            let height = max(160, rep.pixelsHigh)
            guard width <= 8_192, height <= 8_192 else { return Int.max }
            let stride = max(width * 8, (rep as? NSBitmapImageRep)?.bytesPerRow ?? 0)
            guard stride <= (Int.max - bytes) / height else { return Int.max }
            bytes += stride * height
        }
        return max(bytes, 240 * 320 * 4)
    }

    func thumbnail(document: PDFDocument?, sessionID: UUID?, revision current: Int, index: Int,
                   budget: PerformanceBudget = AdaptivePerformance.current) -> NSImage? {
        guard let document else { removeAllObjects(); return nil }
        if source !== document || session != sessionID || revision != current {
            removeAllObjects()
            source = document
            session = sessionID
            revision = current
        }
        cache.setLimits(bytes: budget.readerImageBytes, entries: 384)
        guard index >= 0, index < document.pageCount, let page = document.page(at: index) else { return nil }
        if let entry = cache.lookup(index), entry.matches(page) { return entry.image }
        let image = page.thumbnail(of: CGSize(width: 120, height: 160), for: .cropBox)
        rendered &+= 1
        let entry = Entry(page, image)
        cache.insert(entry, for: index, cost: Self.cost(image))
        return image
    }

    static func audit(_ fixture: Data, budget: PerformanceBudget, critical: PerformanceBudget) throws {
        var lru = PDFBoundedCache<Int, Int>()
        lru.setLimits(bytes: 5, entries: 2)
        lru.insert(10, for: 1, cost: 2)
        lru.insert(20, for: 2, cost: 3)
        _ = lru.lookup(1)
        lru.insert(30, for: 3, cost: 3)
        guard lru.lookup(1) == 10, lru.lookup(2) == nil, lru.retainedBytes == 5 else { throw RecoveryError.invalidRecord }
        lru.insert(40, for: 1, cost: .max)
        lru.setLimits(bytes: 2, entries: 2)
        guard lru.count == 0, lru.retainedBytes == 0 else { throw RecoveryError.invalidRecord }
        guard let a = PDFDocument(data: fixture), let b = PDFDocument(data: fixture),
              let page = a.page(at: 0) else { throw RecoveryError.invalidRecord }
        let store = ReaderThumbnailStore()
        let tab = UUID(), next = UUID()
        func lookup(_ document: PDFDocument, _ id: UUID, _ revision: Int, _ limits: PerformanceBudget) -> NSImage? {
            store.thumbnail(document: document, sessionID: id, revision: revision, index: 0, budget: limits)
        }
        guard lookup(a, tab, 0, budget) != nil, lookup(a, tab, 0, budget) != nil, store.rendered == 1,
              store.cache.count == 1, store.cache.retainedBytes <= budget.readerImageBytes,
              store.thumbnail(document: a, sessionID: tab, revision: 0, index: -1, budget: budget) == nil else {
            throw SemanticEvidence.failure("Falha na reutilização das miniaturas válidas.")
        }
        page.rotation = (page.rotation + 90) % 360
        guard lookup(a, tab, 0, budget) != nil, store.rendered == 2,
              lookup(a, tab, 1, budget) != nil, store.rendered == 3,
              lookup(a, next, 1, budget) != nil, store.rendered == 4,
              lookup(b, next, 1, budget) != nil, store.rendered == 5,
              lookup(b, next, 1, critical) != nil, store.cache.count == 0,
              store.cache.retainedBytes == 0 else {
            throw SemanticEvidence.failure("A troca de aba ou de revisão preservou uma miniatura indevida.")
        }
        print("Thumbnail cache audit passed for tab, revision, page rotation, document replacement and memory pressure.")
    }
}
