// meet-voices: tells the voices of a track apart and describes each stretch of speech with two
// independent speaker-embedding models (WeSpeaker and CAM++). `meet` decides who is who.
//
//   meet-voices --analyze <wav> --models <dir> [--last <seconds>] [--timeout <seconds>]   JSON on stdout
//   meet-voices --download --models <dir>                           fetch the models (the only network use)
//
// All times are seconds from the start of the WAV. Works on a WAV that is still being recorded.
import FluidAudio
import Foundation

let sampleRate = 16_000
let minPiece = 2.0     // shorter stretches say too little about a voice
let maxPiece = 8.0
let clipStep = 2.0     // CAM++ clips are cut to a multiple of this: Core ML prepares (and caches) the model per length
let edge = 0.1         // trimmed off both ends of a turn, where the other voice may still sound

struct Fail: Error, CustomStringConvertible {
    let description: String
    init(_ s: String) { description = s }
}

struct Segment: Encodable { let speaker: String; let start: Double; let end: Double }
struct Piece: Encodable { let speaker: String; let start: Double; let end: Double; let a: [Float]; let b: [Float] }
struct Output: Encodable { let seconds: Double; let segments: [Segment]; let pieces: [Piece] }

/// 16 kHz mono int16 samples of a WAV from `last` seconds before its end, plus the start time of the first.
/// Reads the bytes itself: the recorder only writes the header's sizes when it closes the file.
func readTail(_ path: String, last: Double?) throws -> (samples: [Float], start: Double, total: Double) {
    guard let f = FileHandle(forReadingAtPath: path) else { throw Fail("cannot open \(path)") }
    defer { try? f.close() }
    let size = Int(try f.seekToEnd())
    try f.seek(toOffset: 0)
    let head = [UInt8](try f.read(upToCount: 65_536) ?? Data())
    func u32(_ i: Int) -> Int { (0..<4).reduce(0) { $0 | Int(head[i + $1]) << (8 * $1) } }
    func u16(_ i: Int) -> Int { Int(head[i]) | Int(head[i + 1]) << 8 }
    func tag(_ i: Int) -> String { String(decoding: head[i..<i + 4], as: UTF8.self) }
    guard head.count >= 12, tag(0) == "RIFF", tag(8) == "WAVE" else { throw Fail("not a WAV file") }
    var i = 12, data = -1, declared = 0
    while i + 8 <= head.count {
        let n = u32(i + 4)
        if tag(i) == "fmt " {
            guard i + 24 <= head.count, u16(i + 10) == 1, u32(i + 12) == sampleRate, u16(i + 22) == 16 else {
                throw Fail("expected 16 kHz mono 16-bit PCM")
            }
        }
        if tag(i) == "data" { data = i + 8; declared = n; break }
        i += 8 + n + (n & 1)
    }
    guard data >= 0 else { throw Fail("WAV without a data chunk") }
    let available = max(0, size - data)
    let count = (declared > 0 && declared <= available ? declared : available) / 2
    let skip = last.map { max(0, count - Int($0 * Double(sampleRate))) } ?? 0
    try f.seek(toOffset: UInt64(data + skip * 2))
    let raw = try f.read(upToCount: (count - skip) * 2) ?? Data()
    let samples: [Float] = raw.withUnsafeBytes { p in
        (0..<raw.count / 2).map { Float(Int16(littleEndian: p.loadUnaligned(fromByteOffset: $0 * 2, as: Int16.self))) / 32768 }
    }
    return (samples, Double(skip) / Double(sampleRate), Double(count) / Double(sampleRate))
}

/// Disjoint stretches of `minPiece`...`maxPiece` where only one speaker is active.
func soloPieces(_ segments: [Segment]) -> [Segment] {
    var cuts: [(t: Double, speaker: String, on: Bool)] = []
    for s in segments { cuts.append((s.start, s.speaker, true)); cuts.append((s.end, s.speaker, false)) }
    cuts.sort { $0.t < $1.t }
    var active: [String: Int] = [:], out: [Segment] = [], solo: (String, Double)?
    func close(_ t: Double) {
        guard let (speaker, from) = solo else { return }
        solo = nil
        let a = from + edge, b = t - edge
        guard b - a >= minPiece else { return }
        let n = max(1, Int(((b - a) / maxPiece).rounded(.up)))
        let len = (b - a) / Double(n)
        for k in 0..<n { out.append(Segment(speaker: speaker, start: a + Double(k) * len, end: a + Double(k + 1) * len)) }
    }
    var i = 0
    while i < cuts.count {
        let t = cuts[i].t
        while i < cuts.count, cuts[i].t == t {
            let n = (active[cuts[i].speaker] ?? 0) + (cuts[i].on ? 1 : -1)
            active[cuts[i].speaker] = n > 0 ? n : nil
            i += 1
        }
        let only = active.count == 1 ? active.keys.first : nil
        if solo?.0 != only {
            close(t)
            if let only { solo = (only, t) }
        }
    }
    return out
}

func unit(_ v: [Float]) -> [Float]? {
    let n = v.reduce(0) { $0 + $1 * $1 }.squareRoot()
    return n.isFinite && n > 0 ? v.map { $0 / n } : nil
}

func config() -> OfflineDiarizerConfig {
    var c = OfflineDiarizerConfig.default
    c.segmentation.batchSize = 8 // same result, about 100 MB peak instead of 400
    return c
}

func analyze(_ wav: String, models: URL, last: Double?) async throws -> Output {
    ModelHub.offlineMode = true
    let (samples, start, total) = try readTail(wav, last: last)
    let clock = Date()
    func lap(_ what: String) {
        FileHandle.standardError.write(Data(String(format: "%@ %.1fs\n", what, Date().timeIntervalSince(clock)).utf8))
    }
    let empty = Output(seconds: total, segments: [], pieces: [])
    guard samples.count >= sampleRate * 3, samples.contains(where: { abs($0) > 0.001 }) else { return empty }

    let diarizer = OfflineDiarizerManager(config: config())
    diarizer.initialize(models: try await OfflineDiarizerModels.load(from: models))
    let result: DiarizationResult
    do { result = try await diarizer.process(audio: samples) } catch OfflineDiarizationError.noSpeechDetected { return empty }

    lap("diarized")
    let segments = result.segments.map {
        Segment(speaker: $0.speakerId, start: Double($0.startTimeSeconds), end: Double($0.endTimeSeconds))
    }.sorted { $0.start < $1.start }
    let length = Double(samples.count) / Double(sampleRate)
    let solo = soloPieces(segments).filter { $0.end <= length }
    var pieces: [Piece] = []
    if !solo.isEmpty {
        let a = try await diarizer.embedSpans(audioSource: ArrayAudioSampleSource(samples: samples), spans: solo.map { $0.start..<$0.end })
        lap("embedded a")
        let campp = CampPlusEmbedder(models: try CampPlusModels.load(from: models.appendingPathComponent(Repo.campPlus.folderName)))
        for (s, va) in zip(solo, a) {
            // The middle of the piece, 2, 4, 6 or 8 s long.
            let n = Int(((s.end - s.start) / clipStep + 1e-6).rounded(.down) * clipStep) * sampleRate
            let from = max(0, min(samples.count - n, Int((s.start + s.end) / 2 * Double(sampleRate)) - n / 2))
            let clip = Array(samples[from..<from + n])
            guard let ua = unit(va), let ub = unit(try await campp.embed(audio: clip)) else { continue }
            pieces.append(Piece(speaker: s.speaker, start: s.start + start, end: s.end + start, a: ua, b: ub))
        }
    }
    lap("embedded b")
    return Output(seconds: total,
                  segments: segments.map { Segment(speaker: $0.speaker, start: $0.start + start, end: $0.end + start) },
                  pieces: pieces)
}

func download(_ models: URL) async throws {
    // Pinned like FluidAudio pins the other models: new weights would make saved voices useless.
    ModelRegistry.revisionOverrides = ["FluidInference/campplus-coreml": "f316edbc70d9023a94aaf8965538aba4330dc28e"]
    try FileManager.default.createDirectory(at: models, withIntermediateDirectories: true)
    _ = try await OfflineDiarizerModels.load(from: models)
    try await ModelHub.download(.campPlus, to: models)
    _ = try CampPlusModels.load(from: models.appendingPathComponent(Repo.campPlus.folderName))
}

let args = CommandLine.arguments
func value(_ flag: String) -> String? {
    guard let i = args.firstIndex(of: flag), i + 1 < args.count else { return nil }
    return args[i + 1]
}

// Libraries may print to stdout; keep it for the JSON alone.
let out = dup(STDOUT_FILENO)
dup2(STDERR_FILENO, STDOUT_FILENO)
do {
    guard let dir = value("--models") else { throw Fail("usage: meet-voices --analyze <wav> --models <dir> [--last s] [--timeout s] | --download --models <dir>") }
    let models = URL(fileURLWithPath: dir, isDirectory: true)
    if args.contains("--download") {
        try await download(models)
    } else if let wav = value("--analyze") {
        // Ends the process even if a model hangs and `meet` is no longer there to stop it.
        if let limit = value("--timeout").flatMap(UInt32.init) { alarm(limit) }
        let last = value("--last").flatMap(Double.init)
        let json = try JSONEncoder().encode(try await analyze(wav, models: models, last: last))
        try FileHandle(fileDescriptor: out).write(contentsOf: json + Data("\n".utf8))
    } else {
        throw Fail("nothing to do: pass --analyze or --download")
    }
} catch {
    FileHandle.standardError.write(Data("meet-voices: \(error)\n".utf8))
    exit(1)
}
