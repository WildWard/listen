"""Does Listen really work on this computer? Makes a short recording with a known call, scans it the way the app does,
with the real sound model, and checks what comes out. The installer runs it; you can too:  python -m listen.selftest"""
import sys
import tempfile
import time
from pathlib import Path


def run(say=print) -> None:
    import numpy as np
    import soundfile as sf
    from scipy import signal
    import webview  # noqa: F401   the app's window
    from . import report
    from .engine import Survey

    sr, khz = 384_000, 85.0
    rng = np.random.default_rng(0)
    x = rng.normal(0, 0.002, sr * 2)
    n = int(0.012 * sr)
    call = 0.3 * signal.windows.tukey(n, 0.2) * np.sin(2 * np.pi * khz * 1000 * np.arange(n) / sr)
    for k in range(8):
        a = int((0.4 + 0.09 * k) * sr)
        x[a:a + n] += call
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        folder = Path(d) / "self-test"
        folder.mkdir()
        sf.write(folder / "20260101_213000.wav", x, sr, subtype="PCM_16")
        t = time.time()
        s = Survey(folder)
        s.scan(progress=lambda m: None)
        if s.skipped:
            raise RuntimeError(f"the test recording was skipped: {s.skipped[0]['reason']}")
        if len(s.passes) != 1 or abs(s.passes[0]["measures"].get("f_char_khz", 0) - khz) > 1.5:
            raise RuntimeError("the test call was not found where it is")
        if s.emb.shape != (1, 1536) or not np.isfinite(s.emb).all() or not s.emb.any():
            raise RuntimeError("the sound model gave no usable answer")
        s.label([0], "Hipposideros larvatus")
        out = report.export(s)
        if out["problems"] or out["n_occurrences"] != 1:
            raise RuntimeError(f"the export failed: {out['problems']}")
        if [p["label"] for p in Survey(folder).passes] != ["Hipposideros larvatus"]:
            raise RuntimeError("the saved label could not be read back")
        say(f"Self-test passed: found, measured, labelled and exported a test call in {time.time() - t:.0f} seconds.")


if __name__ == "__main__":
    try:
        run()
    except ImportError as e:
        print(f"Self-test FAILED: a part of the app cannot be loaded ({e}).\n"
              "On Windows this is most often the missing Microsoft Visual C++ runtime. Install it from\n"
              "https://aka.ms/vs/17/release/vc_redist.x64.exe and run the installer again.")
        sys.exit(1)
    except Exception as e:
        print(f"Self-test FAILED: {type(e).__name__}: {e}")
        sys.exit(1)
