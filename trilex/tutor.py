"""Ask Claude how a word is used.

The dictionary itself never touches the network. This is the one feature that
does, and only when you open it: the word you are looking at, its dictionary
entry and your questions are sent to the Claude API under your own API key.

Kept free of Qt so the prompt and the conversation can be tested on their own.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import db
from .search import LANG_NAME, Result

MODEL = "claude-sonnet-5-5"
MODEL_NAME = "Claude Sonnet 5.5"
MAX_TOKENS = 16000
# A refused request is retried server-side on the model Anthropic recommends
# for that kind of refusal, instead of ending the conversation.
BETAS = ["server-side-fallback-2026-07-01"]
KEY_FILE = "anthropic.key"

SYSTEM = """\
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
headings."""

OPENING = "How do I use this word? Show me the patterns it appears in."
QUICK = [
    ("Usage", OPENING),
    ("More examples", "Give me five more example sentences, from everyday to formal."),
    ("Common mistakes", "What mistakes do learners usually make with this word?"),
    ("Similar words", "Which words are easily confused with it, and how do they differ?"),
]


class TutorError(Exception):
    pass


# ------------------------------------------------------------------- API key
def key_path() -> Path:
    return db.data_dir() / KEY_FILE


def saved_key() -> str:
    try:
        return key_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_key(key: str) -> None:
    """Keep the key beside the wordbook, readable only by this user."""
    p = key_path()
    if not key.strip():
        p.unlink(missing_ok=True)
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key.strip() + "\n")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def has_credentials() -> bool:
    return bool(saved_key() or os.environ.get("ANTHROPIC_API_KEY")
                or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


# -------------------------------------------------------------------- context
def describe(res: Result) -> str:
    """The open dictionary entry, as plain text for the model to read."""
    if not res.found:
        return f"The reader searched for “{res.query}”, which is not in the dictionary."
    e = res.entries[0]
    lines = [f"Headword: {e.word}", f"Language: {LANG_NAME.get(e.lang, e.lang)}"]
    if e.pos:
        lines.append(f"Part of speech: {e.pos}")
    if e.reading:
        lines.append(f"Reading: {e.reading}")
    if res.resolved_from:
        lines.append(f"The reader typed the inflected form “{res.resolved_from}”.")

    own, seen = [], set()
    for ent in res.entries[:4]:
        for s in ent.senses:
            if s.lang == ent.lang and s.gloss not in seen:
                seen.add(s.gloss)
                own.append(s.gloss)
    own += [g for g in res.definitions.get(e.lang, []) if g not in seen]
    if own:
        lines.append("Definitions: " + "; ".join(own[:6]))

    for lg in ("en", "sv", "zh"):
        if lg == e.lang:
            continue
        words = list(res.direct.get(lg) or [])
        words += [r.word for r in (res.related.get(lg) or []) if r.word not in words]
        if words:
            lines.append(f"{LANG_NAME[lg]} equivalents: " + ", ".join(words[:8]))

    forms = res.inflections.get(e.lang) or []
    if forms:
        lines.append("Forms: " + ", ".join(f"{i.label} {i.form}" for i in forms[:10]))

    shown = [x for xs in res.examples.values() for x in xs][:4]
    if shown:
        lines.append("Examples already shown in the entry:")
        for x in shown:
            lines.append(f"  - {x.text}" + (f" = {x.trans}" if x.trans else ""))
    return "\n".join(lines)


def system_prompt(res: Result) -> str:
    return f"{SYSTEM}\n\n<entry>\n{describe(res)}\n</entry>"


# --------------------------------------------------------------- conversation
class Tutor:
    """One conversation about one word."""

    def __init__(self, res: Result, api_key: str | None = None, base_url=None):
        self.system = system_prompt(res)
        self.messages: list[dict] = []
        self._key = api_key
        self._base_url = base_url
        self._client = None

    def client(self):
        if self._client is None:
            try:
                import anthropic
            except ImportError as e:
                raise TutorError(
                    "The Claude client library is not installed. Run the "
                    "installer again, or: pip install anthropic") from e
            kw = {}
            key = self._key or saved_key()
            if key:
                kw["api_key"] = key
            if self._base_url:
                kw["base_url"] = self._base_url
            # With no key of its own the SDK falls back to ANTHROPIC_API_KEY
            # or an `ant auth login` profile.
            self._client = anthropic.Anthropic(**kw)
        return self._client

    def ask(self, text: str):
        """Send a question; yield the answer as it is written.

        The exchange joins the history only when it completes, so a failed or
        refused turn can simply be asked again.
        """
        client = self.client()
        import anthropic
        pending = self.messages + [{"role": "user", "content": text}]
        try:
            with client.beta.messages.stream(
                    model=MODEL,
                    max_tokens=MAX_TOKENS,
                    system=self.system,
                    messages=pending,
                    # A tutoring answer is a short, direct reply.
                    output_config={"effort": "low"},
                    betas=BETAS,
                    fallbacks="default") as stream:
                for chunk in stream.text_stream:
                    yield chunk
                final = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise TutorError("The API key was not accepted. Check it under "
                             "Ask Claude → API key.") from e
        except anthropic.PermissionDeniedError as e:
            raise TutorError("This API key is not allowed to use "
                             f"{MODEL_NAME}.") from e
        except anthropic.RateLimitError as e:
            raise TutorError("Rate limited by the Claude API. Try again in a "
                             "moment.") from e
        except anthropic.APIStatusError as e:
            raise TutorError(f"Claude API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise TutorError("Could not reach the Claude API. Check your "
                             "internet connection.") from e
        except TypeError as e:
            # The SDK raises this when it finds no credentials at all.
            raise TutorError("No API key is set.") from e

        if final.stop_reason == "refusal":
            raise TutorError("Claude declined to answer that.")
        # Keep every block, not just the text: thinking blocks must go back
        # unchanged on the next turn.
        self.messages = pending + [{"role": "assistant", "content": final.content}]
        if final.stop_reason == "max_tokens":
            yield "\n\n*(answer cut off)*"
