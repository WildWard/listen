"""Does Listen come to the same result on another kind of computer, and how long does it take there?

  python tests/same_result.py run FOLDER        scans a made-up evening with the real sound model, names a few passes
                                                and writes what came out to FOLDER
  python tests/same_result.py compare ONE TWO   puts two such folders side by side. Stops with an error if they differ

The recordings are made up (four kinds of calls in noise), so this says nothing about how well Listen knows real bats.
"""
import json
import platform
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

SR, FILES, SECONDS = 384_000, 24, 15
KINDS = {"Testus constans": (85, 85, 12), "Testus altus": (118, 118, 8), "Testus cadens": (92, 41, 4), "Testus humilis": (39, 31, 7)}   # from kHz, to kHz, ms
NAMED = 3        # passes of each kind that get a name, as a user would do it
KHZ, ALIKE = .3, .999   # differences allowed: frequencies in kHz, and how alike the answers of the sound model must be (1 = the same)


def evening(folder: Path) -> list[dict]:
    """Writes the recordings and returns what is in them."""
    import soundfile as sf
    from scipy import signal
    truth, kinds = [], list(KINDS)
    for f in range(FILES):
        rng = np.random.default_rng(f)
        x = rng.normal(0, .002, SR * SECONDS)
        for k in range(3):
            kind = kinds[(f + k) % len(kinds)]
            a, b, ms = KINDS[kind]
            a, b, ms, start = a * rng.uniform(.97, 1.03), b * rng.uniform(.97, 1.03), ms * rng.uniform(.9, 1.1), 1 + 4.7 * k
            t = np.arange(int(ms / 1000 * SR)) / SR
            call = signal.windows.tukey(len(t), .2) * signal.chirp(t, a * 1000, t[-1], b * 1000) * rng.uniform(.1, .4)
            for n in range(8):
                at = int((start + n * .09) * SR)
                x[at:at + len(t)] += call
            truth.append({"file": f"20260101_{19 + f // 4}{15 * (f % 4):02d}00.wav", "start": start, "kind": kind})
        sf.write(folder / truth[-1]["file"], x, SR, subtype="PCM_16")
    return truth


def memory_mb() -> int | None:
    """The most memory this program has held so far."""
    try:
        import resource
    except ImportError:   # Windows
        return None
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 ** 2 if sys.platform == "darwin" else 1024))


def run(out: Path) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from listen import embed
    from listen.engine import Survey
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        truth = evening(Path(d))
        embed.ready()
        s, t = Survey(Path(d)), time.time()
        s.scan(progress=lambda m: None)
        seconds = time.time() - t
        assert not s.skipped, s.skipped
        for p in s.passes:
            p["kind"] = next((w["kind"] for w in truth if w["file"] == p["file"] and p["start"] < w["start"] + .8 and p["end"] > w["start"]), None)
        for kind in KINDS:
            some = [p["id"] for p in s.passes if p["kind"] == kind][:NAMED]
            assert len(some) == NAMED, f"only {len(some)} passes of {kind} found"
            s.label(some, kind)
        s.suggest()
        passes = [{"file": p["file"], "start": p["start"], "end": p["end"], "kind": p["kind"], "named": bool(p["label"]), "suggestion": p["suggestion"],
                   "confidence": p["confidence"], "f_char_khz": p["measures"].get("f_char_khz"), "calls": len(p["calls"])} for p in s.passes]
        np.save(out / "model.npy", s.emb)
    open_ = [p for p in passes if not p["named"]]
    result = {"system": platform.system(), "chip": platform.machine(), "python": platform.python_version(), "recorded_seconds": FILES * SECONDS,
              "scan_seconds": round(seconds, 1), "most_memory_mb": memory_mb(), "passes_made": len(truth), "passes_found": len(passes),
              "suggestions": len(open_), "suggestions_right": sum(p["suggestion"] == p["kind"] for p in open_)}
    (out / "result.json").write_text(json.dumps(result | {"passes": passes}, indent=1), encoding="utf8")
    print(json.dumps(result, indent=1))


def compare(one: Path, two: Path) -> int:
    a, b = (json.loads((d / "result.json").read_text(encoding="utf8")) for d in (one, two))
    for r in (a, b):
        print(", ".join(f"{k} {v}" for k, v in r.items() if k != "passes"))
    if len(a["passes"]) != len(b["passes"]):
        print(f"DIFFERENT: {len(a['passes'])} and {len(b['passes'])} passes")
        return 1
    wrong, khz = [], 0
    for p, q in zip(a["passes"], b["passes"]):
        same = all(p[k] == q[k] for k in ("file", "kind", "suggestion", "calls")) and abs(p["start"] - q["start"]) < .01 and abs(p["end"] - q["end"]) < .01
        f, g = p["f_char_khz"], q["f_char_khz"]
        if f is not None and g is not None:
            khz = max(khz, abs(f - g))
        if not same or (f is None) != (g is None) or (f is not None and abs(f - g) > KHZ):
            wrong.append((p, q))
    x, y = np.load(one / "model.npy"), np.load(two / "model.npy")
    alike = float(((x * y).sum(1) / (np.linalg.norm(x, axis=1) * np.linalg.norm(y, axis=1))).min())
    print(f"{len(a['passes'])} passes side by side: largest difference in frequency {khz:.3f} kHz, the sound model's answers at least {alike:.6f} alike (1 = the same)")
    for p, q in wrong:
        print("DIFFERENT:", p, q, sep="\n  ")
    model_differs = not alike >= ALIKE   # this way round an answer that is no number counts as different too
    if model_differs:
        print("DIFFERENT: the answers of the sound model")
    return int(bool(wrong) or model_differs)


if __name__ == "__main__":
    what, *folders = sys.argv[1:] or [""]
    if (what, len(folders)) == ("run", 1):
        run(Path(folders[0]))
    elif (what, len(folders)) == ("compare", 2):
        sys.exit(compare(*map(Path, folders)))
    else:
        sys.exit(__doc__)
