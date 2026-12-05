"""End-to-end check of an installed desktop app, as CI runs it on each OS.

    python tools/smoke.py [APP_DIR]

APP_DIR is where trilex/ lives (default: this checkout). Downloads the
published dictionary if none is installed, opens the main window offscreen,
looks words up, and holds a conversation with a stand-in Claude server.
"""
import json, os, platform, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from trilex import db, packs, tutor                              # noqa: E402

client = packs.PackClient()
if not client.dictionary_installed():
    print("downloading the dictionary ...", flush=True)
    client.download_dictionary(client.dictionary_info())
assert client.dictionary_installed()
if client.installed_sha():
    assert client.dictionary_update() is None, "fresh download reported as stale"

import PySide6                                                   # noqa: E402
from PySide6.QtCore import QTimer                                # noqa: E402
from PySide6.QtWidgets import QApplication                       # noqa: E402
from trilex import gui                                           # noqa: E402

app = QApplication([])
w = gui.MainWindow(dict_path=db.data_dir() / "dict.db",
                   user_path=Path(tempfile.mkdtemp()) / "user.db")
w.show()
app.processEvents()
for q in ("water", "vatten", "水", "shuijiao", "husen"):
    assert w.dic.lookup(q).found, q
# A typo either resolves to an entry or gets suggestions (needs rapidfuzz).
r = w.dic.lookup("beutifull")
assert r.found or r.did_you_mean
# Words that had no example sentence before the corpus pass (1.4.0).
if w.dcon.execute("SELECT 1 FROM meta WHERE k='corpusex:done'").fetchone():
    for q in ("tapetserare", "korståg", "helhetssyn"):
        ex = w.dic.lookup(q).examples.get("sv")
        assert ex and ex[0].trans, f"no translated example for {q}"
    print("corpus examples present", flush=True)
else:
    print("NOTE: the published dictionary predates the corpus examples", flush=True)

# Ask Claude, against a local stand-in for the API.
log = Path(tempfile.mkdtemp()) / "requests.jsonl"
port = "8765"
server = subprocess.Popen([sys.executable, str(HERE / "fake_claude.py"), port, str(log)])
try:
    import socket
    for _ in range(150):              # the stand-in can be slow to start
        try:
            socket.create_connection(("127.0.0.1", int(port)), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.2)
    else:
        raise SystemExit("the stand-in API server did not start")
    os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{port}"
    os.environ["ANTHROPIC_API_KEY"] = "test-key"
    page = w.search_page
    assert not page.ask_b.isEnabled()
    page.search("vattnet")
    assert page.ask_b.isEnabled()
    page.ask_claude()
    dlg = page._tutor

    # Step when each answer has finished rather than after a fixed wait: the
    # first request on a cold machine can take several seconds.
    asked = []

    def step():
        if dlg.worker is not None:
            return
        if not asked:
            asked.append(1)
            dlg.input.setText("och i plural?")
            dlg.send()
        else:
            app.quit()

    poll = QTimer()
    poll.timeout.connect(step)
    poll.start(200)
    QTimer.singleShot(90000, app.quit)
    app.exec()
    poll.stop()
    assert [who for who, _ in dlg.turns] == ["you", "claude", "you", "claude"], dlg.turns
    assert dlg.turns[1][1].startswith("Answer 1") and dlg.turns[3][1].startswith("Answer 3")
    sent = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    body = sent[-1]["body"]
    assert body["model"] == tutor.MODEL == "claude-sonnet-5-5" and body["stream"] is True
    assert "Headword: vatten" in body["system"]
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
finally:
    server.terminate()

print("ok", platform.system(), platform.machine(), "PySide6", PySide6.__version__)
