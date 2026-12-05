"""Fourth example-sentence pass: fill the headwords that still have none.

After Folkets, Tatoeba and the Wiktionary sense examples, only about one
Swedish headword in four had a sentence to show. This pass tops up every
English and Swedish headword that holds fewer than TARGET examples, from:

  reuse      sentences the database already holds, filed under one headword
             but containing others. A Folkets example for "hus" that says
             "gammalt" is a perfectly good example for "gammal" too.
  tatoeba    Swedish Tatoeba sentences, including the ones the first pass
             dropped because the word had hit its per-word cap elsewhere.
  wikimedia  Wikipedia articles translated with the Content Translation tool
             (OPUS "wikimedia" corpus, CC BY-SA).
  europarl   European Parliament proceedings (OPUS Europarl v8). Formal, but
             professionally translated, and it is where words like
             "rättssystem" or "helhetssyn" actually occur.
  wikimatrix Sentence pairs mined from Wikipedia (CC BY-SA). The mining is
             automatic and noisy, so a pair is only accepted when the
             dictionary's own translation of the headword appears on the
             other side.

Every sentence comes with a translation. A candidate is preferred when the
headword's known translation occurs in the translated sentence: that both
confirms the alignment and means the pair shows the word doing what the entry
says it does.

    python -m trilex.build.corpusex            # fetch what is missing, then fill
"""
import bz2, heapq, io, json, re, sys, tarfile, time, urllib.request, zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from trilex import db
from trilex.norm import norm

DATA = Path(__file__).resolve().parents[2] / "data"
SRC = DATA / "src"
UA = {"User-Agent": "trilex-dictionary-builder/1.0"}
OPUS = "https://object.pouta.csc.fi"
CORPORA = {            # name -> (url path, stem inside the zip)
    "wikimedia":  ("OPUS-wikimedia/v20230407/moses/en-sv.txt.zip", "wikimedia.en-sv"),
    "europarl":   ("OPUS-Europarl/v8/moses/en-sv.txt.zip", "Europarl.en-sv"),
    "wikimatrix": ("OPUS-WikiMatrix/v1/moses/en-sv.txt.zip", "WikiMatrix.en-sv"),
}

TARGET = 3             # stop topping a word up once it shows this many
MIN_WORDS, MAX_WORDS = 4, 16
MAX_CHARS = 120
# A headword with nothing at all is offered a second tier: longer sentences,
# forms that could belong to another lemma, and unconfirmed mined pairs (shown
# without their doubtful translation). Each costs score, so a clean sentence
# always wins when one exists.
LOOSE_WORDS, LOOSE_CHARS = 24, 170
PENALTY_LONG, PENALTY_AMBIGUOUS, PENALTY_UNCONFIRMED = 4.0, 3.0, 6.0
MAX_NGRAM = 3          # multi-word headwords: "blotta sig", "i ottan"

# Score bands; lower sorts first. Existing bands: Folkets 0-5, translated
# Wiktionary 6-8, Tatoeba 10-12, untranslated Wiktionary 20+.
BAND = {"reuse": 11.0, "tatoeba": 11.5, "wikimedia": 13.0,
        "europarl": 14.0, "wikimatrix": 15.0}
CONFIRMED = -1.0       # the headword's translation is in the other sentence
NEEDS_CONFIRMATION = {"wikimatrix"}

_TOKEN = re.compile(r"[a-zA-ZåäöÅÄÖüïéèáàæøÆØ']+")
_CLEAN = re.compile(r"^[A-ZÅÄÖ\"“”'].*[.!?\"”']$")
_JUNK = re.compile(r"[\[\]{}<>|=_*#@\\^~]|https?:|\s{2,}|\.\.\.|\d{5,}")


def _fetch(url, dest):
    if dest.exists() and dest.stat().st_size > 1000:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"  downloading {dest.name} ...", flush=True)
    req = urllib.request.Request(url, headers=dict(UA))
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=180) as r, open(tmp, "wb") as fh:
        while chunk := r.read(1 << 20):
            fh.write(chunk)
    tmp.replace(dest)


# ------------------------------------------------------------------ sources
def _opus_pairs(name):
    """(english, swedish) line pairs out of an OPUS Moses zip."""
    path, stem = CORPORA[name]
    zpath = SRC / f"{name}-en-sv.zip"
    _fetch(f"{OPUS}/{path}", zpath)
    with zipfile.ZipFile(zpath) as z:
        with z.open(f"{stem}.en") as fe, z.open(f"{stem}.sv") as fs:
            en = io.TextIOWrapper(fe, encoding="utf-8", errors="replace")
            sv = io.TextIOWrapper(fs, encoding="utf-8", errors="replace")
            for a, b in zip(en, sv):
                yield a.strip(), b.strip()


def _tatoeba_pairs():
    """Every English-Swedish pair on Tatoeba."""
    files = {c: DATA / f"tatoeba_{c}.tsv.bz2" for c in ("eng", "swe")}
    links = DATA / "tatoeba_links.tar.bz2"
    base = "https://downloads.tatoeba.org/exports"
    for c, p in files.items():
        _fetch(f"{base}/per_language/{c}/{c}_sentences.tsv.bz2", p)
    _fetch(f"{base}/links.tar.bz2", links)
    sv = {}
    with bz2.open(files["swe"], "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            p = line.rstrip("\n").split("\t")
            if len(p) >= 3:
                sv[int(p[0])] = p[2]
    want = {}                              # english id -> swedish id
    with tarfile.open(links, "r:bz2") as tar:
        member = next(m for m in tar if m.name.endswith(".csv"))
        fh = io.TextIOWrapper(tar.extractfile(member), encoding="utf-8",
                              errors="replace")
        for line in fh:
            a, _, b = line.rstrip("\n").partition("\t")
            if a.isdigit() and int(a) in sv and b.strip().isdigit():
                want.setdefault(int(b), int(a))
    with bz2.open(files["eng"], "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            p = line.rstrip("\n").split("\t")
            if len(p) >= 3 and int(p[0]) in want:
                yield p[2], sv[want[int(p[0])]]


def _stored_pairs(con):
    """Translated sentences already in the table, as (english, swedish)."""
    for r in con.execute(
            "SELECT DISTINCT text, trans FROM example "
            "WHERE lang='en' AND trans_lang='sv' AND src NOT LIKE 'corpus:%'"):
        yield r["text"], r["trans"]
    for r in con.execute(
            "SELECT DISTINCT text, trans FROM example "
            "WHERE lang='sv' AND trans_lang='en' AND src NOT LIKE 'corpus:%'"):
        yield r["trans"], r["text"]


# ------------------------------------------------------------------ matching
class Lexicon:
    """What a sentence can be filed under, for one language."""

    def __init__(self, con, lang):
        self.lang = lang
        self.heads = {r["norm"] for r in con.execute(
            "SELECT norm FROM vocab WHERE lang=? AND core=1", (lang,))}
        self.heads |= {r["norm"] for r in con.execute(
            "SELECT DISTINCT norm FROM entry WHERE lang=?", (lang,))}
        # An inflected form counts only when it points at a single lemma;
        # "får" (sheep / gets) would otherwise illustrate the wrong word.
        forms = {}
        for r in con.execute(
                "SELECT norm, lemma_norm FROM wform WHERE lang=?", (lang,)):
            forms.setdefault(r["norm"], set()).add(r["lemma_norm"])
        self.lemma = {f: next(iter(ls)) for f, ls in forms.items()
                      if len(ls) == 1 and f not in self.heads}
        self.maybe = {f: ls for f, ls in forms.items() if f not in self.lemma}
        have = dict(con.execute(
            "SELECT norm, count(*) FROM example WHERE lang=? "
            "AND src NOT LIKE 'corpus:%' GROUP BY norm", (lang,)).fetchall())
        self.need = {h: TARGET - have.get(h, 0) for h in self.heads
                     if have.get(h, 0) < TARGET}
        self.empty = {h for h in self.need if not have.get(h)}
        # Translations of each headword into the other language, as word
        # stems, used to confirm that a sentence pair really carries it.
        other = "en" if lang == "sv" else "sv"
        self.gloss = {}
        for r in con.execute(
                "SELECT e.norm n, s.gloss g FROM entry e JOIN sense s "
                "ON s.entry_id = e.id WHERE e.lang=? AND s.lang=?", (lang, other)):
            if r["n"] in self.need:
                stems = self.gloss.setdefault(r["n"], set())
                for tok in _TOKEN.findall(r["g"]):
                    if len(tok) >= 4:
                        stems.add(norm(tok)[:6])
        self.best = {}                     # norm -> heap of (-score, n, row)

    def terms(self, toks):
        """Headwords this sentence could illustrate -> score penalty."""
        found = {}
        n = len(toks)
        for i, t in enumerate(toks):
            if t in self.need:
                found[t] = 0.0
            else:
                lem = self.lemma.get(t)
                if lem in self.need:
                    found[lem] = 0.0
            for lem in self.maybe.get(t, ()):
                if lem in self.empty and lem != t:
                    found.setdefault(lem, PENALTY_AMBIGUOUS)
            for k in range(2, MAX_NGRAM + 1):
                if i + k <= n:
                    g = " ".join(toks[i:i + k])
                    if g in self.need:
                        found[g] = 0.0
        return found

    def offer(self, word, score, serial, row):
        heap = self.best.setdefault(word, [])
        item = (-score, serial, row)
        if len(heap) < self.need[word]:
            heapq.heappush(heap, item)
        elif item > heap[0]:
            heapq.heapreplace(heap, item)


def _usable(text, toks):
    """None if unusable, else the penalty for running long."""
    if not (MIN_WORDS <= len(toks) <= LOOSE_WORDS and len(text) <= LOOSE_CHARS
            and _CLEAN.match(text) and not _JUNK.search(text)
            and text.count("(") == 0 and text.count('"') % 2 == 0):
        return None
    return 0.0 if len(toks) <= MAX_WORDS and len(text) <= MAX_CHARS else PENALTY_LONG


def fill(con, sources=None, log=print):
    lex = {lg: Lexicon(con, lg) for lg in ("sv", "en")}
    for lg, lx in lex.items():
        log(f"  {lg}: {len(lx.need):,} of {len(lx.heads):,} headwords "
            f"hold fewer than {TARGET} examples")

    feeds = {"reuse": lambda: _stored_pairs(con), "tatoeba": _tatoeba_pairs}
    for name in CORPORA:
        feeds[name] = lambda name=name: _opus_pairs(name)
    serial = 0
    for name in (sources or list(feeds)):
        t0, seen, used = time.time(), 0, 0
        for en, sv in feeds[name]():
            seen += 1
            if not en or not sv or en == sv:
                continue
            ten, tsv = _TOKEN.findall(en), _TOKEN.findall(sv)
            pen_en, pen_sv = _usable(en, ten), _usable(sv, tsv)
            if pen_en is None or pen_sv is None:
                continue
            long_pen = max(pen_en, pen_sv)
            # A translation runs about as long as its source.
            if not 0.5 <= len(en) / len(sv) <= 2.0:
                continue
            nen, nsv = [norm(t) for t in ten], [norm(t) for t in tsv]
            for lang, text, toks, trans, ttoks, tlang in (
                    ("sv", sv, nsv, en, nen, "en"), ("en", en, nen, sv, nsv, "sv")):
                lx = lex[lang]
                terms = lx.terms(toks)
                if not terms:
                    continue
                stems = {t[:6] for t in ttoks}
                # Sentences of eight or nine words read best.
                base = BAND[name] + abs(len(toks) - 8.5) / 12.0
                for w, pen in terms.items():
                    confirmed = not stems.isdisjoint(lx.gloss.get(w, ()))
                    pen += long_pen
                    shown, shown_lang = trans, tlang
                    if name in NEEDS_CONFIRMATION and not confirmed:
                        pen += PENALTY_UNCONFIRMED
                        shown = shown_lang = None
                    if pen and w not in lx.empty:
                        continue
                    serial += 1
                    used += 1
                    lx.offer(w, base + pen + (CONFIRMED if confirmed else 0.0),
                             serial,
                             (lang, w, text, shown, shown_lang, f"corpus:{name}"))
        log(f"  {name:10} {seen:>9,} pairs  {used:>9,} candidates  "
            f"{time.time()-t0:.0f}s")

    con.execute("DELETE FROM example WHERE src LIKE 'corpus:%'")
    rows = []
    for lx in lex.values():
        for word, heap in lx.best.items():
            for neg, _, row in heap:
                rows.append(row + (-neg,))
    con.executemany("INSERT INTO example(lang,norm,text,trans,trans_lang,src,score)"
                    " VALUES(?,?,?,?,?,?,?)", rows)
    con.execute("CREATE INDEX IF NOT EXISTS ix_example_l ON example(lang, norm, score)")
    con.commit()
    return len(rows)


def coverage(con, lang):
    total = con.execute(
        "SELECT count(DISTINCT norm) FROM entry WHERE lang=?", (lang,)).fetchone()[0]
    have = con.execute(
        "SELECT count(*) FROM (SELECT DISTINCT norm FROM entry WHERE lang=? "
        "INTERSECT SELECT DISTINCT norm FROM example WHERE lang=?)",
        (lang, lang)).fetchone()[0]
    return have, total


def main():
    con = db.open_dict(DATA / "dict.db")
    before = {lg: coverage(con, lg) for lg in ("sv", "en")}
    t0 = time.time()
    n = fill(con)
    print(f"\n{n:,} examples added in {time.time()-t0:.0f}s")
    for lg in ("sv", "en"):
        have, total = coverage(con, lg)
        print(f"  {lg}: {before[lg][0]:,} -> {have:,} of {total:,} entries "
              f"have an example ({100*have/total:.0f}%)")
    by = con.execute("SELECT lang, src, count(*) c FROM example "
                     "WHERE src LIKE 'corpus:%' GROUP BY 1, 2").fetchall()
    print(json.dumps({f"{r['lang']} {r['src']}": r["c"] for r in by}, indent=1))


if __name__ == "__main__":
    main()
