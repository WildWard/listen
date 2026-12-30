"""A reference library: identified recordings that teach Listen species before any review.

Layout: one sub-folder per species (or genus), named exactly as it should appear,
for example  My calls/Hipposideros larvatus/*.wav. Files may be real time or time-expanded.
Many say so themselves (GUANO, Wildlife Acoustics) and are read right. For the others set the factor
per library, or put a file named te.txt containing e.g. 16 in a species folder.

The library is embedded once and cached in <library>/.wildward-reference.npz, so loading
it again is instant. Nothing leaves the computer.
"""
import hashlib
import json
import os
from pathlib import Path

import numpy as np

from . import calls as callmod, detect, embed, metadata, names

CACHE = ".wildward-reference.npz"
VERSION = "v8"     # raise when calls are measured differently, so libraries are learned again
PART = 200         # call windows that are kept in memory at a time


def _cache_places(library: Path) -> list[Path]:
    """In the library itself, else (a read-only disk) in the user's own folder."""
    key = hashlib.sha1(str(library.resolve()).lower().encode("utf8")).hexdigest()[:16]
    return [library / CACHE, Path.home() / ".wildward-listen" / f"reference-{key}.npz"]


def _recordings(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in detect.AUDIO_EXT and not p.name.startswith("._"))


def _te_for(folder: Path, default: int) -> int:
    f = folder / "te.txt"
    try:
        return max(1, int(f.read_text().strip())) if f.exists() else default
    except ValueError:
        return default


def _signature(library: Path, time_expansion: int) -> str:
    return json.dumps([[d.name, _te_for(d, time_expansion), [[p.name, p.stat().st_size, int(p.stat().st_mtime)] for p in _recordings(d)]]
                       for d in _species_dirs(library)] + [VERSION])


def _species_dirs(library: Path) -> list[Path]:
    return sorted(d for d in library.iterdir() if d.is_dir() and not d.name.startswith("."))


def cached(library: Path, time_expansion: int = 1) -> dict | None:
    """What was learned from this library before, if nothing in it has changed since."""
    library = Path(library)
    try:
        signature = _signature(library, time_expansion)
    except OSError:
        return None
    for cache in _cache_places(library):
        try:
            z = np.load(cache, allow_pickle=False)
            if str(z["signature"]) == signature:
                return {"X": z["X"], "F": z["F"], "y": z["y"], "files": z["files"], "species": sorted(set(z["y"].tolist()))}
        except Exception:   # not there, or cut short when the computer went off: learn the library again
            continue
    return None


def build(library: Path, time_expansion: int = 1, progress=print, max_passes_per_file: int = 3) -> dict:
    """Embed the loudest passes of every reference recording. Returns {'X', 'y', 'files', 'species'}."""
    library = Path(library)
    if known := cached(library, time_expansion):
        progress(f"Reference library loaded from cache: {len(known['species'])} species")
        return known
    species_dirs, signature = _species_dirs(library), _signature(library, time_expansion)
    X, labels, files, feats, skipped, windows, owner = [], [], [], [], 0, [], []

    def take():   # the windows so far become one mean per pass, so a big library needs little memory
        if windows:
            W, o = embed.embed(windows), np.array(owner)
            X.extend(W[o == i].mean(axis=0) for i in sorted(set(owner)))
            windows.clear(), owner.clear()

    for d in species_dirs:
        te = _te_for(d, time_expansion)
        for f in _recordings(d):
            try:
                rec = detect.Recording(f, detect.slowed(f, metadata.read(f).get("time_expansion"), te))
                found = sorted(detect.find_in(rec, f.name), key=lambda p: -p.snr_db)[:max_passes_per_file]
                for p in found:
                    offset = max(0.0, p.start - 0.6)
                    around = rec.segment(offset, p.end + 0.6, p.channel)
                    clip = around[int((p.start - offset) * detect.SR): int((p.end - offset) * detect.SR)]
                    own = detect.pass_windows(around, p, offset=offset)   # same windows as a survey pass, so embeddings compare
                    feats.append(callmod.feature_vector(callmod.summarise(callmod.measure_calls(clip, rec.real_sr, around))))
                    windows += own
                    owner += [len(labels)] * len(own)
                    labels.append(names.clean(d.name) or d.name)   # a folder "Noise" teaches what is not a bat
                    files.append(f"{d.name}/{f.name}")
            except Exception:
                skipped += 1
            if len(windows) > PART:
                take()
        take()
        progress(f"reference: read {d.name}")
    if not labels:
        raise ValueError("No bat calls found in the reference library. Check the folder layout and time-expansion factor.")
    X, y, files, F = np.stack(X), np.array(labels), np.array(files), np.stack(feats)
    for cache in _cache_places(library):
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_name(cache.name + ".tmp")
            with open(tmp, "wb") as f:
                np.savez_compressed(f, X=X, F=F, y=y, files=files, signature=np.array(signature))
            os.replace(tmp, cache)
            break
        except OSError:   # the library is on a disk that cannot be written: try the user's own folder
            continue
    progress(f"Reference library ready: {len(set(labels))} species, {len(labels)} passes, {skipped} files skipped")
    return {"X": X, "F": F, "y": y, "files": files, "species": sorted(set(labels))}
