import Cocoa
import UniformTypeIdentifiers

final class DropView: NSView {
    var accept: (([URL]) -> Void)?
    override init(frame: NSRect) {
        super.init(frame: frame)
        registerForDraggedTypes([.fileURL])
        wantsLayer = true
        layer?.backgroundColor = NSColor.controlBackgroundColor.cgColor
        layer?.cornerRadius = 12
        layer?.borderWidth = 2
        layer?.borderColor = NSColor.systemTeal.withAlphaComponent(0.5).cgColor
    }
    required init?(coder: NSCoder) { fatalError() }
    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation { .copy }
    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        let urls = sender.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly:true]) as? [URL] ?? []
        accept?(urls)
        return !urls.isEmpty
    }
}

final class App: NSObject, NSApplicationDelegate {
    var window: NSWindow!
    var files: [URL] = []
    var outputs: [URL] = []
    var busy = false
    var chat: ModelChat?
    var chatButton = NSButton()
    var log = NSTextView()
    var listing = NSTextView()
    var status = NSTextField(labelWithString: "Choose files or drop them into the box above.")
    var addButton = NSButton()
    var clearButton = NSButton()
    var convertButton = NSButton()
    var folderButton = NSButton()
    var openButton = NSButton()
    var nozzle = NSPopUpButton()
    var keepPlates = NSButton(checkboxWithTitle: "Keep original plate layout", target: nil, action: nil)
    var primeTower = NSButton(checkboxWithTitle: "Use prime tower", target: nil, action: nil)
    var progress = NSProgressIndicator()
    var project: URL {
        Bundle.main.resourceURL!
    }
    func label(_ text: String, _ size: CGFloat, _ bold: Bool = false) -> NSTextField {
        let v = NSTextField(labelWithString:text)
        v.font = bold ? .systemFont(ofSize:size, weight:.semibold) : .systemFont(ofSize:size)
        return v
    }
    func button(_ title: String, _ action: Selector) -> NSButton {
        let b = NSButton(title:title, target:self, action:action)
        b.bezelStyle = .rounded
        return b
    }
    func place(_ v: NSView, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, in parent: NSView) {
        v.frame = NSRect(x:x,y:y,width:w,height:h)
        parent.addSubview(v)
    }
    func textArea(_ text: NSTextView, _ frame: NSRect, _ parent: NSView) {
        let scroll = NSScrollView(frame:frame)
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        text.isEditable = false
        text.isSelectable = true
        text.font = .systemFont(ofSize:12)
        text.textContainerInset = NSSize(width:10,height:8)
        text.autoresizingMask = [.width]
        text.isVerticallyResizable = true
        text.textContainer?.widthTracksTextView = true
        text.frame = NSRect(x:0,y:0,width:frame.width,height:frame.height)
        scroll.documentView = text
        parent.addSubview(scroll)
    }
    func applicationDidFinishLaunching(_ notification: Notification) {
        guard window == nil else { return }
        let menu = NSMenu()
        let appMenu = NSMenuItem()
        let submenu = NSMenu()
        submenu.addItem(withTitle:"Quit Bambu2FF", action:#selector(NSApplication.terminate(_:)), keyEquivalent:"q")
        appMenu.submenu = submenu; menu.addItem(appMenu)
        NSApp.mainMenu = menu
        window = NSWindow(contentRect:NSRect(x:0,y:0,width:740,height:720), styleMask:[.titled,.closable,.miniaturizable], backing:.buffered, defer:false)
        window.title = "Bambu2FF — Convert for Flashforge"
        window.isReleasedWhenClosed = false
        let content = window.contentView!
        place(label("Bambu → Flashforge",26,true),24,660,680,36,in:content)
        place(label("Convert Bambu 3MF projects for your Creator 5 Pro.",14),24,632,690,24,in:content)
        let drop = DropView(frame:NSRect(x:24,y:500,width:692,height:116))
        drop.accept = { [weak self] urls in self?.add(urls) }
        content.addSubview(drop)
        place(label("Drop .3mf files here",20,true),24,65,610,30,in:drop)
        place(label("Or use Choose files to select one or several projects.",13),24,37,610,24,in:drop)
        addButton = button("Choose files…",#selector(chooseFiles))
        clearButton = button("Clear list",#selector(clearFiles))
        place(addButton,24,453,140,34,in:content)
        place(clearButton,173,453,110,34,in:content)
        chatButton = button("AI model chat…",#selector(openChat))
        place(chatButton,300,453,170,34,in:content)
        textArea(listing,NSRect(x:24,y:341,width:692,height:104),content)
        place(label("Nozzle",13,true),24,299,55,24,in:content)
        nozzle.addItems(withTitles:["0.25 mm","0.4 mm","0.6 mm","0.8 mm"])
        nozzle.selectItem(at:1)
        place(nozzle,83,296,118,30,in:content)
        place(keepPlates,229,297,280,28,in:content)
        primeTower.state = .on
        place(primeTower,524,297,188,28,in:content)
        place(label("New files are saved beside the originals. Existing files are never replaced.",12),24,264,692,24,in:content)
        convertButton = button("Convert files",#selector(convert))
        convertButton.keyEquivalent = "\r"
        place(convertButton,24,216,148,36,in:content)
        progress.style = .spinning
        progress.isDisplayedWhenStopped = false
        place(progress,188,222,22,22,in:content)
        place(status,222,213,488,42,in:content)
        status.maximumNumberOfLines = 2
        textArea(log,NSRect(x:24,y:70,width:692,height:132),content)
        folderButton = button("Show results in Finder",#selector(showResults))
        openButton = button("Open in Flash Studio",#selector(openResults))
        place(folderButton,24,20,190,34,in:content)
        place(openButton,223,20,190,34,in:content)
        log.string = "Ready. Choose a file to get started.\nAfter conversion, preview and slice the result in Flash Studio."
        update()
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps:true)
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication) -> Bool { true }
    func application(_ sender: NSApplication, openFiles filenames:[String]) {
        if window == nil { applicationDidFinishLaunching(Notification(name:Notification.Name("launch"))) }
        add(filenames.map { URL(fileURLWithPath:$0) })
        sender.reply(toOpenOrPrint:.success)
    }
    func update() {
        listing.string = files.isEmpty ? "No files selected." : files.map { $0.lastPathComponent + "\n" + $0.deletingLastPathComponent().path }.joined(separator:"\n\n")
        chatButton.isEnabled = !busy && files.count == 1
        convertButton.isEnabled = !busy && !files.isEmpty
        addButton.isEnabled = !busy
        clearButton.isEnabled = !busy && !files.isEmpty
        nozzle.isEnabled = !busy
        keepPlates.isEnabled = !busy
        primeTower.isEnabled = !busy
        folderButton.isEnabled = !busy && !outputs.isEmpty
        openButton.isEnabled = !busy && !outputs.isEmpty
    }
    func add(_ urls:[URL]) {
        guard !busy else { return }
        var rejected = 0
        for url in urls {
            var directory: ObjCBool = false
            if url.pathExtension.lowercased() == "3mf" && FileManager.default.fileExists(atPath:url.path,isDirectory:&directory) && !directory.boolValue {
                if !files.contains(url) { files.append(url) }
            } else { rejected += 1 }
        }
        status.stringValue = "\(files.count) file(s) selected." + (rejected > 0 ? " Only .3mf files are accepted." : "")
        update()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps:true)
    }
    @objc func chooseFiles() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [UTType(filenameExtension: "3mf") ?? .data]
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        if panel.runModal() == .OK { add(panel.urls) }
    }
    @objc func clearFiles() { files = []; outputs = []; log.string = "Ready. Choose a file to get started."; status.stringValue = "Choose files or drop them into the box above."; update() }
    func appendLog(_ text:String) {
        log.string += text + "\n"
        log.scrollToEndOfDocument(nil)
    }
    static func destination(_ source:URL) -> URL {
        let base = source.deletingPathExtension().lastPathComponent + "_FF_Creator5Pro"
        let parent = source.deletingLastPathComponent()
        var output = parent.appendingPathComponent(base + ".3mf")
        var n = 2
        while FileManager.default.fileExists(atPath:output.path) {
            output = parent.appendingPathComponent(base + "_\(n).3mf"); n += 1
        }
        return output
    }
    @objc func convert() {
        guard !busy && !files.isEmpty else { return }
        let input = files
        let root = project
        let size = ["0.25","0.4","0.6","0.8"][nozzle.indexOfSelectedItem]
        let preserve = keepPlates.state == .on
        let towerOption = primeTower.state == .on ? "--keep-prime-tower" : "--no-prime-tower"
        busy = true; outputs = []; log.string = ""; update(); progress.startAnimation(nil)
        status.stringValue = "Converting…"
        DispatchQueue.global(qos:.userInitiated).async {
            var completed:[URL] = []
            var failures = 0
            for (index, source) in input.enumerated() {
                DispatchQueue.main.async {
                    self.status.stringValue = "Converting \(index+1) of \(input.count)…"
                    self.appendLog("Converting: " + source.lastPathComponent)
                }
                let output = App.destination(source)
                let process = Process()
                process.executableURL = URL(fileURLWithPath:"/usr/bin/python3")
                process.currentDirectoryURL = root
                process.arguments = [root.appendingPathComponent("bambu2ff.py").path,source.path,"-o",output.path,"-p","Flashforge Creator 5 Pro \(size) nozzle"] + [towerOption] + (preserve ? ["--keep-plates"] : [])
                let pipe = Pipe(); process.standardOutput = pipe; process.standardError = pipe
                do {
                    try process.run()
                    let data = pipe.fileHandleForReading.readDataToEndOfFile()
                    process.waitUntilExit()
                    let details = String(data:data,encoding:.utf8) ?? ""
                    if process.terminationStatus == 0 {
                        completed.append(output)
                        DispatchQueue.main.async { self.appendLog("Saved: " + output.lastPathComponent + "\n" + details) }
                    } else {
                        failures += 1
                        DispatchQueue.main.async { self.appendLog("Could not convert " + source.lastPathComponent + ":\n" + details) }
                    }
                } catch {
                    failures += 1
                    DispatchQueue.main.async { self.appendLog("Could not start converter: " + error.localizedDescription) }
                }
            }
            let finalOutputs = completed
            let finalFailures = failures
            DispatchQueue.main.async {
                self.outputs = finalOutputs; self.busy = false; self.progress.stopAnimation(nil)
                self.status.stringValue = "\(finalOutputs.count) converted" + (finalFailures > 0 ? "; \(finalFailures) failed — see details below." : ". Ready to open in Flash Studio.")
                self.update()
            }
        }
    }
    @objc func openChat() {
        guard !busy,files.count == 1 else {return}
        let size=["0.25","0.4","0.6","0.8"][nozzle.indexOfSelectedItem]
        chat=ModelChat(root:project,source:files[0],nozzle:size) { [weak self] output in
            guard let self=self else{return}
            self.outputs=[output];self.files=[output]
            self.status.stringValue="AI edits saved. Ready to preview and slice."
            self.appendLog("AI-edited result: "+output.path);self.update()
        }
        chat?.show(parent:window)
    }
    @objc func showResults() { NSWorkspace.shared.activateFileViewerSelecting(outputs) }
    @objc func openResults() {
        guard let app = NSWorkspace.shared.urlForApplication(withBundleIdentifier:"com.flashforge.FlashStudio") ?? (FileManager.default.fileExists(atPath:"/Applications/Flash Studio.app") ? URL(fileURLWithPath:"/Applications/Flash Studio.app") : nil) else {
            status.stringValue = "Flash Studio was not found in Applications."; return
        }
        NSWorkspace.shared.open(outputs,withApplicationAt:app,configuration:NSWorkspace.OpenConfiguration()) { _,error in
            if let error = error { DispatchQueue.main.async { self.status.stringValue = error.localizedDescription } }
        }
    }
}
let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = App()
app.delegate = delegate
app.run()
