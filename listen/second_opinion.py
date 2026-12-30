"""Optional second opinion from BSG-BAT, a European bat classifier.

BSG-BAT is made by the bsg-bat team (Bird Sounds Global, University of Helsinki, LIFEPLAN), licence CC BY 4.0,
doi 10.5281/zenodo.15495676. Listen does not ship it: the user downloads bsgbat.zip from Zenodo, unzips it and
points Listen at the folder (the one holding models\\ and code\\, or models\\ itself). The network below is a
copy of their Net (code/supervised.py) so Listen never runs code from that folder; only the weights are loaded,
with weights_only=True. Needs PyTorch, which is not in requirements.txt: without it this feature says so and
the rest of Listen works as before.

What it gives: for each pass, the species BSG-BAT finds most likely, with its probability. It never changes
Listen's suggestion or the expert's label. It only knows its own species list (21 in v0.21), so for any bat
outside that list it still names one of its 21: the UI says so next to the answer.

The input pipeline follows their data384.wav2spectrograms: mono 384 kHz, mel power spectrogram (n_fft 1024,
hop 768, 128 slaney mel bands from 9 to 150 kHz), log10, windows of 512 frames (about 1 s) every 250 frames,
normalised per window. The mel filters and STFT are numpy copies of librosa's defaults, so librosa is not needed;
tests/test_second_opinion.py checks them against librosa where it is installed.
"""
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

SR = 384_000
N_FFT, HOP = 1024, 768
NTIME, NHOP, NFREQ = 512, 250, 128
FMIN, FMAX = 9_000.0, 150_000.0
CREDIT = "BSG-BAT (bsg-bat team, University of Helsinki), CC BY 4.0, doi 10.5281/zenodo.15495676"


# ---------- spectrogram (numpy copy of librosa.feature.melspectrogram with their settings) ----------
def _hz_to_mel(f):
    f = np.asanyarray(f, dtype=np.float64)
    f_sp, min_log_hz = 200.0 / 3, 1000.0
    min_log_mel, logstep = min_log_hz / f_sp, np.log(6.4) / 27.0
    return np.where(f >= min_log_hz, min_log_mel + np.log(np.maximum(f, min_log_hz) / min_log_hz) / logstep, f / f_sp)


def _mel_to_hz(m):
    m = np.asanyarray(m, dtype=np.float64)
    f_sp, min_log_hz = 200.0 / 3, 1000.0
    min_log_mel, logstep = min_log_hz / f_sp, np.log(6.4) / 27.0
    return np.where(m >= min_log_mel, min_log_hz * np.exp(logstep * (m - min_log_mel)), f_sp * m)


def mel_filters(sr: int = SR, n_fft: int = N_FFT, n_mels: int = NFREQ, fmin: float = FMIN, fmax: float = FMAX) -> np.ndarray:
    """Slaney-style mel filterbank, area-normalised (librosa.filters.mel defaults). Shape (n_mels, 1 + n_fft // 2)."""
    fft_f = np.linspace(0, sr / 2, 1 + n_fft // 2)
    mel_f = _mel_to_hz(np.linspace(_hz_to_mel(fmin), _hz_to_mel(fmax), n_mels + 2))
    fdiff = np.diff(mel_f)
    ramps = mel_f[:, None] - fft_f[None, :]
    lower, upper = -ramps[:-2] / fdiff[:-1, None], ramps[2:] / fdiff[1:, None]
    w = np.maximum(0, np.minimum(lower, upper))
    w *= (2.0 / (mel_f[2:n_mels + 2] - mel_f[:n_mels]))[:, None]
    return w


_MEL = mel_filters()
_WIN = signal.get_window("hann", N_FFT)   # periodic Hann, as librosa uses


def mel_power(y: np.ndarray) -> np.ndarray:
    """Mel power spectrogram, frames x mel bands (librosa: center=True, zero padding, power 2)."""
    y = np.pad(np.asarray(y, np.float32), N_FFT // 2)
    if len(y) < N_FFT:
        y = np.pad(y, (0, N_FFT - len(y)))
    frames = np.lib.stride_tricks.sliding_window_view(y, N_FFT)[::HOP]
    S = np.abs(np.fft.rfft(frames * _WIN, axis=1)) ** 2
    return (S @ _MEL.T).astype(np.float32)


def _normalize(x: np.ndarray) -> np.ndarray:
    x = (x - np.mean(x)) / (np.std(x) + 1e-12)
    return np.clip(x - np.median(x, axis=0), 0.0, 6.0)


def windows(y: np.ndarray) -> np.ndarray:
    """The model's inputs for one stretch of 384 kHz audio: n x 512 frames x 128 mel bands."""
    S = mel_power(y)
    if len(S) < NTIME:   # short pass: zero-padded to one window, as BSG-BAT does
        X = np.zeros((NTIME, NFREQ), np.float32)
        X[:len(S)] = S
        return _normalize(np.log10(X + 1e-6))[None].astype(np.float32)
    n = max(int(np.ceil((len(S) - NTIME) / NHOP)), 1)
    out = np.empty((n, NTIME, NFREQ), np.float32)
    for i in range(n):
        st = min(i * NHOP, len(S) - NTIME)
        out[i] = _normalize(np.log10(S[st:st + NTIME] + 1e-6))
    return out


def load_audio(path: Path, time_expansion: int = 1, channel: int = 0) -> np.ndarray:
    """Mono float32 at 384 kHz, no filtering (BSG-BAT was trained on unfiltered audio)."""
    x, sr = sf.read(path, dtype="float32", always_2d=True)
    x, sr = x[:, min(channel, x.shape[1] - 1)], sr * time_expansion
    if sr != SR:
        g = np.gcd(sr, SR)
        x = signal.resample_poly(x, SR // g, sr // g).astype(np.float32)
    return x


# ---------- the model ----------
def model_dir(folder: Path) -> Path | None:
    """The folder holding species21bg (or similar) and the model_v*_r*.pt files, given the unzipped package or that folder."""
    folder = Path(folder)
    for d in (folder, folder / "models", folder / "bsgbat" / "models"):
        if d.is_dir() and list(d.glob("model_v*_r*.pt")) and list(d.glob("species*")):
            return d
    return None


class Model:
    """The BSG-BAT ensemble: every model_v*_r*.pt in the folder, logits averaged."""

    def __init__(self, folder: Path):
        try:
            import torch
        except ImportError:
            raise RuntimeError("The second opinion needs PyTorch, which is not installed with WildWard Listen.") from None
        d = model_dir(folder)
        if d is None:
            raise RuntimeError(f"No BSG-BAT model found in {folder}. Point to the unzipped bsgbat folder from Zenodo.")
        self.torch = torch
        sp_file = sorted(d.glob("species*"))[0]
        self.classes = [line.split()[0] for line in sp_file.read_text(encoding="utf8").splitlines() if line.strip()]
        self.files = sorted(d.glob("model_v*_r*.pt"))
        self.version = self.files[0].name.split("_")[1].lstrip("v")
        net_cls = _net_class(torch)
        self.nets = []
        for f in self.files:
            net = net_cls(nclasses=len(self.classes))
            net.load_state_dict(torch.load(f, map_location="cpu", weights_only=True))
            net.eval()
            self.nets.append(net)
        self.path = str(d.resolve())
        self.name = f"BSG-BAT {self.version}"
        # the background class is the last one ("Background" in v0.21); everything else is a species
        self.species = [c.replace("_", " ") for c in self.classes if c.lower() != "background"]

    def logits(self, X: np.ndarray) -> np.ndarray:
        """Mean logit of the ensemble, windows x classes."""
        with self.torch.no_grad():
            t = self.torch.from_numpy(X)[:, None]
            return np.mean([net(t).numpy() for net in self.nets], axis=0)

    def opinion(self, y: np.ndarray) -> dict:
        """Best species for one stretch of 384 kHz audio: highest probability over its windows, background left out."""
        p = 1 / (1 + np.exp(-self.logits(windows(y))))
        best = p.max(axis=0)
        bg = [i for i, c in enumerate(self.classes) if c.lower() == "background"]
        sp = [i for i in range(len(self.classes)) if i not in bg]
        order = sorted(sp, key=lambda i: -best[i])
        name = lambda i: self.classes[i].replace("_", " ")
        return {"species": name(order[0]), "p": round(float(best[order[0]]), 3),
                "next": name(order[1]), "next_p": round(float(best[order[1]]), 3),
                "background": round(float(best[bg[0]]), 3) if bg else None}


def _net_class(torch):
    """BSG-BAT's Net from code/supervised.py (v0.21), copied under CC BY 4.0 (credit in CREDIT)."""
    nn, F = torch.nn, torch.nn.functional

    class Net(nn.Module):
        def __init__(self, ntime=NTIME, nfreq=NFREQ, nclasses=22):
            super().__init__()
            self.conv1 = nn.Conv2d(1, 32, 3, padding=1)
            self.conv2 = nn.Conv2d(32, 64, 3, padding=1)
            self.conv3 = nn.Conv2d(64, 128, 3, padding=1)
            self.conv4 = nn.Conv2d(128, 256, 3, padding=1)
            self.conv5 = nn.Conv2d(256, 512, 3, padding=1)
            self.conv6 = nn.Conv2d(512, 512, 3, padding=1)
            nt, nr = ntime, nfreq
            for _ in range(6):
                nt //= 2
                nr //= 2
            nr *= 4
            self.fc1 = nn.Linear(512 * nt * nr, 512)
            self.fc2 = nn.Linear(512, 128)
            self.fc3 = nn.Linear(128, nclasses)

        def forward(self, x):
            x = F.max_pool2d(F.relu(self.conv1(x)), (2, 2))
            x = F.max_pool2d(F.relu(self.conv2(x)), 2)
            x = F.max_pool2d(F.relu(self.conv3(x)), 2)
            x = F.max_pool2d(F.relu(self.conv4(x)), (2, 2))
            x = F.max_pool2d(F.relu(self.conv5(x)), (2, 1))
            x = F.max_pool2d(F.relu(self.conv6(x)), (2, 1))
            x = torch.flatten(x, 1)
            x = F.relu(self.fc1(x))
            x = F.relu(self.fc2(x))
            return self.fc3(x)

    return Net
