"""Build a release from the previous one, without the multi-hour full build.

The dictionary text changes rarely and the media packs almost never, so a
release starts from the assets of the latest published one: it downloads the
dictionary and packs, re-runs the cheap passes over the dictionary, and builds
the installers. This is what the Release workflow runs.

    python -m trilex.build.release              # build everything into data/
    python -m trilex.build.release --publish    # ... and publish with gh
"""
import json, lzma, os, shutil, subprocess, sys, time, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from trilex import db
from trilex.build import corpusex, dist, publish
from trilex.build.pack import sha256

DATA = Path(__file__).resolve().parents[2] / "data"
PACKS = DATA / "packs"
UA = {"User-Agent": "trilex-dictionary-builder/1.0"}
PREVIOUS = ["manifest.json", "dict.db.xz", "media-images.db", "media-audio.db"]


def fetch_previous():
    PACKS.mkdir(parents=True, exist_ok=True)
    for name in PREVIOUS:
        dest = PACKS / name
        if dest.exists() and dest.stat().st_size > 100:
            print(f"  have {name}", flush=True)
            continue
        print(f"  downloading {name} ...", flush=True)
        req = urllib.request.Request(f"{publish.BASE}/{name}", headers=dict(UA))
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(req, timeout=180) as r, open(tmp, "wb") as fh:
            shutil.copyfileobj(r, fh, 1 << 20)
        tmp.replace(dest)


def unpack():
    src, dest = PACKS / "dict.db.xz", DATA / "dict.db"
    if dest.exists() and dest.stat().st_size > 10 << 20:
        print("  have dict.db", flush=True)
        return
    tmp = dest.with_suffix(".db.part")
    with lzma.open(src, "rb") as i, open(tmp, "wb") as o:
        shutil.copyfileobj(i, o, 1 << 20)
    tmp.replace(dest)


def compress():
    """dict.db -> packs/dict.db.xz, in independent blocks so xz can thread."""
    src, dest = DATA / "dict.db", PACKS / "dict.db.xz"
    tmp = dest.with_suffix(".xz.part")
    if shutil.which("xz"):
        with open(tmp, "wb") as out:
            subprocess.run(["xz", "-6", "-T0", "--block-size=24MiB", "-kc", str(src)],
                           stdout=out, check=True)
    else:
        with open(src, "rb") as i, lzma.open(tmp, "wb", preset=6) as o:
            shutil.copyfileobj(i, o, 1 << 20)
    tmp.replace(dest)


def main():
    t0 = time.time()
    print("[1/5] assets of the latest release")
    fetch_previous()
    unpack()

    print("[2/5] example sentences for headwords that have none")
    con = db.open_dict(DATA / "dict.db", media=False)
    before = corpusex.coverage(con, "sv")
    added = corpusex.fill(con)
    con.execute("INSERT OR REPLACE INTO meta VALUES('corpusex:done','1')")
    con.commit()
    have, total = corpusex.coverage(con, "sv")
    print(f"  {added:,} sentences; Swedish entries with an example: "
          f"{before[0]:,} -> {have:,} of {total:,}")
    con.execute("PRAGMA journal_mode=DELETE")
    con.execute("ANALYZE example")
    con.commit()
    con.execute("VACUUM")
    ok = con.execute("PRAGMA integrity_check").fetchone()[0]
    con.close()
    if ok != "ok":
        sys.exit(f"dictionary failed its integrity check: {ok}")

    print("[3/5] compressing the dictionary")
    compress()
    manifest = json.loads((PACKS / "manifest.json").read_text())
    xz = PACKS / "dict.db.xz"
    manifest["dictionary"] = {
        "file": xz.name, "bytes": xz.stat().st_size,
        "uncompressed": (DATA / "dict.db").stat().st_size,
        "sha256": sha256(xz), "built": time.strftime("%Y-%m-%d")}
    (PACKS / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"  {xz.stat().st_size/1048576:.0f} MB "
          f"({manifest['dictionary']['uncompressed']/1048576:.0f} MB installed)")

    print("[4/5] installers")
    dist.build()

    if "--publish" in sys.argv:
        print("[5/5] publishing")
        publish.main()
    else:
        print("[5/5] not publishing (pass --publish)")
    print(f"\nRelease {dist.VERSION} built in {(time.time()-t0)/60:.1f} min.")


if __name__ == "__main__":
    main()
