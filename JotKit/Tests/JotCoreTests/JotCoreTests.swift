import Foundation
import Testing
@testable import JotCore
@testable import JotInbox

@Test func clockFormats() {
    #expect(Read.clock(0) == "0:00")
    #expect(Read.clock(9.7) == "0:09")
    #expect(Read.clock(245) == "4:05")
    #expect(Read.clock(3767) == "1:02:47")
}

@Test func genericTitlesFallBackToTranscript() {
    #expect(Fetcher.title(raw: "Video by jot.demo") == nil)
    #expect(Fetcher.title(raw: "How Apple designs type") == "How Apple designs type")
    let segs: [Read.Segment] = [.init(start: 0, end: 2, text: "Felt texture, fluted glass, thermal gradients, water ripples, speckled graphite,")]
    #expect(Read.title(fromOpening: segs) == "Felt texture, fluted glass, thermal gradients, water ripples…")
    #expect(Read.title(fromOpening: [.init(start: 0, end: 4, text: "Restraint is what makes a layout look designed! Try it on your very next screen.")]) == "Restraint is what makes a layout look designed!")
    #expect(Read.title(fromOpening: []) == nil)
}

@Test func classifiesLoginWalls() {
    let e = Fetcher.classify(stderr: "ERROR: [Instagram] DfX: Requested content is not available, rate-limit reached or login required. Use --cookies", site: "Instagram")
    #expect(e == .needsLogin(site: "Instagram"))
    #expect(e.errorDescription == "Instagram wanted a login for this one. Share the video instead.")
}

@Test func markdownHasHeaderAndTimestamps() {
    let r = Read(id: "x", kind: .link, source: "https://www.instagram.com/reel/JOTDEMO1/", site: "Instagram",
                 title: "22 Backgrounds", creator: nil, handle: "@jot.demo", caption: nil, duration: 26,
                 posted: nil, created: .now, language: "en", engine: "whisper.cpp", model: "ggml-small", audioFile: nil,
                 segments: [.init(start: 0, end: 3, text: "Felt texture,"), .init(start: 3.2, end: 5, text: "fluted glass.")])
    #expect(r.markdown() == "# 22 Backgrounds\n\n@jot.demo · Instagram · 0:26 · https://www.instagram.com/reel/JOTDEMO1/\n\n[0:00] Felt texture,\n[0:03] fluted glass.\n")
    #expect(r.markdown(timestamps: false).hasSuffix("Felt texture, fluted glass.\n"))
    #expect(r.wordCount == 4)
}

@Test func speakersAreNamedAndGroupedForClaude() throws {
    var r = Read(id: "x", kind: .file, source: "Studio chat.m4a", site: nil, title: "Studio chat", creator: nil, handle: nil,
                 caption: nil, duration: 12, posted: nil, created: .now, language: "en", engine: "faster-whisper",
                 model: "faster-whisper-small", audioFile: nil,
                 segments: [.init(start: 0, end: 3, text: "How did the week go?", speaker: 0),
                            .init(start: 4, end: 6, text: "Honestly it was chaos.", speaker: 1),
                            .init(start: 6, end: 9, text: "The power kept tripping.", speaker: 1),
                            .init(start: 9, end: 11, text: "That sounds rough.", speaker: 0)])
    #expect(r.speakerCount == 2)
    #expect(r.startsTurn(0) && r.startsTurn(1) && !r.startsTurn(2) && r.startsTurn(3))
    #expect(r.speakerName(1) == "Speaker 2")
    r.name(speaker: 1, " Sam ")
    #expect(r.speakerName(1) == "Sam" && r.speakerNames == ["", "Sam"])
    #expect(r.markdown(timestamps: false).hasSuffix(
        "**Speaker 1:**\nHow did the week go?\n\n**Sam:**\nHonestly it was chaos. The power kept tripping.\n\n**Speaker 1:**\nThat sounds rough.\n"))
    #expect(r.markdown().contains("**Sam:**\n[0:04] Honestly it was chaos.\n[0:06] The power kept tripping.\n"))
    r.name(speaker: 1, "")
    #expect(r.speakerNames == nil)
    // Older Reads with no speakers still decode, and new ones round-trip.
    let back = try Read.decoder.decode(Read.self, from: Read.encoder.encode(r))
    #expect(back.segments[1].speaker == 1)
}

@Test func voicesAreRememberedThreeAtATimeAndForgotten() {
    let before = CloudShared.voices
    defer { CloudShared.voices = before }  // the book lives in the real App Group defaults
    CloudShared.voices = []
    for i in 0..<5 { CloudShared.remember(" Sam\n", print: "p\(i)") }
    CloudShared.remember("Kez", print: "k0")
    #expect(CloudShared.voices.filter { $0.name == "Sam" }.map(\.print) == ["p2", "p3", "p4"])
    #expect(CloudShared.rememberedNames == ["Kez", "Sam"])
    #expect(CloudShared.voicesInput.split(separator: "\n").first == "Sam\tp2")
    CloudShared.forget("sam")
    #expect(CloudShared.voices.map(\.name) == ["Kez"])

    var r = Read(id: "x", kind: .file, source: "a.m4a", site: nil, title: "", creator: nil, handle: nil, caption: nil,
                 duration: 1, posted: nil, created: .now, language: "en", engine: "e", model: "m", audioFile: nil, segments: [])
    r.voicePrints = ["abc", ""]
    #expect(r.voicePrint(0) == "abc" && r.voicePrint(1) == nil && r.voicePrint(2) == nil)
}
