import Foundation
import XCTest
@testable import TrilexKit

final class TutorTests: XCTestCase {
    func testDescribeEntry() throws {
        let lex = try Fixture.lexicon()
        let res = lex.lookup("vatten")
        let text = TutorPrompt.describe(res)
        XCTAssertTrue(text.hasPrefix("Headword: vatten\nLanguage: Svenska"), text)
        XCTAssertTrue(text.contains("English equivalents: water"), text)
        XCTAssertTrue(TutorPrompt.systemPrompt(res).contains("<entry>\nHeadword: vatten"))
        XCTAssertTrue(TutorPrompt.describe(lex.lookup("qqqq")).contains("not in the dictionary"))
    }

    func testSSEParserSurvivesAnyChunking() {
        let stream = "event: a\ndata: {\"x\":\"水 shuǐ\"}\n\nevent: ping\ndata: {}\r\n\r\ndata: one\ndata: two\n\n"
        let bytes = Data(stream.utf8)
        // Cut the stream at every possible byte, including inside 水.
        for cut in 0...bytes.count {
            var p = SSEParser()
            var got = p.feed(bytes.subdata(in: 0..<cut))
            got += p.feed(bytes.subdata(in: cut..<bytes.count))
            XCTAssertEqual(got.map { $0.event }, ["a", "ping", "message"], "cut \(cut)")
            XCTAssertEqual(got.map { $0.data }, ["{\"x\":\"水 shuǐ\"}", "{}", "one\ntwo"], "cut \(cut)")
        }
    }

    func testTurnAssemblesBlocks() throws {
        var turn = TutorTurn()
        var heard = ""
        let events = [
            #"{"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":"","signature":""}}"#,
            #"{"type":"content_block_delta","index":0,"delta":{"type":"signature_delta","signature":"sig"}}"#,
            #"{"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}"#,
            #"{"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"Hej "}}"#,
            #"{"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"水"}}"#,
            #"{"type":"message_delta","delta":{"stop_reason":"end_turn"}}"#,
        ]
        for e in events {
            heard += try turn.apply(event: "x", data: e) ?? ""
        }
        XCTAssertEqual(heard, "Hej 水")
        XCTAssertEqual(turn.stopReason, "end_turn")
        XCTAssertEqual(turn.blocks, [
            .object(["type": .string("thinking"), "thinking": .string(""), "signature": .string("sig")]),
            .object(["type": .string("text"), "text": .string("Hej 水")]),
        ])
        XCTAssertThrowsError(try turn.apply(
            event: "error", data: #"{"type":"error","error":{"type":"overloaded_error","message":"x"}}"#))
    }

    func testRequestShape() throws {
        let tutor = Tutor(result: try Fixture.lexicon().lookup("vatten"), apiKey: " k \n", baseURL: "http://h/")
        let req = try tutor.request(for: [.object(["role": .string("user"), "content": .string("hi")])])
        XCTAssertEqual(req.url?.absoluteString, "http://h/v1/messages")
        XCTAssertEqual(req.value(forHTTPHeaderField: "x-api-key"), "k")
        XCTAssertEqual(req.value(forHTTPHeaderField: "anthropic-version"), "2026-10-21")
        XCTAssertEqual(req.value(forHTTPHeaderField: "anthropic-beta"), "server-side-fallback-2026-07-01")
        let body = try JSONDecoder().decode(JSONValue.self, from: req.httpBody ?? Data())
        XCTAssertEqual(body["model"]?.string, "claude-sonnet-5-5")
        XCTAssertEqual(body["stream"], .bool(true))
        XCTAssertEqual(body["fallbacks"]?.string, "default")
        XCTAssertEqual(body["output_config"]?["effort"]?.string, "low")
        XCTAssertEqual(body["max_tokens"]?.number, 16000)
        XCTAssertNil(body["temperature"])
    }

    func testNoKeyFailsBeforeTheNetwork() async throws {
        let tutor = Tutor(result: try Fixture.lexicon().lookup("vatten"), apiKey: "")
        do {
            try await tutor.ask("hi") { _ in }
            XCTFail("expected an error")
        } catch let e as TutorError {
            XCTAssertEqual(e.message, "No API key is set.")
        }
    }

    /// End to end against a stand-in server, when one is running:
    ///     TUTOR_TEST_URL=http://127.0.0.1:8765 swift test --filter Live
    func testLiveConversation() async throws {
        guard let url = ProcessInfo.processInfo.environment["TUTOR_TEST_URL"] else {
            throw XCTSkip("TUTOR_TEST_URL not set")
        }
        let res = try Fixture.lexicon().lookup("vatten")
        let tutor = Tutor(result: res, apiKey: "k", baseURL: url)
        final class Box: @unchecked Sendable { var text = "" }
        let box = Box()
        let first = try await tutor.ask(TutorPrompt.opening) { box.text += $0 }
        XCTAssertEqual(first, box.text)
        XCTAssertTrue(first.contains("vatten"), first)
        let second = try await tutor.ask("mer?") { _ in }
        XCTAssertTrue(second.hasPrefix("Answer 3"), second)
        XCTAssertEqual(tutor.messages.count, 4)
        XCTAssertEqual(tutor.messages[1]["content"]?.array?.first?["type"]?.string, "thinking")

        do {
            try await Tutor(result: res, apiKey: "bad", baseURL: url).ask("x") { _ in }
            XCTFail("expected an error")
        } catch let e as TutorError {
            XCTAssertEqual(e.message, "The API key was not accepted. Check it in Settings.")
        }
    }
}
