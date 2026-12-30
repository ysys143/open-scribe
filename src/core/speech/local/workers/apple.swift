// Apple Speech (SpeechAnalyzer) helper.
//   apple-speech install <language>        download the system model for a language
//   apple-speech transcribe request.json   write {text, words, language} to request.output
import AVFoundation
import Foundation
import Speech

struct Failure: Error { let message: String }

func locale(for language: String) async throws -> Locale {
    let supported = await SpeechTranscriber.supportedLocales
    let matches = supported.filter { $0.language.languageCode?.identifier == language }
    let preferred = ["en_US", "ko_KR", "es_ES", "fr_FR", "de_DE", "pt_BR", "zh_CN"]
    if let match = matches.first(where: { preferred.contains($0.identifier) })
        ?? matches.sorted(by: { $0.identifier < $1.identifier }).first {
        return match
    }
    let codes = Set(supported.compactMap { $0.language.languageCode?.identifier }).sorted()
    throw Failure(message: "local/apple-speech does not support language \(language); supported on this Mac: "
        + codes.joined(separator: " "))
}

func transcriber(_ locale: Locale) -> SpeechTranscriber {
    SpeechTranscriber(locale: locale, transcriptionOptions: [], reportingOptions: [],
                      attributeOptions: [.audioTimeRange])
}

func install(_ language: String) async throws {
    guard SpeechTranscriber.isAvailable else { throw Failure(message: "SpeechTranscriber is not available on this Mac") }
    let chosen = try await locale(for: language)
    let module = transcriber(chosen)
    if let request = try await AssetInventory.assetInstallationRequest(supporting: [module]) {
        print("Downloading the system speech model for \(chosen.identifier)")
        try await request.downloadAndInstall()
    }
    print("Apple Speech is ready for \(chosen.identifier)")
}

func transcribe(_ path: String) async throws {
    let data = try Data(contentsOf: URL(fileURLWithPath: path))
    guard let request = try JSONSerialization.jsonObject(with: data) as? [String: Any],
          let audio = request["audio"] as? String, let output = request["output"] as? String,
          let language = request["language"] as? String
    else { throw Failure(message: "invalid request") }
    let chosen = try await locale(for: language)
    let installed = await SpeechTranscriber.installedLocales
    guard installed.contains(where: { $0.identifier == chosen.identifier }) else {
        throw Failure(message: "The system speech model for \(language) is not installed. "
            + "Run: scr local setup apple-speech --language \(language)")
    }
    let started = Date()
    let module = transcriber(chosen)
    let analyzer = SpeechAnalyzer(modules: [module])
    let collector = Task { () -> (String, [[String: Any]]) in
        var text = ""
        var words: [[String: Any]] = []
        for try await result in module.results {
            for run in result.text.runs {
                let piece = String(result.text[run.range].characters)
                text += piece
                let word = piece.trimmingCharacters(in: .whitespacesAndNewlines)
                if word.isEmpty { continue }
                if let range = run.audioTimeRange {
                    words.append(["word": word, "start": range.start.seconds, "end": range.end.seconds])
                } else if let last = words.indices.last {
                    // Untimed punctuation belongs to the word before it.
                    let spacing = piece.hasPrefix(" ") ? " " : ""
                    words[last]["word"] = (words[last]["word"] as! String) + spacing + word
                }
            }
        }
        return (text, words)
    }
    let file = try AVAudioFile(forReading: URL(fileURLWithPath: audio))
    if let last = try await analyzer.analyzeSequence(from: file) {
        try await analyzer.finalizeAndFinish(through: last)
    } else {
        await analyzer.cancelAndFinishNow()
    }
    let (text, words) = try await collector.value
    let answer: [String: Any] = ["text": text, "words": words, "language": language, "locale": chosen.identifier,
                                 "seconds": Date().timeIntervalSince(started)]
    try JSONSerialization.data(withJSONObject: answer).write(to: URL(fileURLWithPath: output))
}

@main
struct AppleSpeech {
    static func main() async {
        let arguments = CommandLine.arguments
        do {
            if arguments.count == 3 && arguments[1] == "install" {
                try await install(arguments[2])
            } else if arguments.count == 3 && arguments[1] == "transcribe" {
                try await transcribe(arguments[2])
            } else {
                throw Failure(message: "usage: apple-speech install <language> | transcribe <request.json>")
            }
        } catch let failure as Failure {
            FileHandle.standardError.write(Data((failure.message + "\n").utf8))
            exit(1)
        } catch {
            FileHandle.standardError.write(Data(("Apple Speech: \(error)\n").utf8))
            exit(1)
        }
    }
}
