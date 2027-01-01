"""What a user takes away, in <survey>/WildWard results/: tables of passes, calls and activity, a one-page report,
Darwin Core occurrences and the files for Whombat. Each part is written on its own: when one fails (a table still
open in Excel, say) the others are written all the same, and the message says what to do."""
import csv
import html
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from . import __version__, count, names, whombat
from .engine import Survey
from .guano import ENOUGH_SPECIES


def _table(path: Path, rows: list[dict], fields: list[str] | None = None, excel: bool = True) -> Path:
    """A CSV file. excel=True starts it with the mark that lets Excel read accents and other alphabets."""
    path.parent.mkdir(exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig" if excel else "utf8") as f:
        w = csv.DictWriter(f, fieldnames=fields or (list(rows[0]) if rows else ["file"]))
        w.writeheader()
        w.writerows(rows)
    return path


def night_of(iso: str) -> str:
    """The evening a time belongs to: a night runs from noon to noon."""
    return (datetime.fromisoformat(iso) - timedelta(hours=12)).date().isoformat()


def which_night(iso: str | None, source: str | None) -> str:
    """The date a file was copied says nothing about the night it was recorded."""
    return night_of(iso) if iso and source != "file date" else "unknown"


def shown_species(p: dict) -> str:
    """What the tables and the report call a pass. A genus is always "Myotis sp.", whether a person or Listen named it."""
    name = p["label"] or p.get("genus") or p["suggestion"] or ""
    return f"{name} sp." if names.is_bat_genus(name) else name


def passes_table(survey: Survey) -> Path:
    rows, few = [], sum(map(names.is_taxon, survey.known_species())) < ENOUGH_SPECIES   # then every call is forced into one of them, and a percentage would be fake
    for p in survey.passes:
        m, tm, ctx, meta = p.get("measures") or {}, p.get("time") or {}, survey.context_for(p["file"]), survey.files_meta.get(p["file"], {})
        rows.append({"file": p["file"], "start_s": p["start"], "end_s": p["end"], "peak_khz": m.get("f_peak_khz", ""),
                     "species": shown_species(p), "reviewed": "yes" if p["label"] else "no",
                     "confidence": "" if p["label"] or few and names.is_taxon(p["suggestion"]) else (p.get("genus_confidence") if p.get("genus") else p["confidence"]) or "",
                     "group": (p["cluster"] or 0) + 1,   # as on the screen
                     "time": tm.get("iso") or "", "time_from": tm.get("source") or "", "night": which_night(tm.get("iso"), tm.get("source")),
                     "site": survey.site_of(p["file"]) or "", "latitude": meta.get("lat", ""), "longitude": meta.get("lon", ""),
                     "channel": p.get("channel", 0) + 1, "call_shape": m.get("shape", ""),
                     "f_char_khz": m.get("f_char_khz", ""), "duration_ms": m.get("duration_ms", ""),
                     "sound_type": (p.get("sound") or {}).get("type", ""),
                     "unusual_frequency": "yes" if p.get("unusual") else "",
                     "nearest_known_species": (p.get("unusual") or {}).get("nearest", ""),
                     "frequency_mismatch": "yes" if p.get("misfit") and not p["label"] else "",
                     "outside_species_list": (p.get("unexpected") or "") if not p["label"] else "",
                     "habitat": ctx.get("habitat", ""), "recording_method": ctx.get("method", ""),
                     "height_m": ctx.get("height_m", ""), "conditions_note": ctx.get("note", "")})
    return _table(survey.results / "passes.csv", rows)


def calls_table(survey: Survey) -> Path:
    """One row per measured call (the first 60 of each pass): for discriminant-function and library work."""
    rows = []
    for p in survey.passes:
        ctx = survey.context_for(p["file"])
        for c in p.get("calls", []):
            rows.append({"file": p["file"], "pass_id": p["id"], "pass_start_s": p["start"],
                         "species": shown_species(p), "reviewed": "yes" if p["label"] else "no",
                         "habitat": ctx.get("habitat", ""), "recording_method": ctx.get("method", "")} | c)
    return _table(survey.results / "calls.csv", rows)


ACTIVITY_FIELDS = ["site", "night", "species", "reviewed_passes", "suggested_passes", "minutes_with_activity", "recordings", "recorded_minutes", "unchecked_not_counted"]


def effort(survey: Survey) -> dict[tuple[str, str], list]:
    """How much was recorded: {(site, night): [recordings, minutes]}, also for nights without a single pass."""
    spent = {}
    for rel, info in survey.files.items():
        if info.get("start"):
            start = (datetime.fromisoformat(info["start"]) + timedelta(hours=survey.hours_for(rel))).isoformat()   # the same clock as the passes
            e = spent.setdefault((survey.site_of(rel) or "", which_night(start, info.get("source"))), [0, 0.0])
            e[0], e[1] = e[0] + 1, e[1] + (info.get("seconds") or 0) / 60
    return spent


def activity_rows(survey: Survey) -> list[dict]:
    """Passes per site, night and species, next to how much was recorded: what a survey report needs. A night with
    recordings and no bats gets a row too. Passes marked as not a bat are left out. Those that only Listen takes for it are left
    out as well, but every row of that night says how many they are: some of them are bats."""
    spent, seen, unchecked = effort(survey), {}, Counter()
    for p in survey.bat_passes():
        iso = (p.get("time") or {}).get("iso")
        if not iso:
            continue
        key = (survey.site_of(p["file"]) or "", which_night(iso, p["time"].get("source")))
        if names.is_noise(p["suggestion"]) and not p["label"]:
            unchecked[key] += 1
            continue
        r = seen.setdefault(key, {}).setdefault(shown_species(p) or "not identified", [0, 0, set()])
        r[0 if p["label"] else 1] += 1
        r[2].add(iso[:16])
    rows = []
    for site, night in sorted(set(spent) | set(seen) | set(unchecked)):
        n, minutes = spent.get((site, night), ("", ""))
        more = {"recordings": n, "recorded_minutes": round(minutes, 1) if n else "", "unchecked_not_counted": unchecked[site, night]}
        for sp, (lab, sug, mins) in sorted(seen.get((site, night), {}).items()) or [("", (0, 0, ()))]:
            rows.append({"site": site, "night": night, "species": sp, "reviewed_passes": lab, "suggested_passes": sug,
                         "minutes_with_activity": len(mins)} | more)
    return rows


def activity_table(survey: Survey) -> Path:
    return _table(survey.results / "activity.csv", activity_rows(survey), ACTIVITY_FIELDS)


def count_table(survey: Survey) -> Path | None:
    path, rows = survey.results / "night_counts.csv", count.table(survey)
    if rows:
        return _table(path, rows)
    path.unlink(missing_ok=True)   # of an earlier export, when the labels have been taken back since


def export(survey: Survey) -> dict:
    survey.results.mkdir(exist_ok=True)
    out, problems = {"folder": str(survey.results)}, []
    for key, make in (("csv", passes_table), ("calls", calls_table), ("activity", activity_table), ("counts", count_table), ("report", page),
                      ("occurrences", darwin_core), ("whombat", whombat.export)):
        try:
            got = make(survey)
            if key == "occurrences":
                got, out["n_occurrences"] = got
                out["left_out"] = sorted({p["label"] for p in survey.passes if names.is_taxon(p["label"]) and not names.scientific(p["label"])})
            if key == "whombat" and (gone := got["gone"]):
                more = f" (+{len(gone) - 5})" if len(gone) > 5 else ""
                problems.append(f"Not in the Whombat files, because they can no longer be opened: {', '.join(gone[:5])}{more}")
            out[key] = str(got) if isinstance(got, Path) else got
        except PermissionError as e:
            problems.append(f"{Path(e.filename or key).name} is open in another program. Close it there and export again.")
        except Exception as e:
            problems.append(f"{key}: {e}")
    return out | {"problems": problems}


def page(survey: Survey) -> Path:
    reviewed = Counter(shown_species(p) for p in survey.bat_passes() if p["label"])
    noise = len(survey.passes) - len(survey.bat_passes())
    guessed_noise = sum(1 for p in survey.passes if not p["label"] and names.is_noise(p["suggestion"]))
    suggested = Counter(shown_species(p) for p in survey.passes if not p["label"] and p["suggestion"] and not names.is_noise(p["suggestion"]))
    unknown = sum(1 for p in survey.passes if not p["label"] and not p["suggestion"])
    species = sorted(set(reviewed) | set(suggested))
    table = "".join(
        f"<tr><td><i>{html.escape(s)}</i></td><td>{reviewed.get(s, 0)}</td><td>{suggested.get(s, 0)}</td></tr>"
        for s in species)
    files = len({p["file"] for p in survey.passes})
    wind = survey.wind_risk()
    wind_note = ""
    if wind["labelled"] + wind["by_sound"]:
        hours = sorted(wind["by_hour"].items(), key=lambda kv: -kv[1])[:3]
        busy_h = ", ".join(f"{h:02d}:00 ({n})" for h, n in hours)
        busy_n = ", ".join(f"{d} ({n})" for d, n in wind["top_nights"][:3])
        wind_note = (f"<h2>Open-air foragers (wind-turbine risk)</h2><p><b>{wind['labelled'] + wind['by_sound']}</b> passes of bats that hunt "
                     f"in open air, the group found flying at turbine height in Southeast Asia ({wind['labelled']} labelled, "
                     f"{wind['by_sound']} by call shape only). "
                     + (f"Busiest hours: {busy_h}. " if hours else "")
                     + (f"Busiest nights: {busy_n}. " if wind["top_nights"] else "")
                     + "Ground-level detectors under-sample bats at rotor height, so treat this as a lower bound and "
                     "pair it with detectors at height for an impact assessment.</p>")
    odd = [p for p in survey.passes if p.get("unusual")]
    odd_note = (f"<h2>Unusual frequencies</h2><p><b>{len(odd)}</b> unreviewed constant-frequency passes call at least 5% away from every "
                f"known species' frequency (around {', '.join(sorted({f'{p["unusual"]["f_khz"]:.0f}' for p in odd}, key=float))} kHz). "
                "They may be species missing from the reference library, or worth a closer look. Listed in passes.csv as "
                "<code>unusual_frequency = yes</code>.</p>") if odd else ""
    conds = [(None, survey.context.get("survey", {}))] + list(survey.context.get("sites", {}).items())
    cond_note = "".join(
        f"<li>{html.escape(site or 'All detectors')}: " + html.escape(", ".join(str(x) for x in (
            c.get("habitat"), c.get("method"), f"microphone {c['height_m']} m up" if c.get("height_m") is not None else None,
            c.get("note")) if x)) + "</li>" for site, c in conds if c)
    cond_note = f"<h2>Recording conditions</h2><ul>{cond_note}</ul>" if cond_note else ""
    act = activity_rows(survey)
    activity = ""
    if act:
        cells = "".join("<tr>" + "".join(f"<td>{html.escape(str(r[k]))}</td>" for k in ACTIVITY_FIELDS) + "</tr>" for r in act[:400])
        head = "".join(f"<th>{k.replace('_', ' ').capitalize()}</th>" for k in ACTIVITY_FIELDS)
        activity = (f"<h2>Activity per site and night</h2><p class='note'>A night runs from noon to noon. Unchecked not counted: passes of that site and night that Listen takes for not a bat and nobody has checked. Some can be bats. Every row of the same site and night carries the same number. The whole table is in activity.csv"
                    + (f", the first 400 of {len(act)} rows are shown here" if len(act) > 400 else "") + f".</p><table><tr>{head}</tr>{cells}</table>")
    counted = ""
    if rows := [r for r in count.table(survey) if r["kind"] == "all bats"]:
        cells = "".join(f"<tr><td>{html.escape(r['site'])}</td><td>{html.escape(r['night'])}</td><td><b>{r['bat_passes']}</b></td><td>{r['from']} to {r['to']}</td><td>{r['random_passes_answered']} of {r['passes']}</td><td>{r['recorded_minutes']}</td></tr>" for r in rows[:400])
        counted = ("<h2>Counted nights</h2><p class='note'>A person looked at passes drawn at random, one by one, and the share of bats among them was taken for the whole night. The range holds what chance does, in 95 of 100 cases. "
                   "It knows nothing of wrong answers, and where only few of the passes are bats, a few of them make the count far too high. These are passes Listen has found, and not animals. The number at the top can be another one, because it adds up "
                   "labels and Listen's own guesses. The kinds are in night_counts.csv. One that is not in it can still have been there" + (f". The first 400 of {len(rows)} rows are shown here" if len(rows) > 400 else "") + ".</p>"
                   f"<table><tr><th>Site</th><th>Night</th><th>Bat passes</th><th>Range</th><th>Answered</th><th>Recorded minutes</th></tr>{cells}</table>")
    skipped = ("<h2>Files that were not read</h2><ul>" + "".join(f"<li>{html.escape(k['file'])}: {html.escape(k['reason'])}</li>" for k in survey.skipped[:300])
               + (f"<li>and {len(survey.skipped) - 300} more</li>" if len(survey.skipped) > 300 else "") + "</ul>") if survey.skipped else ""
    text = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Survey report</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:960px;margin:40px auto;padding:0 16px;color:#12201a}}
h1{{margin:0 0 4px}}table{{border-collapse:collapse;width:100%;margin:16px 0}}td,th{{border-bottom:1px solid #ddd;padding:8px;text-align:left}}
.note{{color:#56645c;font-size:13px}}</style></head><body>
<h1>Bat survey report</h1>
<p class="note">{html.escape(str(survey.folder))} · generated {datetime.now():%Y-%m-%d %H:%M} with WildWard Listen {__version__}</p>
<p><b>{len(survey.bat_passes()) - guessed_noise}</b> passes that are or may be bats, in <b>{files}</b> recordings. <b>{sum(reviewed.values())}</b> reviewed by a person,
<b>{sum(suggested.values())}</b> suggested by the model and not yet reviewed, <b>{unknown}</b> unidentified.{f" Another {noise} were marked as not a bat." if noise else ""}{f" {guessed_noise} more are probably not bats and nobody has checked them yet." if guessed_noise else ""}</p>
{cond_note}
{odd_note}
{wind_note}
<table><tr><th>Species</th><th>Reviewed passes</th><th>Suggested, unreviewed</th></tr>{table}</table>
{counted}
{activity}
<p class="note">Suggestions come from a classifier trained on the reviewed passes of this survey and on the reference library,
if one was used. Treat unreviewed suggestions as leads, not identifications.</p>{skipped}</body></html>"""
    path = survey.results / "report.html"
    path.write_text(text, encoding="utf8")
    return path


DWC_FIELDS = ["occurrenceID", "basisOfRecord", "eventDate", "scientificName", "taxonRank", "kingdom", "phylum", "class",
              "order", "decimalLatitude", "decimalLongitude", "geodeticDatum", "organismQuantity", "organismQuantityType",
              "samplingProtocol", "habitat", "identificationVerificationStatus", "identificationRemarks", "associatedMedia",
              "occurrenceRemarks"]


def darwin_core(survey: Survey) -> tuple[Path, int]:
    """occurrences.csv in Darwin Core, the standard GBIF and most biodiversity databases import.
    One row per pass a person has reviewed, if the label is the scientific name of a bat. Model suggestions are left out on
    purpose: databases should only receive identifications a person has checked."""
    rows = []
    for p in survey.passes:
        name = p["label"]
        if not names.scientific(name):
            continue
        meta = survey.files_meta.get(p["file"], {})
        ctx = survey.context_for(p["file"])
        m = p.get("measures") or {}
        parts = [f"{k} {m[k]}" for k in ("f_char_khz", "duration_ms") if m.get(k) is not None]
        rows.append({
            "occurrenceID": f"wildward-listen:{survey.folder.name}:{p['file']}:{p['start']:.2f}",
            "basisOfRecord": "MachineObservation",
            # the date a file was last changed is not a date of observation, so it never goes out as one
            "eventDate": (p.get("time") or {}).get("iso") or "" if (p.get("time") or {}).get("source") != "file date" else "",
            "scientificName": name,
            "taxonRank": ("genus", "species", "subspecies")[sum(not w.endswith(".") for w in name.split()) - 1],   # "cf." is not a name
            "kingdom": "Animalia", "phylum": "Chordata", "class": "Mammalia", "order": "Chiroptera",
            "decimalLatitude": meta.get("lat", ""), "decimalLongitude": meta.get("lon", ""),
            "geodeticDatum": "WGS84" if "lat" in meta else "",
            "organismQuantity": 1, "organismQuantityType": "bat passes",
            "samplingProtocol": ", ".join(x for x in (
                "acoustic recording, " + ctx["method"] if ctx.get("method") else "passive acoustic monitoring",
                meta.get("device"), f"microphone {ctx['height_m']} m above ground" if ctx.get("height_m") is not None else None) if x),
            "habitat": "; ".join(x for x in (ctx.get("habitat"), ctx.get("note")) if x),
            "identificationVerificationStatus": "reviewed by the user of WildWard Listen",
            "identificationRemarks": "identified from echolocation calls; reviewed in WildWard Listen",
            "associatedMedia": p["file"],
            "occurrenceRemarks": "call " + ", ".join(parts) + (f", shape {m['shape']}" if m.get("shape") else "") if parts else "",
        })
    path = _table(survey.results / "occurrences.csv", rows, DWC_FIELDS, excel=False)
    return path, len(rows)
