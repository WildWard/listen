"""Tests for the optional BSG-BAT second opinion.

The spectrogram test needs librosa (skipped without it). The model test needs PyTorch and the unzipped BSG-BAT
package: set WILDWARD_BSGBAT to its folder (the one with models/, data/ and out/), otherwise it is skipped.
The engine tests use a fake model, so they run anywhere.

Run with:  python -m pytest tests      or      python tests/test_second_opinion.py
"""
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from listen import second_opinion as so  # noqa: E402
from listen.engine import REGIONS, Survey  # noqa: E402


def test_mel_matches_librosa():
    try:
        import librosa
    except ImportError:
        print("skipped: librosa not installed")
        return
    y = np.random.default_rng(1).standard_normal(so.SR).astype(np.float32) * 0.1
    ref = librosa.feature.melspectrogram(y=y, sr=so.SR, n_fft=so.N_FFT, hop_length=so.HOP, n_mels=so.NFREQ,
                                         fmin=so.FMIN, fmax=so.FMAX).T
    mine = so.mel_power(y)
    assert mine.shape == ref.shape
    assert np.max(np.abs(mine - ref)) / np.max(ref) < 1e-5


def test_windows_short_and_long():
    rng = np.random.default_rng(2)
    assert so.windows(rng.standard_normal(so.SR // 10).astype(np.float32)).shape == (1, so.NTIME, so.NFREQ)  # 0.1 s pass
    assert so.windows(rng.standard_normal(so.SR * 3).astype(np.float32)).shape[0] == 4   # 3 s: windows every 0.5 s


def test_real_model_reproduces_their_example():
    """Their out/exampleN.wav.logits were made with model r1: ours must give the same numbers."""
    pkg = os.environ.get("WILDWARD_BSGBAT")
    if not pkg:
        print("skipped: set WILDWARD_BSGBAT to the unzipped bsgbat folder")
        return
    m = so.Model(Path(pkg))
    assert m.name == "BSG-BAT 0.21" and len(m.nets) == 6 and len(m.species) == 21
    import torch
    for k in (1, 2, 3):
        X = so.windows(so.load_audio(Path(pkg) / "data" / f"example{k}.wav"))
        with torch.no_grad():
            r1 = m.nets[0](torch.from_numpy(X)[:, None]).numpy()
        ref = np.loadtxt(Path(pkg) / "out" / f"example{k}.wav.logits")
        assert np.abs(r1 - ref).max() < 0.01


class FakeModel:
    """Says Myotis daubentonii for loud passes and Pipistrellus pipistrellus for quiet ones."""
    path, name = "C:/fake/bsgbat/models", "BSG-BAT 0.21"
    species = ["Myotis daubentonii", "Myotis crypticus", "Pipistrellus pipistrellus"]

    def __init__(self):
        self.lengths = []

    def opinion(self, y):
        self.lengths.append(len(y))
        loud = float(np.abs(y).max()) > 0.5
        return {"species": "Myotis daubentonii" if loud else "Pipistrellus pipistrellus", "p": 0.9, "next": "Myotis crypticus",
                "next_p": 0.1, "background": 0.5}


def survey_with_recording() -> Survey:
    folder = Path(tempfile.mkdtemp())
    y = np.zeros(300_000 * 2, np.float32)   # 2 s at 300 kHz, like the ChiroVox files
    y[300_000:] = 0.9                         # loud second half
    sf.write(folder / "rec.wav", y, 300_000)
    s = Survey(folder)
    s.emb = np.zeros((2, 1536), np.float32)
    s.passes = [{"id": i, "file": "rec.wav", "start": float(i), "end": float(i) + 0.5, "label": None, "cluster": 0,
                 "suggestion": "Myotis myotis", "confidence": 0.8, "measures": {}, "sound": {}} for i in range(2)]
    s.save()          # a scan always ends with a full save
    return s


def test_second_opinion_per_pass_and_nothing_else_changes():
    s = survey_with_recording()
    before = [dict(p) for p in s.passes]
    fake = FakeModel()
    s.set_second_opinion(None, progress=lambda m: None, model=fake)
    assert [p["second"]["species"] for p in s.passes] == ["Pipistrellus pipistrellus", "Myotis daubentonii"]
    assert fake.lengths == [so.SR // 2, so.SR // 2]   # each pass cut out at 384 kHz, 0.5 s long
    for p, b in zip(s.passes, before):
        assert p["suggestion"] == b["suggestion"] and p["label"] == b["label"]
    # saved and loaded back
    again = Survey(s.folder)
    assert again.second["name"] == "BSG-BAT 0.21" and again.passes[1]["second"]["species"] == "Myotis daubentonii"


def test_missing_species_for_the_region():
    s = survey_with_recording()
    s.set_second_opinion(None, progress=lambda m: None, model=FakeModel())
    assert s.second_summary()["missing"] == []          # no region set: nothing to compare with
    s.context["survey"]["region"] = "Hungary"
    info = s.second_summary()
    assert info["region"] == "Hungary"
    assert "Myotis myotis" in info["missing"] and "Myotis daubentonii" not in info["missing"]
    assert len(info["missing"]) == len(set(REGIONS["Hungary"]["species"]) - set(FakeModel.species))


def test_forget_and_rescan_clear_it():
    s = survey_with_recording()
    s.set_second_opinion(None, progress=lambda m: None, model=FakeModel())
    s.set_second_opinion(None, progress=lambda m: None)
    assert s.second is None and not any("second" in p for p in s.passes)
    assert s.summary()["second_opinion"] is None


def test_no_torch_or_no_model_gives_a_plain_message():
    try:
        so.Model(Path(tempfile.mkdtemp()))
    except RuntimeError as e:
        assert "PyTorch" in str(e) or "No BSG-BAT model" in str(e)
    else:
        raise AssertionError("an empty folder must not load")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
