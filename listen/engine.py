"""A survey: a folder of recordings, the passes found in them, clusters, labels and suggestions.

Everything is saved in <folder>/.wildward/ so work survives closing the app:
  survey.json       passes, clusters, labels, suggestions (survey.previous.json: the copy before the last change)
  calls *.jsonl     the measured calls, one line per pass
  embeddings *.npy  one Perch embedding per pass (mean of its windows)
  media*/           spectrogram PNGs and slowed WAVs per pass
  scan/             a scan that is still running, saved file by file, so it can go on where it stopped
  backup/           survey.json as it was before each "scan again"
What the user takes away (tables, report) goes to <folder>/WildWard results/.
"""
import errno
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from datetime import datetime, timedelta
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

import numpy as np
from sklearn.cluster import AgglomerativeClustering
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler

from . import calls as callmod, detect, embed, media, metadata, names, reference as refmod, timestamps

BATCH_WINDOWS = 48        # call windows sent to Perch at once; after each batch the scan is saved
CLUSTER_MAX = 6000        # passes compared all against all; a bigger survey is grouped in rounds of this size
CONTEXT_S = 0.6           # sound around a pass, used to judge the background noise
UNUSUAL_GAP = 0.05   # flag constant-frequency calls at least 5% from every known species' frequency
MIN_CF_KHZ = 25.0
# Open-air foragers: the bats that hunt high in open space, the group found flying inside the turbine
# rotor zone in central Thailand (Srilopan et al. 2026, Biodiversity and Conservation 35:109: Mops,
# Taphozous, Scotophilus, Myotis siligorensis) plus close relatives with the same flight style.
OPEN_AIR_GENERA = {"Mops", "Chaerephon", "Tadarida", "Cheiromeles", "Taphozous", "Saccolaimus", "Scotophilus",
                   "Miniopterus", "Pipistrellus", "Hypsugo", "Scotozous", "Ia",
                   "Nyctalus", "Vespertilio"}   # Europe: noctules and the parti-coloured bat, the classic high fliers
OPEN_AIR_SPECIES = {"Myotis siligorensis"}
OPEN_AIR_SOUNDS = ("open-air hunters", "free-tailed or sheath-tailed")   # second one: surveys scanned before this wording   # unlabelled passes whose call shape points to this group
# Confidence calibration (batlab tools/calibrate_listen.py): maps the classifier's raw top probability to how
# often such an answer was right at recording sites the model had never heard, so "80%" means right ~80% of the time.
_CAL = json.loads((Path(__file__).parent / "calibration.json").read_text(encoding="utf8")) \
    if (Path(__file__).parent / "calibration.json").exists() else {}


def calibrated(raw: float, kind: str) -> float:
    """Never raises a confidence, only lowers it where tests showed the model overconfident: real survey
    passes are messier than the library recordings the calibration was measured on."""
    pts = (_CAL.get("large") or _CAL).get(kind)
    if not pts:
        return raw
    xs, ys = zip(*pts)
    return min(raw, float(np.interp(raw, xs, ys)))


NAMED_HERE = 3.0     # a bat its user has already named in this survey is this many times more likely (batlab, Tests 22 and 23)
SURE = 0.7           # name a species at 70%+ confidence; below that, fall back to a confident genus

# Frequency check. A suggestion gets a "look twice" note when the pass's measured call frequency lies far
# outside every frequency that species has shown in the reference library and this survey's labels.
# It is only a note, the suggestion stays as it is. A first version dropped such suggestions, and on real
# recordings that made things slightly worse: the measured frequency is itself wrong often enough (a
# harmonic, a second bat in the same file). As a note it earns its place: on the Hungarian test survey
# 82% of the suggestions it marked were wrong (27 of 33), against 54% of the rest (132 of 244).
# The margin is wide on purpose: bats shift their calls with clutter.
FIT_MARGIN = 0.25    # a species' known range, widened by a quarter each side
FIT_MIN_CALLS = 3    # only passes with a few clean measured calls get the note

# Species lists per region: a suggestion outside the list is flagged, never blocked.
_REGIONS_FILE = Path(__file__).parent / "regions.json"
REGIONS = json.loads(_REGIONS_FILE.read_text(encoding="utf8")) if _REGIONS_FILE.exists() else {}

# Recording conditions. The same bat calls differently in open air, along an edge or in clutter, and differently
# again when released from the hand or flying in a tent (ChiroVox team, 2026-11). Recorded with the survey and
# exported with every pass, so labelled passes become documented reference calls. Not used by the classifier yet:
# that needs training calls with the same fields filled in (batlab Test 13).
CONTEXT_OPTIONS = {
    "habitat": ["open space", "edge", "clutter", "over water", "at roost"],
    "method": ["static detector", "walked transect", "hand release", "flight tent or enclosure", "hand held"],
}


def clean_context(ctx: dict) -> dict:
    out = {}
    for k in ("habitat", "method"):
        if ctx.get(k) in CONTEXT_OPTIONS[k]:
            out[k] = ctx[k]
    try:
        h = float(ctx.get("height_m"))
        if 0 <= h <= 500:
            out["height_m"] = round(h, 1)
    except (TypeError, ValueError):
        pass
    note = str(ctx.get("note") or "").strip()[:200]
    if note:
        out["note"] = note
    try:
        c = float(ctx.get("clock_h") or 0)
        if c and -14 <= c <= 14:
            out["clock_h"] = c
    except (TypeError, ValueError):
        pass
    if ctx.get("region") in REGIONS:
        out["region"] = ctx["region"]
    return out


def _write(path: Path, fill, keep: Path | None = None) -> None:
    """Write a file through a temporary one, so there is always one whole version on disk. keep: where the old one goes."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        fill(f)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(6):
        try:
            if keep and path.exists():
                os.replace(path, keep)
            os.replace(tmp, path)
            return
        except PermissionError:   # a virus scanner or sync program has it open for a moment
            if attempt == 5:
                raise
            time.sleep(0.2 * (attempt + 1))


def _khz(p: dict) -> float:
    """The frequency a pass is known by: of its calls if they could be measured, else where it is loudest."""
    return float((p.get("measures") or {}).get("f_char_khz") or p["peak_khz"] or 1.0)


def _fingerprint(path: Path) -> str | None:
    """Recognises a recording after it was moved or renamed: its length and 32 small pieces of its sound. Notes that another
    program writes into the file do not make it another recording."""
    try:
        with detect.sf.SoundFile(path) as f:
            h, silent = hashlib.blake2b(f"{f.frames} {f.samplerate} {f.channels}".encode(), digest_size=8), 0
            for k in range(32):
                f.seek(int(f.frames * (k + .5) / 32))
                h.update((part := f.read(2048, dtype="float32")).tobytes())   # as integers, files that hold decimal numbers would all be silence
                silent += not part.any()
            if silent > 8:   # a recorder that writes silence between its triggers: only the whole file tells two nights apart
                f.seek(0)
                while len(part := f.read(1 << 20, dtype="float32")):
                    h.update(part.tobytes())
        return h.hexdigest()
    except Exception:   # not there, not readable right now, or no sound file
        return None


# folder names that say when, not where: 20261024, 2026-10-24, 24-10-2026, 24 Oct 2026, Night 3, card_2, Data
_MONTH = (r"(?:jan(?:uar[yi])?|feb(?:ruar[yi])?|mar(?:ch|et)?|mac|apr(?:il)?|may|mei|june?|juni|july?|juli|julai|aug(?:ust)?|agustus|ogos|"
          r"sept?(?:ember)?|o[ck]t(?:ober)?|nov(?:ember)?|de[cs](?:ember)?|dis(?:ember)?)")
_NOT_A_PLACE = re.compile(r"(?i)[\W_]*((" + "|".join((
    r"(?:night|day|week|month|card|sd|session|trip|data|recordings?|wav|audio|malam|hari|minggu|bulan)[\W_]*\d*", r"(?:19|20)\d{2}(?:[\W_]\d{1,2})?", _MONTH, r"\d{4}[\W_]?\d{1,2}[\W_]?\d{1,2}", r"\d{1,2}[\W_]\d{1,2}[\W_](?:\d{4}|\d{2})",
    r"\d{1,2}(?:st|nd|rd|th)?[\W_]*" + _MONTH + r"(?:[\W_]*(?:\d{4}|\d{2}))?", _MONTH + r"[\W_]*\d{1,4}(?:[\W_]+\d{4})?", r"\d{8}", r"\d{6}")) + r")(?![a-z\d])[\W_]*)+")


@lru_cache(8192)
def _place(folders: tuple) -> str:
    """The folders that say where, all of them: one folder more or less in the survey must not give the others new names."""
    return " / ".join(d for d in folders if not _NOT_A_PLACE.fullmatch(d))


class _Windows:
    """Collects the windows for Perch and hands them over in batches, so an all-night file needs no more memory than a short one."""

    def __init__(self):
        self.raw, self.done, self.count = [], [], 0

    def add(self, windows: list[np.ndarray]) -> None:
        self.raw += windows
        self.count += len(windows)
        if len(self.raw) >= BATCH_WINDOWS:
            self._embed()

    def _embed(self) -> None:
        if self.raw:
            self.done.append(embed.embed(self.raw))
            self.raw = []

    def back_to(self, count: int) -> None:
        """Forget what a recording added that could not be read to its end."""
        if count < self.count:
            W = self.take()[:count]
            self.done, self.count = [W], count

    def take(self) -> np.ndarray:
        self._embed()
        W = np.concatenate(self.done) if self.done else np.zeros((0, 1536), np.float32)
        self.raw, self.done, self.count = [], [], 0
        return W


def _stamp(path: Path) -> dict:
    """Size and date of a file, to notice when it is another one."""
    try:
        st = path.stat()
        return {"size": st.st_size, "changed": int(st.st_mtime)}
    except OSError:
        return {"size": None, "changed": None}


class _Partial:
    """A scan in progress, on disk. One line per recording in files.jsonl, its pass embeddings in emb.f32; the
    embeddings are written first, so a line that is there always has its numbers too."""

    def __init__(self, survey: "Survey", again: bool):
        self.dir = survey.dir / "scan"
        self.log, self.emb_file, self.about = self.dir / "files.jsonl", self.dir / "emb.f32", self.dir / "about.json"
        about = {"again": again, "te": survey.time_expansion, "first_id": len(survey.passes), "measured": refmod.VERSION}
        stored = {}
        try:
            stored = json.loads(self.about.read_text(encoding="utf8"))
        except (OSError, ValueError):
            pass
        if {k: stored.get(k) for k in about} != about:   # nothing there, or left over from another kind of scan
            self.remove()
            self.dir.mkdir(parents=True, exist_ok=True)
            stored = about | {"media": f"media {datetime.now():%Y%m%d %H%M%S}" if again else survey.media.name}
            self.about.write_text(json.dumps(stored), encoding="utf8")
        self.media_name = stored["media"]
        self.records, good, n = [], 0, 0
        if self.log.exists():
            there = {str(p.relative_to(survey.folder)) for p in detect.audio_files(survey.folder)[0]}
            have = self.emb_file.stat().st_size // (1536 * 4) if self.emb_file.exists() else 0
            with open(self.log, "rb") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        break
                    if not line.endswith(b"\n") or n + len(r.get("passes", [])) > have:
                        break
                    if r["file"] in {x["file"] for x in self.records[-200:]}:   # two scans at once must never count a recording twice
                        break
                    path = survey.folder / r["file"]
                    if r["file"] not in there or _another(path, r.get("info", {})):   # moved or replaced while the scan was stopped: read on from here
                        break
                    n, good = n + len(r.get("passes", [])), good + len(line)
                    self.records.append(r)
            os.truncate(self.log, good)
        if self.emb_file.exists():   # also when the computer went off before the first line was written
            os.truncate(self.emb_file, n * 1536 * 4)
        self.done = {r["file"] for r in self.records}

    @property
    def n_passes(self) -> int:
        return sum(len(r.get("passes", [])) for r in self.records)

    def add(self, batch: list[dict], W: np.ndarray) -> None:
        """Save a few recordings with the Perch embeddings of all their windows (averaged per pass here)."""
        if not batch:
            return
        rows, at = [], 0
        for r in batch:
            for p in r.get("passes", []):
                rows.append(W[at: at + p["n_windows"]].mean(axis=0))
                at += p["n_windows"]
        with open(self.emb_file, "ab") as f:
            if rows:
                f.write(np.stack(rows).astype(np.float32).tobytes())
            f.flush()
            os.fsync(f.fileno())
        with open(self.log, "ab") as f:
            f.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in batch).encode("utf8"))
        self.records += batch

    def finish(self) -> tuple[list[dict], np.ndarray]:
        emb = np.fromfile(self.emb_file, np.float32).reshape(-1, 1536) if self.emb_file.exists() else np.zeros((0, 1536), np.float32)
        return self.records, emb

    def close(self) -> None:
        self.records = []

    def remove(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


def _readable(path: Path) -> bool:
    """False while another program has it: soundfile only says "System error" then."""
    try:
        with open(path, "rb") as f:
            f.read(1)
        return True
    except OSError:
        return False


def _another(path: Path, info: dict, look: bool = False) -> bool:
    """Is another recording behind the name of one we have read? Only its sound counts: a zip file or a USB stick changes the date of a
    file, and other programs write notes into it. look: listen to it even when size and date are the same."""
    now = _stamp(path)
    if not info.get("print") or not look and now == {k: info.get(k) for k in ("size", "changed")} or not (sound := _fingerprint(path)):
        return False
    if sound == info["print"]:
        info.update(now)   # so nobody has to listen to it again next time
    return sound != info["print"]


class Survey:
    def __init__(self, folder: Path, time_expansion: int = 1, labels_only: bool = False):
        """labels_only: read what is needed to scan again and keep the labels, also when the rest is damaged."""
        self.folder = Path(folder)
        self.dir = self.folder / ".wildward"
        self.results = self.folder / "WildWard results"
        self.media = self.dir / "media"
        self.state_path = self.dir / "survey.json"
        self.time_expansion = time_expansion
        self.passes: list[dict] = []
        self.emb = np.zeros((0, 1536), np.float32)
        self.skipped: list[dict] = []
        self.files_meta: dict[str, dict] = {}   # detector metadata per recording (GPS, device, time)
        self.reference_path: str | None = None
        self.reference_te = 1
        self.reference: dict | None = None
        self.context: dict = {"survey": {}, "sites": {}}   # recording conditions: survey-wide, then per detector
        self.second: dict | None = None   # optional second opinion model: {path, name, species}
        self.files: dict[str, dict] = {}   # every recording scanned: size, changed, seconds, start time
        self.notice: str | None = None     # something the user should know when the survey opens
        self.stop = False                  # set by the Stop button; the scan ends after the file it is reading
        self.lost: list[dict] = []         # labels no pass fits since the last rescan; tried again on the next one
        self.data = ""                     # which embeddings and calls files belong to this state
        self.relearn = False               # the reference library has to be learned again (it changed, or Listen did)
        self.measured = refmod.VERSION     # which way of measuring the numbers come from
        self.id = uuid.uuid4().hex         # so a page can never label a survey it is not showing
        if self.state_path.exists() or self.previous_path.exists():
            self._load(labels_only)

    @property
    def previous_path(self) -> Path:
        return self.dir / "survey.previous.json"

    # ---------- persistence ----------
    def _read_state(self, rescue: bool = False) -> dict:
        """survey.json, or the copy from just before. rescue: whatever can still be read, for a new scan that keeps the labels."""
        tries = [self.state_path, self.previous_path] + (sorted((self.dir / "backup").glob("survey*.json"), reverse=True) if rescue else [])
        for path in tries:
            try:
                s = json.loads(path.read_text(encoding="utf8"))
                s["passes"][:1], dict(s)
            except Exception:   # not there, cut short, or not a survey
                continue
            if path != self.state_path:
                self.notice = "The saved results were damaged, so the copy from just before was opened. Please check your last labels."
            return s
        if not rescue:
            raise ValueError(f"The saved results in {self.dir} are damaged. Tick \"Read every recording again\": your labels are kept.")
        for path in tries[:2]:   # nothing left to rescue: keep the broken files for whoever wants to look, and start new
            if path.exists():
                path.replace(path.with_name(f"damaged {datetime.now():%Y%m%d %H%M%S} {path.name}"))
        self.notice = "The saved results could not be read at all. This is a new scan, without your earlier labels."
        return {"passes": []}

    def _load(self, labels_only: bool = False) -> None:
        s = self._read_state(rescue=labels_only)
        self.passes, self.skipped = s["passes"], s.get("skipped", [])
        old_style = any("calls" in p for p in self.passes)   # version 0.5 kept the measured calls in here
        for p in self.passes:   # older versions kept "Noise" or "Myotis sp." as typed
            p["label"] = names.clean(p.get("label"))
        self.files_meta, self.files, self.lost = s.get("files_meta", {}), s.get("files", {}), s.get("lost", [])
        self.context = s.get("context") or {"survey": {}, "sites": {}}
        self.second, self.data, self.measured = s.get("second_opinion"), s.get("data", ""), s.get("measured")
        self.time_expansion = s.get("time_expansion", self.time_expansion)
        self.media = self.dir / Path(s.get("media") or "media").name
        self.reference_path, self.reference_te = s.get("reference_path"), s.get("reference_te", 1)
        if labels_only:
            self.relearn = bool(self.reference_path and Path(self.reference_path).is_dir())
            return
        emb, calls_file = self._data_files(self.data)
        try:
            self.emb = np.load(emb) if emb.exists() else self.emb
        except Exception:   # empty or cut short
            self.emb = np.zeros((0, 1536), np.float32)
        if len(self.emb) != len(self.passes):
            raise ValueError(f"The saved results in {self.dir} are damaged. Tick \"Read every recording again\": your labels are kept.")
        try:
            with calls_file.open(encoding="utf8") as f:
                rows = [json.loads(line) for line in f]
            for p, c in zip(self.passes, rows if len(rows) == len(self.passes) else []):
                p["calls"] = c
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.notice = "The measured calls of this survey are damaged. Read every recording again to measure them anew; your labels are kept."
        if self.reference_path and Path(self.reference_path).is_dir():
            self.reference = refmod.cached(Path(self.reference_path), self.reference_te)
            self.relearn = self.reference is None
        elif self.reference_path:
            self.notice = self.notice or f"The reference library {self.reference_path} is not there. Connect its disk, or choose another folder under Reference library."
        if self.passes and self.measured != refmod.VERSION:
            self.notice = self.notice or "This survey was measured with an older version of Listen, and the measurements have been corrected since. Read every recording again to measure it anew; your labels are kept."
        if self._complete_files() or old_style:
            if old_style:
                self._backup()
            self.save(everything=old_style)   # in the new way, with the calls in a file of their own
        self.suggest()   # refresh suggestions and flags: surveys saved by older versions lack genus and unusual fields

    def _data_files(self, data: str) -> tuple[Path, Path]:
        end = f" {data}" if data else ""   # version 0.5 had one name for all
        return self.dir / f"embeddings{end}.npy", self.dir / f"calls{end}.jsonl"

    def _complete_files(self) -> bool:
        """Surveys from version 0.5 do not say how long each recording is. Without that the recording effort is wrong."""
        known = ({p["file"] for p in self.passes} | set(self.files_meta)) - set(self.files)
        for rel in known:
            path = self.folder / rel
            try:
                info = detect.sf.info(path)
                if self._fits(path, rel) is False:   # another recording has this name now: follow_moves takes care of it
                    continue
                start = timestamps.recording_start(path, self.files_meta.get(rel))
                self.files[rel] = {"seconds": round(info.frames / info.samplerate / self.te_for(rel), 2), "start": start[0], "source": start[1],
                                   "print": _fingerprint(path)} | _stamp(path)
            except Exception:   # moved or unreadable since: then its effort stays unknown
                continue
        return bool(known & set(self.files))

    def save(self, everything: bool = True) -> None:
        """Write the survey so that a crash or a full disk can never destroy it: every file is written next to the old
        one, and survey.json, which says what belongs together, is swapped last. everything=False: labels only."""
        self.dir.mkdir(exist_ok=True)
        if everything:
            self.data = uuid.uuid4().hex[:8]
            emb, calls_file = self._data_files(self.data)
            _write(emb, lambda f: np.save(f, self.emb))
            _write(calls_file, lambda f: f.writelines((json.dumps(p.get("calls", []), separators=(",", ":")) + "\n").encode("utf8") for p in self.passes))
        state = json.dumps({"passes": [{k: v for k, v in p.items() if k != "calls"} for p in self.passes], "skipped": self.skipped,
                            "time_expansion": self.time_expansion, "reference_path": self.reference_path, "lost": self.lost, "data": self.data,
                            "files_meta": self.files_meta, "files": self.files, "media": self.media.name, "context": self.context,
                            "second_opinion": self.second, "reference_te": self.reference_te, "measured": self.measured, "saved": time.time()},
                           separators=(",", ":")).encode("utf8")
        _write(self.state_path, lambda f: f.write(state), keep=self.previous_path)
        if everything:   # what neither this state nor the copy before it needs can go
            try:
                before = json.loads(self.previous_path.read_text(encoding="utf8")).get("data", "")
            except (OSError, ValueError):
                before = self.data
            keep = {*self._data_files(self.data), *self._data_files(before)}
            for old in [*self.dir.glob("embeddings*.npy"), *self.dir.glob("calls*.jsonl")]:
                if old not in keep:
                    old.unlink(missing_ok=True)

    # ---------- processing ----------
    def te_for(self, rel: str) -> int:
        """Time expansion of one recording: what the detector wrote into the file, else what the user picked."""
        return int(self.files_meta.get(rel, {}).get("time_expansion") or self.time_expansion or 1)

    def unfinished(self) -> dict | None:
        """How a scan that was stopped or crashed had been started: {'again': bool, 'te': int}, or None."""
        try:
            return json.loads((self.dir / "scan" / "about.json").read_text(encoding="utf8"))
        except (OSError, ValueError):
            return None

    def _known(self) -> set[str]:
        return set(self.files) | {p["file"] for p in self.passes} | set(self.files_meta) | {s["file"] for s in self.skipped}

    def _retry(self) -> None:
        """Forget that a recording could not be read when it has changed since (a copy that was not finished, say), or when it was not
        the recording's fault (another program was using it)."""
        self.skipped = [s for s in self.skipped if (self.folder / s["file"]).exists() and not s.get("again")
                        and ("size" not in s or _stamp(self.folder / s["file"]) == {k: s.get(k) for k in ("size", "changed")})]

    def follow_moves(self) -> None:
        """Recordings that were moved or renamed since the last scan keep their passes and labels. They are recognised by their content
        (in version 0.5 by a name with date and time). When two recordings could be meant, nothing is guessed. When another recording has
        taken the name of one we know, a new memory card with the same names for example, the new one is read and the old passes stay,
        but not under that name."""
        self._retry()
        there, before = {str(p.relative_to(self.folder)): p for p in detect.audio_files(self.folder)[0]}, json.dumps(self.files)
        gone = {rel: i for rel, i in self.files.items() if rel not in there or _another(there[rel], i)}
        gone |= {rel: {} for rel in {p["file"] for p in self.passes} - set(self.files) if rel not in there or self._fits(there[rel], rel) is False}   # version 0.5, moved before this version saw it
        known, stamp = self._known(), lambda path, st: (path.name, st["size"], st["changed"])
        # a detector without a clock gives all its files the same date: when a new one looks like one we know, listen to that one again
        alike = {stamp(there[rel], i): rel for rel, i in self.files.items() if "size" in i and rel in there and rel not in gone}
        for path in (p for rel, p in there.items() if rel not in known):
            if (rel := alike.get(stamp(path, _stamp(path)))) and _another(there[rel], self.files[rel], look=True):
                gone[rel] = self.files[rel]
        folders = {}
        for rel in self.files:
            if rel in there and rel not in gone:
                folders.setdefault(os.path.dirname(rel), []).append(rel)
        for rels in folders.values():   # detectors on one schedule make files with equal names, sizes and dates, and folders get swapped:
            if any(_another(there[rel], self.files[rel], look=True) for rel in {rels[0], rels[-1]}):   # listen to two in every folder
                gone |= {rel: self.files[rel] for rel in rels if _another(there[rel], self.files[rel], look=True)}
        if gone:
            self._follow(gone, there)
        if json.dumps(self.files) != before:   # only new dates
            try:
                self.save(everything=False)
            except OSError:   # a write-protected card: then they are looked at again next time
                pass

    def _follow(self, gone: dict, there: dict) -> None:
        # "river" is now "River", or the survey was made on a Mac, where folders are written with / : still the same place
        plain, spelled = lambda rel: rel.replace("\\", "/").casefold(), {}
        for rel in there:
            spelled.setdefault(plain(rel), []).append(rel)
        to = {rel: new[0] for rel, i in gone.items() if len(new := spelled.get(plain(rel), [])) == 1 and new[0] not in self.files
              and i.get("print") in (None, _fingerprint(there[new[0]])) and (i.get("print") or self._fits(there[new[0]], rel) is not False)}
        if to:
            self._rename(to)
            gone = {rel: i for rel, i in gone.items() if rel not in to}
        known, by_print, by_name = self._known(), {}, {}
        stored = {i["print"]: rel for rel, i in self.files.items() if i.get("print") and rel in there}
        new = [rel for rel in there if rel not in known or rel in gone]
        for rel in new:
            by_print.setdefault(sound := _fingerprint(there[rel]), []).append(rel)
            if timestamps.recording_start(there[rel])[1] == "filename":
                by_name.setdefault(there[rel].name, []).append(rel)
            if (other := stored.get(sound)) and other not in gone and _another(there[other], self.files[other], look=True):   # they swapped names
                gone[other] = self.files[other]
                new.append(other)
        key = lambda rel, i: (by_print, i["print"]) if i.get("print") else (by_name, rel.replace("\\", "/").split("/")[-1])
        wanted = [key(rel, i)[1] for rel, i in gone.items()]
        to = {rel: at[0] for rel, i in gone.items() if len(at := key(rel, i)[0].get(key(rel, i)[1], [])) == 1 and wanted.count(key(rel, i)[1]) == 1
              and (i.get("print") or self._fits(there[at[0]], rel))}
        if to:
            self.notice = self.notice or f"{len(to)} recordings were moved or renamed. Their passes and labels moved with them."
        when = f"{datetime.now():%Y-%m-%d %H%M%S}"
        if replaced := {rel: str(Path(rel).with_name(f"{Path(rel).stem} (replaced {when}){Path(rel).suffix}")) for rel in gone if (self.folder / rel).exists() and rel not in to}:
            self.notice = f"{len(replaced)} recordings were replaced by others with the same name. The new ones are read. The passes of the old ones still count: read every recording again to leave them out."
        if to or replaced:
            self._rename(to | replaced)

    def _fits(self, path: Path, rel: str) -> bool | None:
        """Version 0.5 kept no fingerprint. Is this the recording its passes were found in? Then it is loudest at the same frequencies at the
        same moments. The name proves nothing: recorders on one schedule give the same names. None: cannot be read just now."""
        ps = [p for p in self.passes if p["file"] == rel][:6]
        try:
            r = detect.Recording(path, self.te_for(rel))
            fit = [p["end"] <= r.duration + .2 and abs(detect.peak_frequency_khz(r.segment(p["start"], p["end"], p.get("channel", 0))) - p["peak_khz"]) < 1.5 for p in ps]
            return sum(fit) >= .6 * len(fit)
        except Exception:
            return None

    def _rename(self, to: dict) -> None:
        was = {new: self.site_of(old) for old, new in to.items()}
        stay = {self.site_of(rel) for rel in self.files if rel not in to}
        self.files, self.files_meta = ({to.get(k, k): v for k, v in d.items()} for d in (self.files, self.files_meta))
        for x in [*self.passes, *self.lost, *self.skipped]:
            x["file"] = to.get(x["file"], x["file"])
        sites, new_start = self.context.setdefault("sites", {}), {}
        for new, site in was.items():
            if site in sites and (now := self.site_of(new)) and now not in sites and now not in stay:   # what was noted about a detector goes with its recordings
                sites[now] = sites[site]
            i = self.files.get(new, {})
            if i.get("source") in ("filename", "file date") and (self.folder / new).exists():   # a new name can bring the right date
                start = timestamps.recording_start(self.folder / new)
                if start[1] == "filename" and start[0] != i.get("start"):
                    i["start"], i["source"] = new_start[new] = start
        for p in self.passes:
            if p["file"] in new_start:
                p["time"] = timestamps.at(new_start[p["file"]], p["start"])
        self._complete_files()   # what version 0.5 did not know about them
        self.apply_clock()
        self.save(everything=False)
        self._move_copies(to)

    def _move_copies(self, to: dict) -> None:
        """The copies with a name written into them (guano.py) go with their recordings, so that none stays behind with a name that is
        no longer right, or under the name of another recording."""
        from . import guano
        folder, aside = self.results / "GUANO copies", []
        for n, (old, new) in enumerate(to.items()):   # in two steps, because recordings can swap their names
            copy = folder / old
            try:
                if copy.is_file() and guano.OURS in guano.read_fields(copy):
                    aside.append((copy.rename(copy.with_name(f"~{n} {copy.name}")), copy, (folder / new).with_suffix(copy.suffix)))
            except (OSError, ValueError):   # open in another program: the next export writes a new one
                continue
        for held, copy, goal in aside:
            try:
                goal.parent.mkdir(parents=True, exist_ok=True)
                held.rename(copy if goal.exists() else goal)
            except OSError:
                continue

    def missing(self) -> int:
        """How many recordings of this survey are no longer in the folder."""
        return sum(1 for rel in set(self.files) | {p["file"] for p in self.passes} if not (self.folder / rel).exists())

    def pending(self) -> list[str]:
        """Recordings in the folder that no scan has read yet (a new memory card, or a scan that was stopped)."""
        self._retry()
        known = self._known()
        return [rel for rel in (str(p.relative_to(self.folder)) for p in detect.audio_files(self.folder)[0]) if rel not in known]

    def changed(self) -> int:
        """How many recordings have been replaced since they were read. When the survey is opened, follow_moves takes care of them."""
        return sum(1 for rel, i in self.files.items() if (self.folder / rel).exists() and _another(self.folder / rel, i))

    def _read_file(self, rel: str, first_id: int, media_dir: Path, windows: _Windows) -> dict:
        """Everything Listen wants to know about one recording. The call windows for Perch go into windows."""
        path = self.folder / rel
        meta = metadata.read(path)
        says = meta.pop("time_expansion", None)   # the detector knows better than the menu, unless what it says cannot be
        te = detect.slowed(path, says, self.time_expansion)
        if te == says or te != self.time_expansion:
            meta["time_expansion"] = te
        rec = detect.Recording(path, te)
        start = timestamps.recording_start(path, meta)
        out = {"file": rel, "meta": meta, "passes": [], "info": {"seconds": round(rec.duration, 2), "start": start[0], "source": start[1],
                                                                       "print": _fingerprint(path)} | _stamp(path)}
        for p in detect.find_in(rec, rel):
            pid = first_id + len(out["passes"])
            offset = max(0.0, p.start - CONTEXT_S)
            around = rec.segment(offset, p.end + CONTEXT_S, p.channel)
            clip = around[int((p.start - offset) * detect.SR): int((p.end - offset) * detect.SR)]
            p.peak_khz = round(detect.peak_frequency_khz(clip, rec.real_sr), 1)
            media.spectrogram_png(clip[: detect.SR * 2], media_dir / f"{pid}.png")
            media.slowed_wav(clip[: detect.SR * 2], media_dir / f"{pid}.wav")
            measured = callmod.measure_calls(clip, rec.real_sr, around)
            summary = callmod.summarise(measured)
            own = detect.pass_windows(around, p, offset=offset)
            out["passes"].append(asdict(p) | {
                "label": None, "suggestion": None, "confidence": None, "cluster": None, "n_windows": len(own),
                "time": timestamps.at(start, p.start), "measures": summary, "sound": callmod.sound_type(summary),
                "calls": callmod.as_rows(measured, callmod.dominant(measured) if measured else [])[:60]})
            windows.add(own)
        return out

    def scan(self, progress=print, again: bool = False, report=None, te: int | None = None) -> None:
        """Read the recordings that are not in the survey yet, find passes, make media, embed with Perch, cluster.
        again=True reads every recording afresh, as te if given, and then puts the expert's labels back on the same passes.
        The work is saved every few files: a scan that was stopped, or crashed, goes on where it was.
        report(done, total, seconds left) feeds the progress bar."""
        self.stop = False
        self.follow_moves()
        self._retry()
        ours, other = detect.audio_files(self.folder)
        if again or any(str(p.relative_to(self.folder)) not in self._known() for p in ours):
            progress("Loading the sound model")
            embed.ready()   # before anything is touched: if this cannot work, say so now and not after an hour
        old = None
        if again and (self.passes or self.lost):
            old = {"labels": [{"file": p["file"], "start": p["start"], "end": p["end"], "channel": p.get("channel", 0), "label": p["label"],
                               "check": p.get("check"), "te": self.te_for(p["file"]), "khz": _khz(p)}
                              | {k: v for k, v in self.files.get(p["file"], {}).items() if k in ("print", "size", "changed")}
                              for p in self.passes if p.get("label")] + self.lost, "media": self.media}
            self._backup()
        if again:
            self.time_expansion = te or self.time_expansion   # only now: the old labels' times are in the old setting
            self.passes, self.emb, self.skipped, self.files_meta, self.files = [], np.zeros((0, 1536), np.float32), [], {}, {}
            self.second = None
        if not self.passes:
            self.measured = refmod.VERSION
        part = _Partial(self, again)
        if again:
            self.media = self.dir / part.media_name
        self.media.mkdir(parents=True, exist_ok=True)
        have = self._known() | part.done
        todo = [str(p.relative_to(self.folder)) for p in ours if str(p.relative_to(self.folder)) not in have]
        total, t0, last_save = len(todo) + len(part.done), time.time(), time.time()
        batch, windows, n_passes = [], _Windows(), len(self.passes) + part.n_passes
        for n, rel in enumerate(todo, len(part.done) + 1):
            if self.stop:
                break
            before = windows.count
            try:
                rec = self._read_file(rel, n_passes, self.media, windows)
            except Exception as e:  # unreadable or wrong rate: report it, keep going
                if getattr(e, "errno", None) == errno.ENOSPC:   # a full disk is not the recording's fault. What has been read is kept
                    raise
                rec = {"file": rel, "reason": str(e) or type(e).__name__, "stamp": _stamp(self.folder / rel)}
                if not isinstance(e, (ValueError, detect.sf.SoundFileError)) or not _readable(self.folder / rel):   # locked by another program, or no memory just now
                    rec["stamp"]["again"] = True
                windows.back_to(before)
            batch.append(rec)
            n_passes += len(rec.get("passes", []))
            if windows.count >= BATCH_WINDOWS or time.time() - last_save > 60:
                part.add(batch, windows.take())
                batch, last_save = [], time.time()
            progress(f"read {n}/{total} files, {n_passes} passes")
            if report:
                report(n, total, (time.time() - t0) / (n - total + len(todo)) * (total - n))
        part.add(batch, windows.take())
        if self.stop:
            part.close()
            return
        records, emb = part.finish()
        for r in records:
            rel = r["file"]
            if "reason" in r:
                self.skipped.append({"file": rel, "reason": r["reason"]} | (r.get("stamp") or {}))
                continue
            self.files[rel] = r["info"]
            if r["meta"]:
                self.files_meta[rel] = r["meta"]
            for p in r["passes"]:
                p.pop("n_windows", None)
                self.passes.append({"id": len(self.passes)} | p)
        self.emb = np.concatenate([self.emb, emb]) if len(emb) else self.emb
        listed = {s["file"] for s in self.skipped}
        self.skipped += [{"file": rel, "reason": why} for p, why in other if (rel := str(p.relative_to(self.folder))) not in listed]
        self.skipped = list({k["file"]: k for k in self.skipped}.values())
        if old:
            self._carry_labels(old)
        self.apply_clock()
        self.cluster()
        self.suggest()
        self.save()
        part.remove()
        if old and old["media"] != self.media and old["media"].parent == self.dir:
            shutil.rmtree(old["media"], ignore_errors=True)   # pictures of the old scan, all drawn by Listen

    def _backup(self) -> None:
        if self.state_path.exists():
            d = self.dir / "backup"
            d.mkdir(exist_ok=True)
            shutil.copy2(self.state_path, d / f"survey {datetime.now():%Y-%m-%d %H%M%S}.json")

    def _carry_labels(self, old: dict) -> None:
        """After a rescan: give every new pass the label its old self had (same recording, overlapping in time). The sound says which
        recording that is, wherever it lies now. Another one with the same name (a new card copied over the old one) never gets the
        label. Labels that find no pass are kept in self.lost and tried again next time, so a wrong setting never costs anyone their work."""
        by_file, by_print = {}, {}
        for p in self.passes:
            by_file.setdefault(p["file"], []).append(p)
        for rel, i in self.files.items():
            by_print.setdefault(i.get("print"), []).append(rel)
        kept, self.lost, moved = 0, [], {}
        for o in sorted(old["labels"], key=lambda o: self.files.get(o["file"], {}).get("print") != o.get("print")):   # its own label first, then the one of a copy
            rel, now = o["file"], self.files.get(o["file"], {})
            if o.get("print"):
                rel = rel if now.get("print") == o["print"] else by_print.get(o["print"], [None])[0]
                if rel and rel != o["file"]:
                    moved[o["file"]] = rel
            elif "size" in o and (o["size"], o["changed"]) != (now.get("size"), now.get("changed")):
                rel = None
            k = o.get("te", 1) / self.te_for(rel)   # with another time expansion the same moment has another time, and the call another frequency
            a, b, best, share = o["start"] * k, o["end"] * k, None, 0.0
            for p in by_file.get(rel, []):
                part = (min(b, p["end"]) - max(a, p["start"])) / max(1e-6, min(b - a, p["end"] - p["start"]))
                part += p.get("channel", 0) == o.get("channel", 0)
                if p["label"] or k != 1 and abs(_khz(p) * k / o["khz"] - 1) > .1:
                    continue
                if min(b, p["end"]) - max(a, p["start"]) > .5 * min(b - a, p["end"] - p["start"]) and part > share:
                    best, share = p, part
            if best:
                best["label"], kept = o["label"], kept + 1
                if o.get("check"):
                    best["check"] = o["check"]
            else:
                self.lost.append(o)
        self._move_copies(moved)
        if n := len(old["labels"]):
            self.notice = f"{kept} of your {n} labels were put back after the new scan." + (
                f" The other {n - kept} are kept and tried again the next time you read every recording again." if kept < n else "")

    def hours_for(self, rel: str) -> float:
        """The hours the user adds to the detector's clock. Next to recordings on UTC, one that says itself that it is on local time stays as it is."""
        h, on_utc = float(self.context.get("survey", {}).get("clock_h") or 0), self.files_meta.get(rel, {}).get("utc")
        if not h or on_utc is not False:
            return h
        now = (id(self.files_meta), len(self.files_meta), len(self.passes), h)   # asked for every pass, so it must cost nothing
        if getattr(self, "_utc", (None,))[0] != now:
            self._utc = now, any(m.get("utc") for m in self.files_meta.values())
        return 0.0 if self._utc[1] else h

    def apply_clock(self) -> None:
        """Work out every pass time from the recording's start, plus the hours the user says the detector's clock was off."""
        for p in self.passes:
            shift = self.hours_for(p["file"])
            tm = p.get("time") or {}
            raw = tm.get("raw") or tm.get("iso")
            if raw:
                t = datetime.fromisoformat(raw) + timedelta(hours=shift)
                p["time"] = {"iso": t.isoformat(timespec="seconds"), "hour": t.hour, "source": tm.get("source")} | ({"raw": raw} if shift else {})

    def remake_media(self) -> None:
        """Redraw spectrograms and audio clips from the recordings, without re-running detection."""
        self.media.mkdir(parents=True, exist_ok=True)
        by_file = {}
        for p in self.passes:
            by_file.setdefault(p["file"], []).append(p)
        for rel, ps in by_file.items():
            rec = detect.Recording(self.folder / rel, self.te_for(rel))
            for p in ps:
                clip = rec.segment(p["start"], min(p["end"], p["start"] + 2), p.get("channel", 0))
                media.spectrogram_png(clip, self.media / f"{p['id']}.png")
                media.slowed_wav(clip, self.media / f"{p['id']}.wav")

    def big_spectrogram(self, pid: int) -> Path:
        """A large, sharp spectrogram for the one-at-a-time review screen, drawn on first request and cached."""
        out = self.media / f"{pid}_big4.png"
        if not out.exists():
            p = self.passes[pid]
            rec = detect.Recording(self.folder / p["file"], self.te_for(p["file"]))
            clip = rec.segment(p["start"], min(p["end"], p["start"] + 2), p.get("channel", 0))
            tmp = out.with_name(f"{pid}_big4.part.png")
            media.spectrogram_png(clip, tmp, width=1200, height=540)
            os.replace(tmp, out)   # closing the app now can never leave half a picture behind
        return out

    def cluster(self, threshold: float = 0.25) -> None:
        if len(self.passes) < 2:
            for p in self.passes:
                p["cluster"] = 0
            return
        X = self.emb / (np.linalg.norm(self.emb, axis=1, keepdims=True) + 1e-9)
        ids, left, first = np.full(len(X), -1), np.arange(len(X)), 0
        rng = np.random.default_rng(0)
        while len(left):   # a normal survey takes one round; a huge one is grouped by a sample, the rest joins the nearest group
            some = left if len(left) <= CLUSTER_MAX else np.sort(rng.choice(left, CLUSTER_MAX, replace=False))
            got = AgglomerativeClustering(n_clusters=None, distance_threshold=threshold, metric="cosine",
                                          linkage="average").fit_predict(X[some]) if len(some) > 1 else np.zeros(1, int)
            ids[some] = got + first
            rest = np.setdiff1d(left, some)
            if len(rest):
                centres = np.stack([X[some[got == c]].mean(axis=0) for c in range(got.max() + 1)])
                centres /= np.linalg.norm(centres, axis=1, keepdims=True) + 1e-9
                near = X[rest] @ centres.T
                k = near.argmax(axis=1)
                fits = 1 - near[np.arange(len(rest)), k] <= threshold
                ids[rest[fits]] = k[fits] + first
                rest = rest[~fits]
            first, left = ids.max() + 1, rest
        # number clusters by size, biggest first, so the review starts where the most work is
        order = {c: i for i, (c, _) in enumerate(sorted(zip(*np.unique(ids, return_counts=True)), key=lambda t: -t[1]))}
        for p, c in zip(self.passes, ids):
            p["cluster"] = int(order[c])

    # ---------- review ----------
    def label(self, pass_ids: list[int], label: str | None, labels: list | None = None) -> None:
        """Give passes one label (None clears it), or, for Undo, each pass its own from labels."""
        for n, i in enumerate(pass_ids):
            new = names.clean(labels[n] if labels is not None else label)
            p = self.passes[i]
            # remember what Listen suggested before the expert decided: that's how it checks itself on this survey
            if names.is_taxon(new) and not p["label"] and names.is_taxon(p.get("suggestion")):
                p["check"] = {"suggested": p["suggestion"], "confidence": p["confidence"]}
            if p.get("check"):
                if names.is_taxon(new):   # a corrected label counts, not the first one
                    c = p["check"]
                    c["right"] = c["suggested"] == new or names.genus(c["suggested"]) == new   # confirming the genus Listen offered counts too
                    c["genus_right"] = names.genus(c["suggested"]) == names.genus(new)
                else:
                    p.pop("check")
            p["label"] = new
        self.save(everything=False)   # first the expert's work, then the learning
        self.suggest()

    def set_reference(self, library: Path | None, te: int = 1, progress=print, save: bool = True) -> None:
        """Learn species from a reference library (or forget it with None), then refresh suggestions."""
        if library is None:
            self.reference, self.reference_path = None, None
        else:
            library = Path(library).resolve()   # absolute, so the survey finds it again from anywhere
            self.reference = refmod.build(library, te, progress=progress)
            self.reference_path, self.reference_te = str(library), te
        if len(self.emb) == len(self.passes):   # not while a damaged survey waits for its new scan
            self.suggest()
        if save:
            self.save(everything=False)

    def set_second_opinion(self, folder: Path | None, progress=print, model=None) -> None:
        """Ask BSG-BAT (or forget it with None) about every pass. Stored per pass as p["second"]; it never
        changes suggestions or labels. model: an already loaded second_opinion.Model (tests pass a fake)."""
        if folder is None and model is None:
            self.second = None
            for p in self.passes:
                p.pop("second", None)
            self.save(everything=False)
            return
        from . import second_opinion
        model = model or second_opinion.Model(Path(folder))
        by_file = {}
        for p in self.passes:
            by_file.setdefault(p["file"], []).append(p)
        for n, (rel, ps) in enumerate(by_file.items(), 1):
            sound = {}
            try:
                for p in ps:
                    ch = p.get("channel", 0)
                    if ch not in sound:
                        sound[ch] = second_opinion.load_audio(self.folder / rel, self.te_for(rel), ch)
                    p["second"] = model.opinion(sound[ch][int(p["start"] * second_opinion.SR): int(p["end"] * second_opinion.SR)])
            except Exception as e:   # a recording that moved or broke since the scan: skip its passes
                progress(f"second opinion: could not read {rel}: {e}")
                continue
            progress(f"second opinion: {n}/{len(by_file)} files")
        self.second = {"path": model.path, "name": model.name, "species": model.species, "credit": second_opinion.CREDIT}
        self.save(everything=False)

    def second_summary(self) -> dict | None:
        """The second-opinion model and the species on this survey's regional list that it does not know."""
        if not self.second:
            return None
        region = self.context.get("survey", {}).get("region")
        missing = sorted(set(REGIONS[region]["species"]) - set(self.second["species"])) if region in REGIONS else []
        return self.second | {"missing": missing, "region": region if region in REGIONS else None}

    def known_species(self) -> list[str]:
        ref = list(self.reference["species"]) if self.reference else []
        return sorted(set(ref) | {p["label"] for p in self.passes if p["label"] and not names.is_noise(p["label"])})

    def suggest(self) -> None:
        """Train on the reference library plus the expert's confirmed labels; suggest a species for the rest.
        Labels from this survey count three times as much as reference calls: they come from this site."""
        labelled = [p for p in self.passes if p["label"]]
        # features: Perch embedding plus the measured call parameters (weighted x3 so frequency counts)
        own = np.hstack([self.emb, np.repeat(np.stack([callmod.feature_vector(p.get("measures") or {}) for p in self.passes]), 3, axis=1)])             if self.passes else np.zeros((0, 1536 + 21), np.float32)
        X_parts, y_parts, w_parts = [], [], []
        if self.reference is not None and "F" in self.reference:
            X_parts.append(np.hstack([self.reference["X"], np.repeat(self.reference["F"], 3, axis=1)]))
            y_parts.append(self.reference["y"]); w_parts.append(np.ones(len(self.reference["y"])))
        if labelled:
            idx = np.array([p["id"] for p in labelled])
            X_parts.append(own[idx]); y_parts.append(np.array([p["label"] for p in labelled]))
            w_parts.append(np.full(len(idx), 3.0))
        nothing = {"suggestion": None, "confidence": None, "genus": None, "genus_confidence": None, "top": [], "misfit": None, "unexpected": None}
        X, y, w = (np.concatenate(a) for a in (X_parts, y_parts, w_parts)) if X_parts else (None, [], None)
        if len(set(y)) < 2:
            for p in self.passes:
                p |= nothing
            self.flag_unusual()
            return
        clf = make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler(),
                            LogisticRegression(max_iter=4000, C=0.05, class_weight="balanced"))
        clf.fit(X, y, logisticregression__sample_weight=w)
        todo = [p for p in self.passes if not p["label"]]
        if not todo:
            for p in self.passes:
                p |= nothing
            self.flag_unusual()
            return
        proba = clf.predict_proba(own[[p["id"] for p in todo]])
        bats = np.array([names.is_taxon(str(c)) for c in clf.classes_])
        here = np.isin(clf.classes_, list({p["label"] for p in labelled})) & bats
        if here.any() and not here[bats].all():   # this only sorts the bats among themselves: the likeliest one keeps its lead over "Not a bat"
            q = proba[:, bats] * np.where(here[bats], NAMED_HERE, 1.0)
            proba[:, bats] = q * (proba[:, bats].max(axis=1, keepdims=True) / q.max(axis=1, keepdims=True))
            proba /= proba.sum(axis=1, keepdims=True)
        # genus of each class: the first word of a binomial; one-word labels (genus or "Unknown") stand alone
        genus_of = np.array([names.genus(str(c)) for c in clf.classes_])
        genera = np.unique(genus_of)
        bands = self.species_bands()
        region = self.context.get("survey", {}).get("region")
        expected = set(REGIONS[region]["species"]) if region in REGIONS else None
        new = []
        for p, pr in zip(todo, proba):
            n, k = dict(nothing), int(pr.argmax())
            n["misfit"] = self.frequency_mismatch(p, str(clf.classes_[k]), bands)
            n["suggestion"], n["confidence"] = str(clf.classes_[k]), round(calibrated(float(pr[k]), "species"), 3)
            # runners-up for one-key review: the right answer is often second when the top guess is wrong. The third place is kept
            # for the likeliest bat that has not been named here yet, or a newcomer would never be offered.
            order = pr.argsort()[::-1]
            three, new_here = list(order[:3]), next((j for j in order if bats[j] and not here[j]), None)
            if here.any() and new_here is not None and new_here not in three:
                three[-1] = new_here
            n["top"] = [[str(clf.classes_[j]), round(calibrated(float(pr[j]), "species"), 3)] for j in three]
            # No clean call in it: insects, rain and far-away bats end up here, and the model can still sound certain.
            # Then there is no suggestion; the best guesses stay in "top" for whoever knows better.
            if names.is_taxon(n["suggestion"]) and ((p.get("measures") or {}).get("f_char_khz") is None or (p.get("sound") or {}).get("type") == "unclear"):
                new.append(nothing | {"top": n["top"]})
                continue
            # when the species is uncertain but the genus isn't, say the genus: at new sites this was
            # right 94% of the time vs 80% for confident species calls (batlab accuracy_eval)
            gp = np.array([pr[genus_of == g].sum() for g in genera])
            g = int(gp.argmax())
            g_conf = calibrated(float(gp[g]), "genus")
            if n["confidence"] < SURE and g_conf >= SURE and names.is_taxon(str(genera[g])):
                n["genus"], n["genus_confidence"] = str(genera[g]), round(g_conf, 3)
            sp = n["suggestion"]
            if expected is not None and len(sp.split()) == 2 and names.is_taxon(sp) and sp not in expected:
                n["unexpected"] = region
            new.append(n)
        for p in self.passes:   # all at once: an export or the page never sees a survey without its suggestions
            if p["label"]:
                p |= nothing
        for p, n in zip(todo, new):
            p |= n
        self.flag_unusual()

    def species_bands(self) -> dict[str, tuple[float, float, int]]:
        """The characteristic call frequencies each known species has shown, from the reference library and
        this survey's labels: (lowest, highest, number of passes). With five or more passes the outer tenth
        on each side is dropped, so one stray call in a reference file doesn't stretch the range."""
        f_by = {}
        if self.reference is not None and "F" in self.reference:
            for sp, fc in zip(self.reference["y"], self.reference["F"][:, 0]):
                if np.isfinite(fc):
                    f_by.setdefault(str(sp), []).append(float(fc))
        for p in self.passes:
            fc = (p.get("measures") or {}).get("f_char_khz")
            if names.is_taxon(p["label"]) and fc is not None:
                f_by.setdefault(p["label"], []).append(float(fc))
        out = {}
        for sp, v in f_by.items():
            lo, hi = (np.percentile(v, [10, 90]) if len(v) >= 5 else (min(v), max(v)))
            out[sp] = (float(lo), float(hi), len(v))
        return out

    def frequency_mismatch(self, p: dict, species: str, bands: dict) -> dict | None:
        """A note when this pass's measured frequency is far from everything the suggested species has shown.
        Never changes the suggestion: the measurement can be the thing that is wrong."""
        m = p.get("measures") or {}
        fc = m.get("f_char_khz")
        if fc is None or m.get("n_calls", 0) < FIT_MIN_CALLS or (p.get("sound") or {}).get("type") == "unclear":
            return None
        if species not in bands or not names.is_taxon(species):
            return None   # nothing known about where it calls
        lo, hi, n = bands[species]
        fc = float(fc)
        if lo / (1 + FIT_MARGIN) <= fc <= hi * (1 + FIT_MARGIN):
            return None
        return {"f_khz": round(fc, 1), "low": round(lo, 1), "high": round(hi, 1), "n": n}

    def known_frequencies(self) -> list[tuple[str, float]]:
        """Frequency bands that known constant-frequency species (horseshoe and leaf-nosed bats) call in,
        from the reference library and this survey's labels. Each species' passes are chained into bands
        (neighbours within 5%); a band counts when it holds at least a third of that species' passes, so
        stray calls in a reference file don't make a frequency "known", and a species with two bands keeps both."""
        f_by = {}
        if self.reference is not None and "F" in self.reference:
            F = self.reference["F"]
            for sp, fc, cf in zip(self.reference["y"], F[:, 0], F[:, -1]):
                if cf == 1 and np.isfinite(fc):
                    f_by.setdefault(str(sp), []).append(float(fc))
        for p in self.passes:
            m = p.get("measures") or {}
            if p["label"] and not names.is_noise(p["label"]) and m.get("shape") in ("CF", "CF-FM"):
                f_by.setdefault(p["label"], []).append(float(m["f_char_khz"]))
        bands = []
        for sp, v in f_by.items():
            v = sorted(v)
            groups = [[v[0]]]
            for f in v[1:]:
                (groups[-1].append(f) if f - groups[-1][-1] <= 0.05 * f else groups.append([f]))
            # a single reference pass still counts: it is all the library knows about that species
            keep = [g for g in groups if len(g) >= max(2, len(v) / 3)] or [max(groups, key=len)]
            bands += [(sp, float(np.median(g))) for g in keep]
        return bands

    def flag_unusual(self, min_gap: float = UNUSUAL_GAP) -> None:
        """Flag constant-frequency passes whose call frequency is far from every known species.
        Such a pass may be a species missing from the library, or one worth a closer look: several
        cryptic South-East Asian bats were first noticed by calling at an unexpected frequency.
        See batlab FINDINGS, Test 8, for how often this is right."""
        known = self.known_frequencies()
        for p in self.passes:
            p["unusual"] = None
            m = p.get("measures") or {}
            if not known or p["label"] or m.get("shape") not in ("CF", "CF-FM") or m.get("n_calls", 0) < 3                     or (p.get("sound") or {}).get("type") == "unclear":
                continue
            fc = float(m["f_char_khz"])
            if fc < MIN_CF_KHZ:   # no constant-frequency bat calls this low; a flat tone here is noise or insects
                continue
            nearest, nf = min(known, key=lambda k: abs(k[1] - fc))
            gap = abs(nf - fc) / nf
            if gap >= min_gap:
                p["unusual"] = {"f_khz": round(fc, 1), "nearest": nearest, "nearest_khz": round(nf, 1), "gap": round(gap, 3)}

    def who(self, p: dict) -> str:
        """What to call a pass in charts: the expert's label, else its broad sound type."""
        return p["label"] or (p.get("sound") or {}).get("hint", "unclear").split(" (")[0].replace("typical of ", "")

    def open_air(self, p: dict) -> str | None:
        """'labelled' / 'by sound' if this pass is an open-air forager, else None."""
        name = p["label"] or ""
        if names.is_taxon(name) and (name.split()[0] in OPEN_AIR_GENERA or name in OPEN_AIR_SPECIES):
            return "labelled"
        if not name and any(k in (p.get("sound") or {}).get("hint", "") for k in OPEN_AIR_SOUNDS):
            return "by sound"
        return None

    def wind_risk(self) -> dict:
        """Open-air forager activity by hour and by night: when bats that fly at turbine height are about."""
        by_hour, by_night, n_lab, n_snd = {}, {}, 0, 0
        for p in self.bat_passes():
            kind = self.open_air(p)
            if not kind or not p["label"] and names.is_noise(p["suggestion"]):
                continue
            n_lab, n_snd = n_lab + (kind == "labelled"), n_snd + (kind == "by sound")
            tm = p.get("time") or {}
            if tm.get("source") == "file date":   # when a file was copied says nothing about bats
                continue
            if tm.get("hour") is not None:
                by_hour[tm["hour"]] = by_hour.get(tm["hour"], 0) + 1
            if tm.get("iso"):
                night = (datetime.fromisoformat(tm["iso"]) - timedelta(hours=12)).date().isoformat()
                by_night[night] = by_night.get(night, 0) + 1
        return {"labelled": n_lab, "by_sound": n_snd, "by_hour": by_hour,
                "top_nights": sorted(by_night.items(), key=lambda kv: -kv[1])[:5], "nights": len(by_night)}

    def site_of(self, rel: str) -> str | None:
        """Where a recording was made: its folder and the detector's serial number (one detector can serve two places), or whichever
        of the two is there, else its GPS position. The folders that count are the ones that say where, not when:
        October/River/2026-10-24 is the site River, Danum/Transect 1/Night 2 is Danum / Transect 1."""
        m = self.files_meta.get(rel, {})
        named = " · ".join(x for x in (_place(Path(rel).parts[:-1]), m.get("serial")) if x)
        return named or (f"{m['lat']:.4f},{m['lon']:.4f}" if "lat" in m else None)

    def bat_passes(self) -> list[dict]:
        """Passes that count as bat activity: all but the ones a person marked as not a bat."""
        return [p for p in self.passes if not names.is_noise(p["label"])]

    def set_context(self, site: str | None, ctx: dict) -> None:
        """Recording conditions for the whole survey (site None) or one detector; a detector's fields win."""
        ctx = clean_context(ctx)
        if site is None:
            self.context["survey"] = ctx
        elif ctx:
            self.context["sites"][site] = ctx
        else:
            self.context["sites"][site] = {}   # not taken out, or a note of version 0.5 under the serial number would come back
        if site is None:
            self.apply_clock()
            self.suggest()   # the region's species list changes which suggestions get flagged
        self.save(everything=False)

    def context_for(self, rel: str) -> dict:
        return self.context.get("survey", {}) | self._noted(rel)

    def _noted(self, rel: str) -> dict:
        """What the user noted about the place of this recording. In version 0.5 a place was called by the detector's serial number or its position."""
        sites, m = self.context.get("sites", {}), self.files_meta.get(rel, {})
        position = f"{m['lat']:.4f},{m['lon']:.4f}" if "lat" in m else ""
        site = self.site_of(rel) or ""
        return sites[site] if site in sites else sites.get(m.get("serial") or position) or {}

    def sites_and_nights(self) -> tuple[list[dict], list[dict]]:
        """Detector sites (from GUANO / AudioMoth metadata) and activity per night across the survey.
        A night runs noon to noon, so passes after midnight count with the evening they started."""
        sites = {}
        for rel in sorted(set(self.files_meta) | set(self.files) | {p["file"] for p in self.passes}):
            m, key = self.files_meta.get(rel, {}), self.site_of(rel)
            if not key:
                continue
            s = sites.setdefault(key, {"id": key, "lat": m.get("lat"), "lon": m.get("lon"), "device": m.get("device"),
                                       "files": 0, "passes": 0, "groups": {},
                                       "context": self._noted(rel)})
            s["files"] += 1
        file_site = {rel: self.site_of(rel) for rel in {p["file"] for p in self.passes}}
        nights = {}
        for p in self.bat_passes():
            g = self.who(p)
            key = file_site.get(p["file"])
            if key in sites:
                sites[key]["passes"] += 1
                sites[key]["groups"][g] = sites[key]["groups"].get(g, 0) + 1
            iso = (p.get("time") or {}).get("iso")
            if not iso or p["time"].get("source") == "file date":   # the day a file was copied is no night
                continue
            night = (datetime.fromisoformat(iso) - timedelta(hours=12)).date().isoformat()
            n = nights.setdefault(night, {"night": night, "passes": 0, "groups": {}, "sites": {}})
            n["passes"] += 1
            n["groups"][g] = n["groups"].get(g, 0) + 1
            if key in sites:
                n["sites"][key] = n["sites"].get(key, 0) + 1
        return list(sites.values()), sorted(nights.values(), key=lambda n: n["night"])

    def self_check(self) -> dict | None:
        """How often Listen's suggestions matched what the expert then labelled, in this survey."""
        checks = [p["check"] for p in self.passes if p.get("check") and p["label"]]
        if not checks:
            return None
        sure = [c for c in checks if (c.get("confidence") or 0) >= SURE]
        return {"n": len(checks), "right": sum(c["right"] for c in checks), "genus_right": sum(c["genus_right"] for c in checks),
                "n_sure": len(sure), "right_sure": sum(c["right"] for c in sure)}

    def summary(self) -> dict:
        clusters = {}
        for p in self.passes:
            c = clusters.setdefault(p["cluster"], {"id": p["cluster"], "passes": [], "labels": {}, "suggestions": {},
                                                   "sounds": {}, "conf": [], "unusual": 0, "unusual_khz": [], "unclear": 0})
            c["unclear"] += not p["label"] and ((p.get("sound") or {}).get("type") == "unclear" or names.is_noise(p["suggestion"]))
            c["passes"].append(p["id"])
            sound = (p.get("sound") or {}).get("hint")
            if sound:
                c["sounds"][sound] = c["sounds"].get(sound, 0) + 1
            if p.get("unusual"):
                c["unusual"] += 1
                c["unusual_khz"].append(p["unusual"]["f_khz"])
            if p["label"]:
                c["labels"][p["label"]] = c["labels"].get(p["label"], 0) + 1
            elif p["suggestion"]:
                c["suggestions"][p["suggestion"]] = c["suggestions"].get(p["suggestion"], 0) + 1
                c["conf"].append(p["confidence"])
        for c in clusters.values():
            # review priority: groups the model is least sure about teach it the most, bigger groups save more clicks
            open_n = sum(1 for i in c["passes"] if not self.passes[i]["label"])
            unsure = 1 - (sum(c["conf"]) / len(c["conf"])) if c["conf"] else 1.0
            c["priority"] = round(unsure * (open_n ** 0.5), 3)
            if open_n and c["unclear"] > open_n / 2:
                c["priority"] = round(c["priority"] / 1000, 6)   # mostly hiss, rain or bats far away: after all others
            del c["conf"]
            c["unusual_khz"] = round(float(np.median(c["unusual_khz"])), 1) if c["unusual_khz"] else None
        activity = {}
        for p in self.bat_passes():
            h = (p.get("time") or {}).get("hour")
            if h is not None:
                who = self.who(p)
                activity.setdefault(h, {})
                activity[h][who] = activity[h].get(who, 0) + 1
        sources = {(p.get("time") or {}).get("source") for p in self.passes}
        sites, nights = self.sites_and_nights()
        return {"id": self.id, "folder": str(self.folder), "time_expansion": self.time_expansion,
                "passes": [{k: v for k, v in p.items() if k != "calls"} for p in self.passes],
                "clusters": sorted(clusters.values(), key=lambda c: c["id"]), "skipped": self.skipped, "notice": self.notice, "results": str(self.results),
                "utc_files": sum(1 for m in self.files_meta.values() if m.get("utc")), "activity": activity, "time_source": sorted(s for s in sources if s),
                "known_species": self.known_species(), "bands": self.known_frequencies(), "sites": sites, "nights": nights, "wind": self.wind_risk(),
                "self_check": self.self_check(), "second_opinion": self.second_summary(),
                "context": self.context.get("survey", {}), "context_options": CONTEXT_OPTIONS, "regions": sorted(REGIONS),
                "reference": {"path": self.reference_path, "species": len(self.reference["species"]),
                              "passes": int(len(self.reference["y"]))} if self.reference else None}
