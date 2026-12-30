"""Tests for the exports: tables, Darwin Core, GUANO copies, Whombat. They make their own small WAV files, no recordings needed.

Run with:  python -m pytest tests      or      python tests/test_exports.py
"""
import csv
import json
import os
import re
import struct
import sys
import tempfile
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from listen import engine, guano, metadata, names, report, whombat  # noqa: E402
from listen.engine import Survey  # noqa: E402

SR = 384_000
EXISTING = ("GUANO|Version: 1.0\nTimestamp: 2026-07-04T21:30:00+02:00\nLoc Position: 47.5 19.04\n"
            "Make: Pettersson\nModel: D500X\nPET|Gain: 45\nNote: first line\\nsecond line")


def chunk(cid: bytes, body: bytes) -> bytes:
    return cid + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) % 2 else b"")


def add_chunks(path: Path, chunks: list[bytes], before_data: bool = False) -> None:
    """Add RIFF chunks to a WAV file made by soundfile, after the audio or in front of it."""
    raw = path.read_bytes()
    extra = b"".join(chunks)
    if before_data:
        at = raw.index(b"data")
        raw = raw[:at] + extra + raw[at:]
    else:
        raw += extra
    path.write_bytes(raw[:4] + struct.pack("<I", len(raw) - 8) + raw[8:])


def make_wav(path: Path, seconds: float = 0.5, guano_text: str | None = None, odd: bool = False) -> np.ndarray:
    n = int(SR * seconds) + (1 if odd else 0)
    x = (0.3 * np.sin(2 * np.pi * 45_000 * np.arange(n) / SR)).astype(np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, x, SR, subtype="PCM_16")
    if guano_text is not None:
        add_chunks(path, [chunk(b"guan", guano_text.encode("utf8"))])
    return sf.read(path, dtype="int16")[0]


def chunk_ids(path: Path) -> list[bytes]:
    with open(path, "rb") as f:
        return [cid for cid, _, _ in guano._layout(f, path.stat().st_size)]


def survey_with(folder: Path, passes: list[dict], te: int = 1) -> Survey:
    s = Survey(folder, te)
    s.dir.mkdir(exist_ok=True)
    s.passes = [{"id": i, "label": None, "suggestion": None, "confidence": None, "cluster": 0, "calls": []} | p
                for i, p in enumerate(passes)]
    return s


def bat(file: str, start: float = 0.0, **more) -> dict:
    """A pass with everything a scan writes down about it."""
    return {"file": file, "start": start, "end": start + 0.2, "peak_khz": 45.0, "channel": 0, "measures": {"f_char_khz": 45.0, "n_calls": 5, "shape": "FM"},
            "time": {"iso": "2026-10-24T21:30:00", "hour": 21, "source": "filename"}} | more


def table(path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


CALLS = [{"t_start": 0.010, "duration_ms": 4.0, "f_min_khz": 40.0, "f_max_khz": 80.0, "main_bat": "yes"},
         {"t_start": 0.100, "duration_ms": 30.0, "f_min_khz": 108.0, "f_max_khz": 108.0, "main_bat": "yes"},
         {"t_start": 0.150, "duration_ms": 3.0, "f_min_khz": 20.0, "f_max_khz": 25.0, "main_bat": "no"}]


# ---------- GUANO ----------

def test_copy_keeps_audio_and_every_existing_field():
    d = Path(tempfile.mkdtemp())
    audio = make_wav(d / "a.wav", guano_text=EXISTING)
    before = (d / "a.wav").read_bytes()
    out = guano.write_copy(d / "a.wav", d / "out" / "a.wav", {"Species Manual ID": "Myotis myotis"})
    assert (d / "a.wav").read_bytes() == before                      # the original is untouched
    assert np.array_equal(sf.read(d / "out" / "a.wav", dtype="int16")[0], audio)
    back = guano.read_fields(d / "out" / "a.wav")
    assert back == out and back["Species Manual ID"] == "Myotis myotis"
    for key, value in guano.parse(EXISTING).items():                 # nothing the detector wrote is lost
        assert back[key] == value, key
    assert back["Note"] == "first line\nsecond line"                 # multi-line notes survive
    assert chunk_ids(d / "out" / "a.wav").count(b"guan") == 1


def test_block_follows_the_standard():
    d = Path(tempfile.mkdtemp())
    make_wav(d / "a.wav", guano_text=EXISTING)
    guano.write_copy(d / "a.wav", d / "b.wav", {"Species Manual ID": "Nyctalus noctula, Myotis myotis", "User|Őrség": "ő"})
    raw = (d / "b.wav").read_bytes()
    assert struct.unpack("<I", raw[4:8])[0] == len(raw) - 8          # RIFF length is right
    at = raw.rindex(b"guan")
    size = struct.unpack("<I", raw[at + 4: at + 8])[0]
    block = raw[at + 8: at + 8 + size]
    assert size % 2 == 0 and at + 8 + size == len(raw)               # even length, and it is the last chunk
    text = block.decode("utf8")
    assert text.startswith("GUANO|Version: 1.0\n") and "\r" not in text
    assert "Note: first line\\nsecond line" in text                  # a line break inside a value is written as \n
    assert "User|Őrség: ő" in text                                   # UTF-8


def test_file_without_guano_and_with_other_chunks():
    d = Path(tempfile.mkdtemp())
    audio = make_wav(d / "moth.wav", odd=True)                       # odd number of bytes of audio: needs a pad byte
    text = b"Recorded at 21:30:00 24/10/2026 (UTC+7) by AudioMoth 24E144085F256B7C"
    comment = b"INFO" + chunk(b"ICMT", text)
    add_chunks(d / "moth.wav", [chunk(b"LIST", comment)], before_data=True)
    assert metadata.read(d / "moth.wav")["serial"] == "24E144085F256B7C"
    guano.write_copy(d / "moth.wav", d / "out.wav", {"Species Manual ID": "Hipposideros larvatus"})
    assert chunk_ids(d / "out.wav") == [b"fmt ", b"LIST", b"data", b"guan"]
    assert np.array_equal(sf.read(d / "out.wav", dtype="int16")[0], audio)
    m = metadata.read(d / "out.wav")                                 # Listen's own reader still sees both
    assert m["serial"] == "24E144085F256B7C" and m["time"] == "2026-10-24T21:30:00"
    assert guano.read_fields(d / "out.wav") == {"GUANO|Version": "1.0", "Species Manual ID": "Hipposideros larvatus"}


def test_second_write_replaces_and_can_remove():
    d = Path(tempfile.mkdtemp())
    make_wav(d / "a.wav", guano_text=EXISTING)
    guano.write_copy(d / "a.wav", d / "b.wav", {"Species Manual ID": "Myotis myotis"})
    guano.write_copy(d / "b.wav", d / "c.wav", {"Species Manual ID": "Myotis blythii", "PET|Gain": None})
    back = guano.read_fields(d / "c.wav")
    assert back["Species Manual ID"] == "Myotis blythii" and "PET|Gain" not in back
    assert chunk_ids(d / "c.wav").count(b"guan") == 1


def test_never_writes_over_the_original():
    d = Path(tempfile.mkdtemp())
    make_wav(d / "a.wav")
    before = (d / "a.wav").read_bytes()
    try:
        guano.write_copy(d / "a.wav", d / "a.wav", {"Species Manual ID": "x"})
        raise AssertionError("should have refused")
    except ValueError:
        pass
    assert (d / "a.wav").read_bytes() == before


def test_only_identified_recordings_are_exported():
    d = Path(tempfile.mkdtemp())
    for name in ("one.wav", "site/two.wav", "three.wav", "four.wav", "five.wav"):
        make_wav(d / name, guano_text=EXISTING if name == "one.wav" else None)
    s = survey_with(d, [
        {"file": "one.wav", "start": 0.0, "end": 0.2, "label": "Myotis myotis"},
        {"file": "one.wav", "start": 0.2, "end": 0.4, "label": "Myotis myotis"},
        {"file": "one.wav", "start": 0.4, "end": 0.5, "label": "Nyctalus noctula"},
        {"file": "one.wav", "start": 0.3, "end": 0.4, "suggestion": "Eptesicus serotinus", "confidence": 0.9},
        {"file": "one.wav", "start": 0.1, "end": 0.2, "suggestion": "Plecotus auritus", "confidence": 0.4},
        {"file": str(Path("site") / "two.wav"), "start": 0.0, "end": 0.2, "label": "Barbastella barbastellus"},
        {"file": "three.wav", "start": 0.0, "end": 0.2, "suggestion": "Myotis myotis", "confidence": 0.95},
        {"file": "four.wav", "start": 0.0, "end": 0.2, "label": "Unknown bat"},
        {"file": "five.wav", "start": 0.0, "end": 0.2, "label": "Plecotus austriacus"},
        {"file": "five.wav", "start": 0.2, "end": 0.4, "label": "Hypsugo savii"},
    ])
    s.context = {"survey": {"habitat": "edge", "method": "hand release", "height_m": 2.0}, "sites": {}}
    res = guano.export_labelled(s)
    assert res["files"] == 3 and not res["skipped"]
    out = d / "WildWard results" / "GUANO copies"
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.wav")) == ["five.wav", "one.wav", "site/two.wav"]
    one = guano.read_fields(out / "one.wav")
    assert one["Species Manual ID"] == "Myotis myotis, Nyctalus noctula"     # the dominant species first
    assert one["Species Auto ID"] == "Eptesicus serotinus"                  # only confident suggestions, unreviewed passes
    assert one["Timestamp"] == "2026-07-04T21:30:00+02:00" and one["Loc Position"] == "47.5 19.04"   # the detector's own
    assert one["Tags"] == "hand-release" and one["WildWard|Habitat"] == "edge"
    assert one["WildWard|Passes"] == "5" and one["WildWard|Reviewed Passes"] == "3"
    two = guano.read_fields(out / "site" / "two.wav")
    assert two["Original Filename"] == "two.wav" and "Species Auto ID" not in two


def test_a_guess_is_only_written_when_listen_had_a_choice():
    """With a few known species every call is forced into one of them, so the page shows no percentages below five."""
    d = Path(tempfile.mkdtemp())
    known = ["Myotis myotis", "Nyctalus noctula", "Barbastella barbastellus", "Plecotus auritus", "Hypsugo savii"]
    s = survey_with(d, [bat("a.wav", 0.01 * i, label=x) for i, x in enumerate(known)] + [bat("a.wav", 0.3, suggestion="Nyctalus noctula", confidence=0.95)])
    guess, auto = s.passes[-1], lambda: guano.fields_for(s, "a.wav", {}).get("Species Auto ID")
    assert auto() == "Nyctalus noctula"
    for flag in ("misfit", "unusual"):                                       # Listen itself says: the frequency does not fit
        guess[flag] = {"f_khz": 130.0}; assert auto() is None, flag
        guess[flag] = None
    s.passes[0]["label"] = "Unknown (not in library)"; assert auto() is None  # four species


MOTH = b"Recorded at 18:30:00 24/10/2026 (UTC) by AudioMoth 24E144085F256B7C"


def test_every_export_has_the_same_clock():
    """'Hours to add to the detector's clock' counts for the copies and for Whombat as it does for the tables."""
    d, files = Path(tempfile.mkdtemp()), ("moth.wav", "zulu.wav", "wrong.wav")
    make_wav(d / "moth.wav"); add_chunks(d / "moth.wav", [chunk(b"LIST", b"INFO" + chunk(b"ICMT", MOTH))])     # UTC, says its comment
    make_wav(d / "zulu.wav", guano_text="GUANO|Version: 1.0\nTimestamp: 2026-10-24T18:30:00Z")                 # UTC, says its GUANO
    make_wav(d / "wrong.wav", guano_text="GUANO|Version: 1.0\nTimestamp: 2026-10-24T18:30:00")                 # a clock that was set wrong
    s = survey_with(d, [bat(f, label="Myotis myotis") for f in files])
    s.files_meta, s.emb = {f: metadata.read(d / f) for f in files}, np.zeros((3, 1536), np.float32)

    def written(hours):
        s.set_context(None, {"clock_h": hours})
        out = Path(guano.export_labelled(s)["folder"])
        return [guano.read_fields(out / f) for f in files], {(r["date"], r["time"]) for r in whombat.build(s)[1]["data"]["recordings"]}

    copies, clock = written(0)
    assert [c["Timestamp"] for c in copies] == ["2026-10-24T18:30:00Z", "2026-10-24T18:30:00Z", "2026-10-24T18:30:00"], copies
    assert clock == {("2026-10-24", "18:30:00")} and not any("WildWard|Detector Timestamp" in c for c in copies)
    copies, clock = written(7)
    assert [c["Timestamp"] for c in copies] == ["2026-10-25T01:30:00+07:00", "2026-10-25T01:30:00+07:00", "2026-10-25T01:30:00"], copies
    assert clock == {("2026-10-25", "01:30:00")}
    assert [c.get("WildWard|Detector Timestamp") for c in copies] == [None, "2026-10-24T18:30:00Z", "2026-10-24T18:30:00"]   # nothing is lost
    assert written(-3.5)[0][0]["Timestamp"] == "2026-10-24T15:00:00-03:30"


def test_a_copy_goes_when_its_name_is_taken_back():
    d = Path(tempfile.mkdtemp())
    files = ["noise.wav", str(Path("site") / "cleared.wav"), "named.wav", "last.wav", "own.wav", "M00001.wav"]
    for f in files:
        make_wav(d / f)
    s = survey_with(d, [bat(f, label="Myotis myotis") for f in files])
    res = guano.export_labelled(s); out = Path(res["folder"])
    assert res["files"] == 6 and res["removed"] == 0
    s.passes[0]["label"] = "Not a bat"
    for p in s.passes[1:]:
        p["label"] = p["label"] if p["file"] == "named.wav" else None
    (d / "last.wav").unlink()                                                # now the copy is all that is left of it
    make_wav(d / "M00001.wav", seconds=0.7)                                  # here too: the next memory card has the same file names
    make_wav(out / "own.wav")                                                # a file of the user's own, without Listen's mark
    (out / "mine").mkdir(); (out / "mine" / "noise.wav").write_bytes((out / "noise.wav").read_bytes())      # a copy the user put away
    res = guano.export_labelled(s)
    assert res["files"] == 1 and res["removed"] == 2 and not res["skipped"], res
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.wav")) == ["M00001.wav", "last.wav", "mine/noise.wav", "named.wav", "own.wav"]
    assert all((d / f).exists() for f in files if f != "last.wav") and guano.export_labelled(s)["removed"] == 0


# ---------- names and tables ----------

def test_copies_go_with_their_recordings():
    from test_scan import folder, scan
    d = folder(("a.wav", dict(bats=[(.5, 50)])), ("b.wav", dict(bats=[(.5, 90)]))); s = scan(d); s.label([0], "Myotis muricola"); s.label([1], "Hipposideros larvatus"); copies = d / "WildWard results" / "GUANO copies"; guano.export_labelled(s)
    said = lambda: {p.relative_to(copies).as_posix(): guano.read_fields(p)["Species Manual ID"] for p in copies.rglob("*.wav")}
    (d / "a.wav").rename(d / "c"); (d / "b.wav").rename(d / "a.wav"); (d / "c").rename(d / "b.wav"); os.utime(d / "a.wav", (1, 1)); s = Survey(d); s.follow_moves(); assert said() == {"a.wav": "Hipposideros larvatus", "b.wav": "Myotis muricola"}
    (d / "River").mkdir(); (d / "b.wav").rename(d / "River" / "b.wav"); s = Survey(d); s.follow_moves(); assert said() == {"a.wav": "Hipposideros larvatus", "River/b.wav": "Myotis muricola"}
    if os.name == "nt":   # the same folder in another spelling is the same folder
        (d / "River").rename(d / "RIVER"); s = Survey(d); s.follow_moves(); assert guano.export_labelled(s)["removed"] == 0 and len(said()) == 2
    x, sr = sf.read(d / "a.wav"); sf.write(d / "a.wav", x[::-1], sr, subtype="PCM_16"); s = scan(d); s.label([p["id"] for p in s.passes if p["file"] == "a.wav"], "Kerivoula papillosa"); guano.export_labelled(s)
    assert sorted((n.split(" ")[0], x) for n, x in said().items() if n.startswith("a")) == [("a", "Hipposideros larvatus"), ("a.wav", "Kerivoula papillosa")], said()   # the old copy is all that is left of that bat


def test_a_copy_that_is_all_that_is_left_is_never_written_over():
    from test_scan import folder, recording, scan
    d = folder(("M1.wav", dict(bats=[(.5, 45)]))); s = scan(d); s.label([0], "Myotis muricola"); copies = d / "WildWard results" / "GUANO copies"; guano.export_labelled(s); (d / "M1.wav").unlink(); s = Survey(d); s.scan(progress=lambda m: None, again=True)
    recording(d / "M1.wav", [(.5, 110)], seed=5); s = scan(d); s.label([0], "Hipposideros larvatus"); guano.export_labelled(s); assert sorted(guano.read_fields(p)["Species Manual ID"] for p in copies.glob("*.wav")) == ["Hipposideros larvatus", "Myotis muricola"]


def test_the_copy_of_a_recording_that_is_flac_now():
    from test_scan import folder, scan
    d = folder(("a.wav", dict(bats=[(.5, 45)]))); s = scan(d); s.label([0], "Myotis muricola"); copies = d / "WildWard results" / "GUANO copies"; guano.export_labelled(s); x, sr = sf.read(d / "a.wav", dtype="int16"); sf.write(d / "a.flac", x, sr); (d / "a.wav").unlink()
    s = Survey(d); s.follow_moves(); assert s.passes[0]["file"] == "a.flac" and s.passes[0]["label"] and [p.name for p in copies.iterdir()] == ["a.wav"]; s.label([0], "Pipistrellus javanicus"); assert guano.export_labelled(s)["removed"] == 1 and not list(copies.iterdir())


def test_a_genus_has_one_name_in_every_table():
    d = Path(tempfile.mkdtemp()); make_wav(d / "a.wav")
    unsure = {"suggestion": "Myotis muricola", "confidence": 0.41, "genus": "Myotis", "genus_confidence": 0.93}      # sure of the genus only
    s = survey_with(d, [bat("a.wav", 0.0, label="Myotis", calls=CALLS[:1]), bat("a.wav", 0.1, calls=CALLS[:1], **unsure), bat("a.wav", 0.2, **unsure)])
    out = report.export(s); assert not out["problems"], out["problems"]
    assert [r["species"] for r in table(out["csv"])] == ["Myotis sp."] * 3 and [r["species"] for r in table(out["calls"])] == ["Myotis sp."] * 2
    assert [(r["species"], r["reviewed_passes"], r["suggested_passes"]) for r in table(out["activity"])] == [("Myotis sp.", "1", "2")]
    page = Path(out["report"]).read_text(encoding="utf8")
    assert re.findall(r"<tr><td><i>(.*?)</i></td><td>(\d+)</td><td>(\d+)</td></tr>", page) == [("Myotis sp.", "1", "2")] and "muricola" not in page
    assert [(r["scientificName"], r["taxonRank"]) for r in table(out["occurrences"])] == [("Myotis", "genus")]      # databases want the plain name


def test_only_names_of_bats_go_to_other_databases():
    good = {"Myotis": "genus", "Myotis cf. muricola": "species", "Rhinolophus affinis superans": "subspecies", "Ia io": "species", "Chaerephon plicatus": "species"}
    bad = ["Bat", "Feeding buzz", "Horseshoe bat", "Not sure", "Novonycteris asiatica", "Vespertilionidae"]
    d = Path(tempfile.mkdtemp()); make_wav(d / "a.wav")
    s = survey_with(d, [bat("a.wav", 0.01 * i, label=x) for i, x in enumerate([*good, *bad])])
    s.reference = {"species": ["Novonycteris asiatica"], "y": []}            # written like a bat and in the user's own library, but in no list
    out = report.export(s); assert not out["problems"], out["problems"]
    assert {r["scientificName"]: r["taxonRank"] for r in table(out["occurrences"])} == good
    assert out["left_out"] == bad                                            # and the export page says so
    tags = json.loads(Path(out["whombat"]["annotations"]).read_text(encoding="utf8"))["data"]["tags"]
    assert {t["value"] for t in tags} == set(good)
    # every bat the program itself knows by name is in the list
    assert all(map(names.is_bat_genus, engine.OPEN_AIR_GENERA)) and all(names.scientific(x) for r in engine.REGIONS.values() for x in r["species"])


# ---------- Whombat ----------

def project_for(te: int = 1):
    d = Path(tempfile.mkdtemp())
    make_wav(d / "night1" / "a.wav", seconds=0.5 * te, guano_text=EXISTING)   # a slowed file is te times longer
    make_wav(d / "b.wav", seconds=0.5 * te)
    a = str(Path("night1") / "a.wav")
    s = survey_with(d, [
        {"file": a, "start": 0.05, "end": 0.30, "label": "Rhinolophus hipposideros", "calls": CALLS},
        {"file": a, "start": 0.35, "end": 0.45, "suggestion": "Myotis myotis", "confidence": 0.99, "calls": CALLS[:1]},
        {"file": "b.wav", "start": 0.0, "end": 0.2, "label": "Myotis", "calls": []},
        {"file": "b.wav", "start": 0.2, "end": 0.9, "label": "Unknown bat", "calls": CALLS[:1]},
    ], te)
    s.files_meta = {a: metadata.read(d / a)}
    return s, whombat.build(s)[:2]


def test_whombat_references_all_resolve():
    s, (dataset, project) = project_for()
    p = project["data"]
    assert project["version"] == dataset["version"] == "1.1.0"
    assert p["collection_type"] == "annotation_project" and dataset["data"]["collection_type"] == "dataset"
    recs = {r["uuid"] for r in p["recordings"]}
    clips = {c["uuid"] for c in p["clips"]}
    events = {e["uuid"] for e in p["sound_events"]}
    anns = {a["uuid"] for a in p["sound_event_annotations"]}
    tags = {t["id"] for t in p["tags"]}
    every = [x["uuid"] for k in ("recordings", "clips", "sound_events", "sound_event_annotations", "clip_annotations", "tasks")
             for x in p[k]] + [p["uuid"]]
    assert len(every) == len(set(every)) and all(uuid.UUID(u) for u in every)
    assert all(c["recording"] in recs for c in p["clips"]) and all(e["recording"] in recs for e in p["sound_events"])
    assert all(a["sound_event"] in events for a in p["sound_event_annotations"])
    assert all(t["clip"] in clips for t in p["tasks"]) and len(p["tasks"]) == len(p["clips"]) == 4
    for ca in p["clip_annotations"]:
        assert ca["clip"] in clips and all(x in anns for x in ca["sound_events"]) and all(t in tags for t in ca.get("tags", []))
    assert all(t in tags for a in p["sound_event_annotations"] for t in a.get("tags", []))
    assert dataset["data"]["recordings"] == p["recordings"]
    json.dumps(project)                                               # plain JSON types only


def test_whombat_recordings_and_boxes():
    s, (_, project) = project_for()
    p = project["data"]
    rec = next(r for r in p["recordings"] if r["path"] == "night1/a.wav")    # forward slashes, relative to the survey folder
    assert rec["samplerate"] == SR and rec["channels"] == 1 and abs(rec["duration"] - 0.5) < 1e-6
    assert rec["date"] == "2026-07-04" and rec["time"] == "21:30:00" and rec["latitude"] == 47.5 and "time_expansion" not in rec
    fm, cf, other = (e["geometry"]["coordinates"] for e in p["sound_events"][:3])
    assert p["sound_events"][0]["geometry"]["type"] == "BoundingBox"
    assert abs(fm[0] - (0.05 + 0.010 - 0.0005)) < 1e-6 and abs(fm[2] - (0.05 + 0.010 + 0.004 + 0.0005)) < 1e-6   # seconds in the recording
    assert fm[1] == 39_000 and fm[3] == 81_000                               # hertz, with the 1 kHz margin
    assert cf[3] - cf[1] == 2_000                                            # a flat call still gets a box with height
    for box in (e["geometry"]["coordinates"] for e in p["sound_events"]):
        assert 0 <= box[0] < box[2] <= 0.5 + 1e-9 and 0 <= box[1] < box[3] <= SR / 2
    clip = p["clips"][3]                                                     # a pass that runs past the end of the file
    assert clip["end_time"] <= 0.5


def test_whombat_only_a_persons_labels_become_tags():
    s, (_, project) = project_for()
    p = project["data"]
    assert sorted((t["key"], t["value"]) for t in p["tags"]) == [("genus", "Myotis"), ("species", "Rhinolophus hipposideros")]
    assert "Myotis myotis" not in json.dumps(project)                        # the model's suggestion stays out
    tag = {(t["key"], t["value"]): t["id"] for t in p["tags"]}
    ca = p["clip_annotations"]
    assert ca[0]["tags"] == [tag[("species", "Rhinolophus hipposideros")]] and "tags" not in ca[1]
    assert ca[2]["tags"] == [tag[("genus", "Myotis")]]
    assert "tags" not in ca[3] and "Unknown bat" in ca[3]["notes"][0]["message"]
    by_event = {a["sound_event"]: a for a in p["sound_event_annotations"]}
    first = [by_event[e["uuid"]] for e in p["sound_events"][:3]]
    assert "tags" in first[0] and "tags" in first[1] and "tags" not in first[2]     # not the second bat's call
    states = [[b["state"] for b in t["status_badges"]] for t in p["tasks"]]
    assert states == [["completed"], [], ["completed"], ["completed"]]


def test_whombat_same_ids_every_time_and_time_expansion():
    s, (d1, p1) = project_for()
    d2, p2 = whombat.build(s)[:2]
    strip = lambda o: json.dumps({k: v for k, v in o["data"].items() if k != "created_on"}, sort_keys=True)
    assert strip(p1) == strip(p2) and strip(d1) == strip(d2)
    s10, (_, p10) = project_for(te=10)
    rec = p10["data"]["recordings"][0]
    assert rec["time_expansion"] == 10.0 and rec["samplerate"] == SR * 10 and abs(rec["duration"] - 0.5) < 1e-6
    assert len(p10["data"]["clips"]) == 4 and len(p10["data"]["sound_events"]) == 5


def test_whombat_leaves_out_what_cannot_be_valid():
    d = Path(tempfile.mkdtemp())
    make_wav(d / "a.wav")                                                    # half a second long
    make_wav(d / "b.wav")
    late = [{"t_start": 0.19, "duration_ms": 5.0, "f_min_khz": 40.0, "f_max_khz": 60.0, "main_bat": "yes"},
            {"t_start": 0.01, "duration_ms": 5.0, "f_min_khz": 250.0, "f_max_khz": 260.0, "main_bat": "yes"}]
    s = survey_with(d, [
        {"file": "a.wav", "start": 0.1, "end": 0.3, "label": "Myotis myotis", "calls": CALLS[:1]},
        {"file": "a.wav", "start": 0.4, "end": 0.9, "label": "Myotis myotis", "calls": late},   # runs past the end
        {"file": "b.wav", "start": 0.7, "end": 0.9, "label": "Myotis myotis", "calls": CALLS[:1]},   # wholly past the end
    ])
    p = whombat.build(s)[1]["data"]
    assert [r["path"] for r in p["recordings"]] == ["a.wav"]                 # a recording with no valid clip is not listed
    assert [(c["start_time"], c["end_time"]) for c in p["clips"]] == [(0.1, 0.3), (0.4, 0.5)]
    assert len(p["sound_events"]) == 1                                       # the call past the end and the one above 192 kHz are dropped
    for c in p["clips"]:
        assert c["start_time"] < c["end_time"]
    for e in p["sound_events"]:
        b = e["geometry"]["coordinates"]
        assert b[0] < b[2] and b[1] < b[3]
    assert all(len(x["sound_events"]) <= 1 for x in p["clip_annotations"])


def test_export_writes_both_files():
    s, _ = project_for()
    res = whombat.export(s)
    project = json.loads(Path(res["annotations"]).read_text(encoding="utf8"))
    dataset = json.loads(Path(res["dataset"]).read_text(encoding="utf8"))
    assert res["recordings"] == 2 and res["clips"] == 4 and res["tagged_clips"] == 2 and res["sound_events"] == 5
    assert project["data"]["name"].endswith("(WildWard Listen)") and dataset["data"]["name"] == s.folder.name


def test_whombat_goes_on_without_a_recording_that_is_gone():
    d = Path(tempfile.mkdtemp()); there = ["a.wav", *(f"gone {i}.wav" for i in range(7))]
    make_wav(d / "a.wav"); (d / "gone 0.wav").write_bytes(b"RIFF")            # one is damaged, the others were moved or deleted since the scan
    s = survey_with(d, [bat(f, label="Myotis myotis") for f in there])
    out = report.export(s)
    assert out["whombat"]["recordings"] == out["whombat"]["clips"] == 1 and Path(out["whombat"]["annotations"]).exists()
    assert out["problems"] == ["Not in the Whombat files, because they can no longer be opened: gone 0.wav, gone 1.wav, gone 2.wav, gone 3.wav, gone 4.wav (+2)"]
    s.passes = s.passes[:1]; assert not report.export(s)["problems"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
