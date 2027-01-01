import Foundation
import Darwin

/// Native process architecture and processor name are independent checks.
/// No preference, command-line override or model name from a document.
enum MacEligibility {
    static let explanation = "Este PDF exige um Mac com Apple M4 ou superior e macOS 26 ou posterior. A instalação anterior e os documentos permanecem intactos."
    static var chip: String {
        var count = 0
        guard sysctlbyname("machdep.cpu.brand_string", nil, &count, nil, 0) == 0,
              count > 1, count < 256 else { return "" }
        var bytes = [CChar](repeating: 0, count: count)
        let result = bytes.withUnsafeMutableBytes { sysctlbyname("machdep.cpu.brand_string", $0.baseAddress, &count, nil, 0) }
        guard result == 0, bytes.last == 0 else { return "" }
        return String(cString: bytes)
    }
    static func accepts(_ chip: String, major: Int, native: Bool) -> Bool {
        guard native, major >= 26, chip.count <= 64 else { return false }
        return chip.range(of: #"\AApple M([4-9]|[1-9][0-9]{1,2})( Pro| Max| Ultra)?\z"#,
                          options: .regularExpression) != nil
    }
    static var supported: Bool {
        #if arch(arm64)
        return accepts(chip, major: ProcessInfo.processInfo.operatingSystemVersion.majorVersion, native: true)
        #else
        return false
        #endif
    }

    // Fixed synthetic probes are also exercised on virtual CI hosts. This
    // route never grants a regular launch or accepts a custom benchmark PDF.
    static func diagnostic(_ args: [String], processor: String) -> Bool {
        guard processor.range(of: #"^Apple M[0-9]+ \(Virtual\)$"#, options: .regularExpression) != nil,
              args.count > 1, !args.contains("--benchmark-input") else { return false }
        switch args[1] {
        case "--compute-audit", "--review-audit", "--smoke-test": return args.count == 2
        case "--render-preview", "--render-appearance-preview", "--window-lifecycle-audit",
             "--ai-audit", "--vision-audit", "--stress-audit": return args.count == 3 && !args[2].hasPrefix("-")
        case "--benchmark": return args.count == 5 && args[3] == "--benchmark-pages" && ["100","500","1000","10000"].contains(args[4])
        case "--vision-worker", "--owned-child-signal-audit", "--recovery-crash-worker",
             "--library-crash-worker", "--bundle-lease-audit-worker": return true
        default: return false
        }
    }
    static func audit() throws {
        func require(_ flag: Bool) throws {
            if !flag { throw NSError(domain: "PDF.Hardware", code: 1, userInfo: [NSLocalizedDescriptionKey: "A seleção de Macs compatíveis falhou."]) }
        }
        for generation in [0,1,2,3,4,5,6,9,10,99,100] {
            for edition in ["", " Pro", " Max", " Ultra"] {
                let name = "Apple M\(generation)\(edition)"
                for os in [25,26,27] {
                    try require(accepts(name, major: os, native: true) == (generation >= 4 && os >= 26))
                    try require(!accepts(name, major: os, native: false))
                }
            }
        }
        for name in ["", "Apple M04", "Intel", "Generic Apple M4", "Apple M4x", "Apple M5 Pro\n", "Apple M1 (Virtual)"] {
            try require(!accepts(name, major: 27, native: true))
        }
        for args in [["PDF"], ["PDF","--open","a.pdf"], ["PDF","--benchmark","a","--benchmark-input","b"]] {
            try require(!diagnostic(args, processor: "Apple M1 (Virtual)"))
        }
        try require(!diagnostic(["PDF","--smoke-test"], processor: "Apple M3 Max"))
        try require(diagnostic(["PDF","--smoke-test"], processor: "Apple M1 (Virtual)"))
    }
}
