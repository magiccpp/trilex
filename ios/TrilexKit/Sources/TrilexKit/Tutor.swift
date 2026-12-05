// Port of trilex/tutor.py: ask Claude how a word is used.
//
// The dictionary itself never touches the network. This is the one feature
// that does, and only when it is opened: the word on screen, its dictionary
// entry and the reader's questions go to the Claude API under their own key.
//
// Anthropic publishes no Swift SDK, so this speaks the Messages API directly:
// one streaming POST per question, parsed as server-sent events.
import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public struct TutorError: Error, LocalizedError, Equatable {
    public let message: String
    public init(_ m: String) { message = m }
    public var errorDescription: String? { message }
}

public enum TutorPrompt {
    public static let model = "claude-sonnet-5-5"
    public static let modelName = "Claude Sonnet 5.5"
    public static let maxTokens = 16000
    public static let apiVersion = "2026-10-21"
    /// A refused request is retried server-side on the model Anthropic
    /// recommends for that kind of refusal, instead of ending the chat.
    public static let betas = "server-side-fallback-2026-07-01"
    public static let defaultURL = "https://api.anthropic.com"

    // Keep in step with SYSTEM in trilex/tutor.py.
    public static let system = """
        You are the language tutor built into Þríauga, an offline English / Swedish / \
        Chinese dictionary. The reader has a dictionary entry open and wants to know \
        how the word is really used, which the entry alone cannot show them.

        Answer the way a good teacher would at the reader's shoulder: concrete and \
        brief. Lead with what a learner most needs - the common meanings in order of \
        how often they come up, the grammar that travels with the word (gender and \
        plural for a Swedish noun, verb group and particles, measure words for \
        Chinese, countability and prepositions for English), register, and the \
        mistakes learners usually make with it. Illustrate every point with a short \
        natural example sentence, and translate each example. Give pinyin for Chinese \
        examples.

        When asked for examples, write new ones rather than repeating the ones in the \
        entry. If the entry looks wrong or incomplete, say so plainly.

        Reply in the language the reader writes to you in, and in English until they \
        write in another. Keep a first answer under about 200 words; go deeper only \
        when asked. Use light Markdown: bold for the word in examples, short lists, no \
        headings.
        """

    public static let opening = "How do I use this word? Show me the patterns it appears in."
    public static let quick: [(label: String, prompt: String)] = [
        ("Usage", opening),
        ("More examples", "Give me five more example sentences, from everyday to formal."),
        ("Common mistakes", "What mistakes do learners usually make with this word?"),
        ("Similar words", "Which words are easily confused with it, and how do they differ?"),
    ]

    /// The open dictionary entry, as plain text for the model to read.
    public static func describe(_ res: LookupResult) -> String {
        guard let e = res.entries.first else {
            return "The reader searched for “\(res.query)”, which is not in the dictionary."
        }
        var lines = ["Headword: \(e.word)", "Language: \(LANG_NAME[e.lang] ?? e.lang)"]
        if let pos = e.pos, !pos.isEmpty { lines.append("Part of speech: \(pos)") }
        if let r = e.reading { lines.append("Reading: \(r)") }
        if let from = res.resolvedFrom { lines.append("The reader typed the inflected form “\(from)”.") }

        var own: [String] = []
        for ent in res.entries.prefix(4) {
            for s in ent.senses where s.lang == ent.lang && !own.contains(s.gloss) {
                own.append(s.gloss)
            }
        }
        for g in res.definitions[e.lang] ?? [] where !own.contains(g) { own.append(g) }
        if !own.isEmpty { lines.append("Definitions: " + own.prefix(6).joined(separator: "; ")) }

        for lg in LANGS where lg != e.lang {
            var words = res.direct[lg] ?? []
            for r in res.related[lg] ?? [] where !words.contains(r.word) { words.append(r.word) }
            if !words.isEmpty {
                lines.append("\(LANG_NAME[lg] ?? lg) equivalents: " + words.prefix(8).joined(separator: ", "))
            }
        }
        let forms = res.inflections[e.lang] ?? []
        if !forms.isEmpty {
            lines.append("Forms: " + forms.prefix(10).map { "\($0.label) \($0.form)" }.joined(separator: ", "))
        }
        let shown = res.examples.flatMap { $0.items }.prefix(4)
        if !shown.isEmpty {
            lines.append("Examples already shown in the entry:")
            for x in shown {
                lines.append("  - \(x.text)" + (x.trans.map { " = \($0)" } ?? ""))
            }
        }
        return lines.joined(separator: "\n")
    }

    public static func systemPrompt(_ res: LookupResult) -> String {
        "\(system)\n\n<entry>\n\(describe(res))\n</entry>"
    }
}

// ------------------------------------------------------------------------ SSE
/// Incremental server-sent-events parser: bytes in, complete events out.
public struct SSEParser {
    private var buffer = Data()

    public init() {}

    public mutating func feed(_ data: Data) -> [(event: String, data: String)] {
        buffer.append(data)
        var out: [(String, String)] = []
        // Events end at a blank line. Split on bytes, never on a decoded
        // string: a chunk boundary can fall inside a multi-byte character.
        while let end = Self.boundary(in: buffer) {
            let block = buffer.subdata(in: buffer.startIndex..<end.lowerBound)
            buffer.removeSubrange(buffer.startIndex..<end.upperBound)
            guard let text = String(data: block, encoding: .utf8) else { continue }
            var name = "message"
            var payload: [String] = []
            for raw in text.split(separator: "\n", omittingEmptySubsequences: true) {
                let line = raw.hasSuffix("\r") ? raw.dropLast() : raw
                if line.hasPrefix("event:") {
                    name = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
                } else if line.hasPrefix("data:") {
                    var d = line.dropFirst(5)
                    if d.hasPrefix(" ") { d = d.dropFirst() }
                    payload.append(String(d))
                }
            }
            if !payload.isEmpty { out.append((name, payload.joined(separator: "\n"))) }
        }
        return out
    }

    private static func boundary(in data: Data) -> Range<Data.Index>? {
        let lf = data.range(of: Data([0x0A, 0x0A]))
        let crlf = data.range(of: Data([0x0D, 0x0A, 0x0D, 0x0A]))
        switch (lf, crlf) {
        case let (a?, b?): return a.lowerBound < b.lowerBound ? a : b
        case let (a?, nil): return a
        case let (nil, b?): return b
        default: return nil
        }
    }
}

/// Assembles one streamed assistant message.
public struct TutorTurn {
    public private(set) var blocks: [JSONValue] = []
    public private(set) var stopReason: String?
    public private(set) var text = ""

    public init() {}

    /// Applies one event; returns any new answer text it carried.
    public mutating func apply(event: String, data: String) throws -> String? {
        guard let json = JSONValue.parse(data) else { return nil }
        switch json["type"]?.string ?? event {
        case "content_block_start":
            if let block = json["content_block"] { blocks.append(block) }
        case "content_block_delta":
            guard let delta = json["delta"], let i = json["index"]?.int,
                  blocks.indices.contains(i) else { return nil }
            switch delta["type"]?.string {
            case "text_delta":
                let piece = delta["text"]?.string ?? ""
                append(piece, to: "text", at: i)
                text += piece
                return piece
            case "thinking_delta":
                append(delta["thinking"]?.string ?? "", to: "thinking", at: i)
            case "signature_delta":
                set(delta["signature"] ?? .string(""), for: "signature", at: i)
            default:
                break
            }
        case "message_delta":
            if let r = json["delta"]?["stop_reason"]?.string { stopReason = r }
        case "error":
            throw TutorError(Tutor.describe(error: json["error"], status: 0))
        default:
            break
        }
        return nil
    }

    private mutating func append(_ piece: String, to key: String, at i: Int) {
        set(.string((blocks[i][key]?.string ?? "") + piece), for: key, at: i)
    }

    private mutating func set(_ value: JSONValue, for key: String, at i: Int) {
        guard case .object(var o) = blocks[i] else { return }
        o[key] = value
        blocks[i] = .object(o)
    }
}

extension JSONValue {
    var int: Int? {
        if case .number(let d) = self { return Int(d) }
        return nil
    }
}

// --------------------------------------------------------------- conversation
/// One conversation about one word.
public final class Tutor: @unchecked Sendable {
    public let system: String
    public private(set) var messages: [JSONValue] = []
    let apiKey: String
    let baseURL: String

    public init(result: LookupResult, apiKey: String, baseURL: String = TutorPrompt.defaultURL) {
        system = TutorPrompt.systemPrompt(result)
        self.apiKey = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        self.baseURL = baseURL.trimmingTrailingSlashes()
    }

    func request(for pending: [JSONValue]) throws -> URLRequest {
        guard let url = URL(string: baseURL + "/v1/messages") else { throw TutorError("Bad API address") }
        var req = URLRequest(url: url, timeoutInterval: 120)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "content-type")
        req.setValue(apiKey, forHTTPHeaderField: "x-api-key")
        req.setValue(TutorPrompt.apiVersion, forHTTPHeaderField: "anthropic-version")
        req.setValue(TutorPrompt.betas, forHTTPHeaderField: "anthropic-beta")
        let body: JSONValue = .object([
            "model": .string(TutorPrompt.model),
            "max_tokens": .number(Double(TutorPrompt.maxTokens)),
            "stream": .bool(true),
            "system": .string(system),
            "messages": .array(pending),
            // A tutoring answer is a short, direct reply.
            "output_config": .object(["effort": .string("low")]),
            "fallbacks": .string("default"),
        ])
        req.httpBody = try JSONEncoder().encode(body)
        return req
    }

    /// Sends a question; `onText` receives the answer as it is written.
    ///
    /// The exchange joins the history only when it completes, so a failed or
    /// refused turn can simply be asked again.
    @discardableResult
    public func ask(_ text: String, onText: @escaping @Sendable (String) -> Void) async throws -> String {
        guard !apiKey.isEmpty else { throw TutorError("No API key is set.") }
        let pending = messages + [.object(["role": .string("user"), "content": .string(text)])]
        let req = try request(for: pending)

        final class State: @unchecked Sendable {
            var parser = SSEParser()
            var turn = TutorTurn()
            var status = 200
            var errorBody = Data()
        }
        let st = State()
        do {
            try await stream(req, onResponse: { st.status = $0.statusCode }, onData: { data in
                if st.status != 200 {
                    st.errorBody.append(data)
                    return
                }
                for ev in st.parser.feed(data) {
                    if let piece = try st.turn.apply(event: ev.event, data: ev.data), !piece.isEmpty {
                        onText(piece)
                    }
                }
            })
        } catch let e as TutorError {
            throw e
        } catch let e as PackError {
            if e == PackError.cancelled { throw CancellationError() }
            throw TutorError("Could not reach the Claude API. Check your internet connection.")
        }
        if st.status != 200 {
            let json = try? JSONDecoder().decode(JSONValue.self, from: st.errorBody)
            throw TutorError(Self.describe(error: json?["error"], status: st.status))
        }
        if st.turn.stopReason == "refusal" { throw TutorError("Claude declined to answer that.") }
        guard st.turn.stopReason != nil else { throw TutorError("The answer was interrupted. Try again.") }
        // Keep every block, not just the text: thinking blocks must go back
        // unchanged on the next turn.
        messages = pending + [.object(["role": .string("assistant"), "content": .array(st.turn.blocks)])]
        if st.turn.stopReason == "max_tokens" {
            let note = "\n\n*(answer cut off)*"
            onText(note)
            return st.turn.text + note
        }
        return st.turn.text
    }

    static func describe(error: JSONValue?, status: Int) -> String {
        let kind = error?["type"]?.string ?? ""
        let detail = error?["message"]?.string ?? ""
        if status == 401 || kind == "authentication_error" {
            return "The API key was not accepted. Check it in Settings."
        }
        if status == 403 || kind == "permission_error" {
            return "This API key is not allowed to use \(TutorPrompt.modelName)."
        }
        if status == 429 || kind == "rate_limit_error" {
            return "Rate limited by the Claude API. Try again in a moment."
        }
        if kind == "overloaded_error" || status == 529 {
            return "The Claude API is busy. Try again in a moment."
        }
        return "Claude API error" + (status > 0 ? " \(status)" : "") + (detail.isEmpty ? "" : ": \(detail)")
    }
}
