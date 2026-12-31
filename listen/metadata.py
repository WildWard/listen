"""Detector metadata stored inside WAV files: where, when and with what a recording was made.

Reads three common formats, without loading any audio:
  GUANO   the open bat-acoustics metadata standard (Wildlife Acoustics Song Meter, Pettersson,
          Elekon and others), a 'guan' chunk of "Key: value" lines, e.g. "Loc Position: 5.43 100.29"
  WAMD    the older format of Wildlife Acoustics (Echo Meter, Song Meter, Kaleidoscope), a 'wamd' chunk of
          numbered fields. Kaleidoscope writes here when it has saved a recording slowed down
  AudioMoth the comment AudioMoth firmware writes, e.g. "Recorded at 21:30:00 24/10/2026 (UTC+7)
          by AudioMoth 24E144085F256B7C ..."
Times are kept as the detector's own clock. When that clock ran on UTC, 'utc' is set, so the survey can ask for the local time.
"""
import re
import struct
from datetime import datetime
from pathlib import Path

_AUDIOMOTH = re.compile(r"Recorded at (\d{2}:\d{2}:\d{2}) (\d{2}/\d{2}/\d{4})(?: \(UTC([+-]\d+(?::\d+)?)?\))? (?:by AudioMoth|during deployment) ([0-9A-F]+)")

_TWICE = re.compile(r"(?i)^(\S.*?) (?=\1(?: |$))")


def _chunks(path: Path, limit: int = 64):
    """Yield (id, bytes) for the RIFF chunks of a WAV file, skipping the audio data itself."""
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return
        for _ in range(limit):
            h = f.read(8)
            if len(h) < 8:
                return
            cid, size = h[:4], struct.unpack("<I", h[4:])[0]
            if cid == b"data":
                f.seek(size + (size & 1), 1)
                continue
            body = f.read(min(size, 1 << 20))
            if size > len(body):
                f.seek(size - len(body), 1)
            if size & 1:
                f.seek(1, 1)
            yield cid, body


def once(device: str) -> str:
    """Some makers begin the model with their own name: "Pettersson Pettersson M500" is a Pettersson M500."""
    return _TWICE.sub("", device)


def _guano(text: str) -> dict:
    kv = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            kv[k.strip()] = v.strip()
    out = {"format": "GUANO"}
    if "Loc Position" in kv:
        try:
            lat, lon = (float(x) for x in kv["Loc Position"].replace(",", " ").split()[:2])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                out["lat"], out["lon"] = lat, lon
        except ValueError:
            pass
    if "Timestamp" in kv:
        try:  # ISO 8601, possibly with a UTC offset: keep the local wall clock
            t = datetime.fromisoformat(kv["Timestamp"].replace("Z", "+00:00"))
            if t.utcoffset() is not None:
                out["utc"] = not t.utcoffset()   # what stands here beats the AudioMoth comment: in Listen's own copies the hours are in already
            out["time"] = t.replace(tzinfo=None).isoformat()
        except ValueError:
            pass
    device = once(" ".join(x for x in (kv.get("Make"), kv.get("Model")) if x))
    if device:
        out["device"] = device
    if kv.get("Serial"):
        out["serial"] = kv["Serial"]
    if kv.get("TE"):
        try:
            te = int(float(kv["TE"]))
            if 1 <= te <= 64:
                out["time_expansion"] = te
        except (ValueError, OverflowError):
            pass
    return out


def _wamd(body: bytes) -> dict:
    """Fields are: number (2 bytes), length (4 bytes), content. Only the ones Listen can use are read."""
    fields, i = {}, 0
    while i + 6 <= len(body):
        kind, size = struct.unpack("<HI", body[i:i + 6])
        fields[kind] = body[i + 6:i + 6 + size]
        i += 6 + size
    text = lambda k: fields.get(k, b"").decode("utf-8", "replace").strip("\0 ")
    out = {"format": "WAMD"}
    if text(1):
        out["device"] = text(1)
    if text(2):
        out["serial"] = text(2)
    try:   # "2018-07-07 19:36:51", sometimes with parts of a second and the hours from UTC behind it
        t = datetime.fromisoformat(re.sub(r"\.\d+", "", text(5)))
        if t.utcoffset() is not None and not text(5).endswith("-00:00"):   # -00:00: nobody told the detector where it is
            out["utc"] = not t.utcoffset()
        out["time"] = t.replace(tzinfo=None).isoformat()
    except ValueError:
        pass
    try:   # "WGS84,4.05,N,114.8,E,30" or "WGS84,4.05,114.8,30". A receiver without a fix writes 0,0
        g = [x.strip() for x in text(6).split(",")][1:]
        lat, lon = (float(g[0]) * (-1 if g[1] == "S" else 1), float(g[2]) * (-1 if g[3] == "W" else 1)) if g[1:2] and g[1] in ("N", "S") else (float(g[0]), float(g[1]))
        if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
            out["lat"], out["lon"] = lat, lon
    except (ValueError, IndexError):
        pass
    if len(fields.get(15, b"")) == 2 and 1 <= (te := struct.unpack("<H", fields[15])[0]) <= 64:
        out["time_expansion"] = te
    return out


def read(path: Path) -> dict:
    """Metadata found in the file (possibly empty): time, lat, lon, device, serial, time_expansion, format."""
    out, old = {}, {}
    try:
        for cid, body in _chunks(Path(path)):
            if cid == b"guan":   # software may add a second GUANO block when it edits a file: later values win
                out |= _guano(body.decode("utf-8", "replace").lstrip("﻿"))
            elif cid == b"wamd":
                old |= _wamd(body)
            elif cid == b"LIST" and body[:4] == b"INFO":
                m = _AUDIOMOTH.search(body.decode("latin-1"))
                if m:
                    t = datetime.strptime(f"{m.group(2)} {m.group(1)}", "%d/%m/%Y %H:%M:%S")
                    out = {"format": "AudioMoth", "time": t.isoformat(), "device": "AudioMoth", "serial": m.group(4)} | (
                        {"utc": not (m.group(3) or "0").strip("+-0:")}) | out
    except (OSError, ValueError, struct.error):   # damaged metadata must never stop a scan
        pass
    out = old | out          # where both are there, GUANO wins: it is what programs still write
    return out if len(out) > 1 else {}   # a bare "format" with nothing useful counts as no metadata
