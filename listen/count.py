"""How many bat passes did a night hold, or all nights of a site? Counted from answers to passes that were drawn at random, with a range.

Every pass has a fixed place in a random order, made from the recording's fingerprint and the time in it. Nobody chooses it: not Listen, which
would like the clear ones, and not the user. The first n passes of that order are a fair sample of the night, so the share of bats among
them is a fair guess for the whole night, whatever the model thinks. An unanswered pass ends the sample: what comes after it does not count
until it is answered, or the hard ones would be missing. A label that was given to a whole group at once is no answer: nobody has looked at
this very pass, so it is asked again.

A site has the same order over all its nights. So whoever counts the site has also answered the first passes of each night, and the other way
round nothing is lost.

Tested in batlab, Test 35. The range holds what chance does. It knows nothing of wrong answers, and where only few of the passes are bats
these weigh heavily."""
import hashlib
from collections import Counter

from . import names

FIRST, GOAL = 100, .2   # answers before a count is called good enough, and half the width of the range as a share of the count
FEW = 5                 # a kind seen less often than this can be very rare, and then it is only in the table because it happened to be drawn
NEXT = 60               # so many passes go to the page at once. It asks for more with every answer


def _place_in_line(recording: str, start: float, channel: int = 0, copy: int = 0) -> bytes:
    """copy: a recording that lies in the survey twice gets a second place. Side by side, one bat would count like two answers."""
    return hashlib.blake2b((f"{recording}|{start:.2f}|{channel}" + (f"|{copy}" if copy else "")).encode("utf8"), digest_size=8).digest()


def interval(k: int, n: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson's 95% interval for a share, when k of n answers say yes and there are total passes."""
    if n >= total:
        return k / n, k / n
    m = n * (total - 1) / (total - n)   # most of a small night is not a sample any more, it is the night
    p, d = k / n, 1 + z * z / m
    middle, half = (p + z * z / (2 * m)) / d, z * (p * (1 - p) / m + z * z / (4 * m * m)) ** .5 / d
    return max(0., middle - half), min(1., middle + half)


def _count(k: int, n: int, total: int, yes: int = 0, no: int = 0) -> dict:
    """k of n random answers say yes. yes and no: what somebody has looked at in the whole night, drawn or not. That much is certain."""
    low, high = interval(k, n, total)
    if 0 < k < FEW:
        low = interval(k - 1, n, total)[0]   # so the sighting that brought it into the table does not speak for more of them
    least, most = max(k, yes), total - max(n - k, no)
    first, last = min(most, max(least, round(low * total))), max(least, min(most, round(high * total)))
    number = min(last, max(first, round(k / n * total)))
    return {"passes": number, "from": first, "to": last, "good": bool(number and n >= min(FIRST, total) and (last - first) / 2 <= GOAL * number)}


def _answered(p: dict) -> bool:
    return bool(p["label"] and p.get("looked"))


def _row(site: str, night: str | None, passes: list[dict], place: dict) -> dict:
    line = sorted(passes, key=lambda p: place[p["id"]])
    open_ = [not _answered(p) for p in line]
    n = open_.index(True) if True in open_ else len(line)
    drawn, every = (Counter(p["label"] for p, still in zip(line[:m], open_) if not still) for m in (n, len(line)))
    bats = [name for name, _ in every.most_common() if not names.is_noise(name)]
    k, total, looked, following = sum(drawn[name] for name in bats), len(line), sum(every.values()), []
    for p, still in zip(line[n:], open_[n:]):
        if still:
            following.append(p["id"])
            if len(following) == NEXT:
                break
    row = {"site": site, "night": night, "passes": total, "answered": n, "waiting": looked - n, "next": following, "all": None, "kinds": {}, "more": None}
    if n:
        yes = sum(every[name] for name in bats)
        row["all"] = _count(k, n, total, yes, looked - yes)
        row["kinds"] = {name: _count(drawn[name], n, total, every[name], looked - every[name]) for name in bats}
    if k and not row["all"]["good"]:   # by the plain formula, and only a hint
        need = 1.96 ** 2 * (1 - k / n) / (k / n * GOAL ** 2)
        row["more"] = min(total - n, max(10, round(max(FIRST, need / (1 + need / total)) - n, -1)))
    return row


def counts(survey) -> list[dict]:
    """For every site its nights, and before them all nights together (night: None) where there are several. Each with how many passes are
    answered in the fixed order, what that says, and which passes come next."""
    from .report import which_night   # here, because report needs the survey, and the survey needs this
    recording, place, sites, twins = {}, {}, {}, {}
    for p in survey.passes:
        f = p["file"]
        if f not in recording:
            recording[f] = (survey.site_of(f) or "", (survey.files.get(f) or {}).get("print") or f.replace("\\", "/"))
        site, sound = recording[f]
        tm = p.get("time") or {}
        twins.setdefault((site, sound, f"{p['start']:.2f}", p.get("channel") or 0), []).append(p)
        sites.setdefault(site, {}).setdefault(which_night(tm.get("iso"), tm.get("source")), []).append(p)
    for (_, sound, _, channel), same in twins.items():
        line = [_place_in_line(sound, same[0]["start"], channel, n) for n in range(len(same))]
        if len(same) > 1:   # the same sound twice at one site: whoever has an answer stands further ahead, also when a new scan finds the copy first
            line.sort()
            same.sort(key=lambda p: (not _answered(p), p["id"]))
        place.update((p["id"], (where, p["id"])) for where, p in zip(line, same))
    out = []
    for site, nights in sorted(sites.items()):
        if len(nights) > 1:
            out.append(_row(site, None, [p for ps in nights.values() for p in ps], place))
        out += [_row(site, night, ps, place) for night, ps in sorted(nights.items())]
    return out


def table(survey) -> list[dict]:
    """For night_counts.csv and the report: what has enough answers to say anything, all bats first and then each kind that was named there."""
    from .report import effort, shown_species
    spent, rows = effort(survey), []
    for r in counts(survey):
        if r["answered"] < min(FIRST, r["passes"]):
            continue
        minutes = sum(m for (site, night), (_, m) in spent.items() if site == r["site"] and r["night"] in (None, night))
        for kind, c in [("all bats", r["all"]), *((shown_species({"label": name}), c) for name, c in r["kinds"].items())]:
            rows.append({"site": r["site"], "night": r["night"] or "all nights", "passes": r["passes"], "recorded_minutes": round(minutes, 1) or "", "random_passes_answered": r["answered"],
                         "kind": kind, "bat_passes": c["passes"], "from": c["from"], "to": c["to"]})
    return rows
