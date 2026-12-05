import Security
import SwiftUI
import TrilexKit

/// The reader's own Anthropic API key, kept in the Keychain.
enum ClaudeKey {
    private static let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "io.xiaodong.thriauga.anthropic",
        kSecAttrAccount as String: "api-key",
    ]

    static func load() -> String {
        var q = query
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess,
              let data = out as? Data else { return "" }
        return String(data: data, encoding: .utf8) ?? ""
    }

    /// An empty key removes the stored one.
    static func save(_ key: String) {
        let trimmed = key.trimmingCharacters(in: .whitespacesAndNewlines)
        SecItemDelete(query as CFDictionary)
        guard !trimmed.isEmpty else { return }
        var q = query
        q[kSecValueData as String] = Data(trimmed.utf8)
        q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        SecItemAdd(q as CFDictionary, nil)
    }
}

/// A conversation with Claude about the word on screen.
///
/// This is the only part of the app that sends anything about what you look
/// up over the network, and only while this sheet is in use.
struct TutorView: View {
    let result: LookupResult

    private struct Turn: Identifiable {
        enum Role { case you, claude, error }
        let id = UUID()
        let role: Role
        var text: String
    }

    @Environment(\.dismiss) private var dismiss
    @State private var key = ClaudeKey.load()
    @State private var keyDraft = ""
    @State private var tutor: Tutor?
    @State private var turns: [Turn] = []
    @State private var input = ""
    @State private var busy = false
    @State private var worker: Task<String?, Never>?
    @FocusState private var inputFocused: Bool

    private var word: String { result.entries.first?.word ?? result.query }

    var body: some View {
        NavigationStack {
            Group {
                if key.isEmpty { keyForm } else { chat }
            }
            .navigationTitle(word)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Text("Ask Claude").font(.footnote).foregroundStyle(Theme.muted)
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .onAppear { start() }
        .onDisappear { worker?.cancel() }
    }

    // ------------------------------------------------------------------- key
    private var keyForm: some View {
        Form {
            Section {
                SecureField("sk-ant-…", text: $keyDraft)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Save and ask") {
                    ClaudeKey.save(keyDraft)
                    key = ClaudeKey.load()
                    keyDraft = ""
                    start()
                }
                .disabled(keyDraft.trimmingCharacters(in: .whitespaces).count < 8)
            } header: {
                Text("Anthropic API key")
            } footer: {
                Text("Answers come from \(TutorPrompt.modelName) and are billed to your own key from "
                     + "console.anthropic.com. The key is stored in this iPhone's Keychain. "
                     + "Only the word, its entry and your questions are sent.")
            }
        }
    }

    // ------------------------------------------------------------------ chat
    private var chat: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        ForEach(turns) { bubble($0) }
                        Color.clear.frame(height: 1).id("end")
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .onChange(of: turns.last?.text) { _, _ in
                    proxy.scrollTo("end", anchor: .bottom)
                }
            }
            Divider()
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(TutorPrompt.quick, id: \.label) { q in
                        Button(q.label) { send(q.prompt) }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.top, 8)
            }
            .disabled(busy)
            HStack(spacing: 8) {
                TextField("Ask about “\(word)”…", text: $input, axis: .vertical)
                    .lineLimit(1...4)
                    .textFieldStyle(.roundedBorder)
                    .focused($inputFocused)
                    .onSubmit { sendInput() }
                Button {
                    sendInput()
                } label: {
                    Image(systemName: "arrow.up.circle.fill").font(.title2)
                }
                .disabled(busy || input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                .accessibilityLabel("Send")
            }
            .padding(12)
        }
        .background(Theme.background)
    }

    @ViewBuilder private func bubble(_ turn: Turn) -> some View {
        switch turn.role {
        case .you:
            Text(turn.text)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(Theme.accent.opacity(0.14), in: RoundedRectangle(cornerRadius: 14))
                .frame(maxWidth: .infinity, alignment: .trailing)
        case .claude:
            if turn.text.isEmpty {
                ProgressView()
            } else {
                Text(Self.markdown(turn.text)).textSelection(.enabled)
            }
        case .error:
            Label(turn.text, systemImage: "exclamationmark.triangle")
                .font(.footnote)
                .foregroundStyle(.red)
        }
    }

    /// Inline Markdown only (bold, italics, code); line breaks are kept, so
    /// lists read as written.
    private static func markdown(_ text: String) -> AttributedString {
        let opts = AttributedString.MarkdownParsingOptions(
            interpretedSyntax: .inlineOnlyPreservingWhitespace,
            failurePolicy: .returnPartiallyParsedIfPossible)
        return (try? AttributedString(markdown: text, options: opts)) ?? AttributedString(text)
    }

    // --------------------------------------------------------------- sending
    /// Opens with the question the button stands for.
    private func start() {
        guard !key.isEmpty, tutor == nil else { return }
        tutor = Tutor(result: result, apiKey: key)
        send(TutorPrompt.opening)
    }

    private func sendInput() {
        let text = input
        input = ""
        send(text)
    }

    @MainActor
    private func send(_ text: String) {
        let question = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !question.isEmpty, !busy, let tutor else { return }
        turns.append(Turn(role: .you, text: question))
        turns.append(Turn(role: .claude, text: ""))
        busy = true
        // The answer arrives on a network thread; the stream hands the pieces
        // to the main actor in order.
        let (pieces, feed) = AsyncStream<String>.makeStream()
        let job = Task.detached { () -> String? in
            defer { feed.finish() }
            do {
                try await tutor.ask(question) { feed.yield($0) }
                return nil
            } catch is CancellationError {
                return nil
            } catch {
                return error.localizedDescription
            }
        }
        worker = job
        Task { @MainActor in
            for await piece in pieces {
                turns[turns.count - 1].text += piece
            }
            if let failure = await job.value {
                if turns.last?.role == .claude, turns.last?.text.isEmpty == true {
                    turns.removeLast()
                }
                turns.append(Turn(role: .error, text: failure))
            }
            busy = false
        }
    }
}
