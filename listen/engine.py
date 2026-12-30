"""A survey: a folder of recordings, the passes found in them, clusters, labels and suggestions.

Everything is saved in <folder>/.wildward/ so work survives closing the app:
  survey.json      passes, clusters, labels, suggestions
  embeddings.npy   one Perch embedding per pass (mean of its windows)
  media/           spectrogram PNGs and slowed WAVs per pass
"""
import json
import time
from datetime import datetime, timedelta
from dataclasses import asdict
from pathlib import Path

import numpy as np
from sklearn.cluster import AgglomerativeClustering
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler

from . import calls as callmod, detect, embed, media, metadata, reference as refmod, timestamps

AUDIO_EXT = {".wav", ".WAV"}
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
    if ctx.get("region") in REGIONS:
        out["region"] = ctx["region"]
    return out


class Survey:
    def __init__(self, folder: Path, time_expansion: int = 1):
        self.folder = Path(folder)
        self.dir = self.folder / ".wildward"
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
        if self.state_path.exists():
            self._load()

    # ---------- persistence ----------
    def _load(self) -> None:
        s = json.loads(self.state_path.read_text(encoding="utf8"))
        self.passes, self.skipped = s["passes"], s.get("skipped", [])
        self.files_meta = s.get("files_meta", {})
        self.context = s.get("context") or {"survey": {}, "sites": {}}
        self.second = s.get("second_opinion")
        self.time_expansion = s.get("time_expansion", self.time_expansion)
        self.emb = np.load(self.dir / "embeddings.npy")
        self.reference_path, self.reference_te = s.get("reference_path"), s.get("reference_te", 1)
        if self.reference_path and Path(self.reference_path).is_dir():
            try:  # cached, so this is quick
                self.reference = refmod.build(Path(self.reference_path), self.reference_te, progress=lambda m: None)
            except Exception:
                self.reference = None
        self.suggest()   # refresh suggestions and flags: surveys saved by older versions lack genus and unusual fields

    def save(self) -> None:
        self.dir.mkdir(exist_ok=True)
        self.state_path.write_text(json.dumps({"passes": self.passes, "skipped": self.skipped,
                                               "time_expansion": self.time_expansion, "reference_path": self.reference_path,
                                               "files_meta": self.files_meta, "context": self.context, "second_opinion": self.second,
                                               "reference_te": self.reference_te, "saved": time.time()},
                                              indent=1), encoding="utf8")
        np.save(self.dir / "embeddings.npy", self.emb)

    # ---------- processing ----------
    def scan(self, progress=print) -> None:
        """Find passes in every recording, make media, embed with Perch, cluster."""
        files = sorted(p for p in self.folder.rglob("*") if p.suffix in AUDIO_EXT and ".wildward" not in p.parts)
        self.media.mkdir(parents=True, exist_ok=True)
        passes, windows, owner = [], [], []
        self.files_meta = {}
        for n, f in enumerate(files, 1):
            rel = str(f.relative_to(self.folder))
            try:
                x = detect.load(f, self.time_expansion)
            except Exception as e:  # unreadable or wrong rate: report it, keep going
                self.skipped.append({"file": rel, "reason": str(e)})
                continue
            meta = metadata.read(f)
            if meta:
                self.files_meta[rel] = meta
            file_time = timestamps.recording_start(f, meta)
            for p in detect.find_passes(x, rel):
                pid = len(passes)
                clip = x[int(p.start * detect.SR): int(p.end * detect.SR)]
                media.spectrogram_png(clip[: detect.SR * 2], self.media / f"{pid}.png")
                media.slowed_wav(clip[: detect.SR * 2], self.media / f"{pid}.wav")
                measured = callmod.measure_calls(clip)
                summary = callmod.summarise(measured)
                d = asdict(p) | {"id": pid, "label": None, "suggestion": None, "confidence": None, "cluster": None,
                                 "time": timestamps.at(file_time, p.start), "measures": summary,
                                 "sound": callmod.sound_type(summary),
                                 "calls": callmod.as_rows(measured, callmod.dominant(measured) if measured else [])[:60]}
                passes.append(d)
                for w in detect.pass_windows(x, p):
                    windows.append(w)
                    owner.append(pid)
            progress(f"read {n}/{len(files)} files, {len(passes)} passes")
        self.passes = passes
        self.second = None   # new passes: the old second opinions no longer fit, ask again from its page
        if windows:
            progress(f"listening to {len(windows)} call windows with Perch")
            W = embed.embed(np.stack(windows), progress=lambda a, b: progress(f"embedded {a}/{b}"))
            owner = np.array(owner)
            self.emb = np.stack([W[owner == i].mean(axis=0) for i in range(len(passes))])
        self.cluster()
        self.flag_unusual()
        self.save()

    def remake_media(self) -> None:
        """Redraw spectrograms and audio clips from the recordings, without re-running detection."""
        self.media.mkdir(parents=True, exist_ok=True)
        by_file = {}
        for p in self.passes:
            by_file.setdefault(p["file"], []).append(p)
        for rel, ps in by_file.items():
            x = detect.load(self.folder / rel, self.time_expansion)
            for p in ps:
                clip = x[int(p["start"] * detect.SR): int(p["end"] * detect.SR)][: detect.SR * 2]
                media.spectrogram_png(clip, self.media / f"{p['id']}.png")
                media.slowed_wav(clip, self.media / f"{p['id']}.wav")

    def big_spectrogram(self, pid: int) -> Path:
        """A large, sharp spectrogram for the one-at-a-time review screen, drawn on first request and cached."""
        out = self.media / f"{pid}_big3.png"
        if not out.exists():
            p = self.passes[pid]
            x = detect.load(self.folder / p["file"], self.time_expansion)
            clip = x[int(p["start"] * detect.SR): int(p["end"] * detect.SR)][: detect.SR * 2]
            media.spectrogram_png(clip, out, width=1200, height=540)
        return out

    def cluster(self, threshold: float = 0.25) -> None:
        if len(self.passes) < 2:
            for p in self.passes:
                p["cluster"] = 0
            return
        X = self.emb / (np.linalg.norm(self.emb, axis=1, keepdims=True) + 1e-9)
        ids = AgglomerativeClustering(n_clusters=None, distance_threshold=threshold, metric="cosine",
                                      linkage="average").fit_predict(X)
        # number clusters by size, biggest first, so the review starts where the most work is
        order = {c: i for i, (c, _) in enumerate(sorted(zip(*np.unique(ids, return_counts=True)), key=lambda t: -t[1]))}
        for p, c in zip(self.passes, ids):
            p["cluster"] = int(order[c])

    # ---------- review ----------
    def label(self, pass_ids: list[int], label: str | None) -> None:
        label = (label or "").strip() or None
        for i in pass_ids:
            p = self.passes[i]
            # remember what Listen suggested before the expert decided: that's how it checks itself on this survey
            if label and not p["label"] and p.get("suggestion") and not label.lower().startswith("unknown"):
                p["check"] = {"suggested": p["suggestion"], "confidence": p["confidence"],
                              "right": p["suggestion"] == label or (p.get("genus") or "") == label,  # confirming the genus Listen offered counts too
                              "genus_right": p["suggestion"].split()[0] == label.split()[0]}
            elif not label:
                p.pop("check", None)
            p["label"] = label
        self.suggest()
        self.save()

    def set_reference(self, library: Path | None, te: int = 1, progress=print) -> None:
        """Learn species from a reference library (or forget it with None), then refresh suggestions."""
        if library is None:
            self.reference, self.reference_path = None, None
        else:
            library = Path(library).resolve()   # absolute, so the survey finds it again from anywhere
            self.reference = refmod.build(library, te, progress=progress)
            self.reference_path, self.reference_te = str(library), te
        self.suggest()
        self.save()

    def set_second_opinion(self, folder: Path | None, progress=print, model=None) -> None:
        """Ask BSG-BAT (or forget it with None) about every pass. Stored per pass as p["second"]; it never
        changes suggestions or labels. model: an already loaded second_opinion.Model (tests pass a fake)."""
        if folder is None and model is None:
            self.second = None
            for p in self.passes:
                p.pop("second", None)
            self.save()
            return
        from . import second_opinion
        model = model or second_opinion.Model(Path(folder))
        by_file = {}
        for p in self.passes:
            by_file.setdefault(p["file"], []).append(p)
        for n, (rel, ps) in enumerate(by_file.items(), 1):
            try:
                y = second_opinion.load_audio(self.folder / rel, self.time_expansion)
            except Exception as e:   # a recording that moved or broke since the scan: skip its passes
                progress(f"second opinion: could not read {rel}: {e}")
                continue
            for p in ps:
                seg = y[int(p["start"] * second_opinion.SR): int(p["end"] * second_opinion.SR)]
                p["second"] = model.opinion(seg)
            progress(f"second opinion: {n}/{len(by_file)} files")
        self.second = {"path": model.path, "name": model.name, "species": model.species, "credit": second_opinion.CREDIT}
        self.save()

    def second_summary(self) -> dict | None:
        """The second-opinion model and the species on this survey's regional list that it does not know."""
        if not self.second:
            return None
        region = self.context.get("survey", {}).get("region")
        missing = sorted(set(REGIONS[region]["species"]) - set(self.second["species"])) if region in REGIONS else []
        return self.second | {"missing": missing, "region": region if region in REGIONS else None}

    def known_species(self) -> list[str]:
        ref = list(self.reference["species"]) if self.reference else []
        return sorted(set(ref) | {p["label"] for p in self.passes if p["label"]})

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
        for p in self.passes:
            p["suggestion"], p["confidence"], p["genus"], p["genus_confidence"], p["top"] = None, None, None, None, []
            p["misfit"], p["unexpected"] = None, None
        self.flag_unusual()
        if not X_parts:
            return
        X, y, w = np.concatenate(X_parts), np.concatenate(y_parts), np.concatenate(w_parts)
        if len(set(y)) < 2:
            return
        clf = make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler(),
                            LogisticRegression(max_iter=4000, C=0.05, class_weight="balanced"))
        clf.fit(X, y, logisticregression__sample_weight=w)
        todo = [p for p in self.passes if not p["label"]]
        if not todo:
            return
        proba = clf.predict_proba(own[[p["id"] for p in todo]])
        # genus of each class: the first word of a binomial; one-word labels (genus or "Unknown") stand alone
        genus_of = np.array([c.split()[0] for c in clf.classes_])
        genera = np.unique(genus_of)
        bands = self.species_bands()
        region = self.context.get("survey", {}).get("region")
        expected = set(REGIONS[region]["species"]) if region in REGIONS else None
        for p, pr in zip(todo, proba):
            k = int(pr.argmax())
            p["misfit"] = self.frequency_mismatch(p, str(clf.classes_[k]), bands)
            p["suggestion"], p["confidence"] = str(clf.classes_[k]), round(calibrated(float(pr[k]), "species"), 3)
            # runners-up for one-key review: the right answer is often second when the top guess is wrong
            p["top"] = [[str(clf.classes_[j]), round(calibrated(float(pr[j]), "species"), 3)] for j in pr.argsort()[::-1][:3]]
            # when the species is uncertain but the genus isn't, say the genus: at new sites this was
            # right 94% of the time vs 80% for confident species calls (batlab accuracy_eval)
            gp = np.array([pr[genus_of == g].sum() for g in genera])
            g = int(gp.argmax())
            g_conf = calibrated(float(gp[g]), "genus")
            p["genus"], p["genus_confidence"] = ((str(genera[g]), round(g_conf, 3))
                                                 if p["confidence"] < SURE and g_conf >= SURE else (None, None))
            sp = p["suggestion"]
            if expected is not None and len(sp.split()) == 2 and not sp.startswith("Unknown") and sp not in expected:
                p["unexpected"] = region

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
            if p["label"] and fc is not None:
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
        if species not in bands or species.startswith("Unknown"):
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
            if p["label"] and m.get("shape") in ("CF", "CF-FM"):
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
        if name and (name.split()[0] in OPEN_AIR_GENERA or name in OPEN_AIR_SPECIES):
            return "labelled"
        if not name and any(k in (p.get("sound") or {}).get("hint", "") for k in OPEN_AIR_SOUNDS):
            return "by sound"
        return None

    def wind_risk(self) -> dict:
        """Open-air forager activity by hour and by night: when bats that fly at turbine height are about."""
        by_hour, by_night, n_lab, n_snd = {}, {}, 0, 0
        for p in self.passes:
            kind = self.open_air(p)
            if not kind:
                continue
            n_lab, n_snd = n_lab + (kind == "labelled"), n_snd + (kind == "by sound")
            tm = p.get("time") or {}
            if tm.get("hour") is not None:
                by_hour[tm["hour"]] = by_hour.get(tm["hour"], 0) + 1
            if tm.get("iso"):
                night = (datetime.fromisoformat(tm["iso"]) - timedelta(hours=12)).date().isoformat()
                by_night[night] = by_night.get(night, 0) + 1
        return {"labelled": n_lab, "by_sound": n_snd, "by_hour": by_hour,
                "top_nights": sorted(by_night.items(), key=lambda kv: -kv[1])[:5], "nights": len(by_night)}

    def site_of(self, rel: str) -> str | None:
        """The detector a recording came from: its serial number, else its GPS position."""
        m = self.files_meta.get(rel, {})
        return m.get("serial") or (f"{m['lat']:.4f},{m['lon']:.4f}" if "lat" in m else None)

    def set_context(self, site: str | None, ctx: dict) -> None:
        """Recording conditions for the whole survey (site None) or one detector; a detector's fields win."""
        ctx = clean_context(ctx)
        if site is None:
            self.context["survey"] = ctx
        elif ctx:
            self.context["sites"][site] = ctx
        else:
            self.context["sites"].pop(site, None)
        if site is None:
            self.suggest()   # the region's species list changes which suggestions get flagged
        self.save()

    def context_for(self, rel: str) -> dict:
        return self.context.get("survey", {}) | self.context.get("sites", {}).get(self.site_of(rel) or "", {})

    def sites_and_nights(self) -> tuple[list[dict], list[dict]]:
        """Detector sites (from GUANO / AudioMoth metadata) and activity per night across the survey.
        A night runs noon to noon, so passes after midnight count with the evening they started."""
        sites = {}
        for rel, m in self.files_meta.items():
            key = self.site_of(rel)
            if not key:
                continue
            s = sites.setdefault(key, {"id": key, "lat": m.get("lat"), "lon": m.get("lon"), "device": m.get("device"),
                                       "files": 0, "passes": 0, "groups": {},
                                       "context": self.context.get("sites", {}).get(key, {})})
            s["files"] += 1
        file_site = {rel: self.site_of(rel) for rel in self.files_meta}
        nights = {}
        for p in self.passes:
            g = self.who(p)
            key = file_site.get(p["file"])
            if key in sites:
                sites[key]["passes"] += 1
                sites[key]["groups"][g] = sites[key]["groups"].get(g, 0) + 1
            iso = (p.get("time") or {}).get("iso")
            if not iso:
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
                                                   "sounds": {}, "conf": [], "unusual": 0, "unusual_khz": []})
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
            del c["conf"]
            c["unusual_khz"] = round(float(np.median(c["unusual_khz"])), 1) if c["unusual_khz"] else None
        activity = {}
        for p in self.passes:
            h = (p.get("time") or {}).get("hour")
            if h is not None:
                who = self.who(p)
                activity.setdefault(h, {})
                activity[h][who] = activity[h].get(who, 0) + 1
        sources = {(p.get("time") or {}).get("source") for p in self.passes}
        sites, nights = self.sites_and_nights()
        return {"folder": str(self.folder), "time_expansion": self.time_expansion,
                "passes": [{k: v for k, v in p.items() if k != "calls"} for p in self.passes],
                "clusters": sorted(clusters.values(), key=lambda c: c["id"]), "skipped": self.skipped,
                "activity": activity, "time_source": sorted(s for s in sources if s),
                "known_species": self.known_species(), "bands": self.known_frequencies(), "sites": sites, "nights": nights, "wind": self.wind_risk(),
                "self_check": self.self_check(), "second_opinion": self.second_summary(),
                "context": self.context.get("survey", {}), "context_options": CONTEXT_OPTIONS, "regions": sorted(REGIONS),
                "reference": {"path": self.reference_path, "species": len(self.reference["species"]),
                              "passes": int(len(self.reference["y"]))} if self.reference else None}
