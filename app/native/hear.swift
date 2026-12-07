// hear: turn an audio file into text with the Mac's own on-device speech engine.
//
//   hear <audio-file> [locale]     prints the text; exit 1 and a message on stderr on failure
//
// macOS 26+: SpeechAnalyzer + SpeechTranscriber (on-device; macOS downloads the language model
// once). Older macOS: SFSpeechRecognizer with on-device recognition required. Audio never
// leaves the Mac. Bench builds this file with `swiftc` into .bench/bin/hear on first use.

import AVFoundation
import Foundation
import Speech

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

@available(macOS 26.0, *)
func run(_ module: some SpeechModule, _ results: @escaping @Sendable () async throws -> String, _ url: URL) async throws -> String? {
    if let install = try await AssetInventory.assetInstallationRequest(supporting: [module]) {
        do { try await install.downloadAndInstall() } catch { return nil }  // once per language
    }
    let file = try AVAudioFile(forReading: url)
    let collect = Task { try await results() }
    _ = try await SpeechAnalyzer(inputAudioFile: file, modules: [module], finishAfterFile: true)
    return try await collect.value
}

@available(macOS 26.0, *)
func analyze(_ url: URL, _ wanted: Locale) async throws -> String? {
    // The transcriber is the newest model; dictation covers more languages.
    if let locale = await SpeechTranscriber.supportedLocale(equivalentTo: wanted) {
        let t = SpeechTranscriber(locale: locale, preset: .transcription)
        let text = try await run(t, {
            var text = ""
            for try await r in t.results { text += String(r.text.characters) }
            return text
        }, url)
        if let text { return text }
    }
    if let locale = await DictationTranscriber.supportedLocale(equivalentTo: wanted) {
        let d = DictationTranscriber(locale: locale, preset: .longDictation)
        let text = try await run(d, {
            var text = ""
            for try await r in d.results { text += String(r.text.characters) }
            return text
        }, url)
        if let text { return text }
    }
    return nil
}

func recognize(_ url: URL, _ wanted: Locale) async throws -> String {
    let status = await withCheckedContinuation { done in
        SFSpeechRecognizer.requestAuthorization { done.resume(returning: $0) }
    }
    guard status == .authorized else { fail("speech recognition is not allowed for Bench") }
    guard let recognizer = SFSpeechRecognizer(locale: wanted), recognizer.supportsOnDeviceRecognition
    else { fail("no on-device speech model for \(wanted.identifier)") }
    let request = SFSpeechURLRecognitionRequest(url: url)
    request.requiresOnDeviceRecognition = true
    request.addsPunctuation = true
    return try await withCheckedThrowingContinuation { done in
        recognizer.recognitionTask(with: request) { result, error in
            if let error { done.resume(throwing: error); return }
            if let result, result.isFinal { done.resume(returning: result.bestTranscription.formattedString) }
        }
    }
}

let args = CommandLine.arguments
guard args.count >= 2 else { fail("usage: hear <audio-file> [locale]") }
let url = URL(fileURLWithPath: args[1])
let locale = args.count > 2 && !args[2].isEmpty ? Locale(identifier: args[2]) : Locale.current
do {
    let text: String
    if #available(macOS 26.0, *), let found = try await analyze(url, locale) {
        text = found
    } else {
        text = try await recognize(url, locale)
    }
    print(text.trimmingCharacters(in: .whitespacesAndNewlines))
} catch {
    fail("\(error.localizedDescription)")
}
