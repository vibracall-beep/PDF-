import AppKit
import Darwin
import Foundation

private func failure(_ message: String) -> Error {
    NSError(domain: "PDF.Install", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
}

private enum Payload {
    static let archive = "PDF-arm64.tar.gz"
    static func read(_ folder: URL) throws -> (URL, String) {
        let tar = folder.appendingPathComponent(archive)
        let sum = folder.appendingPathComponent(archive + ".sha256")
        for file in [tar,sum] {
            let properties = try file.resourceValues(forKeys: [.fileSizeKey,.isRegularFileKey,.isSymbolicLinkKey])
            guard properties.isRegularFile == true, properties.isSymbolicLink != true,
                  let size = properties.fileSize, size > 0, size <= (file == sum ? 256 : 12 * 1_073_741_824) else {
                throw failure("Confira a pasta de instalação e extraia novamente o ZIP inteiro.")
            }
        }
        let content = try String(contentsOf: sum, encoding: .utf8)
        let sha = String(content.prefix(64))
        guard sha.utf8.count == 64, sha.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
              content == sha + "  " + archive + "\n" else {
            throw failure("O código de integridade está incompleto ou inválido.")
        }
        return (tar, sha)
    }

    // Never run a program from the user-selected directory. The sealed
    // installer contains its own script and uses fixed system executables.
    static func install(folder: URL, parent: URL, progress: @escaping (String) -> Void) throws {
        let (tar,sha) = try read(folder)
        guard let script = Bundle.main.url(forResource: "install-binary", withExtension: "sh") else {
            throw failure("O instalador está incompleto. Extraia o ZIP de novo.")
        }
        let process = Process(), pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [script.path,tar.path,sha,parent.path]
        var env = ProcessInfo.processInfo.environment
        for key in Array(env.keys) where key.hasPrefix("DYLD_") || key.hasPrefix("PDF_") ||
            key.hasPrefix("BASH_FUNC_") || ["BASH_ENV","ENV","CDPATH","PYTHONHOME","PYTHONPATH"].contains(key) {
            env.removeValue(forKey: key)
        }
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        guard let anchor = Bundle.main.url(forResource:"release",withExtension:"txt") else { throw failure("Identidade da versão ausente.") }
        let expected = try String(contentsOf:anchor,encoding:.utf8)
        guard expected.utf8.count == 64 else { throw failure("Identidade da versão inválida.") }
        env["PDF_RELEASE_EXECUTABLE"] = expected
        process.environment = env
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        var tail = Data()
        while true {
            let bytes = pipe.fileHandleForReading.availableData
            if bytes.isEmpty { break }
            tail.append(bytes)
            if tail.count > 8000 { tail.removeFirst(tail.count - 8000) }
            let message = String(decoding: bytes, as: UTF8.self)
            if message.contains("Espaço verificado") { progress("Preparando o aplicativo e verificando a assinatura local…") }
            if message.contains("Native check") { progress("Testando os recursos locais do PDF…") }
            if message.contains("Portable document tools") { progress("Verificando o processamento de documentos…") }
        }
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            let lines = String(decoding: tail, as: UTF8.self).split(separator:"\n")
            throw failure(String(lines.suffix(4).joined(separator: "\n").suffix(600)))
        }
    }
}

@MainActor private final class Installer: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let window = NSWindow(contentRect: NSRect(x:0,y:0,width:586,height:460),
                          styleMask: [.titled,.closable,.miniaturizable], backing: .buffered, defer: false)
    let action = NSButton(title: "Instalar PDF", target: nil, action: nil)
    let remove = NSButton(title: "Desinstalar…", target: nil, action: nil)
    let open = NSButton(title: "Abrir PDF", target: nil, action: nil)
    let spinner = NSProgressIndicator()
    let status = NSTextField(wrappingLabelWithString: "")
    let parent = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Applications", isDirectory: true)
    var target: URL { parent.appendingPathComponent("PDF.app") }
    var installing = false
    var audit: Bool { CommandLine.arguments.dropFirst().first == "--audit-window" }
    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "Instalação do PDF"
        window.delegate = self
        guard let view = window.contentView else { exit(1) }
        func label(_ text: String, _ y: CGFloat, _ height: CGFloat, _ font: NSFont, _ color: NSColor = .labelColor) {
            let field = NSTextField(wrappingLabelWithString: text)
            field.frame = NSRect(x:32,y:y,width:522,height:height)
            field.font = font
            field.textColor = color
            view.addSubview(field)
        }
        label("PDF    /    APPLE SILICON",401,22,.systemFont(ofSize:12,weight:.semibold),.controlAccentColor)
        label("PDF para seu Mac",348,46,.systemFont(ofSize:31,weight:.bold))
        label("Instalação local para Apple M4 ou superior",311,30,.systemFont(ofSize:17,weight:.medium))
        let destination = (target.path as NSString).abbreviatingWithTildeInPath
        label((MacEligibility.chip.isEmpty ? "Processador desconhecido" : MacEligibility.chip) + "   ·   macOS " + String(ProcessInfo.processInfo.operatingSystemVersion.majorVersion) + "\n" + destination,
              249,49,.systemFont(ofSize:14),.secondaryLabelColor)
        label("Feche o PDF antes de começar. Reserve 15 GB livres além do ZIP. A instalação pode levar vários minutos. Mantenha esta janela aberta.",
              183,63,.systemFont(ofSize:14))
        status.frame = NSRect(x:32,y:102,width:522,height:70)
        status.font = .systemFont(ofSize:13)
        status.isSelectable = true
        view.addSubview(status)
        spinner.frame = NSRect(x:32,y:88,width:522,height:8)
        spinner.style = .bar
        spinner.isIndeterminate = true
        spinner.isDisplayedWhenStopped = false
        view.addSubview(spinner)
        for (button, selector, x, width) in [(remove,#selector(uninstall),25,142),(open,#selector(launch),235,124),(action,#selector(begin),359,201)] {
            button.bezelStyle = .rounded
            button.target = self
            button.action = selector
            button.frame = NSRect(x:CGFloat(x),y:31,width:CGFloat(width),height:35)
            view.addSubview(button)
        }
        action.keyEquivalent = "\r"
        refresh()
        status.stringValue = MacEligibility.supported ? "A atualização mantém uma cópia da versão anterior. Documentos e preferências são preservados." : MacEligibility.explanation
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if audit {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
                guard self.window.isVisible, self.action.isEnabled == MacEligibility.supported,
                      !self.status.stringValue.isEmpty, self.action.target === self,
                      self.remove.target === self, self.open.target === self else { exit(1) }
                print("Installer window and hardware state verified")
                exit(0)
            }
        }
    }
    func refresh() {
        let installed = FileManager.default.fileExists(atPath: target.path)
        action.title = installed ? "Atualizar PDF" : "Instalar PDF"
        action.isEnabled = MacEligibility.supported && !installing
        remove.isEnabled = installed && !installing
        open.isEnabled = installed && !installing && MacEligibility.supported
    }
    func windowShouldClose(_ sender: NSWindow) -> Bool { !installing }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply { installing ? .terminateCancel : .terminateNow }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func alert(_ text: String) {
        let panel = NSAlert()
        panel.messageText = "Verifique a instalação"
        panel.informativeText = text
        panel.runModal()
    }
    func ready() -> Bool {
        guard !installing else { return false }
        guard NSRunningApplication.runningApplications(withBundleIdentifier:"local.pdf.desktop").isEmpty else {
            alert("Feche o PDF e tente novamente.")
            return false
        }
        return true
    }
    @objc func begin() {
        guard MacEligibility.supported, ready() else { return }
        var folder = Bundle.main.bundleURL.deletingLastPathComponent()
        if (try? Payload.read(folder)) == nil {
            let choose = NSOpenPanel()
            choose.message = "Selecione a pasta PDF-Mac que você extraiu do ZIP."
            choose.canChooseDirectories = true
            choose.canChooseFiles = false
            choose.allowsMultipleSelection = false
            guard choose.runModal() == .OK, let selected = choose.url else { return }
            folder = selected
        }
        let source = folder, destination = parent
        installing = true
        refresh()
        spinner.startAnimation(nil)
        status.stringValue = "Verificando o pacote e o espaço livre…"
        DispatchQueue.global(qos:.userInitiated).async {
            do {
                try Payload.install(folder:source,parent:destination) { message in
                    DispatchQueue.main.async { self.status.stringValue = message }
                }
                DispatchQueue.main.async { self.finish(nil) }
            } catch { DispatchQueue.main.async { self.finish(error.localizedDescription) } }
        }
    }
    func finish(_ problem: String?) {
        installing = false
        spinner.stopAnimation(nil)
        refresh()
        if let problem {
            status.stringValue = "A instalação não foi concluída. Consulte os detalhes antes de tentar novamente."
            alert(problem)
        } else { status.stringValue = "Instalação verificada. O PDF está disponível em Aplicativos na sua pasta pessoal." }
    }
    func managedApp() -> Bool {
        var s = stat()
        guard lstat(target.path, &s) == 0, s.st_mode & S_IFMT == S_IFDIR,
              lstat(parent.path, &s) == 0, s.st_mode & S_IFMT == S_IFDIR,
              let data = try? Data(contentsOf: target.appendingPathComponent("Contents/Info.plist")),
              let info = try? PropertyListSerialization.propertyList(from:data, format:nil) as? [String:Any],
              info["CFBundleIdentifier"] as? String == "local.pdf.desktop",
              info["CFBundleExecutable"] as? String == "PDF" else { return false }
        return true
    }
    @objc func launch() {
        guard MacEligibility.supported, managedApp() else { alert("Aplicativo não encontrado ou incompatível."); return }
        NSWorkspace.shared.openApplication(at:target, configuration:.init()) { _,error in
            if let error { DispatchQueue.main.async { self.alert(error.localizedDescription) } }
        }
    }
    @objc func uninstall() {
        guard ready(), managedApp() else { return }
        let panel = NSAlert()
        panel.messageText = "Mover o PDF para o Lixo?"
        panel.informativeText = "Somente o aplicativo atual será movido. PDFs, cofre, biblioteca, ajustes e cópias anteriores serão preservados."
        panel.addButton(withTitle: "Cancelar")
        panel.addButton(withTitle: "Mover para o Lixo")
        guard panel.runModal() == .alertSecondButtonReturn, ready(), managedApp() else { return }
        let lock = Darwin.open(target.appendingPathComponent("Contents/Resources/installation.lock").path,O_RDONLY|O_NOFOLLOW|O_NONBLOCK)
        guard lock >= 0 else { alert("Não foi possível confirmar a instalação."); return }
        defer { Darwin.close(lock) }
        guard flock(lock, LOCK_EX|LOCK_NB) == 0 else { alert("O PDF ainda está em uso."); return }
        var a = stat(), b = stat()
        guard fstat(lock,&a)==0, a.st_mode & S_IFMT == S_IFREG,
              lstat(target.appendingPathComponent("Contents/Resources/installation.lock").path,&b)==0,
              a.st_ino == b.st_ino, a.st_dev == b.st_dev, managedApp() else { alert("O aplicativo mudou. Tente novamente."); return }
        do {
            try FileManager.default.trashItem(at: target, resultingItemURL: nil)
            status.stringValue = "O PDF foi movido para o Lixo. Os seus documentos foram preservados."
            refresh()
        } catch { alert(error.localizedDescription) }
    }
}

@main struct NativeInstaller {
    @MainActor static func main() {
        let args = CommandLine.arguments
        if args.count == 3 && args[1] == "--audit-staging" {
            let dest = URL(fileURLWithPath:args[2]).standardizedFileURL
            let env = ProcessInfo.processInfo.environment
            guard env["GITHUB_ACTIONS"] == "true",let raw = env["RUNNER_TEMP"],
                  dest.deletingLastPathComponent().deletingLastPathComponent().resolvingSymlinksInPath().path == URL(fileURLWithPath:raw,isDirectory:true).resolvingSymlinksInPath().path,
                  dest.lastPathComponent == "Aplicativos isolados",
                  dest.deletingLastPathComponent().lastPathComponent.hasPrefix("PDF instalação "),
                  !FileManager.default.fileExists(atPath:dest.path) else { exit(78) }
            do {
                try Payload.install(folder:Bundle.main.bundleURL.deletingLastPathComponent(),parent:dest) { print($0) }
                exit(0)
            } catch { fputs(error.localizedDescription + "\n",stderr);exit(1) }
        }
        let app = NSApplication.shared
        let delegate = Installer()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { app.run() }
    }
}
