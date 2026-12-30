// Menu bar app: starts the TV Remote server, opens the dashboard, and stops the server on quit.
import AppKit
import ServiceManagement

let home = URL(string: "http://127.0.0.1:8765/")!

final class App: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    let login = NSMenuItem(title: "Open at Login", action: #selector(toggleLogin), keyEquivalent: "")
    var server: Process?
    var pipe: Pipe?
    var quitting = false
    var restarts = 0

    func applicationDidFinishLaunching(_ n: Notification) {
        item.button?.image = NSImage(systemSymbolName: "tv", accessibilityDescription: "TV Remote")
        let menu = NSMenu()
        menu.delegate = self
        menu.addItem(withTitle: "Open TV Remote", action: #selector(open), keyEquivalent: "o")
        menu.addItem(withTitle: "Play a Video or Song…", action: #selector(choose), keyEquivalent: "")
        menu.addItem(withTitle: "Stop Playing", action: #selector(stop), keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(login)
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit TV Remote", action: #selector(quit), keyEquivalent: "q")
        for i in menu.items { i.target = self }
        item.menu = menu
        if CommandLine.arguments.contains("--open-at-login") { try? SMAppService.mainApp.register() }
        start()
    }

    func menuWillOpen(_ menu: NSMenu) { login.state = SMAppService.mainApp.status == .enabled ? .on : .off }

    /// Double-clicking the app again opens the dashboard.
    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows: Bool) -> Bool { open(); return false }

    func start() {
        let res = Bundle.main.resourceURL!
        let places = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/Library/Developer/CommandLineTools/usr/bin/python3"]
        guard let python = places.first(where: FileManager.default.isExecutableFile) else {
            return fail("Python 3 is missing", "Install it with Homebrew: brew install python ffmpeg")
        }
        let p = Process(), input = Pipe()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-B", res.appendingPathComponent("server.py").path]
        var env = ProcessInfo.processInfo.environment
        env["TV_APP"] = "1"
        env["PYTHONPATH"] = res.appendingPathComponent("lib").path
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        p.environment = env
        p.standardInput = input  // the server stops when this pipe closes
        let logs = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/TV Remote.log")
        FileManager.default.createFile(atPath: logs.path, contents: nil)
        if let h = try? FileHandle(forWritingTo: logs) { p.standardOutput = h; p.standardError = h }
        let began = Date()
        p.terminationHandler = { _ in
            DispatchQueue.main.async {
                if self.quitting { return }
                self.restarts = Date().timeIntervalSince(began) > 60 ? 1 : self.restarts + 1
                if self.restarts > 3 {
                    self.fail("The TV Remote server stopped", "Another copy may already be running. Details are in ~/Library/Logs/TV Remote.log")
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 2) { self.start() }
                }
            }
        }
        do { try p.run(); server = p; pipe = input } catch { fail("Could not start the server", error.localizedDescription) }
    }

    func fail(_ title: String, _ text: String) {
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        NSApp.activate(ignoringOtherApps: true)
        a.runModal()
    }

    func post(_ path: String, _ body: String) {
        var r = URLRequest(url: home.appendingPathComponent("api/" + path), timeoutInterval: 600)
        r.httpMethod = "POST"
        r.setValue("1", forHTTPHeaderField: "X-TV")
        r.httpBody = Data(body.utf8)
        URLSession.shared.dataTask(with: r).resume()
    }

    @objc func open() { NSWorkspace.shared.open(home) }
    @objc func choose() { post("choose", "{}") }
    @objc func stop() { post("media", "{\"cmd\":\"stop\"}") }
    @objc func quit() { NSApp.terminate(nil) }
    @objc func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled { try SMAppService.mainApp.unregister() } else { try SMAppService.mainApp.register() }
        } catch { fail("Could not change Open at Login", error.localizedDescription) }
    }

    func applicationWillTerminate(_ n: Notification) {
        quitting = true
        try? pipe?.fileHandleForWriting.close()
        server?.waitUntilExit()
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
