"""Find bat passes in ultrasonic recordings.

A pass is a short burst of echolocation calls (one bat flying by). We work at 384 kHz,
look for energy in the 15-180 kHz band well above the file's own noise floor, and merge
detections that are close in time into passes.

Recordings are read a minute at a time, so a file that runs all night needs no more memory than a short one.
"""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

SR = 384_000
MIN_SR = 192_000          # below this the file can't hold most bat calls
MAX_SR = 1_000_000        # and no detector records faster than this
FRAME, HOP = 2048, 1024   # ~5.3 ms frames
BAND = (15_000, 180_000)
WINDOW = 160_000          # one Perch input: 0.417 s real time, 5 s once slowed 12x
AUDIO_EXT = {".wav", ".flac"}
# other sound files people have in survey folders: listed as skipped, never passed over in silence
OTHER_AUDIO = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".aif", ".aiff", ".wac", ".wv", ".w4v", ".raw", ".zc", ".anl"}
OWN_FOLDERS = {".wildward", "WildWard results"}   # what Listen itself writes into a survey folder
BLOCK_S = 60.0            # seconds of real time read at once
LEAD_S = 0.064            # read before and after each piece, so the filter has settled where we measure (24 frames)
MAX_PASS_S = 5.0          # on a busy night the bats never stop: longer runs are cut at their longest pause
# The noise floor of a frequency bin is taken from its quietest fifth of the time, because a horseshoe bat close to
# the microphone is on air more than half of it. In plain noise that level sits 4.9 dB below the median, which is
# what the thresholds were tuned on, so it is added back.
FLOOR_PCT, FLOOR_FIX = 20, 4.9
SILENCE_DB = -150.0   # quieter than any microphone: zeros in the file


@dataclass
class Pass:
    file: str
    start: float        # seconds
    end: float
    peak_khz: float     # frequency with the most energy
    calls: int          # number of separate call frames above threshold
    snr_db: float
    channel: int = 0


def top_hz(real_sr: float | None) -> float:
    """The highest frequency worth measuring. Bringing a 192 kHz file up to 384 kHz leaves a faint mirror image of
    every call above 96 kHz, which must never be mistaken for the call itself."""
    return min(BAND[1], 0.475 * real_sr) if real_sr else BAND[1]


def noise_floor(db: np.ndarray) -> np.ndarray:
    """Per frequency bin, the background level in dB (bins x time in, bins x 1 out). Stretches of digital silence, with which
    some detectors and programs fill the gaps between triggers, are not background: they would make everything else a call."""
    heard = db.max(axis=0) > SILENCE_DB
    if heard.any() and not heard.all():
        db = db[:, heard]
    return np.percentile(db, FLOOR_PCT, axis=1, keepdims=True).astype(np.float32) + FLOOR_FIX


class Recording:
    """One sound file, read piece by piece as mono 384 kHz audio with the low-frequency noise removed.

    time_expansion: how many times slower the file was saved than real time (many detectors and
    libraries store ultrasound slowed 10x or 16x). The real sample rate is file rate x factor."""

    def __init__(self, path: Path, time_expansion: int = 1):
        self.path = Path(path)
        info = sf.info(self.path)
        self.file_sr, self.frames, self.channels = info.samplerate, info.frames, info.channels
        self.real_sr = info.samplerate * max(1, int(time_expansion or 1))
        self.duration = self.frames / self.real_sr
        if self.real_sr < MIN_SR:
            raise ValueError(f"sample rate {info.samplerate} Hz is too low for bat calls. "
                             "If these files are time-expanded, set the time-expansion factor (often 10 or 16).")
        if not self.frames:
            raise ValueError("the file holds no sound")

    def segment(self, start: float, end: float, channel: int = 0) -> np.ndarray:
        """Audio from start to end (seconds, real time), float32 at 384 kHz."""
        start, end = max(0.0, start), min(self.duration, end)
        a = max(0, round((start - LEAD_S) * self.real_sr))
        b = min(self.frames, round((end + LEAD_S) * self.real_sr))
        x, _ = sf.read(self.path, start=a, stop=b, dtype="float32", always_2d=True)
        x = x[:, min(channel, x.shape[1] - 1)]
        if self.real_sr != SR:
            g = int(np.gcd(self.real_sr, SR))
            x = signal.resample_poly(x, SR // g, self.real_sr // g).astype(np.float32)
        sos = signal.butter(6, BAND, "bandpass", fs=SR, output="sos")
        if len(x) > 64:   # shorter than that there is nothing to filter
            x = signal.sosfiltfilt(sos, x).astype(np.float32)
        skip = round((start - a / self.real_sr) * SR)
        return x[skip: skip + round((end - start) * SR)]

    def loudness(self, channel: int = 0) -> np.ndarray:
        """tonal_snr_db for the whole channel, one value per HOP, worked out a minute at a time."""
        out, n_blocks = [], max(1, int(np.ceil((self.duration - 20) / BLOCK_S)))   # a short tail joins the last block
        per_block = int(round(BLOCK_S * SR / HOP))
        for k in range(n_blocks):
            last = k == n_blocks - 1
            x = self.segment(k * BLOCK_S, self.duration if last else (k + 1) * BLOCK_S + FRAME / SR, channel)
            e = tonal_snr_db(x, self.real_sr)
            out.append(e if last else e[:per_block])
        return np.concatenate(out)


def slowed(path: Path, says: int | None, default: int) -> int:
    """How many times slower this file was saved: what the file says about itself if that can be true, else what the user set. A file
    at 384 kHz was not slowed down ten times, whatever the setting says: read like that, it gives wrong numbers that look right."""
    sr, te = sf.info(path).samplerate, max(1, int(default or 1))
    return says if says and MIN_SR <= sr * says <= MAX_SR else te if sr * te <= MAX_SR else 1


def load(path: Path, time_expansion: int = 1, channel: int = 0) -> np.ndarray:
    """A whole recording at once. Raises ValueError if unusable."""
    rec = Recording(path, time_expansion)
    return rec.segment(0, rec.duration, channel)


def tonal_snr_db(x: np.ndarray, real_sr: float | None = None) -> np.ndarray:
    """Per frame: the strongest frequency bin's level above that bin's own noise floor.
    Bat calls are narrow and tonal, so they stand out per bin even when total energy is low."""
    if len(x) < FRAME:
        x = np.pad(x, (0, FRAME - len(x)))
    f, _, S = signal.stft(x, fs=SR, nperseg=512, noverlap=512 - 256, boundary=None, padded=False)
    band = (f >= BAND[0]) & (f <= top_hz(real_sr))
    db = 20 * np.log10(np.abs(S[band]) + 1e-9)
    snr = (db - noise_floor(db)).max(axis=0)
    # resample from 256-sample hops to our 1024-sample frames
    n = len(snr) // 4
    return snr[: n * 4].reshape(n, 4).max(axis=1)


def peak_frequency_khz(x: np.ndarray, real_sr: float | None = None) -> float:
    f, p = signal.welch(x, fs=SR, nperseg=min(2048, len(x)))
    band = (f >= BAND[0]) & (f <= top_hz(real_sr))
    return float(f[band][np.argmax(p[band])] / 1000)


def _cut(seg: np.ndarray) -> list[np.ndarray]:
    """Cut a run of call frames that is too long at the longest pause near its middle."""
    if (seg[-1] - seg[0]) * HOP / SR <= MAX_PASS_S or len(seg) < 2:
        return [seg]
    gaps, lo, hi = np.diff(seg), seg[0] + 0.25 * (seg[-1] - seg[0]), seg[0] + 0.75 * (seg[-1] - seg[0])
    inside = (seg[:-1] >= lo) & (seg[:-1] <= hi)
    k = int(np.argmax(np.where(inside, gaps, 0))) if inside.any() else int(np.argmax(gaps))
    return _cut(seg[: k + 1]) + _cut(seg[k + 1:])


def passes_from_loudness(e: np.ndarray, threshold_db: float = 18.0, merge_gap: float = 0.4,
                         min_calls: int = 2) -> list[tuple[float, float, int, float]]:
    """Frames with a tonal peak threshold_db above the noise floor are call frames; nearby frames form a pass.
    Returns (start, end, calls, snr) per pass."""
    idx = np.flatnonzero(e > threshold_db)
    if not len(idx):
        return []
    runs = np.split(idx, np.flatnonzero(np.diff(idx) * HOP / SR > merge_gap) + 1)
    out = []
    for run in runs:
        for seg in _cut(run):
            calls = int(np.sum(np.diff(seg) > 2)) + 1  # separate bursts of hot frames
            if calls >= min_calls:
                out.append((round(float(seg[0]) * HOP / SR, 3), round((float(seg[-1]) * HOP + FRAME) / SR, 3), calls, round(float(e[seg].max()), 1)))
    return out


def find_passes(x: np.ndarray, file: str, threshold_db: float = 18.0, merge_gap: float = 0.4,
                min_calls: int = 2, real_sr: float | None = None) -> list[Pass]:
    """Passes in audio that is already in memory."""
    found = passes_from_loudness(tonal_snr_db(x, real_sr), threshold_db, merge_gap, min_calls)
    return [Pass(file, s, en, round(peak_frequency_khz(x[int(s * SR): int(en * SR)], real_sr), 1), calls, snr)
            for s, en, calls, snr in found]


def find_in(rec: Recording, file: str) -> list[Pass]:
    """Passes in a recording. With two or more microphones a bat both of them heard counts once, on the louder one."""
    found = [Pass(file, s, en, 0.0, calls, snr, ch) for ch in range(rec.channels)
             for s, en, calls, snr in passes_from_loudness(rec.loudness(ch))]
    if rec.channels > 1:
        kept = []
        for p in sorted(found, key=lambda p: -p.snr_db):
            if not any(k.channel != p.channel and min(k.end, p.end) - max(k.start, p.start) > 0.3 * min(k.end - k.start, p.end - p.start)
                       for k in kept):
                kept.append(p)
        found = sorted(kept, key=lambda p: (p.start, p.channel))
    return found


def pass_windows(x: np.ndarray, p: Pass, max_windows: int = 3, offset: float = 0.0) -> list[np.ndarray]:
    """Up to max_windows Perch-sized windows covering the loudest parts of a pass, peak-normalised.
    offset: where x starts within the recording, in seconds."""
    a, b = int((p.start - offset) * SR), int((p.end - offset) * SR)
    centre_points = [(a + b) // 2] if b - a <= WINDOW else list(np.linspace(a + WINDOW // 2, b - WINDOW // 2, min(max_windows, int(np.ceil((b - a) / WINDOW)))).astype(int))
    out = []
    for c in centre_points:
        s = max(0, min(len(x) - WINDOW, c - WINDOW // 2))
        w = x[s: s + WINDOW]
        if len(w) < WINDOW:
            w = np.pad(w, (0, WINDOW - len(w)))
        out.append((w / (np.abs(w).max() + 1e-9)).astype(np.float32))
    return out


def audio_files(folder: Path) -> tuple[list[Path], list[tuple[Path, str]]]:
    """(recordings Listen can read, [(other sound file, why it can't be read)]) in a folder and its sub-folders,
    without Listen's own output."""
    ours, other = [], []
    for p in sorted(Path(folder).rglob("*")):
        ext = p.suffix.lower()
        if (ext not in AUDIO_EXT and ext not in OTHER_AUDIO) or p.name.startswith("._") or OWN_FOLDERS & set(p.relative_to(folder).parts[:-1]):
            continue
        if not p.is_file():
            if len(str(p)) >= 250:   # Windows hides such files from most programs
                other.append((p, "the path is too long for Windows. Move the survey to a folder with a shorter name."))
        elif ext in AUDIO_EXT:
            ours.append(p)
        else:
            other.append((p, f"{ext} files cannot be read yet. Save them as WAV or FLAC."))
    return ours, other
