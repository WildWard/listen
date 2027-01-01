"""Tests for reading recordings and keeping the user's work safe. They make their own small recordings and use a
stand-in for the Perch model, so they need neither a download nor much time.

Run with:  python -m pytest tests      or      python tests/test_scan.py
"""
import csv
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from listen import calls, count, detect, embed, engine, guano, metadata, names, reference, report, server, timestamps  # noqa: E402

RNG = np.random.default_rng(3)


def fake_embed(windows, batch=16, progress=None):
    """Something like Perch: windows that sound alike get vectors that lie close together."""
    out = np.zeros((len(windows), 1536), np.float32)
    for i, w in enumerate(windows):
        p = np.abs(np.fft.rfft(w[:131072])).reshape(-1)[:65536].reshape(1024, 64).max(axis=1)
        out[i, :1024] = p / (np.linalg.norm(p) + 1e-9)
    return out


embed.embed, embed.ready = fake_embed, lambda: None


def recording(path: Path, bats: list[tuple[float, float]], seconds: float = 3.0, sr: int = 384_000, duty: float = .1,
              ms: float = 10, channels: int = 1, channel: int = 0, seed: int = 0, n_calls: int = 8) -> Path:
    """bats: (start second, kHz) of a pass of n_calls flat calls. duty: the share of the time the bat is on air."""
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 0.002, (int(seconds * sr), channels))
    n = int(ms / 1000 * sr)
    for t0, khz in bats:
        for k in range(n_calls):
            a = int((t0 + k * ms / 1000 / duty) * sr)
            if a + n < len(x):
                x[a:a + n, channel] += 0.3 * signal.windows.tukey(n, .2) * np.sin(2 * np.pi * khz * 1000 * np.arange(n) / sr)
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, x, sr, subtype="PCM_16")
    return path


def folder(*files) -> Path:
    d = Path(tempfile.mkdtemp())
    for name, kw in files:
        recording(d / name, **kw)
    return d


def scan(d: Path, te: int = 1, **kw) -> engine.Survey:
    s = engine.Survey(d, te)
    s.scan(progress=lambda m: None, **kw)
    return s


def f_chars(s) -> list:
    return [p["measures"].get("f_char_khz") for p in s.passes]


# ---------- reading and measuring ----------

def test_frequencies_are_right_at_every_sample_rate():
    """A 192 kHz file must not be read in the mirror image above 96 kHz."""
    for sr in (192_000, 250_000, 256_000, 384_000, 500_000):
        for khz in (35, 55, 75, 90):
            d = folder(("a.wav", dict(bats=[(.5, khz)], sr=sr)))
            s = scan(d)
            assert len(s.passes) == 1, (sr, khz, len(s.passes))
            assert abs(f_chars(s)[0] - khz) < 1.5 and abs(s.passes[0]["peak_khz"] - khz) < 1.5, (sr, khz, f_chars(s), s.passes[0]["peak_khz"])


def test_a_bat_that_calls_most_of_the_time_keeps_its_tone():
    for duty in (.3, .5, .65):
        s = scan(folder(("a.wav", dict(bats=[(0, 80)], duty=duty, ms=40, n_calls=int(3 * duty / .04)))))   # from the first second to the last
        assert len(s.passes) == 1 and abs(f_chars(s)[0] - 80) < 1.5 and s.passes[0]["measures"]["shape"] == "CF", (duty, f_chars(s))


def test_flac_upper_case_and_other_formats():
    d = folder(("a.flac", dict(bats=[(.5, 60)])), ("b.WAV", dict(bats=[(.5, 60)])), ("sub/c.Wav", dict(bats=[(.5, 60)])))
    (d / "d.mp3").write_bytes(b"x")
    s = scan(d)
    assert sorted(p["file"].replace("\\", "/") for p in s.passes) == ["a.flac", "b.WAV", "sub/c.Wav"]
    assert [k["file"] for k in s.skipped] == ["d.mp3"] and "FLAC" in s.skipped[0]["reason"]


def test_second_microphone_counts_and_the_same_bat_counts_once():
    d = Path(tempfile.mkdtemp())
    recording(d / "only_right.wav", [(.5, 60)], channels=2, channel=1)
    x, sr = sf.read(recording(d / "both.wav", [(.5, 60)], channels=2))
    x[:, 1] += x[:, 0] * .5
    sf.write(d / "both.wav", x, sr, subtype="PCM_16")
    s = scan(d)
    assert [(p["file"], p["channel"]) for p in s.passes] == [("both.wav", 0), ("only_right.wav", 1)]
    assert abs(s.passes[1]["measures"]["f_char_khz"] - 60) < 1.5


def test_long_recording_same_passes_as_short_pieces():
    """A long file is read a minute at a time. A pass on the edge between two blocks must come out whole, once."""
    bats = [(1, 50), (59.8, 70), (100, 60), (119.96, 80), (150, 45)]
    s = scan(folder(("long.wav", dict(bats=bats, seconds=155, sr=192_000))))
    assert len(s.passes) == 5, [(p["start"], p["end"]) for p in s.passes]
    for p, (t, khz) in zip(s.passes, bats):
        assert abs(p["start"] - t) < .02 and abs(p["measures"]["f_char_khz"] - khz) < 1.5, (p["start"], t, p["measures"])


def test_nonstop_activity_is_cut_into_reviewable_passes():
    s = scan(folder(("busy.wav", dict(bats=[(.2 + i * .75, 60) for i in range(18)], seconds=15, duty=.12))))
    assert len(s.passes) >= 3 and all(p["end"] - p["start"] <= detect.MAX_PASS_S + .1 for p in s.passes)


def test_damaged_metadata_and_bad_files_never_stop_a_scan():
    d = folder(("good.wav", dict(bats=[(.5, 60)])), ("odd.wav", dict(bats=[(.5, 60)])))
    (d / "broken.wav").write_bytes(b"RIFF1234WAVE")
    (d / "empty.wav").write_bytes(b"")
    raw = (d / "odd.wav").read_bytes()
    text = b"GUANO|Version: 1.0\nTE: inf\nTimestamp: 2026-99-99\nLoc Position: north"
    import struct
    raw += b"guan" + struct.pack("<I", len(text)) + text + (b"\0" if len(text) % 2 else b"")
    (d / "odd.wav").write_bytes(raw[:4] + struct.pack("<I", len(raw) - 8) + raw[8:])
    s = scan(d)
    assert len(s.passes) == 2 and {k["file"] for k in s.skipped} == {"broken.wav", "empty.wav"}


def test_constant_tone_is_read_from_the_tone():
    """A leaf-nosed bat: 100 kHz held for 4 ms, then a sweep down to 85. Its frequency is 100, not somewhere in the sweep."""
    sr = 384_000
    f = np.r_[np.full(int(.0040 * sr), 100e3), np.linspace(100e3, 85e3, int(.0018 * sr))]
    call = .3 * signal.windows.tukey(len(f), .1) * np.sin(2 * np.pi * np.cumsum(f) / sr)
    x = np.random.default_rng(1).normal(0, .002, sr)
    for k in range(8):
        x[40_000 + k * 20_000: 40_000 + k * 20_000 + len(call)] += call
    s = calls.summarise(calls.measure_calls(x.astype(np.float32), sr))
    assert s["shape"] == "CF-FM" and abs(s["f_char_khz"] - 100) < 1, s


def test_a_horseshoe_call_that_rises_into_its_tone_is_a_tone():
    """Up from 70 to 81 kHz in 4 ms, 81 kHz for 35 ms, down to 66: the outline of most horseshoe bats. Until 0.5 this could read as a vesper bat."""
    sr = 384_000
    f = np.r_[np.linspace(70e3, 81e3, int(.004 * sr)), np.full(int(.035 * sr), 81e3), np.linspace(81e3, 66e3, int(.003 * sr))]
    call = .3 * signal.windows.tukey(len(f), .05) * np.sin(2 * np.pi * np.cumsum(f) / sr)
    x = np.random.default_rng(1).normal(0, .002, sr)
    for k in range(6):
        x[30_000 + k * 50_000: 30_000 + k * 50_000 + len(call)] += call
    s = calls.summarise(calls.measure_calls(x.astype(np.float32), sr))
    assert s["shape"] == "CF-FM" and abs(s["f_char_khz"] - 81) < 1 and "horseshoe" in calls.sound_type(s)["hint"], s


def test_two_calls_without_a_pause_are_still_a_tone_and_a_sweep_is_not():
    sr, mk = 384_000, lambda f: .3 * signal.windows.tukey(len(f), .05) * np.sin(2 * np.pi * np.cumsum(f) / 384_000)
    ramp = lambda a, b, ms: np.linspace(a * 1e3, b * 1e3, int(ms / 1000 * sr))
    double = np.r_[ramp(74, 81, 2), ramp(81, 81, 17), ramp(81, 66, 2), ramp(66, 81, 2), ramp(81, 81, 17), ramp(81, 66, 2)]
    pipistrelle = np.r_[ramp(80, 44, 2), ramp(44, 40, 10)]          # falls into a nearly flat tail: a sweep, not a tone
    for f, tone in ((double, True), (pipistrelle, False)):
        x = np.random.default_rng(1).normal(0, .002, sr)
        for k in range(6):
            x[30_000 + k * 50_000: 30_000 + k * 50_000 + len(f)] += mk(f)
        s = calls.summarise(calls.measure_calls(x.astype(np.float32), sr))
        assert (s["shape"] in ("CF", "CF-FM")) == tone, s


# ---------- keeping the user's work ----------

def test_rescan_keeps_labels_and_pictures_match():
    d = folder(("b_20261024_213000.wav", dict(bats=[(.5, 50), (1.9, 90)])))
    s = scan(d)
    assert len(s.passes) == 2
    s.label([0], "Myotis muricola"); s.label([1], "Hipposideros larvatus")
    old_media = s.media
    recording(d / "a_20261024_200000.wav", [(.5, 120)])
    s = engine.Survey(d)
    s.scan(progress=lambda m: None, again=True)
    got = {(p["file"], round(p["measures"]["f_char_khz"], -1)): p["label"] for p in s.passes}
    assert got == {("a_20261024_200000.wav", 120): None, ("b_20261024_213000.wav", 50): "Myotis muricola", ("b_20261024_213000.wav", 90): "Hipposideros larvatus"}
    assert "2 of your 2 labels" in s.notice and s.media != old_media and not old_media.exists()
    assert len(list((d / ".wildward" / "backup").glob("*.json"))) == 1
    assert [p["label"] for p in engine.Survey(d).passes] == [p["label"] for p in s.passes]


def test_new_recordings_are_added_without_touching_the_rest():
    d = folder(("a.wav", dict(bats=[(.5, 50)])))
    s = scan(d); s.label([0], "Myotis muricola")
    recording(d / "0_first_by_name.wav", [(.5, 90)])
    s = engine.Survey(d)
    assert s.pending() == ["0_first_by_name.wav"]
    before = (s.media / "0.png").read_bytes()
    s.scan(progress=lambda m: None)
    assert [(p["id"], p["file"], p["label"]) for p in s.passes] == [(0, "a.wav", "Myotis muricola"), (1, "0_first_by_name.wav", None)]
    assert (s.media / "0.png").read_bytes() == before and (s.media / "1.png").exists() and len(s.emb) == 2 and not s.pending()


def test_wrong_time_expansion_can_be_corrected():
    d = Path(tempfile.mkdtemp())
    x, sr = sf.read(recording(d / "x.wav", [(.5, 60)]))
    sf.write(d / "x.wav", x, sr // 10, subtype="PCM_16")   # the same sound, stored ten times slower
    app = server.App()

    def open_(te, rescan=False):
        assert "ok" in app.open(str(d), te, rescan), app.log
        while app.state == "scanning":
            threading.Event().wait(.02)
        return app.survey
    assert not open_(1).passes and app.survey.skipped
    s = open_(10)
    assert len(s.passes) == 1 and s.time_expansion == 10 and abs(f_chars(s)[0] - 60) < 1.5
    s.label([0], "Myotis muricola")
    s = open_(12, rescan=True)   # another factor: the same moment has another time, the label still finds it
    assert s.time_expansion == 12 and [p["label"] for p in s.passes] == ["Myotis muricola"]


def test_a_stopped_or_crashed_scan_goes_on():
    d = folder(*[(f"{i}.wav", dict(bats=[(.5, 40 + 10 * i)])) for i in range(6)])
    engine.BATCH_WINDOWS, old = 2, engine.BATCH_WINDOWS
    read = []
    real = engine.Survey._read_file

    def crash(self, rel, *a):
        read.append(rel)
        if len(read) == 5:
            raise KeyboardInterrupt   # the power goes
        return real(self, rel, *a)
    engine.Survey._read_file = crash
    try:
        try:
            scan(d)
            raise AssertionError("should have stopped")
        except KeyboardInterrupt:
            pass
        assert not (d / ".wildward" / "survey.json").exists()
        with open(d / ".wildward" / "scan" / "files.jsonl", "ab") as f:
            f.write(b'{"file": "4.wav", "pas')   # half a line, as a crash leaves it
        read[:] = ["-"] * 100
        s = scan(d)
    finally:
        engine.Survey._read_file, engine.BATCH_WINDOWS = real, old
    assert read[100:] == ["4.wav", "5.wav"], read[100:]
    assert [round(f) for f in f_chars(s)] == [40, 50, 60, 70, 80, 90] and len(s.emb) == 6
    fresh = scan(folder(*[(f"{i}.wav", dict(bats=[(.5, 40 + 10 * i)])) for i in range(6)]))
    assert np.allclose(s.emb, fresh.emb) and not (d / ".wildward" / "scan").exists()


def test_recordings_moved_while_a_scan_is_stopped_count_once():
    d = folder(*((f"n{i}.wav", dict(bats=[(.5, 40 + 7 * i)], seed=i)) for i in range(5))); s = engine.Survey(d)
    s.scan(progress=lambda m: None, report=lambda n, total, left: setattr(s, "stop", n == 3)); (d / "River").mkdir()
    for f in list(d.glob("*.wav")): f.rename(d / "River" / f.name)
    s = scan(d); assert sorted(p["file"] for p in s.passes) == [str(Path("River") / f"n{i}.wav") for i in range(5)] and len(s.emb) == 5, [p["file"] for p in s.passes]
    want = {p["file"]: p["measures"]["f_char_khz"] for p in s.passes}; assert all(abs(want[str(Path("River") / f"n{i}.wav")] - (40 + 7 * i)) < 1.5 for i in range(5)), want
    fresh = folder(*((f"n{i}.wav", dict(bats=[(.5, 40 + 7 * i)], seed=i)) for i in range(5))); f = scan(fresh)   # every pass has its own picture, not its neighbour's
    pics = {p["file"]: (f.media / f"{p['id']}.png").read_bytes() for p in f.passes}; assert len(set(pics.values())) == 5
    assert all((s.media / f"{p['id']}.png").read_bytes() == pics[Path(p["file"]).name] for p in s.passes)


def test_a_broken_save_falls_back_to_the_copy_before():
    d = folder(("a.wav", dict(bats=[(.5, 50), (1.9, 90)])))
    s = scan(d); s.label([0], "Myotis muricola"); s.label([1], "Hipposideros larvatus")
    p = d / ".wildward" / "survey.json"
    p.write_bytes(p.read_bytes()[:200])
    s = engine.Survey(d)
    assert [x["label"] for x in s.passes] == ["Myotis muricola", None] and "damaged" in s.notice


def test_old_surveys_still_open():
    """Surveys saved by version 0.5 had the calls inside survey.json and no list of files."""
    d = folder(("a.wav", dict(bats=[(.5, 50)])))
    s = scan(d); s.label([0], "Myotis muricola")
    w = d / ".wildward"
    j = json.loads((w / "survey.json").read_text(encoding="utf8"))
    j["passes"][0]["calls"] = s.passes[0]["calls"]
    for k in ("files", "media", "data", "lost"):
        j.pop(k)
    j["passes"][0].pop("channel")
    (w / "survey.json").write_text(json.dumps(j, indent=1), encoding="utf8"); [x.unlink() for x in w.glob("calls*.jsonl")]; next(w.glob("embeddings*.npy")).replace(w / "embeddings.npy"); (w / "survey.previous.json").unlink()
    s = engine.Survey(d)
    assert s.passes[0]["label"] == "Myotis muricola" and s.passes[0]["calls"] and not s.pending() and s.big_spectrogram(0).exists()
    out = report.export(s); assert not out["problems"], out["problems"]
    again = engine.Survey(d)                              # and the measured calls are still there the next time
    assert again.passes[0]["calls"] == s.passes[0]["calls"] and list((w / "backup").glob("*.json"))


# ---------- not a bat, undo, exports ----------

def test_not_a_bat_goes_nowhere():
    d = folder(("20261024_213000.wav", dict(bats=[(.5, 50), (1.9, 90)])))
    s = scan(d)
    s.label([0], " Noise "); s.label([1], "Myotis muricola")
    assert s.passes[0]["label"] == names.NOT_A_BAT and s.known_species() == ["Myotis muricola"]
    out = report.export(s)
    assert not out["problems"] and out["n_occurrences"] == 1
    text = lambda k: Path(out[k]).read_text(encoding="utf-8-sig")
    assert "Not a bat" not in text("occurrences") and "Not a bat" not in text("activity") and "Not a bat" in text("csv")
    assert sum(sum(h.values()) for h in s.summary()["activity"].values()) == 1
    s.label([1], "rain")
    assert guano.export_labelled(s)["files"] == 0 and report.export(s)["n_occurrences"] == 0


def test_undo_and_self_check():
    d = folder(("a.wav", dict(bats=[(.5, 50), (1.9, 90)])))
    s = scan(d)
    s.passes[0] |= {"suggestion": "Myotis muricola", "confidence": .9}
    s.label([0], "Myotis horsfieldii")
    assert s.self_check()["right"] == 0 and s.self_check()["genus_right"] == 1
    s.label([0], "Myotis muricola")
    assert s.self_check()["right"] == 1   # the corrected label counts
    s.label([0, 1], None, labels=[None, "Myotis muricola"])
    assert [p["label"] for p in s.passes] == [None, "Myotis muricola"] and s.self_check() is None


def test_activity_table_has_effort_and_empty_nights():
    d = folder(("Site A/20261024_213000.wav", dict(bats=[(.5, 50)])), ("Site A/20261025_003000.wav", dict(bats=[(.5, 50)])),
               ("Site A/20261025_213000.wav", dict(bats=[])), ("Site B/20261024_213000.wav", dict(bats=[(.5, 90)])))
    s = scan(d)
    s.label([p["id"] for p in s.passes], "Myotis muricola")
    rows = [(r["site"], r["night"], r["species"], r["reviewed_passes"], r["recordings"]) for r in report.activity_rows(s)]
    assert rows == [("Site A", "2026-10-24", "Myotis muricola", 2, 2), ("Site A", "2026-10-25", "", 0, 1), ("Site B", "2026-10-24", "Myotis muricola", 1, 1)], rows


def test_activity_table_says_what_it_leaves_out():
    """A night on which only Listen said "not a bat", and nobody looked, must not read like a night without bats."""
    d = folder(("A/20261024_213000.wav", dict(bats=[(.5, 50), (1.9, 90)])), ("A/20261025_213000.wav", dict(bats=[(.5, 50), (1.9, 90)])),
               ("A/20261026_213000.wav", dict(bats=[])))
    s = scan(d)
    first, second = ([p for p in s.passes if day in p["file"]] for day in ("1024", "1025"))
    assert len(first) == len(second) == 2
    for p in (first[0], *second):
        p["suggestion"] = names.NOT_A_BAT
    first[1]["suggestion"] = "Myotis muricola"
    rows = lambda: [(r["night"], r["species"], r["suggested_passes"], r["unchecked_not_counted"]) for r in report.activity_rows(s)]
    assert rows() == [("2026-10-24", "Myotis muricola", 1, 1), ("2026-10-25", "", 0, 2), ("2026-10-26", "", 0, 0)], rows()
    second[0]["label"], second[1]["label"] = names.NOT_A_BAT, "Myotis muricola"   # somebody has looked
    assert rows()[1] == ("2026-10-25", "Myotis muricola", 0, 0), rows()
    assert "unchecked_not_counted" in Path(report.export(s)["activity"]).read_text(encoding="utf-8-sig").splitlines()[0]


def test_a_sure_genus_is_a_bat():
    """Four Myotis share the votes and "Not a bat", or "Unknown", has the most of any single answer. Then the page must not say one thing and the tables another."""
    for other in (names.NOT_A_BAT, names.UNKNOWN):
        four_myotis_against(other)


def four_myotis_against(other):
    s, rng = engine.Survey(folder()), np.random.default_rng(1)
    kinds = [other] + ["Myotis " + x for x in ("muricola", "horsfieldii", "siligorensis", "ater")]
    m = {"f_char_khz": 50., "f_start_khz": 60., "f_end_khz": 45., "duration_ms": 5., "bandwidth_khz": 15., "slope_khz_ms": 3., "shape": "FM", "n_calls": 5}
    s.passes = [{"id": i, "file": "a.wav", "label": kinds[i % 5] if i < 30 else None, "suggestion": None, "confidence": None, "measures": dict(m), "sound": {"type": "FM"}} for i in range(60)]
    s.emb = rng.normal(0, .2, (60, 1536)).astype(np.float32)
    for i in range(60):
        for j in ([i % 5] if i < 30 else range(5)):
            s.emb[i, j * 40:j * 40 + 40] += 1 if i < 30 else .67 if j == 0 else .6
    s.suggest()
    open_ = [p for p in s.passes if not p["label"]]
    assert any(p["top"][0][0] == other and p["genus"] == "Myotis" for p in open_), "the case does not come up, make it again"
    assert not [p for p in open_ if not names.is_taxon(p["suggestion"]) and p["genus"]]


def made_up_nights(nights=(400, 400), bats=.2, seed=0):
    """A survey without recordings: evenings at the river, each one full of bats at the start."""
    s, rng = engine.Survey(folder()), np.random.default_rng(seed)
    for d, n in enumerate(nights):
        f = f"River/2026102{4 + d}_200000.wav"
        s.files[f] = {"print": f"sound {d}", "seconds": 3600 * (d + 1), "start": f"2026-10-2{4 + d}T20:00:00", "source": "filename"}
        for i in range(n):
            s.passes.append({"id": len(s.passes), "file": f, "start": float(i * 5), "end": i * 5 + 1.0, "label": None, "suggestion": None, "confidence": None, "cluster": 0, "peak_khz": 50., "measures": {},
                             "sound": {}, "calls": [], "channel": 0, "snr_db": 20., "time": {"iso": f"2026-10-2{4 + d}T21:00:00", "hour": 21, "source": "filename"}, "true": bool(rng.random() < (bats * 3 if i < n / 4 else bats / 3))})
    s.emb = np.zeros((len(s.passes), 1536), np.float32)
    return s


def answer(s, ids):
    for i in ids:
        s.passes[i].update(label="Myotis muricola" if s.passes[i]["true"] else names.NOT_A_BAT, looked=True)


def counted(s, night=None):
    return next(r for r in count.counts(s) if r["night"] == night)


def draw(s, n, night=None):
    """The first n passes that are asked for, given as the page gets them: some at a time."""
    asked = []
    while len(asked) < n:
        few = counted(s, night)["next"][:n - len(asked)]
        answer(s, few)
        asked += few
    for i in asked:
        s.passes[i]["label"] = None
    return asked


def test_a_night_is_counted_from_a_fair_draw():
    s, night = made_up_nights((3000,)), "2026-10-24"
    true = sum(p["true"] for p in s.passes)
    first, line = counted(s, night), draw(s, 500, night)
    assert len(count.counts(s)) == 1 and (first["site"], first["passes"], first["answered"], first["all"]) == ("River", 3000, 0, None) and first["next"] == line[:count.NEXT]
    assert len({i < 750 for i in line[:40]}) == 2 and line != sorted(line)   # from all over the night, not from its start
    answer(s, line[:400])
    c = counted(s, night)
    assert c["answered"] == 400 and c["all"]["from"] <= true <= c["all"]["to"] and c["all"]["from"] < c["all"]["passes"] < c["all"]["to"] and c["kinds"]["Myotis muricola"] == c["all"], (c["all"], true)
    # answers the user picks himself, here the bats at the start of the night, change nothing
    before = c["all"]
    answer(s, [p["id"] for p in s.passes if p["true"] and not p["label"] and p["id"] not in line][:100])
    assert counted(s, night)["all"] == before
    answer(s, [p["id"] for p in s.passes])
    c = counted(s, night)
    assert (c["answered"], c["all"]["passes"], c["all"]["from"], c["all"]["to"], c["all"]["good"], c["next"], c["more"]) == (3000, true, true, true, True, [], None)


def test_all_nights_of_a_site_are_counted_together():
    s = made_up_nights((900, 500, 700))
    rows = count.counts(s)
    assert [r["night"] for r in rows] == [None, "2026-10-24", "2026-10-25", "2026-10-26"] and rows[0]["passes"] == 2100
    answer(s, draw(s, 600))
    whole, *nights = count.counts(s)
    assert whole["answered"] == 600 == sum(r["answered"] for r in nights) and min(r["answered"] for r in nights) > 50   # the same answers count for the nights
    assert whole["all"]["from"] <= sum(p["true"] for p in s.passes) <= whole["all"]["to"]
    s.passes[0]["file"] = "Cave/20261024_200000.wav"   # another site is another count
    assert [(r["site"], r["night"]) for r in count.counts(s)][:2] == [("Cave", "2026-10-24"), ("River", None)]


def test_a_skipped_pass_holds_the_count():
    s = made_up_nights((400,))
    line = draw(s, 200, "2026-10-24")
    answer(s, line[:50] + line[51:200])
    c = counted(s, "2026-10-24")
    assert c["answered"] == 50 and c["waiting"] == 149 and c["next"][0] == line[50] and not c["all"]["good"]
    answer(s, [line[50]])
    assert counted(s, "2026-10-24")["answered"] == 200


def test_the_draw_stays_when_recordings_are_renamed_or_listen_changes_its_mind():
    s = made_up_nights((400,))
    line = draw(s, 200, "2026-10-24")
    for p in s.passes:
        p["suggestion"], p["confidence"], p["cluster"] = names.NOT_A_BAT, .9, p["id"] % 7
    s.files["River/first evening.wav"] = s.files.pop("River/20261024_200000.wav")
    for p in s.passes:
        p["file"] = "River/first evening.wav"
    assert draw(s, 200, "2026-10-24") == line


def test_two_microphones_are_drawn_apart():
    """The same bat in both channels of a recording: if the two passes stood next to each other in the line, one bat would count like two answers."""
    s = made_up_nights((300,))
    for p in s.passes[150:]:
        p["start"], p["channel"] = s.passes[p["id"] - 150]["start"], 1
    line = draw(s, 300, "2026-10-24")
    assert sum(abs(a - b) == 150 for a, b in zip(line, line[1:])) < 10


def test_what_somebody_has_looked_at_is_certain():
    """Also outside the draw: a count below the bats that were named that night would be nonsense, and so would a range that leaves them out."""
    s, night, rng = made_up_nights((2000,), bats=.045), "2026-10-24", np.random.default_rng(2)
    bats, line = [p["id"] for p in s.passes if p["true"]], draw(s, 2000, night)
    answer(s, line[:100]); free = counted(s, night)["all"]
    answer(s, bats)
    c = counted(s, night)["all"]
    assert c["from"] >= len(bats) > free["from"] and c["from"] <= c["passes"] <= c["to"] == max(free["to"], len(bats)), (len(bats), free, c)
    for p in s.passes:
        if p["true"] and p["id"] not in line[:100]:
            p["label"] = "Myotis ater"   # a kind that the draw has not met
    assert counted(s, night)["kinds"]["Myotis ater"]["from"] == sum(p["label"] == "Myotis ater" for p in s.passes)
    answer(s, [i for i in range(2000) if i not in line[150:153]])   # all but three
    c = counted(s, night)
    assert c["answered"] == 150 and c["all"]["to"] - c["all"]["from"] <= 3 and c["all"]["from"] <= len(bats) <= c["all"]["to"] and c["all"]["good"], c
    for _ in range(3000):   # whatever the numbers are, they fit together
        total = int(rng.integers(1, 400)); n = int(rng.integers(1, total + 1)); k = int(rng.integers(0, n + 1)); yes = k + int(rng.integers(0, total - n + 1)); no = n - k + int(rng.integers(0, total - n - (yes - k) + 1))
        c = count._count(k, n, total, yes, no)
        assert yes <= c["from"] <= c["passes"] <= c["to"] <= total - no, (k, n, total, yes, no, c)


def test_not_a_bat_is_understood_in_every_language():
    """What the button says is also typed. A name for noise that is taken for a species would be counted as a bat."""
    import re
    text = (Path(engine.__file__).parent / "ui" / "i18n.js").read_text(encoding="utf8")
    line = next(l for l in text.splitlines() if l.startswith('  "Not a bat":'))
    said = re.findall(r': "([^"]+)"', line); assert len(said) == 5, line
    assert {names.clean(w) for w in said + ["Nem denevér", "not a bat"]} == {names.NOT_A_BAT}
    import unicodedata
    assert {names.clean(unicodedata.normalize("NFD", w)) for w in said} == {names.NOT_A_BAT}   # accents typed as letters of their own


def test_a_label_for_a_whole_group_is_no_answer():
    """Nobody has looked at each of its passes. A count that took them for answers would be as good as the group, and its range would not say so."""
    s, night = made_up_nights((200,)), "2026-10-24"
    line = draw(s, 200, night)
    s.suggest = lambda: None
    s.label(list(range(200)), names.NOT_A_BAT)
    assert counted(s, night)["answered"] == 0 and counted(s, night)["next"] == line[:count.NEXT] and report.export(s)["counts"] is None
    s.label(line[:3], None, ["Myotis muricola"] * 3, [True, True, False])
    assert [s.passes[i]["looked"] for i in line[:3]] == [True, True, False] and counted(s, night)["answered"] == 2 and counted(s, night)["next"][0] == line[2]
    s.label(line[:1], None, [None], [True])
    assert not s.passes[line[0]]["looked"] and counted(s, night)["answered"] == 0


def test_a_new_scan_knows_which_passes_somebody_looked_at():
    d = folder(("a.wav", dict(bats=[(.5, 50), (3.5, 50)], seconds=5)))
    s = scan(d)
    s.label([0], "Myotis muricola", looked=[True]); s.label([1], "Myotis muricola")
    s = scan(d, again=True)
    assert [(p["label"], p["looked"]) for p in s.passes] == [("Myotis muricola", True), ("Myotis muricola", False)], s.passes
    s = engine.Survey(d)
    assert [p["looked"] for p in s.passes] == [True, False]
    state = json.loads(s.state_path.read_text(encoding="utf8"))   # a version before 0.7.0 gives the whole group another name and leaves the mark it does not know
    for p in state["passes"]:
        p["label"] = "Hipposideros larvatus"
    s.state_path.write_text(json.dumps(state), encoding="utf8")
    assert [(p["label"], p["looked"]) for p in engine.Survey(d).passes] == [("Hipposideros larvatus", False)] * 2


def test_a_recording_that_is_there_twice_is_drawn_twice():
    """Side by side in the line, the two passes would be one answer that counts like two, and the range too narrow."""
    s, night = made_up_nights((300,)), "2026-10-24"
    alone = draw(s, 300, night)
    f = s.passes[0]["file"]; s.files["River/card 1/x.wav"] = dict(s.files[f])
    s.passes += [p | {"id": p["id"] + 300, "file": "River/card 1/x.wav"} for p in s.passes]
    line = draw(s, 600, night)
    assert sum(abs(a - b) == 300 for a, b in zip(line, line[1:])) < 10
    answer(s, line[:200]); before = counted(s, night)
    s.passes = [p | {"id": n} for n, p in enumerate(s.passes[300:] + s.passes[:300])]   # a new scan finds the copy first: no answer is lost
    assert before["answered"] == 200 and counted(s, night)["answered"] == 200 and counted(s, night)["all"] == before["all"]
    s = made_up_nights((300,)); s.files["A backup/20261024_200000.wav"] = dict(s.files[f])   # and a copy at another site has nothing to do with this one
    s.passes = [p | {"id": n, "file": "A backup/20261024_200000.wav" if n < 300 else f} for n, p in enumerate(s.passes + s.passes)]
    assert {r["site"]: [i % 300 for i in r["next"]] for r in count.counts(s)} == {"A backup": alone[:count.NEXT], "River": alone[:count.NEXT]}


def test_the_range_of_a_rare_kind_starts_low_enough():
    """A kind has a range only if it was seen. So one that was seen once can be as rare as that."""
    rng = np.random.default_rng(3)
    for true in (1, 3, 8, 30, 120):
        y = np.arange(3000) < true
        rows = [count._count(k, 100, 3000) for k in (int(rng.permutation(y)[:100].sum()) for _ in range(1500)) if k]
        assert np.mean([c["from"] <= true <= c["to"] for c in rows]) > .92, true
    assert [count._count(k, 100, 3000)["from"] for k in range(6)] == [0, 1, 5, 17, 31, 66]


def test_the_range_keeps_its_promise():
    """In 300 made-up nights the truth has to lie in the range about as often as it says, also with the stop at 20%."""
    rng, inside = np.random.default_rng(5), 0
    for _ in range(300):
        y = rng.random(2000) < .25
        hits, n = np.cumsum(y), count.FIRST
        while not (c := count._count(int(hits[n - 1]), n, 2000))["good"]:
            n += 10
        inside += c["from"] <= y.sum() <= c["to"]
    assert inside >= 276, inside   # 92%
    for k, n, total in ((0, 50, 60), (50, 50, 60), (3, 100, 104), (1, 1, 2), (0, 5, 5)):   # what has been answered is certain, also at the edges
        c = count._count(k, n, total)
        assert k <= c["from"] <= c["passes"] <= c["to"] <= total - (n - k), (k, n, total, c)


def test_counts_are_exported_once_there_are_enough_answers():
    s = made_up_nights()
    assert report.export(s)["counts"] is None and not (s.results / "night_counts.csv").exists() and "Counted nights" not in (s.results / "report.html").read_text(encoding="utf8")
    answer(s, draw(s, count.FIRST, "2026-10-25"))
    out = report.export(s)
    rows = list(csv.DictReader(open(out["counts"], encoding="utf-8-sig")))
    assert [r["kind"] for r in rows] == ["all bats", "Myotis muricola"] and (rows[0]["night"], rows[0]["random_passes_answered"], rows[0]["recorded_minutes"]) == ("2026-10-25", "100", "120.0"), rows
    assert int(rows[0]["from"]) <= int(rows[0]["bat_passes"]) <= int(rows[0]["to"]) and "Counted nights" in (s.results / "report.html").read_text(encoding="utf8")
    answer(s, draw(s, count.FIRST + 20))
    rows = list(csv.DictReader(open(report.export(s)["counts"], encoding="utf-8-sig")))
    assert ("all nights", "180.0") in {(r["night"], r["recorded_minutes"]) for r in rows}
    next(p for p in s.passes if p["label"] == "Myotis muricola")["label"] = "Myotis"   # the other tables call a genus "Myotis sp."
    assert {r["kind"] for r in csv.DictReader(open(report.export(s)["counts"], encoding="utf-8-sig"))} == {"all bats", "Myotis muricola", "Myotis sp."}
    table, count.table = count.table, lambda _: [dict(rows[0], recorded_minutes="", kind="all bats")] * 401
    try: assert "The first 400 of 401 rows" in Path(report.export(s)["report"]).read_text(encoding="utf8")
    finally: count.table = table
    for p in s.passes:
        p["label"] = None
    assert report.export(s)["counts"] is None and not (s.results / "night_counts.csv").exists()


def test_dates_clock_and_open_tables():
    d = folder(("nodate.wav", dict(bats=[(.5, 50)])))
    s = scan(d); s.label([0], "Myotis muricola")
    import csv
    row = next(csv.DictReader(open(report.export(s)["occurrences"], encoding="utf8")))
    assert row["eventDate"] == ""   # the day a file was copied is not a day a bat was seen
    assert timestamps.recording_start(Path("SN12345678_999999_20261024_213000.wav"))[0] == "2026-10-24T21:30:00"
    assert metadata._AUDIOMOTH.search("Recorded at 21:30:00 24/10/2026 (UTC) during deployment 24E144085F256B7C at medium gain")
    s = scan(folder(("20261024_133000.wav", dict(bats=[(.5, 50)]))))
    s.set_context(None, {"clock_h": 8}); assert s.passes[0]["time"]["hour"] == 21
    s.set_context(None, {"clock_h": 7}); assert s.passes[0]["time"]["hour"] == 20
    s.set_context(None, {}); assert s.passes[0]["time"]["hour"] == 13
    s.results.mkdir(exist_ok=True)
    real = report._table
    report._table = lambda path, *a, **k: (_ for _ in ()).throw(PermissionError(13, "in use", str(path))) if path.name == "passes.csv" else real(path, *a, **k)
    try:
        out = report.export(s)
    finally:
        report._table = real
    assert len(out["problems"]) == 1 and "passes.csv is open" in out["problems"][0] and Path(out["report"]).exists()


def test_big_surveys_are_grouped_in_rounds():
    s = engine.Survey(Path(tempfile.mkdtemp()))
    centres = RNG.standard_normal((12, 1536))
    which = RNG.integers(0, 12, 900)
    s.emb = (centres[which] + .1 * RNG.standard_normal((900, 1536))).astype(np.float32)
    s.passes = [{"id": i} for i in range(900)]
    engine.CLUSTER_MAX, old = 200, engine.CLUSTER_MAX
    try:
        s.cluster()
    finally:
        engine.CLUSTER_MAX = old
    got = {}
    for p, w in zip(s.passes, which):
        got.setdefault(p["cluster"], set()).add(int(w))
    assert len(got) == 12 and all(len(v) == 1 for v in got.values())


def test_reference_library_notices_changes():
    lib = folder(("Myotis muricola/a.flac", dict(bats=[(.5, 50)])), ("Hipposideros larvatus/b.wav", dict(bats=[(.5, 90)])))
    said = []
    r = reference.build(lib, 1, progress=said.append)
    assert r["species"] == ["Hipposideros larvatus", "Myotis muricola"] and len(r["X"]) == 2
    reference.build(lib, 1, progress=said.append); assert "cache" in said[-1]
    (lib / "Myotis muricola" / "te.txt").write_text("2")
    F = sorted(reference.build(lib, 1, progress=said.append)["F"][:, 0])
    assert "cache" not in said[-1] and abs(F[0] - 90) < 1.5 and abs(F[1] - 100) < 1.5, F   # 50 kHz stored twice too slow is 100


# ---------- the local server ----------

def test_only_our_own_page_may_talk_to_listen():
    d = folder(("a.wav", dict(bats=[(.5, 50)])))
    app = server.App(scan(d))
    srv = server.serve(app, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{app.port}"

    def ask(path, body=None, **headers):
        req = urllib.request.Request(url + path, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    label = json.dumps({"passes": [0], "label": "Evil"}).encode()
    js = {"Content-Type": "application/json"}
    try:
        assert ask("/api/label", label, **{"Content-Type": "text/plain"})[0] == 403
        assert ask("/api/label", label, Origin="https://example.com", **js)[0] == 403
        assert ask("/api/survey", Host="evil.example.com")[0] == 403
        assert app.survey.passes[0]["label"] is None
        assert ask("/api/label", label.replace(b"Evil", b"Myotis"), Origin=url, **js)[0] == 200 and app.survey.passes[0]["label"] == "Myotis"
        assert ask("/api/label", b"not json", **js)[0] == 500      # an answer, not silence
        assert ask("/media/..%2f..%2fsurvey.json")[0] == 404
        second = server.App(); second.port = 1                      # a second window on the same folder
        assert "already open" in second.open(str(d), 1, False)["error"]
        assert ask("/")[0] == 200 and ask("/logo.png")[0] == 200
    finally:
        srv.shutdown(); srv.server_close()
    assert "ok" in second.open(str(d), 1, False)                    # the first window is gone


# ---------- found by an independent review of 0.6 ----------

def wait(app):
    while app.state == "scanning":
        threading.Event().wait(.02)
    return app.survey


def test_a_wrong_setting_on_rescan_costs_no_labels():
    d = Path(tempfile.mkdtemp())
    x, sr = sf.read(recording(d / "x.wav", [(.5, 60), (1.9, 90)]))
    sf.write(d / "x.wav", x, sr // 10, subtype="PCM_16")
    app = server.App()
    app.open(str(d), 10, False); wait(app).label([0, 1], "Myotis muricola")
    assert "error" in app.open(str(d), 1, False)          # another factor without a rescan: say so, change nothing
    app.open(str(d), None, True); assert [p["label"] for p in wait(app).passes] == ["Myotis muricola"] * 2 and app.survey.time_expansion == 10
    app.open(str(d), 1, True); assert not wait(app).passes and len(app.survey.lost) == 2 and "0 of your 2" in app.survey.notice
    app.open(str(d), 10, True); assert [p["label"] for p in wait(app).passes] == ["Myotis muricola"] * 2 and not app.survey.lost


def test_labels_follow_a_recording_into_another_folder():
    d = folder(("a.wav", dict(bats=[(.5, 50)])))
    scan(d).label([0], "Myotis muricola")
    (d / "Site A").mkdir(); (d / "a.wav").rename(d / "Site A" / "a.wav")
    s = engine.Survey(d); s.scan(progress=lambda m: None, again=True)
    assert [(p["file"].replace("\\", "/"), p["label"]) for p in s.passes] == [("Site A/a.wav", "Myotis muricola")]


def test_requests_for_another_survey_are_refused_and_ports_are_not_shared():
    a, b = folder(("a.wav", dict(bats=[(.5, 50)]))), folder(("b.wav", dict(bats=[(.5, 50)])))
    scan(a); scan(b)
    app = server.App(); srv = server.serve(app, 0); threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        app.open(str(a), None, False); old = wait(app).id
        app.open(str(b), None, False); wait(app)
        req = urllib.request.Request(f"http://127.0.0.1:{app.port}/api/label", json.dumps({"survey": old, "passes": [0], "label": "Myotis"}).encode(), {"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=20); raise AssertionError("was accepted")
        except urllib.error.HTTPError as e:
            assert e.code == 409
        assert app.survey.passes[0]["label"] is None
        try:
            server.serve(server.App(), app.port).server_close(); raise AssertionError("two servers on one port")
        except OSError:
            pass
        second = server.App(); second.port = 1
        with app.lock:                                    # the first window is busy learning
            assert "already open" in second.open(str(b), None, False)["error"]
    finally:
        srv.shutdown(); srv.server_close()


def test_two_quick_clicks_are_one_scan():
    d = folder(*[(f"{i}.wav", dict(bats=[(.5, 50)])) for i in range(4)])
    app, got = server.App(), []
    t = [threading.Thread(target=lambda: got.append(app.open(str(d), None, False))) for _ in range(3)]
    [x.start() for x in t]; [x.join() for x in t]
    assert sum("ok" in g for g in got) == 1 and len(wait(app).passes) == 4


def test_a_save_that_fails_halfway_leaves_the_old_survey():
    d = folder(("a.wav", dict(bats=[(.5, 50)])))
    scan(d).label([0], "Myotis muricola")
    recording(d / "b.wav", [(.5, 90)])
    real, s = engine._write, engine.Survey(d)

    def full(path, fill, keep=None):
        if path.name == "survey.json":
            raise OSError(28, "No space left on device")
        return real(path, fill, keep)
    engine._write = full
    try:
        s.scan(progress=lambda m: None); raise AssertionError("should have failed")
    except OSError:
        pass
    finally:
        engine._write = real
    s = engine.Survey(d)
    assert [p["label"] for p in s.passes] == ["Myotis muricola"] and s.pending() == ["b.wav"]
    s.scan(progress=lambda m: None); assert len(s.passes) == 2 and len(engine.Survey(d).emb) == 2
    s._data_files(s.data)[0].write_bytes(b"broken")   # and when a file is damaged, a rescan still knows the labels
    app = server.App(); assert "error" in app.open(str(d), None, False)
    assert "ok" in app.open(str(d), None, True) and [p["label"] for p in wait(app).passes] == ["Myotis muricola", None]


def test_a_copy_that_was_not_finished_is_tried_again():
    d = folder(("a.wav", dict(bats=[(.5, 50)])))
    whole = recording(d / "b.wav", [(.5, 60)]).read_bytes()
    (d / "b.wav").write_bytes(b"RIFF")
    s = scan(d); assert [k["file"] for k in s.skipped] == ["b.wav"] and not engine.Survey(d).pending()
    (d / "b.wav").write_bytes(whole)
    s = engine.Survey(d); assert s.pending() == ["b.wav"]
    s.scan(progress=lambda m: None); assert len(s.passes) == 2 and not s.skipped
    recording(d / "a.wav", [(.5, 90)], seconds=4); assert engine.Survey(d).changed() == 1


def test_exports_count_right():
    d = folder(("River/20261024_110000.wav", dict(bats=[(.5, 50)])), ("Cave/20261024_190000.wav", dict(bats=[(.5, 90)])), ("nodate.wav", dict(bats=[(.5, 60)])))
    s = scan(d)
    for m in ("River/20261024_110000.wav", "Cave/20261024_190000.wav"):
        s.files_meta[str(Path(m))] = {"serial": "SN1"}
    s.set_context(None, {"clock_h": 7})                    # 11:00 UTC is 18:00 there: the same night
    rows = [(r["site"], r["night"], r["recordings"]) for r in report.activity_rows(s)]
    assert rows == [("", "unknown", 1), ("Cave · SN1", "2026-10-24", 1), ("River · SN1", "2026-10-24", 1)], rows
    ids = {Path(p["file"]).parts[0]: p["id"] for p in s.passes}
    s.label([ids["River"]], "Myotis sp."); s.label([ids["Cave"]], "C bat call")
    out = report.export(s); import csv
    occ = list(csv.DictReader(open(out["occurrences"], encoding="utf8")))
    assert [(o["scientificName"], o["taxonRank"]) for o in occ] == [("Myotis", "genus")] and out["left_out"] == ["C bat call"]


def test_the_file_knows_its_own_time_expansion():
    import struct
    d = folder(("a.wav", dict(bats=[(.5, 60)])))
    raw, text = (d / "a.wav").read_bytes(), b"GUANO|Version: 1.0\nTE: 1 \n"
    raw += b"guan" + struct.pack("<I", len(text)) + text + (b"\0" if len(text) % 2 else b"")
    (d / "a.wav").write_bytes(raw[:4] + struct.pack("<I", len(raw) - 8) + raw[8:])
    s = scan(d, 10); assert abs(f_chars(s)[0] - 60) < 1.5 and s.te_for("a.wav") == 1


def wamd(path: Path, **fields) -> Path:
    """Adds the chunk Wildlife Acoustics writes: number, length, content."""
    import struct
    kinds = dict(model=1, serial=2, time=5, gps=6, te=15)
    body = b"\x00\x00\x02\x00\x00\x00\x01\x00" + b"".join(struct.pack("<HI", kinds[k], len(v)) + v for k, v in fields.items()) + b"\xff\xff\x04\x00\x00\x00\0\0\0\0"
    raw = path.read_bytes() + b"wamd" + struct.pack("<I", len(body)) + body + (b"\0" if len(body) % 2 else b"")
    path.write_bytes(raw[:4] + struct.pack("<I", len(raw) - 8) + raw[8:])
    return path


def test_recordings_saved_slowed_down_are_noticed():
    d, lib = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    slow = recording(d / "slow.wav", bats=[(.5, 60)]); x, sr = sf.read(slow)                  # the same sound, saved 16 times slower
    sf.write(slow, x, sr // 16, subtype="PCM_16"); wamd(slow, te=b"\x10\x00", time=b"2015-08-22 09:27:06.423")
    recording(d / "real.wav", bats=[(.5, 60)])
    odd = wamd(recording(d / "odd.wav", bats=[(.5, 60)]), te=b"\x10\x00")                    # says 16 but plays at full speed: cannot be
    s = scan(d); assert [round(f) for f in f_chars(s)] == [60, 60, 60], f_chars(s)
    assert (s.te_for("slow.wav"), s.te_for("real.wav"), s.te_for("odd.wav")) == (16, 1, 1)
    assert next(p for p in s.passes if p["file"] == "slow.wav")["time"]["iso"].startswith("2015-08-22T09:27:0")
    for n, sp in (("slow.wav", "Bat a"), ("real.wav", "Bat a"), ("real.wav", "Bat b")):          # and in a reference library, side by side
        (lib / sp).mkdir(exist_ok=True); shutil.copy(d / n, lib / sp / n)
    r = reference.build(lib, progress=lambda m: None); assert len(r["y"]) == 3 and np.ptp(r["F"][:, :3], axis=0).max() < 2, r["F"][:, :3]


def test_notes_of_wildlife_acoustics():
    d = Path(tempfile.mkdtemp()); f = lambda n: recording(d / n, bats=[(.5, 60)])
    m = metadata.read(wamd(f("a.wav"), model=b"SM4BAT-FS", serial=b"S4U01234", time=b"2024-03-01 21:15:00+07:00", gps=b"WGS84,4.05,S,114.8,E,30"))
    assert m == {"format": "WAMD", "device": "SM4BAT-FS", "serial": "S4U01234", "time": "2024-03-01T21:15:00", "utc": False, "lat": -4.05, "lon": 114.8}, m
    m = metadata.read(wamd(f("b.wav"), model=b"Echo Meter Touch 2 Pro", time=b"2018-07-07 19:36:51", gps=b"WGS84,-5.16,122.87,12"))
    assert (m["lat"], m["lon"], m["time"], "utc" in m) == (-5.16, 122.87, "2018-07-07T19:36:51", False), m
    m = metadata.read(wamd(f("c.wav"), time=b"2011-01-07 02:18:24-00:00", gps=b"WGS84,0.0,0.0,0.0")); assert "lat" not in m and "utc" not in m, m
    assert metadata.read(wamd(f("d.wav"), time=b"soon", gps=b"WGS84", te=b"\x00\x00")) == {}
    import struct
    raw = (d / "a.wav").read_bytes(); text = b"GUANO|Version: 1.0\nMake: X\nModel: Y\nTimestamp: 2024-03-01T20:00:00\n"
    (d / "a.wav").write_bytes(raw + b"guan" + struct.pack("<I", len(text)) + text + (b"\0" if len(text) % 2 else b""))
    m = metadata.read(d / "a.wav"); assert (m["format"], m["device"], m["time"], m["lat"]) == ("GUANO", "X Y", "2024-03-01T20:00:00", -4.05), m


def test_names():
    c = names.clean
    assert [c(x) for x in (" insects ", "Myotis sp.", "Myotis spp", "Myotis  muricola", "")] == [names.NOT_A_BAT, "Myotis", "Myotis", "Myotis muricola", None]
    good = ("Myotis", "Myotis muricola", "Myotis cf. muricola", "Rhinolophus affinis superans"); bad = ("C bat call", "myotis muricola", "Unknown (not in library)", names.NOT_A_BAT, "SP2", "Bat 1", "Myotis A", "")
    assert all(map(names.scientific, good)) and not any(map(names.scientific, bad))


# ---------- found by the second independent review ----------

def test_labels_never_move_to_another_sites_recording():
    """Two detectors on the same schedule write the same file names."""
    d = folder(("Site A/20261024_213000.wav", dict(bats=[(.5, 50)])), ("Site B/20261024_213000.wav", dict(bats=[(.5, 90)])))
    s = scan(d); a = next(p["id"] for p in s.passes if p["file"].startswith("Site A")); s.label([a], "Myotis muricola")
    away = Path(tempfile.mkdtemp()) / "a.wav"; (d / "Site A" / "20261024_213000.wav").replace(away)
    s = engine.Survey(d); s.scan(progress=lambda m: None, again=True)
    assert [p["label"] for p in s.passes] == [None] and len(s.lost) == 1 and "0 of your 1" in s.notice
    away.replace(d / "Site A" / "20261024_213000.wav")
    s = engine.Survey(d); s.scan(progress=lambda m: None, again=True)
    assert {p["file"][:6]: p["label"] for p in s.passes} == {"Site A": "Myotis muricola", "Site B": None} and not s.lost


def test_moved_recordings_are_not_counted_twice():
    d = folder(*[(f"2026102{i}_213000.wav", dict(bats=[(.5, 50 + 9 * i)], seed=i)) for i in (1, 2, 3)])
    s = scan(d); s.label([0, 1, 2], "Myotis muricola")
    (d / "River").mkdir()
    for f in d.glob("*.wav"): f.replace(d / "River" / f.name.replace("2026", "renamed 2026"))
    app = server.App(); assert app.open(str(d), None, False) == {"ok": True} and app.state == "ready"      # nothing to scan
    s = app.survey; assert len(s.passes) == 3 and len(s.files) == 3 and all(p["file"].startswith("River") and p["label"] for p in s.passes) and "3 recordings were moved" in s.notice
    (d / "River" / s.passes[0]["file"].split("River")[1][1:]).unlink()
    app.open(str(d), None, False); assert app.survey.missing() == 1 and "no longer in the folder" in app.survey.notice


def test_two_nights_of_a_triggered_recorder_are_two_recordings():
    def triggered(path, at, khz):   # full length, digital silence wherever nothing was triggered
        sr = 250_000; x = np.zeros(10 * sr); n = sr // 2; a = int(at * sr); x[a:a + n] = np.random.default_rng(int(khz)).normal(0, .002, n)
        for k in range(5): b = a + int((.03 + .09 * k) * sr); x[b:b + 2000] += .3 * np.sin(2 * np.pi * khz * 1000 * np.arange(2000) / sr) * np.hanning(2000)
        sf.write(path, x, sr, subtype="PCM_16"); return path
    d = Path(tempfile.mkdtemp()); a = triggered(d / "20261024_213000.wav", 1.1, 45); s = scan(d); s.label([s.passes[0]["id"]], "Myotis muricola")
    a.unlink(); triggered(d / "20261025_213000.wav", 3.3, 90); assert (d / "20261025_213000.wav").stat().st_size == next(iter(s.files.values()))["size"]
    s = engine.Survey(d); s.follow_moves(); assert [(p["file"], p["label"]) for p in s.passes] == [("20261024_213000.wav", "Myotis muricola")], s.passes


def test_a_folder_spelled_differently_is_the_same_folder():
    d = folder(("river/a.wav", dict(bats=[(.5, 45)])), ("river/b.wav", dict(bats=[(.5, 60)], seed=1))); s = scan(d); s.label([p["id"] for p in s.passes], "Myotis muricola")
    (d / "river").rename(d / "x"); (d / "x").rename(d / "River")
    s = engine.Survey(d); s.follow_moves(); s.scan(progress=lambda m: None)
    assert [(Path(p["file"]).parts[0], p["label"]) for p in s.passes] == [("River", "Myotis muricola")] * 2, [(p["file"], p["label"]) for p in s.passes]
    j = json.loads(s.state_path.read_text(encoding="utf8")); turn = lambda x: x.replace("\\", "/") if os.sep == "\\" else x.replace("/", "\\")     # made on another kind of computer
    for p in j["passes"]: p["file"] = turn(p["file"])
    j["files"] = {turn(k): v for k, v in j["files"].items()}; j["files_meta"] = {turn(k): v for k, v in j["files_meta"].items()}; s.state_path.write_text(json.dumps(j), encoding="utf8")
    s = engine.Survey(d); s.follow_moves(); s.scan(progress=lambda m: None); assert len(s.passes) == 2 and all(p["label"] for p in s.passes) and not s.missing(), [p["file"] for p in s.passes]


def test_a_new_card_with_the_same_file_names_gets_no_old_labels():
    """Not even a bat at the same second with the same frequency: it is another recording."""
    d = folder(("M00001.wav", dict(bats=[(.5, 50)])), ("M00002.wav", dict(bats=[(.5, 55)])))
    scan(d).label([0, 1], "Myotis muricola")
    recording(d / "M00001.wav", [(.5, 90)], seed=5); recording(d / "M00002.wav", [(.5, 56)], seed=6)
    s = engine.Survey(d); s.scan(progress=lambda m: None, again=True)
    assert [p["label"] for p in s.passes] == [None, None] and len(s.lost) == 2


def test_notes_written_into_a_recording_cost_no_labels():
    """Another program adds its own notes to the file: longer, newer, but the same sound."""
    d = folder(("a.wav", dict(bats=[(.5, 50)])), ("b.wav", dict(bats=[(.5, 90)]))); scan(d).label([0, 1], "Myotis muricola")
    raw = (d / "a.wav").read_bytes(); note = b"guan" + (40).to_bytes(4, "little") + b"GUANO|Version:1.0\nNote:checked by hand\n".ljust(40)
    (d / "a.wav").write_bytes(b"RIFF" + (len(raw) - 8 + len(note)).to_bytes(4, "little") + raw[8:] + note)
    s = engine.Survey(d); s.scan(progress=lambda m: None, again=True); assert [p["label"] for p in s.passes] == ["Myotis muricola"] * 2 and not s.lost, s.notice


def test_the_table_says_the_measured_peak():
    d = folder(("a.wav", dict(bats=[(.5, 83)]))); s = scan(d); import csv
    s.passes.append(s.passes[0] | {"id": 1, "suggestion": "Myotis ater", "confidence": .9}); s.emb = np.vstack([s.emb, s.emb]); known = s.known_species
    for n, want in (4, ""), (5, "0.9"): s.known_species = lambda: [f"Myotis {'abcde'[i] * 4}" for i in range(n)]; assert [r["confidence"] for r in csv.DictReader(open(report.export(s)["csv"], encoding="utf-8-sig"))][1] == want   # as on the screen
    s.passes.pop(); s.emb = s.emb[:1]; s.known_species = known
    row = next(csv.DictReader(open(report.export(s)["csv"], encoding="utf-8-sig"))); assert float(row["peak_khz"]) == s.passes[0]["measures"]["f_peak_khz"] and abs(float(row["peak_khz"]) - 83) < 1, row["peak_khz"]


def labels(s) -> dict:
    return {p["file"].replace("\\", "/"): p["label"] for p in s.passes}


def open_(d, **kw) -> engine.Survey:
    app = server.App(); assert app.open(str(d), kw.get("te"), kw.get("rescan", False)) == {"ok": True}; wait(app); s = app.survey; app._release(); return s


def test_real_recordings_opened_as_slowed_down_are_read_right():
    """384 kHz times 10 is no recording any detector makes. Next to it one that really was slowed down."""
    d = folder(("a.wav", dict(bats=[(.5, 50), (1.9, 90)]))); x, sr = sf.read(recording(d / "b.wav", [(.5, 70)], seed=2)); sf.write(d / "b.wav", x, sr // 10, subtype="PCM_16")
    s = scan(d, te=10); assert sorted(round(f) for f in f_chars(s)) == [50, 70, 90] and not s.skipped and [s.te_for(f) for f in ("a.wav", "b.wav")] == [1, 10], (f_chars(s), s.skipped)
    s.label([next(p["id"] for p in s.passes if p["file"] == "a.wav" and p["start"] > 1)], "Hipposideros larvatus")   # a wrong setting there and back moves no label
    for te in (1, 10): s = engine.Survey(d); s.scan(progress=lambda m: None, again=True, te=te); assert [round(p["measures"]["f_char_khz"]) for p in s.passes if p["label"]] == [90] and not s.lost


def test_labels_find_their_recording_wherever_it_lies():
    """Copied into a folder, the originals deleted, and then the scan that the app itself recommends."""
    d = folder(*((f"M0000{i}.wav", dict(bats=[(.5, 40 + 9 * i)], seed=i)) for i in range(4))); scan(d).label([0, 1, 2, 3], "Myotis muricola"); (d / "River").mkdir()
    for f in list(d.glob("*.wav")): shutil.copy2(f, d / "River" / f.name)
    assert len(open_(d).passes) == 8
    for f in d.glob("*.wav"): f.unlink()
    assert "4 recordings of this survey are no longer in the folder" in open_(d).notice
    s = open_(d, rescan=True); assert labels(s) == {f"River/M0000{i}.wav": "Myotis muricola" for i in range(4)} and not s.lost, (labels(s), s.notice)


def test_the_next_card_has_the_same_names():
    """Detectors that count, M00000 and on: the old card's folder got a name, and the new card lies where the old one was."""
    d = folder(*((f"Card/M0000{i}.wav", dict(bats=[(.5, 45)], seed=i)) for i in range(3))); scan(d).label([0, 1, 2], "Myotis muricola"); (d / "Card").rename(d / "River")
    for i in range(4): recording(d / "Card" / f"M0000{i}.wav", [(.5, 90)], seed=10 + i)
    s = open_(d); assert labels(s) == {f"River/M0000{i}.wav": "Myotis muricola" for i in range(3)} | {f"Card/M0000{i}.wav": None for i in range(4)}, (labels(s), s.notice)
    assert guano.export_labelled(s)["files"] == 3 and not (d / "WildWard results" / "GUANO copies" / "Card").exists()
    for i in range(3): recording(d / "Card" / f"M0000{i}.wav", [(.5, 60)], seed=20 + i)      # a third card straight over the second, and one name that was given there
    for i in range(3): os.utime(d / "Card" / f"M0000{i}.wav", (1.9e9, 1.9e9 + i))
    s.label([p["id"] for p in s.passes if p["file"].startswith("Card")][:1], "Hipposideros larvatus"); assert "another recording has this name now" in guano.export_labelled(s)["skipped"][0]["reason"]
    s = open_(d); assert "3 recordings were replaced by others with the same name" in s.notice and len(s.passes) == 10, s.notice
    new = [p for p in s.passes if (d / p["file"]).exists() and p["file"].startswith("Card")]; assert len(new) == 4 and not any(p["label"] for p in new) and sorted(round(p["measures"]["f_char_khz"]) for p in new) == [60, 60, 60, 90]
    s = open_(d, rescan=True); assert len(s.passes) == 7 and sum(p["label"] == "Myotis muricola" for p in s.passes) == 3 and [o["label"] for o in s.lost] == ["Hipposideros larvatus"]


def test_a_scan_that_ended_at_the_first_save_goes_on():
    """The computer went off when the first numbers were written, but not yet which recording they belong to."""
    d = folder(("a.wav", dict(bats=[(.5, 50)])), ("b.wav", dict(bats=[(.5, 90)]))); (d / ".wildward" / "scan").mkdir(parents=True); part = d / ".wildward" / "scan"
    (part / "about.json").write_text(json.dumps({"again": False, "te": 1, "first_id": 0, "measured": reference.VERSION, "media": "media"}), encoding="utf8"); np.zeros((3, 1536), np.float32).tofile(part / "emb.f32")
    s = scan(d); assert len(s.passes) == len(s.emb) == 2 and engine.Survey(d).passes


def test_two_recordings_that_swapped_their_names():
    d = folder(("a.wav", dict(bats=[(.5, 50)])), ("b.wav", dict(bats=[(.5, 90)]))); scan(d).label([0], "Myotis muricola")
    (d / "a.wav").rename(d / "c"); (d / "b.wav").rename(d / "a.wav"); (d / "c").rename(d / "b.wav"); os.utime(d / "a.wav", (1, 1)); s = open_(d); assert labels(s) == {"a.wav": None, "b.wav": "Myotis muricola"} and len(s.passes) == 2, labels(s)


def test_a_new_date_on_a_file_is_no_change():
    """A zip file or a USB stick changes it. Nobody may be sent into a scan of hours for that."""
    d = folder(("a.wav", dict(bats=[(.5, 50)])), ("b.wav", dict(bats=[(.5, 90)]))); scan(d)
    for f in d.glob("*.wav"): os.utime(f, (1e9, 1e9))
    s = open_(d); assert s.notice is None and len(s.passes) == 2; real, heard = engine._fingerprint, []
    engine._fingerprint = lambda path: heard.append(path) or real(path)
    try: open_(d); assert len(heard) == 2, heard   # and it is looked at once, not every time. Two in every folder are always listened to
    finally: engine._fingerprint = real
    d = folder(*((f"{i}.wav", dict(bats=[(.5, 40 + 9 * i)], seed=i)) for i in range(6))); scan(d); (d / "3.wav").unlink(); [os.utime(f, (1e9, 1e9)) for f in d.glob("*.wav")]; open_(d); engine._fingerprint, heard = lambda path: heard.append(path) or real(path), []
    try: open_(d); assert len(heard) == 2, heard   # also when a recording is missing
    finally: engine._fingerprint = real
    os.utime(d / "0.wav", (1.1e9, 1.1e9)); save = engine.Survey.save; engine.Survey.save = lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "The media is write protected"))
    try: s = engine.Survey(d); s.follow_moves(); assert len(s.passes) == 6
    finally: engine.Survey.save = save


def test_recordings_of_decimal_numbers_are_told_apart():
    """R, Python and Audacity can save WAV files like that. Read as whole numbers they are all the same silence."""
    d = folder(*((f"M{i}.wav", dict(bats=[(.5, 45)], seed=i)) for i in range(3)))
    def decimal(i, khz, seed): x, sr = sf.read(recording(d / f"M{i}.wav", [(.5, khz)], seed=seed)); sf.write(d / f"M{i}.wav", x, sr, subtype="FLOAT"); os.utime(d / f"M{i}.wav", (1.7e9 + seed, 1.7e9 + seed))
    for i in range(3): decimal(i, 45, i)
    scan(d).label([0, 1, 2], "Myotis muricola"); assert len({engine._fingerprint(f) for f in d.glob("*.wav")}) == 3
    for i in range(3): decimal(i, 90, 10 + i)
    s = open_(d); assert "3 recordings were replaced" in s.notice and [p["label"] for p in s.passes if "replaced" not in p["file"]] == [None] * 3; s = open_(d, rescan=True); assert not any(p["label"] for p in s.passes) and len(s.lost) == 3


def test_two_detectors_that_swapped_their_folders():
    """The same schedule: equal names, equal length, equal dates."""
    d = folder(*((f"{a}/2026102{i}_200000.wav", dict(bats=[(.5, khz + i)], seed=i + khz)) for a, khz in (("River", 45), ("Cave", 90)) for i in range(4))); [os.utime(f, (1.7e9, 1.7e9)) for f in d.rglob("*.wav")]
    s = scan(d); s.label([p["id"] for p in s.passes if p["file"].startswith("River")], "Myotis muricola"); s.label([p["id"] for p in s.passes if p["file"].startswith("Cave")], "Hipposideros larvatus")
    (d / "River").rename(d / "x"); (d / "Cave").rename(d / "River"); (d / "x").rename(d / "Cave"); s = open_(d); assert "8 recordings were moved" in s.notice and {(p["file"].split(os.sep)[0], p["label"], p["measures"]["f_char_khz"] > 80) for p in s.passes} == {("Cave", "Myotis muricola", False), ("River", "Hipposideros larvatus", True)}


def test_another_detector_with_the_same_names_gets_no_labels_of_version_05():
    for old, new in (("T1", "T2"), ("T1", "T1")):   # put beside, or in its place
        d = folder(*((f"{old}/2026102{i}_200000.wav", dict(bats=[(.5, 45)], seed=i)) for i in range(3))); scan(d).label([0, 1, 2], "Myotis muricola"); f = d / ".wildward" / "survey.json"
        f.write_text(json.dumps({k: v for k, v in json.loads(f.read_text(encoding="utf8")).items() if k not in ("measured", "files")}), encoding="utf8"); shutil.rmtree(d / old)
        for i in range(3): recording(d / new / f"2026102{i}_200000.wav", [(.5, 110)], seed=20 + i)
        s = open_(d); assert len(s.passes) == 6 and {(p["label"], round(p["measures"]["f_char_khz"] / 10)) for p in s.passes} == {("Myotis muricola", 4), (None, 11)}, (old, new, labels(s), s.notice)


def test_a_recording_another_program_holds_is_tried_again():
    if os.name != "nt": return print("skipped: Windows only")
    import ctypes; k = ctypes.windll.kernel32; k.CreateFileW.restype = ctypes.c_void_p
    d = folder(("a.wav", dict(bats=[(.5, 50)])), ("b.wav", dict(bats=[(.5, 90)]))); held = k.CreateFileW(str(d / "b.wav"), 0x80000000, 0, None, 3, 0, None)   # nobody else may read it
    try: s = scan(d); assert len(s.passes) == 1 and s.skipped[0]["file"] == "b.wav"
    finally: k.CloseHandle(ctypes.c_void_p(held))
    s = open_(d); assert len(s.passes) == 2 and not s.skipped


def test_a_recording_keeps_its_own_label_when_its_copy_goes():
    d = folder(("A/x.wav", dict(bats=[(.5, 50)]))); (d / "B").mkdir(); shutil.copy2(d / "A" / "x.wav", d / "B" / "x.wav"); s = scan(d); s.label([0], "Unknown (not in library)"); s.label([1], "Myotis muricola"); (d / "A" / "x.wav").unlink()
    s = open_(d, rescan=True); assert labels(s) == {"B/x.wav": "Myotis muricola"} and len(s.lost) == 1


def test_a_lost_label_is_said_before_a_missing_library():
    d, lib = folder(("a.wav", dict(bats=[(.5, 50), (1.9, 90)]))), folder(("Myotis muricola/a.wav", dict(bats=[(.5, 50)])), ("Hipposideros larvatus/a.wav", dict(bats=[(.5, 90)]))); s = scan(d); s.set_reference(lib, 1, progress=lambda m: None); s.label([0], "Myotis muricola"); s.label([1], "Hipposideros larvatus")
    f = d / ".wildward" / "survey.json"; f.write_bytes(f.read_bytes()[:900]); lib.rename(lib.with_name(lib.name + " away")); assert "Please check your last labels" in engine.Survey(d).notice


def test_capitals_in_a_folder_name_are_no_difference_on_windows():
    if os.name != "nt": return print("skipped: Windows only")
    d = folder(("Data/M1.wav", dict(bats=[(.5, 50)]))); scan(d).label([0], "Myotis muricola"); shutil.rmtree(d / "Data"); recording(d / "DATA" / "M1.wav", [(.5, 90)], seed=9); os.utime(d / "DATA" / "M1.wav", (1.9e9, 1.9e9))
    s = open_(d); assert "1 recordings were replaced" in s.notice and sorted((("replaced" in p["file"]), p["label"]) for p in s.passes) == [(False, None), (True, "Myotis muricola")]; assert "no longer in the folder" in open_(d).notice
    d = folder(*((f"River/{i}.wav", dict(bats=[(.5, 40 + 9 * i)], seed=i)) for i in range(5))); s = engine.Survey(d); s.scan(progress=lambda m: None, report=lambda n, total, left: setattr(s, "stop", n == 3)); (d / "River").rename(d / "x"); (d / "x").rename(d / "river")
    s = open_(d); assert len(s.passes) == 5 and {p["file"].split(os.sep)[0] for p in s.passes} == {"river"}


def test_a_survey_of_an_older_version_says_so():
    d = folder(("20261024_213000.wav", dict(bats=[(.5, 50)])), ("M00001.wav", dict(bats=[(.5, 90)]))); scan(d).label([0, 1], "Myotis muricola"); f = d / ".wildward" / "survey.json"
    def older(*without): f.write_text(json.dumps({k: v for k, v in json.loads(f.read_text(encoding="utf8")).items() if k not in without}), encoding="utf8")
    older("measured"); assert "measured with an older version" in open_(d).notice; s = open_(d, rescan=True); assert "older" not in s.notice and open_(d).notice is None and all(p["label"] for p in s.passes)
    older("measured", "files"); (d / "River").mkdir()   # version 0.5 kept nothing about the recordings, and these were moved before 0.6 came
    for w in d.glob("*.wav"): w.rename(d / "River" / w.name)
    s = open_(d); assert labels(s) == {"River/20261024_213000.wav": "Myotis muricola", "M00001.wav": "Myotis muricola", "River/M00001.wav": None} and s.missing() == 1, labels(s)   # a name that only counts proves nothing


def test_a_better_name_brings_the_right_date():
    d = folder(("20200101_213000.wav", dict(bats=[(.5, 50)])), ("M00000.wav", dict(bats=[(.5, 90)]))); s = scan(d); s.set_context(None, {"clock_h": 1})
    (d / "20200101_213000.wav").rename(d / "20261024_213000.wav"); (d / "M00000.wav").rename(d / "20261025_030000_M00000.wav"); s = open_(d)
    assert sorted((p["time"]["iso"][:16], p["time"]["source"]) for p in s.passes) == [("2026-10-24T22:30", "filename"), ("2026-10-25T04:00", "filename")] and {i["start"][:10] for i in s.files.values()} == {"2026-10-24", "2026-10-25"}


def test_what_was_noted_about_a_place_goes_with_its_folder():
    d = folder(("North/a.wav", dict(bats=[(.5, 50)])), ("South/a.wav", dict(bats=[(.5, 90)]))); scan(d).set_context("North", {"habitat": "edge", "method": "hand release"}); (d / "North").rename(d / "Ridge")
    s = open_(d); assert s.context_for(str(Path("Ridge/a.wav"))).get("habitat") == "edge" and not s.context_for(str(Path("South/a.wav"))).get("habitat")
    for m, old_name in (({"lat": 4.96, "lon": 117.8}, "4.9600,117.8000"), ({"lat": 4.96, "lon": 117.8, "serial": "S1"}, "S1")):   # as version 0.5 called it
        s.files_meta = {str(Path("South/a.wav")): m}; s.context["sites"] = {old_name: {"habitat": "over water"}}
        assert s.context_for(str(Path("South/a.wav")))["habitat"] == "over water" and [x["context"] for x in s.sites_and_nights()[0] if x["id"].startswith("South")] == [{"habitat": "over water"}]
        s.set_context(s.site_of(str(Path("South/a.wav"))), {}); assert not s.context_for(str(Path("South/a.wav"))) and report.export(s)["csv"]   # emptied is empty
    d = folder(("River/1.wav", dict(bats=[(.5, 50)])), ("River/2.wav", dict(bats=[(.5, 60)])), ("Cave/3.wav", dict(bats=[(.5, 90)]))); scan(d).set_context("River", {"habitat": "over water"}); (d / "River" / "2.wav").rename(d / "Cave" / "2.wav")
    s = open_(d); assert not s.context_for(str(Path("Cave/3.wav"))) and not s.context_for(str(Path("Cave/2.wav"))) and s.context_for(str(Path("River/1.wav")))   # one misplaced file brings no notes to a place that has recordings of its own


def test_what_was_not_the_recordings_fault_is_tried_again():
    d = folder(("a.wav", dict(bats=[(.5, 50)])), ("b.wav", dict(bats=[(.5, 90)]))); real = engine.Survey._read_file
    def fails(e): return lambda self, rel, *a: (_ for _ in ()).throw(e) if rel == "b.wav" else real(self, rel, *a)
    try:
        engine.Survey._read_file = fails(PermissionError(13, "in use")); s = scan(d); assert len(s.passes) == 1 and s.skipped[0]["file"] == "b.wav"
        engine.Survey._read_file = fails(OSError(28, "No space left on device")); s = open_(d); assert "No space left" in s.notice and len(s.passes) == 1
    finally: engine.Survey._read_file = real
    s = open_(d); assert len(s.passes) == 2 and not s.skipped


def test_a_card_that_was_pulled_out_locks_nothing():
    d, e = folder(("a.wav", dict(bats=[(.5, 50)]))), folder(("a.wav", dict(bats=[(.5, 90)]))); scan(d), scan(e); app = server.App(); app.open(str(d), None, False)
    class Gone:
        def unlink(self, **k): raise OSError(21, "The device is not ready")
    app.claimed.unlink(); app.claimed = Gone(); assert app.open(str(e), None, False) == {"ok": True}; app._release()


def test_a_big_library_is_learned_in_small_parts():
    lib = folder(*((f"Myotis muricola/{i:02d}.wav", dict(bats=[(.2 + k, 50) for k in range(3)], seconds=3.2, seed=i, sr=192_000)) for i in range(12))); real, parts, most = embed.embed, [], reference.PART
    embed.embed, reference.PART = lambda w, **k: parts.append(len(w)) or real(w, **k), 10
    try: r = reference.build(lib, progress=lambda m: None)
    finally: embed.embed, reference.PART = real, most
    alone = folder(("Myotis muricola/a.wav", dict(bats=[(.2 + k, 50) for k in range(3)], seconds=3.2, seed=11, sr=192_000))); one = reference.build(alone, progress=lambda m: None)
    assert len(parts) == 3 and max(parts) < 20 and len(r["X"]) == len(r["y"]) == len(r["F"]) and np.allclose(r["X"][-len(one["X"]):], one["X"], atol=1e-6), (parts, len(r["X"]))


def test_a_recorder_on_local_time_keeps_it_beside_others_on_utc():
    d = folder(("A/20261024_120000.wav", dict(bats=[(.5, 50)])), ("B/20261024_200000.wav", dict(bats=[(.5, 90)]))); s = scan(d); A, B = (str(Path(x)) for x in ("A/20261024_120000.wav", "B/20261024_200000.wav"))
    s.files_meta[A] = s.files_meta.get(A, {}) | {"utc": True}; s.files_meta[B] = s.files_meta.get(B, {}) | {"utc": False}
    s.set_context(None, {"clock_h": 8}); assert {p["file"]: p["time"]["hour"] for p in s.passes} == {A: 20, B: 20}
    s = engine.Survey(Path(tempfile.mkdtemp())); s.files_meta = {f"{i}.wav": {"utc": False} for i in range(6000)}; s.context["survey"] = {"clock_h": 1}; t = time.time(); assert {s.hours_for(f) for f in s.files_meta} == {1.0} and time.time() - t < 1
    raw = (d / A).read_bytes()
    for zone, utc in ("", True), ("+7", False), ("+0", True), ("-3:30", False):   # an AudioMoth says it in its comment
        note = f"Recorded at 21:00:00 24/10/2026 (UTC{zone}) by AudioMoth 24E144085F256B7C at medium gain".encode().ljust(100); note = b"INFOICMT" + len(note).to_bytes(4, "little") + note
        (d / "moth.WAV").write_bytes(b"RIFF" + (len(raw) + len(note)).to_bytes(4, "little") + raw[8:] + b"LIST" + len(note).to_bytes(4, "little") + note); assert metadata.read(d / "moth.WAV")["utc"] is utc, zone
    (d / "moth.WAV").unlink()
    s = scan(d); s.files_meta[A], s.files_meta[B] = {"utc": False}, {"utc": False}; s.set_context(None, {"clock_h": 1}); assert {p["file"]: p["time"]["hour"] for p in s.passes} == {A: 13, B: 21}   # nobody on UTC: the clock itself was wrong


def test_the_day_a_file_was_copied_is_no_night():
    s = scan(folder(("nodate.wav", dict(bats=[(.5, 50)])), ("20261024_213000.wav", dict(bats=[(.5, 90)])))); assert [(n["night"], n["passes"]) for n in s.sites_and_nights()[1]] == [("2026-10-24", 1)]


def test_a_library_on_a_disk_that_is_not_there_is_named():
    d, lib = folder(("a.wav", dict(bats=[(.5, 50)]))), folder(("Myotis muricola/a.wav", dict(bats=[(.5, 50)])), ("Hipposideros larvatus/a.wav", dict(bats=[(.5, 90)]))); s = scan(d); s.set_reference(lib, 1, progress=lambda m: None)
    lib.rename(lib.with_name(lib.name + " away")); n = engine.Survey(d).notice or ""; assert n.startswith("The reference library ") and f"{lib.name} is not there" in n, n


def test_a_path_in_quotes_is_a_path():
    d = folder(("a.wav", dict(bats=[(.5, 50)]))); app = server.App(); assert app.open(f' "{d}" ', None, False) == {"ok": True}; wait(app); assert len(app.survey.passes) == 1


def test_gaps_of_digital_silence_do_not_hide_the_bats():
    d = Path(tempfile.mkdtemp()); sr = 384_000; x = np.zeros(10 * sr); rng = np.random.default_rng(1)
    for t0 in (1.0, 4.0, 7.0):
        a = int(t0 * sr); x[a:a + sr] = rng.normal(0, .002, sr)
        for k in range(9):
            b = a + int((.05 + k * .1) * sr); n = int(.006 * sr); x[b:b + n] += .3 * signal.windows.tukey(n, .2) * np.sin(2 * np.pi * 50_000 * np.arange(n) / sr)
    sf.write(d / "gaps.wav", x, sr, subtype="PCM_16")
    s = scan(d); assert len(s.passes) == 3 and all(abs(f - 50) < 1.5 for f in f_chars(s)), f_chars(s)


def test_a_failed_scan_leaves_the_saved_survey_open():
    d = folder(("a.wav", dict(bats=[(.5, 50)])))
    scan(d).label([0], "Myotis muricola"); recording(d / "b.wav", [(.5, 90)])
    def broken(): raise MemoryError("no memory")
    ready, embed.ready = embed.ready, broken
    try:
        for again in (True, False):
            app = server.App(); app.open(str(d), None, again); s = wait(app)
            assert app.state == "ready" and [p["label"] for p in s.passes] == ["Myotis muricola"] and "no memory" in s.notice and not s.unfinished()
    finally:
        embed.ready = ready
    app = server.App(); app.open(str(d), None, False); assert len(wait(app).passes) == 2


def test_damaged_files_never_lock_a_survey():
    def fresh():
        d = folder(("a.wav", dict(bats=[(.5, 50)]))); s = scan(d); s.label([0], "Myotis muricola"); return d, s, d / ".wildward"
    def after(d, rescan):
        app = server.App(); got = app.open(str(d), None, rescan); return got, (wait(app) if "ok" in got else None)
    d, s, w = fresh(); s._data_files(s.data)[0].write_bytes(b"")                       # empty numbers
    assert "Tick" in after(d, False)[0]["error"] and [p["label"] for p in after(d, True)[1].passes] == ["Myotis muricola"]
    d, s, w = fresh(); s._data_files(s.data)[1].write_text("{broken")                  # damaged calls: opens, and says so
    s = after(d, False)[1]; assert s.passes[0]["label"] and "measured calls" in s.notice
    d, s, w = fresh(); s._backup()                                                      # both copies cut short, a backup is there
    for f in ("survey.json", "survey.previous.json"): (w / f).write_text('{"passes": [{"id"')
    assert "Tick" in after(d, False)[0]["error"] and [p["label"] for p in after(d, True)[1].passes] == ["Myotis muricola"]
    d, s, w = fresh(); shutil.rmtree(w / "backup", ignore_errors=True)                  # nothing left at all
    for f in ("survey.json", "survey.previous.json"): (w / f).write_text("")
    s = after(d, True)[1]; assert len(s.passes) == 1 and "could not be read" in s.notice and list(w.glob("damaged *"))


def test_a_long_busy_recording_does_not_fill_the_memory():
    d = folder(("night.wav", dict(bats=[(.2 + i * 2.0, 50) for i in range(60)], seconds=121, n_calls=5)))
    s, most, real = engine.Survey(d), [0], engine._Windows.add
    def add(self, w):
        real(self, w); most[0] = max(most[0], len(self.raw))
    engine._Windows.add, small, engine.BATCH_WINDOWS = add, engine.BATCH_WINDOWS, 16
    try: s.scan(progress=lambda m: None)
    finally: engine._Windows.add, engine.BATCH_WINDOWS = real, small
    assert len(s.passes) == 60 and len(s.emb) == 60 and most[0] < 24 and np.linalg.norm(s.emb, axis=1).min() > .1


def test_a_recording_that_breaks_off_leaves_no_numbers_behind():
    w = engine._Windows(); batch, engine.BATCH_WINDOWS = engine.BATCH_WINDOWS, 4
    try:
        for part in range(3): w.add([np.full(160_000, 1.0 + part, np.float32)] * 3)
        w.back_to(4); assert w.count == 4; w.add([np.ones(160_000, np.float32)]); assert w.take().shape == (5, 1536) and w.count == 0
    finally: engine.BATCH_WINDOWS = batch


def test_the_other_window_is_found_behind_a_proxy_and_on_another_computer():
    d = folder(("a.wav", dict(bats=[(.5, 50)]))); scan(d)
    app = server.App(); srv = server.serve(app, 0); threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = {k: os.environ.get(k) for k in ("http_proxy", "no_proxy")}
    try:
        app.open(str(d), None, False); wait(app); os.environ["http_proxy"], os.environ["no_proxy"] = "http://127.0.0.1:9", ""      # nobody answers there
        second = server.App(); second.port = 1; assert "already open" in second.open(str(d), None, False).get("error", "")
    finally:
        for k, v in old.items(): os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        srv.shutdown(); srv.server_close()
    (d / ".wildward" / "open.json").write_text(json.dumps({"port": 8790, "computer": "FIELD-LAPTOP"}))
    app = server.App(); app.port = 8790; assert app.open(str(d), None, False) == {"ok": True} and "FIELD-LAPTOP" in wait(app).notice


def test_labels_given_just_before_opening_again_are_kept():
    d = folder(("a.wav", dict(bats=[(.5, 50)]))); scan(d)
    app = server.App(); app.open(str(d), None, False); s = wait(app)
    def slow():
        with app.lock:
            threading.Event().wait(.4); s.label([0], "Myotis muricola")
    t = threading.Thread(target=slow); t.start(); threading.Event().wait(.1); app.open(str(d), None, False); t.join()
    assert wait(app).passes[0]["label"] == "Myotis muricola"


def test_sites_are_places_not_dates():
    s = engine.Survey(Path(tempfile.mkdtemp()))
    def sites(*files):
        s.files = {str(Path(f)): {} for f in files}; return [s.site_of(str(Path(f))) for f in files]
    assert sites("October/River/a.wav", "October/Cave/a.wav") == ["River", "Cave"]
    assert sites("Danum/Transect 1/Night 1/a.wav", "Danum/Transect 1/Night 2/a.wav", "Danum/Transect 2/a.wav") == ["Danum / Transect 1", "Danum / Transect 1", "Danum / Transect 2"]
    alone = sites("Danum/T1/a.wav"); assert sites("Danum/T1/a.wav", "Sepilok/T1/a.wav")[:1] == alone   # a second place must not rename the first: its notes hang on the name
    assert sites("2026/River/a.wav", "2026-10/River/a.wav", "Trip 2/River/a.wav", "Malam 3/River/a.wav", "SD 1/River/a.wav") == ["River"] * 5
    assert sites("River/2026-10-24/a.wav", "River/2026-10-25/a.wav") == ["River", "River"]
    assert sites("20261024/River/a.wav", "20261025/River/a.wav", "20261025/Cave/a.wav") == ["River", "River", "Cave"]
    assert sites("Plot 1/Night 1/a.wav", "Plot 1/Night 2/a.wav", "Plot 2/Night 1/a.wav") == ["Plot 1", "Plot 1", "Plot 2"]
    assert sites("Danum/24-10-2026/a.wav", "Danum/25-10-2026/a.wav") == ["Danum", "Danum"] and sites("24 Oct 2026/Danum/a.wav", "3 Mac 2026/Danum/a.wav") == ["Danum", "Danum"]
    assert sites("Cave 2/a.wav", "Transect 12/a.wav", "Marudi/a.wav", "Site 24-10/a.wav") == ["Cave 2", "Transect 12", "Marudi", "Site 24-10"]
    assert sites("20261024/a.wav", "20261025/a.wav") == [None, None] and sites("a.wav", "River/b.wav") == [None, "River"] and sites("River/a.wav") == ["River"]


def test_asking_for_the_site_is_quick_in_a_big_survey():
    s = engine.Survey(Path(tempfile.mkdtemp())); s.files = {str(Path(f"River/{i % 40}/{i}.wav")): {} for i in range(3000)}; s.passes = [{"file": f} for f in s.files for _ in range(4)]
    t = time.time(); [s.site_of(p["file"]) for p in s.passes]; assert time.time() - t < 1.5


def test_wind_part_leaves_out_copy_dates_and_what_is_not_a_bat():
    d = folder(("nodate.wav", dict(bats=[(.5, 25)])), ("20261024_213000.wav", dict(bats=[(.5, 25)], seed=2)))
    s = scan(d); s.label([p["id"] for p in s.passes], "Mops plicatus"); w = s.wind_risk()
    assert w["labelled"] == 2 and w["by_hour"] == {21: 1} and w["nights"] == 1
    s.label([0], None); s.passes[0]["suggestion"] = names.NOT_A_BAT; assert s.wind_risk()["labelled"] + s.wind_risk()["by_sound"] == 1


def test_a_library_folder_called_noise_teaches_what_is_not_a_bat():
    lib = folder(("Myotis muricola/a.wav", dict(bats=[(.5, 50)])), ("Noise/n.wav", dict(bats=[(.5, 24)], seed=3)), ("Hipposideros larvatus/h.wav", dict(bats=[(.5, 90)], seed=4)))
    d = folder(("x.wav", dict(bats=[(.5, 24)], seed=9))); s = scan(d); s.set_reference(lib, 1, progress=lambda m: None)
    assert "Noise" not in s.reference["species"] and names.NOT_A_BAT in s.reference["species"] and "Noise" not in s.known_species()
    for c in lib.glob(".wildward-reference*.npz"): c.write_bytes(c.read_bytes()[:200])       # cut short when the computer went off
    s = engine.Survey(d); assert s.relearn and s.passes


def test_a_big_picture_is_whole_or_not_there():
    d = folder(("a.wav", dict(bats=[(.5, 50)]))); s = scan(d); real = engine.media.spectrogram_png
    def half(clip, path, **kw):
        Path(path).write_bytes(b"half a picture"); raise KeyboardInterrupt
    engine.media.spectrogram_png = half
    try: s.big_spectrogram(0); raise AssertionError
    except KeyboardInterrupt: pass
    finally: engine.media.spectrogram_png = real
    assert s.big_spectrogram(0).stat().st_size > 2000


def test_sweeps_with_a_long_flat_tail_are_not_tones():
    sr = 384_000
    for parts, hint in (((45, 25, 3), (25, 24.4, 12)), "open-air"), (((90, 47, 2), (47, 46, 9)), "vesper"):
        f = np.concatenate([np.linspace(a * 1e3, b * 1e3, int(ms / 1000 * sr)) for a, b, ms in parts]); call = .3 * signal.windows.tukey(len(f), .05) * np.sin(2 * np.pi * np.cumsum(f) / sr)
        x = np.random.default_rng(1).normal(0, .002, sr)
        for k in range(8): x[20_000 + k * 44_000: 20_000 + k * 44_000 + len(call)] += call
        s = calls.summarise(calls.measure_calls(x.astype(np.float32), sr)); assert hint in calls.sound_type(s)["hint"], (s, calls.sound_type(s))


def test_echoes_are_not_calls():
    """Ten calls 100 ms apart, each with a tail of weaker and weaker echoes, are ten calls of about 12 ms."""
    sr = 384_000; n = int(.012 * sr); call = .3 * signal.windows.tukey(n, .1) * np.sin(2 * np.pi * np.cumsum(np.linspace(46e3, 40e3, n)) / sr); rng = np.random.default_rng(2)
    x = rng.normal(0, .0015, int(1.1 * sr))
    for k in range(10):
        a = int((.03 + .1 * k) * sr); x[a:a + n] += call
        for ms, db in ((15, 12), (19, 15), (23, 19), (28, 22), (33, 25)):
            b, m = a + int(ms / 1000 * sr), n // 5; x[b:b + m] += 10 ** (-db / 20) * call[-m:]
    s = calls.summarise(calls.measure_calls(x.astype(np.float32), sr))
    assert s["n_calls"] == 10 and abs(s["interval_ms"] - 100) < 3 and 8 < s["duration_ms"] < 20, s


# ---------- recordings another program was still writing, and one that was replaced in the middle of a folder ----------

NIGHT = [(.5, 45), (2.0, 60), (3.5, 90)]


def half(path: Path, seconds: float = 3.0, bats=NIGHT, seed: int = 7) -> bytes:
    """Write only the beginning of a recording of 5 seconds, as a detector or a copy leaves it that is not done. Returns the whole one."""
    whole = recording(path, bats, seconds=5, seed=seed).read_bytes(); x, sr = sf.read(path, dtype="int16"); sf.write(path, x[:int(seconds * sr)], sr, subtype="PCM_16"); return whole


def by_tone(s) -> list:
    return sorted((p["file"].replace("\\", "/"), round(p["measures"]["f_char_khz"]), p["label"]) for p in s.passes)


def in_order(s) -> None:
    """Every pass has its own number, its own row of numbers and its own picture."""
    assert [p["id"] for p in s.passes] == list(range(len(s.passes))) and len(s.emb) == len(s.passes) == len({(s.media / f"{s.picture(p['id'])}.png").read_bytes() for p in s.passes})
    fresh = engine.Survey(Path(tempfile.mkdtemp())); [shutil.copy2(s.folder / p["file"], fresh.folder / Path(p["file"]).name) for p in s.passes if (s.folder / p["file"]).exists()]; fresh.scan(progress=lambda m: None)
    want = {(p["file"], p["start"]): ((fresh.media / f"{p['id']}.png").read_bytes(), fresh.emb[p["id"]]) for p in fresh.passes}
    for p in s.passes:
        if (s.folder / p["file"]).exists(): pic, row = want[(Path(p["file"]).name, p["start"])]; assert (s.media / f"{s.picture(p['id'])}.png").read_bytes() == pic and np.allclose(s.emb[p["id"]], row, atol=1e-5), p


def test_a_recording_that_grows_while_it_is_read_is_tried_again():
    d = folder(("a.wav", dict(bats=[(.5, 50)]))); whole = half(d / "b.wav"); real = detect.find_in
    def writing(rec, rel):   # the other program goes on writing while Listen looks for bats
        if rel == "b.wav": (d / "b.wav").write_bytes(whole)
        return real(rec, rel)
    detect.find_in = writing
    try: s = scan(d)
    finally: detect.find_in = real
    assert by_tone(s) == [("a.wav", 50, None)] and len(s.emb) == 1 and [(k["file"], "still writing" in k["reason"]) for k in s.skipped] == [("b.wav", True)], (by_tone(s), s.skipped)
    s = open_(d); assert by_tone(s) == [("a.wav", 50, None), ("b.wav", 45, None), ("b.wav", 60, None), ("b.wav", 90, None)] and not s.skipped and s.notice is None; in_order(s)


def test_a_recording_that_failed_while_it_was_written_is_tried_again():
    """It was complete a moment after Listen gave up. The size and date of the complete one must not count as tried."""
    d = folder(("a.wav", dict(bats=[(.5, 50)]))); whole = recording(d / "b.wav", [(.5, 60)]).read_bytes(); (d / "b.wav").write_bytes(b"RIFF"); real = metadata.read
    def reads(path):
        if Path(path).name == "b.wav": (d / "b.wav").write_bytes(whole); raise ValueError("cut short")
        return real(path)
    metadata.read = reads
    try: s = scan(d)
    finally: metadata.read = real
    assert len(s.passes) == 1 and s.skipped[0]["file"] == "b.wav"; assert by_tone(open_(d)) == [("a.wav", 50, None), ("b.wav", 60, None)]


def test_the_whole_recording_takes_the_place_of_its_beginning():
    """The other program had paused. Nothing counts twice, and every label is on its pass again."""
    d = folder(("a.wav", dict(bats=[(.5, 75)])), ("c.wav", dict(bats=[(.5, 30)], seed=2))); whole = half(d / "b.wav"); s = scan(d); assert [p["file"] for p in s.passes] == ["a.wav", "b.wav", "b.wav", "c.wav"]
    s.passes[1]["suggestion"], s.passes[1]["confidence"] = "Myotis ater", .9
    s.label([1], "Myotis muricola"); s.label([2], names.NOT_A_BAT); s.label([3], "Mops plicatus"); s.big_spectrogram(3); check = s.passes[1]["check"]; (d / "b.wav").write_bytes(whole)
    s = open_(d); assert by_tone(s) == [("a.wav", 75, None), ("b.wav", 45, "Myotis muricola"), ("b.wav", 60, names.NOT_A_BAT), ("b.wav", 90, None), ("c.wav", 30, "Mops plicatus")] and not s.lost, (by_tone(s), s.lost)
    assert s.notice.startswith("2 of your 2 labels were put back") and next(p for p in s.passes if p["label"] == "Myotis muricola")["check"] == check and s.files["b.wav"]["seconds"] == 5; in_order(s)
    assert len(list((d / ".wildward").glob("media*"))) == 1; again = open_(d); assert by_tone(again) == by_tone(s) and again.notice is None
    s = open_(d, rescan=True); assert by_tone(s) == by_tone(again) and not s.lost


def test_the_only_recording_of_a_survey_may_grow_too():
    d = Path(tempfile.mkdtemp()); whole = half(d / "b.wav"); scan(d).label([0, 1], "Myotis muricola"); (d / "b.wav").write_bytes(whole)
    s = open_(d); assert by_tone(s) == [("b.wav", 45, "Myotis muricola"), ("b.wav", 60, "Myotis muricola"), ("b.wav", 90, None)] and not s.lost; in_order(s)


def test_labels_wait_when_the_scan_of_the_whole_recording_stops():
    d = folder(("a.wav", dict(bats=[(.5, 75)]))); whole = half(d / "b.wav"); s = scan(d); s.label([1], "Myotis muricola"); s.label([2], "Mops plicatus"); (d / "b.wav").write_bytes(whole)
    recording(d / "0.wav", [(.5, 30)], seed=4)
    s = engine.Survey(d); s.scan(progress=lambda m: None, report=lambda n, total, left: setattr(s, "stop", True)); assert s.stop   # after the new one, before b.wav
    s = engine.Survey(d); assert by_tone(s) == [("a.wav", 75, None)] and sorted(o["label"] for o in s.lost) == ["Mops plicatus", "Myotis muricola"] and s.pending() == ["0.wav", "b.wav"]
    s = open_(d); assert by_tone(s) == [("0.wav", 30, None), ("a.wav", 75, None), ("b.wav", 45, "Myotis muricola"), ("b.wav", 60, "Mops plicatus"), ("b.wav", 90, None)] and not s.lost; in_order(s)


def test_a_whole_recording_that_vanished_or_grew_on_keeps_its_labels():
    d = folder(("a.wav", dict(bats=[(.5, 75)]))); whole = half(d / "b.wav"); scan(d).label([1, 2], "Myotis muricola"); half(d / "b.wav", 4); s = engine.Survey(d); s.follow_moves(); assert len(s.passes) == 1 and len(s.lost) == 2
    (d / "b.wav").unlink()   # gone before anybody read it
    s = open_(d); assert by_tone(s) == [("a.wav", 75, None)] and len(s.lost) == 2; s = open_(d, rescan=True); assert len(s.lost) == 2 and "0 of your 2" in s.notice
    recording(d / "b.wav", [(.5, 45)], seconds=5, seed=30); s = open_(d); assert by_tone(s) == [("a.wav", 75, None), ("b.wav", 45, None)] and len(s.lost) == 2   # another one with that name gets nothing
    (d / "b.wav").unlink(); (d / "River").mkdir(); (d / "River" / "b.wav").write_bytes(whole)      # it is back, longer still and in another folder
    s = open_(d); assert [x for x in by_tone(s) if x[0] == "River/b.wav"] == [("River/b.wav", 45, "Myotis muricola"), ("River/b.wav", 60, "Myotis muricola"), ("River/b.wav", 90, None)] and not s.lost, (by_tone(s), s.lost)


def test_a_whole_recording_that_cannot_be_read_keeps_its_labels():
    d = folder(("a.wav", dict(bats=[(.5, 75)]))); whole = half(d / "b.wav"); scan(d).label([1, 2], "Myotis muricola"); (d / "b.wav").write_bytes(whole); real = engine.Survey._read_file
    def fails(self, rel, *a): raise PermissionError(13, "in use")
    engine.Survey._read_file = fails
    try: s = open_(d); assert len(s.passes) == 1 and len(s.lost) == 2 and s.notice.startswith("0 of your 2 labels")
    finally: engine.Survey._read_file = real
    s = open_(d); assert [p["label"] for p in s.passes if p["file"] == "b.wav"] == ["Myotis muricola"] * 2 + [None] and not s.lost


def test_only_the_same_beginning_is_the_same_recording():
    """Shorter now, longer with another beginning, or a survey that does not know the exact length: another recording, as always."""
    def after(change, forget=False):
        d = folder(("a.wav", dict(bats=[(.5, 75)]))); whole = half(d / "b.wav"); s = scan(d); s.label([1, 2], "Myotis muricola")
        if forget: j = json.loads(s.state_path.read_text(encoding="utf8")); [i.pop("frames") for i in j["files"].values()]; s.state_path.write_text(json.dumps(j), encoding="utf8")
        change(d / "b.wav", whole); s = open_(d); assert "1 recordings were replaced" in s.notice and sum("(replaced " in p["file"] and p["label"] == "Myotis muricola" for p in s.passes) == 2 and not s.lost, by_tone(s)
        return [round(p["measures"]["f_char_khz"]) for p in s.passes if p["file"] == "b.wav" and not p["label"]]
    assert after(lambda f, whole: half(f, 1.5)) == [45]
    assert after(lambda f, whole: recording(f, NIGHT, seconds=5, seed=8)) == [45, 60, 90]   # the same bats at the same moments, but not the same sound
    assert after(lambda f, whole: f.write_bytes(whole), forget=True) == [45, 60, 90]


def test_a_grown_recording_on_a_card_that_cannot_be_written_stays_as_it_was():
    d = folder(("a.wav", dict(bats=[(.5, 75)]))); whole = half(d / "b.wav"); scan(d).label([1, 2], "Myotis muricola"); (d / "b.wav").write_bytes(whole); real, kept = engine._write, (d / ".wildward" / "survey.json").read_bytes()
    for fails in ("embeddings", "survey.json"):
        def full(path, *a, **k): return (_ for _ in ()).throw(OSError(28, "No space left on device")) if path.name.startswith(fails) else real(path, *a, **k)
        engine._write = full
        try: s = engine.Survey(d); s.follow_moves()
        finally: engine._write = real
        assert len(s.passes) == len(s.emb) == 3 and not s.lost and (d / ".wildward" / "survey.json").read_bytes() == kept and s._data_files(s.data)[0].exists() and len(list((d / ".wildward").glob("media*"))) == 1
    s = open_(d); assert [p["label"] for p in s.passes if p["file"] == "b.wav"] == ["Myotis muricola"] * 2 + [None]


def test_a_grown_recording_beside_moved_and_replaced_ones():
    d = folder(("a.wav", dict(bats=[(.5, 75)])), ("c.wav", dict(bats=[(.5, 30)], seed=2)), ("e.wav", dict(bats=[(.5, 100)], seed=3))); whole = half(d / "b.wav"); s = scan(d)
    for p in s.passes: s.label([p["id"]], f"Bat {p['file'][0]}")
    (d / "b.wav").write_bytes(whole); (d / "a.wav").rename(d / "z.wav"); recording(d / "c.wav", [(.5, 50)], seed=12); os.utime(d / "c.wav", (1.9e9, 1.9e9))
    s = open_(d); assert [(f.split(" ")[0], k, l) for f, k, l in by_tone(s)] == [("b.wav", 45, "Bat b"), ("b.wav", 60, "Bat b"), ("b.wav", 90, None), ("c", 30, "Bat c"), ("c.wav", 50, None), ("e.wav", 100, "Bat e"), ("z.wav", 75, "Bat a")], by_tone(s)
    assert not s.lost and "were replaced" in s.notice; in_order(s)


def grow(d: Path, name: str, whole: bytes, seconds: float) -> None:
    (d / name).write_bytes(whole[:44 + int(seconds * 384_000) * 2])


def test_of_two_labels_for_one_pass_the_newest_counts():
    """The first ones could not be put back, because the recording grew on. The person labels the same passes again."""
    d = folder(("a.wav", dict(bats=[(.5, 75)])), ("z.wav", dict(bats=[(.5, 30)], seed=3))); whole = half(d / "b.wav"); s = scan(d); s.label([p["id"] for p in s.passes if p["file"] == "b.wav"], "Mops plicatus")
    grow(d, "b.wav", whole, 3.2); recording(d / "zz.wav", [(.5, 40)], seed=4); s = engine.Survey(d); s.scan(progress=lambda m: None, report=lambda n, total, left: n == total and grow(d, "b.wav", whole, 3.4))   # while a later one is read
    s = engine.Survey(d); mine = [p["id"] for p in s.passes if p["file"] == "b.wav"]; assert len(mine) == 2 and len(s.lost) == 2 and not any(s.passes[i]["label"] for i in mine)
    s.label(mine, "Myotis muricola"); (d / "b.wav").write_bytes(whole); s = open_(d)
    assert [x for x in by_tone(s) if x[0] == "b.wav"] == [("b.wav", 45, "Myotis muricola"), ("b.wav", 60, "Myotis muricola"), ("b.wav", 90, None)] and [o["label"] for o in s.lost] == ["Mops plicatus"] * 2, (by_tone(s), s.lost)


def test_a_grown_recording_moves_only_as_many_pictures_as_it_had():
    """Copying the pictures and sounds of a whole survey took minutes on a memory card, while the page showed nothing."""
    d = folder(("a.wav", dict(bats=[(.5, 75)])), *((f"c{i}.wav", dict(bats=[(.5, 20 + 9 * i)], seed=10 + i)) for i in range(8))); whole = half(d / "b.wav"); s = scan(d); [s.big_spectrogram(p["id"]) for p in s.passes]
    s.label([p["id"] for p in s.passes if p["file"] in ("b.wav", "c7.wav")], "Myotis muricola"); names_ = {f.name for f in s.media.iterdir()}; copies, real = [], shutil.copyfile
    shutil.copyfile = lambda a, b, **k: copies.append(b) or real(a, b, **k)
    try: grow(d, "b.wav", whole, 4); s = engine.Survey(d); s.follow_moves(); assert len(copies) == 4 and s.media.name == "media" and len(s.passes) == 9; in_order(s)
    finally: shutil.copyfile = real
    assert len(names_ - {f.name for f in s.media.iterdir()}) == 4 * 3   # those of the two that went, and of the two that took their numbers
    s = open_(d); in_order(s); (d / "b.wav").write_bytes(whole); s = open_(d); in_order(s); assert len(s.passes) == 12 and sum(p["label"] == "Myotis muricola" for p in s.passes) == 3 and not s.lost
    fresh = engine.Survey(Path(tempfile.mkdtemp())); [shutil.copy2(f, fresh.folder / f.name) for f in d.glob("*.wav")]; fresh.scan(progress=lambda m: None); big = {(p["file"], p["start"]): fresh.big_spectrogram(p["id"]).read_bytes() for p in fresh.passes}
    assert all(s.big_spectrogram(p["id"]).read_bytes() == big[p["file"], p["start"]] for p in s.passes)
    srv = server.serve(app := server.App(s), 0); threading.Thread(target=srv.serve_forever, daemon=True).start(); before = {p["id"]: (s.media / f"{s.picture(p['id'])}.png").read_bytes() for p in s.passes}; assert any("picture" in p for p in s.passes)
    try: assert all(urllib.request.urlopen(f"http://127.0.0.1:{app.port}/media/{i}.png").read() == pic for i, pic in before.items())   # the page asks by number
    finally: srv.shutdown(); srv.server_close()
    [f.unlink() for f in s.media.glob("*.png")]; s.remake_media(); assert all((s.media / f"{s.picture(p['id'])}.png").exists() for p in s.passes); s = open_(d, rescan=True); in_order(s); assert not any("picture" in p for p in s.passes)


def test_a_copy_read_by_a_stopped_scan_counts_once_when_the_first_one_goes():
    for gone in (lambda f: f.unlink(), lambda f: recording(f, [(.5, 50)], seed=9)):
        d = folder(("X/b.wav", dict(bats=[(.5, 75)]))); scan(d).label([0], "Myotis muricola"); shutil.copy2(d / "X" / "b.wav", d / "c.wav"); recording(d / "z.wav", [(.5, 30)], seed=4)
        s = engine.Survey(d); s.scan(progress=lambda m: None, report=lambda n, total, left: setattr(s, "stop", True)); gone(d / "X" / "b.wav")   # after c.wav
        s = open_(d); assert [x for x in by_tone(s) if x[0] in ("c.wav", "z.wav")] == [("c.wav", 75, "Myotis muricola"), ("z.wav", 30, None)], by_tone(s); in_order(s)


def test_the_page_says_that_labels_wait():
    """The recording had grown, and then the scan could not read it: the labels are safe, but nobody sees them."""
    d = folder(("a.wav", dict(bats=[(.5, 75)]))); whole = half(d / "b.wav"); scan(d).label([1, 2], "Myotis muricola"); (d / "b.wav").write_bytes(whole); app, real = server.App(), (embed.ready, engine.Survey._read_file)
    def fails(): raise RuntimeError("no model")
    def stopped(self, *a): self.stop = True; raise PermissionError(13, "in use")
    try:
        embed.ready = fails; app.open(str(d), None, False); assert wait(app).notice == "The scan failed: no model. Your saved results are open. 2 of your labels wait for recordings that have to be read first. Open the folder again to read them."
        embed.ready, engine.Survey._read_file = real[0], stopped; app.open(str(d), None, False)
        assert wait(app).notice == "The scan was stopped. 1 new recordings are not in these results yet, and 2 of your labels wait for them. Open the folder again and it goes on where it was."
    finally: embed.ready, engine.Survey._read_file = real
    open_(d); s = open_(d); assert [p["label"] for p in s.passes if p["file"] == "b.wav"] == ["Myotis muricola"] * 2 + [None] and not s.lost and not s.waiting()


def test_what_was_noted_about_a_place_goes_with_the_whole_recording():
    """The detector writes its serial number at the end of the file, and that gives the place another name."""
    d = folder(("a.wav", dict(bats=[(.5, 75)])), ("Pond/a.wav", dict(bats=[(.5, 30)], seed=2))); rel = {f: str(Path(f) / "b.wav") for f in ("Lake", "Pond")}
    for n, f in enumerate(rel): half(d / f / "b.wav", seed=7 + n)
    s = scan(d); [s.set_context(f, {"note": f"under the bridge, {f}"}) for f in rel]
    for n, f in enumerate(rel): recording(d / "x.wav", NIGHT, seconds=5, seed=7 + n); guano.write_copy(d / "x.wav", d / rel[f], {"Serial": "S4U01234"}); (d / "x.wav").unlink()
    s = open_(d); assert s.site_of(rel["Lake"]) == "Lake · S4U01234" and s.context_for(rel["Lake"])["note"] == "under the bridge, Lake", s.context
    assert s.context_for(str(Path("Pond/a.wav")))["note"] == "under the bridge, Pond" and not s.context_for(rel["Pond"]), "another recording is still at the place without a number"


def same_dates(d: Path) -> None:
    for f in d.rglob("*.wav"): os.utime(f, (1.7e9, 1.7e9))


def listened(d: Path) -> list:
    """The recordings Listen listens to when it opens this survey."""
    real, heard = engine._fingerprint, []; engine._fingerprint = lambda path, *a: heard.append(Path(path).name) or real(path, *a)
    try: s = engine.Survey(d); s.follow_moves(); return heard
    finally: engine._fingerprint = real


def test_one_recording_replaced_in_the_middle_of_a_folder():
    """A detector without a clock: the same name, size and date."""
    d = folder(*((f"M{i}.wav", dict(bats=[(.5, 40 + 9 * i)], seed=i)) for i in range(5))); same_dates(d); scan(d).label([0, 1, 2, 3, 4], "Myotis muricola"); time.sleep(.05)
    recording(d / "M2.wav", [(.5, 110)], seed=20); same_dates(d); s = open_(d); assert "1 recordings were replaced" in s.notice and [(p["file"], p["label"]) for p in s.passes if round(p["measures"]["f_char_khz"]) == 110] == [("M2.wav", None)]
    assert len(s.passes) == 6 and [round(p["measures"]["f_char_khz"]) for p in s.passes if "(replaced " in p["file"] and p["label"]] == [58] and sum(p["label"] == "Myotis muricola" for p in s.passes) == 5; assert open_(d).notice.endswith("Read every recording again to leave them out.")
    (d / "M1.wav").rename(d / "x"); (d / "M3.wav").rename(d / "M1.wav"); (d / "x").rename(d / "M3.wav"); s = open_(d); assert {p["file"]: round(p["measures"]["f_char_khz"]) for p in s.passes if p["file"] in ("M1.wav", "M3.wav")} == {"M1.wav": 67, "M3.wav": 49} and all(p["label"] for p in s.passes if p["file"] != "M2.wav")   # swapped


def test_a_folder_that_was_only_touched_is_listened_to_once():
    d = folder(*((f"M{i:02d}.wav", dict(bats=[], seconds=.3, seed=i)) for i in range(30))); same_dates(d); scan(d); assert listened(d) == listened(d) and len(listened(d)) == 2 and engine._touched(d / "M00.wav") and engine._touched(d / "no.wav") is None
    time.sleep(.05); same_dates(d); heard = listened(d); assert len(heard) == 12 and {"M00.wav", "M29.wav"} < set(heard) and len(listened(d)) == 2, heard   # the same dates again, but the disk noticed
    time.sleep(.05); [os.utime(d / f"M{i:02d}.wav", (1.7e9, 1.7e9)) for i in (7, 8, 20)]; assert sorted(listened(d)) == ["M00.wav", "M07.wav", "M08.wav", "M20.wav", "M29.wav"] and len(listened(d)) == 2
    f = d / ".wildward" / "survey.json"; j = json.loads(f.read_text(encoding="utf8")); [i.pop("touched") for i in j["files"].values()]; f.write_text(json.dumps(j), encoding="utf8")   # a survey of version 0.6.0
    assert len(listened(d)) == 2 and all(i["touched"] for i in json.loads(f.read_text(encoding="utf8"))["files"].values())


def test_a_touched_recording_another_program_holds_is_listened_to_next_time():
    d = folder(*((f"M{i}.wav", dict(bats=[(.5, 40 + 9 * i)], seed=i)) for i in range(5))); same_dates(d); scan(d); time.sleep(.05); recording(d / "M2.wav", [(.5, 110)], seed=20); same_dates(d)
    real = engine._fingerprint; engine._fingerprint = lambda path, *a: None if Path(path).name == "M2.wav" else real(path, *a)
    try: s = engine.Survey(d); s.follow_moves(); assert len(s.passes) == 5 and s.notice is None
    finally: engine._fingerprint = real
    assert "1 recordings were replaced" in open_(d).notice


def test_the_maker_stands_once_in_front_of_the_device():
    for said, want in (("Make: Pettersson\nModel: Pettersson M500", "Pettersson M500"), ("Make: PETTERSSON\nModel: Pettersson M500", "Pettersson M500"), ("Make: Wildlife Acoustics\nModel: SM4BAT", "Wildlife Acoustics SM4BAT"), ("Make: Pettersson", "Pettersson"), ("Make: Song\nModel: Songmeter SM4", "Song Songmeter SM4"), ("Model: M500", "M500"), ("Note: x", None)):
        assert metadata._guano(f"GUANO|Version: 1.0\n{said}").get("device") == want, said
    d = folder(("a.wav", dict(bats=[(.5, 50)]))); s = scan(d); s.files_meta["a.wav"] = {"device": "Pettersson Pettersson M500", "serial": "7"}; s.save()   # read by version 0.6.0
    assert open_(d).sites_and_nights()[0][0]["device"] == "Pettersson M500"


if __name__ == "__main__":
    only = sys.argv[1:]
    for name, fn in list(globals().items()):
        if name.startswith("test_") and (not only or any(o in name for o in only)):
            fn()
            print("ok ", name)
