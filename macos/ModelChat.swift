import Cocoa

final class ModelChat: NSObject {
    let root: URL
    let source: URL
    let nozzle: String
    let onOutput: (URL) -> Void
    var panel: NSWindow!
    var transcript = NSTextView()
    var input = NSTextField()
    var send = NSButton()
    var applyButton = NSButton()
    var done = NSButton()
    var status = NSTextField(labelWithString: "")
    var messages: [[String:String]] = []
    var proposal: [String:Any]?
    var busy = false
    init(root: URL, source: URL, nozzle: String, onOutput: @escaping (URL)->Void) {
        self.root=root; self.source=source; self.nozzle=nozzle; self.onOutput=onOutput
        super.init()
    }
    func show(parent:NSWindow) {
        panel=NSWindow(contentRect:NSRect(x:0,y:0,width:720,height:580),styleMask:[.titled],backing:.buffered,defer:false)
        panel.title="AI model chat"
        let content=panel.contentView!
        func place(_ v:NSView,_ x:CGFloat,_ y:CGFloat,_ w:CGFloat,_ h:CGFloat) { v.frame=NSRect(x:x,y:y,width:w,height:h);content.addSubview(v) }
        let title=NSTextField(labelWithString:source.lastPathComponent)
        title.font = .systemFont(ofSize:16,weight:.semibold);title.lineBreakMode = .byTruncatingMiddle
        place(title,20,535,680,26)
        let privacy=NSTextField(wrappingLabelWithString:"Uses your Codex sign-in. Your messages and a summary of this model’s parts are sent to OpenAI when you press Send.")
        privacy.font = .systemFont(ofSize:12);place(privacy,20,488,680,40)
        let scroll=NSScrollView(frame:NSRect(x:20,y:170,width:680,height:305));scroll.hasVerticalScroller=true;scroll.borderType = .bezelBorder
        transcript.isEditable=false;transcript.isSelectable=true;transcript.font = .systemFont(ofSize:13)
        transcript.textContainerInset=NSSize(width:12,height:12);transcript.isVerticallyResizable=true
        transcript.autoresizingMask=[.width];transcript.textContainer?.widthTracksTextView=true
        transcript.frame=NSRect(x:0,y:0,width:680,height:305);scroll.documentView=transcript;content.addSubview(scroll)
        transcript.string="Ask about unfamiliar parts, request colors, or ask to integrate the pumpkin’s pupils.\n\nThe AI can explain any supported 3MF inventory. Available edits: solid part colors and pupil integration for the recognized pumpkin model. Other geometry edits are not available yet.\n\nChanges are saved to a new file after you review and apply them."
        input.placeholderString="Example: Make the body orange, eyes white and pupils black."
        input.target=self;input.action=#selector(sendMessage)
        place(input,20,119,585,34)
        send=NSButton(title:"Send",target:self,action:#selector(sendMessage));send.bezelStyle = .rounded
        place(send,615,119,85,34)
        place(status,20,77,680,30)
        applyButton=NSButton(title:"Apply proposed edits",target:self,action:#selector(applyEdits));applyButton.bezelStyle = .rounded;applyButton.isEnabled=false
        place(applyButton,20,24,190,34)
        done=NSButton(title:"Done",target:self,action:#selector(close));done.bezelStyle = .rounded;place(done,610,24,90,34)
        parent.beginSheet(panel);panel.makeFirstResponder(input)
    }
    func append(_ value:String) { transcript.string += "\n\n"+value;transcript.scrollToEndOfDocument(nil) }
    func setBusy(_ value:Bool,_ message:String) {
        busy=value;input.isEnabled = !value;send.isEnabled = !value;done.isEnabled = !value
        applyButton.isEnabled = !value && !((proposal?["actions"] as? [[String:Any]]) ?? []).isEmpty
        status.stringValue=message
    }
    func run(_ mode:String,_ payload:[String:Any],output:URL?=nil,completion:@escaping(Result<[String:Any],Error>)->Void) {
        DispatchQueue.global(qos:.userInitiated).async {
            do {
                let process=Process();process.executableURL=URL(fileURLWithPath:"/usr/bin/python3");process.currentDirectoryURL=self.root
                process.arguments=[self.root.appendingPathComponent("ai_chat.py").path,mode,self.source.path,"--nozzle",self.nozzle]
                if let output=output { process.arguments! += ["--output",output.path] }
                let stdin=Pipe(),stdout=Pipe()
                process.standardInput=stdin;process.standardOutput=stdout
                // Keep converter diagnostics out of the JSON response and out of the UI.
                process.standardError=FileHandle.nullDevice
                try process.run()
                try stdin.fileHandleForWriting.write(contentsOf:JSONSerialization.data(withJSONObject:payload))
                try stdin.fileHandleForWriting.close()
                let data=stdout.fileHandleForReading.readDataToEndOfFile();process.waitUntilExit()
                guard let reply=try JSONSerialization.jsonObject(with:data) as? [String:Any] else { throw self.error("Invalid AI response.") }
                if let message=reply["error"] as? String { throw self.error(message) }
                guard process.terminationStatus==0 else { throw self.error("The request failed. Please retry.") }
                DispatchQueue.main.async { completion(.success(reply)) }
            } catch { DispatchQueue.main.async { completion(.failure(error)) } }
        }
    }
    func error(_ message:String)->NSError { NSError(domain:"Bambu2FF",code:1,userInfo:[NSLocalizedDescriptionKey:message]) }
    @objc func sendMessage() {
        let text=input.stringValue.trimmingCharacters(in:.whitespacesAndNewlines)
        guard !busy && !text.isEmpty else {return}
        proposal=nil;messages.append(["role":"user","content":text]);append("You: "+text);input.stringValue=""
        setBusy(true,"Thinking…")
        run("ask",["messages":messages]) { result in
            switch result {
            case .success(let reply):
                let text=reply["reply"] as? String ?? "No response."
                self.messages.append(["role":"assistant","content":text]);self.append("AI: "+text)
                self.proposal=reply;self.setBusy(false,"Review the response before applying any edits.")
            case .failure(let error):self.append("Could not respond: "+error.localizedDescription);self.setBusy(false,"Request failed. You can retry.")
            }
        }
    }
    @objc func applyEdits() {
        guard !busy,let proposal=proposal else{return}
        var output=source.deletingLastPathComponent().appendingPathComponent(source.deletingPathExtension().lastPathComponent+"_AIedited.3mf")
        var n=2
        while FileManager.default.fileExists(atPath:output.path) {
            output=source.deletingLastPathComponent().appendingPathComponent(source.deletingPathExtension().lastPathComponent+"_AIedited_\(n).3mf");n += 1
        }
        setBusy(true,"Applying edits and converting…")
        run("apply",proposal,output:output) { result in
            switch result {
            case .success(let response):
                self.proposal=nil
                let url=URL(fileURLWithPath:response["output"] as? String ?? output.path)
                self.append("Saved: "+url.lastPathComponent+"\nOpen the result in Flash Studio and re-slice to check colors and geometry.")
                self.onOutput(url);self.setBusy(false,"Saved a new file. Original unchanged.")
                // Subsequent changes need a fresh model context, not the original inventory.
                self.send.isEnabled=false;self.input.isEnabled=false
                self.append("To continue editing this result, click Done and open AI model chat again.")
            case .failure(let error):self.append("Could not apply edits: "+error.localizedDescription);self.setBusy(false,"No successful output. Review the error above.")
            }
        }
    }
    @objc func close() {guard !busy else{return};panel.sheetParent?.endSheet(panel)}
}
