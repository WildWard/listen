"""How many bat passes did a night hold, or all nights of a site? Counted from answers to passes that were drawn at random, with a range.

Every pass has a fixed place in a random order, made from the recording's fingerprint and the time in it. Nobody chooses it: not Listen, which
would like the clear ones, and not the user. The first n passes of that order are a fair sample of the night, so the share of bats among
them is a fair guess for the whole night, whatever the model thinks. An unanswered pass ends the sample: what comes after it does not count
until it is answered, or the hard ones would be missing.

A site has the same order over all its nights. So whoever counts the site has also answered the first passes of each night, and the other way
round nothing is lost.

Tested in batlab, Test 35. The range holds what chance does. It knows nothing of wrong answers, and on quiet nights these weigh heavily."""
import hashlib
from collections import Counter

from . import names

FIRST, GOAL = 100, .2   # answers before a count is called good enough, and half the width of the range as a share of the count
NEXT = 60               # so many passes go to the page at once. It asks for more with every answer


def _place_in_line(recording: str, start: float, channel: int = 0) -> bytes:
    return hashlib.blake2b(f"{recording}|{start:.2f}|{channel}".encode("utf8"), digest_size=8).digest()


def interval(k: int, n: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson's 95% interval for a share, when k of n answers say yes and there are total passes."""
    if n >= total:
        return k / n, k / n
    m = n * (total - 1) / (total - n)   # most of a small night is not a sample any more, it is the night
    p, d = k / n, 1 + z * z / m
    middle, half = (p + z * z / (2 * m)) / d, z * (p * (1 - p) / m + z * z / (4 * m * m)) ** .5 / d
    return max(0., middle - half), min(1., middle + half)


def _count(k: int, n: int, total: int) -> dict:
    low, high = interval(k, n, total)
    return {"passes": round(k / n * total), "from": max(k, round(low * total)), "to": min(total - (n - k), round(high * total)),   # what has been answered is certain
            "good": bool(k and n >= min(FIRST, total) and (high - low) / 2 <= GOAL * k / n)}


def _row(site: str, night: str | None, passes: list[dict], place: dict) -> dict:
    line = sorted(passes, key=lambda p: place[p["id"]])
    n = next((i for i, p in enumerate(line) if not p["label"]), len(line))
    kinds = Counter(p["label"] for p in line[:n] if not names.is_noise(p["label"]))
    k, total, following = sum(kinds.values()), len(line), []
    for p in line[n:]:
        if not p["label"]:
            following.append(p["id"])
            if len(following) == NEXT:
                break
    row = {"site": site, "night": night, "passes": total, "answered": n, "next": following, "all": None, "kinds": {}, "more": None}
    if n:
        row["all"] = _count(k, n, total)
        row["kinds"] = {name: _count(c, n, total) for name, c in kinds.most_common()}
    if k and not row["all"]["good"]:   # by the plain formula, and only a hint
        need = 1.96 ** 2 * (1 - k / n) / (k / n * GOAL ** 2)
        row["more"] = min(total - n, max(10, round(max(FIRST, need / (1 + need / total)) - n, -1)))
    return row


def counts(survey) -> list[dict]:
    """For every site its nights, and before them all nights together (night: None) where there are several. Each with how many passes are
    answered in the fixed order, what that says, and which passes come next."""
    from .report import which_night   # here, because report needs the survey, and the survey needs this
    recording, place, sites = {}, {}, {}
    for p in survey.passes:
        f = p["file"]
        if f not in recording:
            recording[f] = (survey.site_of(f) or "", (survey.files.get(f) or {}).get("print") or f.replace("\\", "/"))
        site, sound = recording[f]
        tm = p.get("time") or {}
        place[p["id"]] = (_place_in_line(sound, p["start"], p.get("channel") or 0), p["id"])
        sites.setdefault(site, {}).setdefault(which_night(tm.get("iso"), tm.get("source")), []).append(p)
    out = []
    for site, nights in sorted(sites.items()):
        if len(nights) > 1:
            out.append(_row(site, None, [p for ps in nights.values() for p in ps], place))
        out += [_row(site, night, ps, place) for night, ps in sorted(nights.items())]
    return out


def table(survey) -> list[dict]:
    """For night_counts.csv and the report: what has enough answers to say anything, all bats first and then each kind."""
    from .report import effort
    spent, rows = effort(survey), []
    for r in counts(survey):
        if r["answered"] < min(FIRST, r["passes"]):
            continue
        minutes = sum(m for (site, night), (_, m) in spent.items() if site == r["site"] and r["night"] in (None, night))
        for kind, c in [("all bats", r["all"]), *r["kinds"].items()]:
            rows.append({"site": r["site"], "night": r["night"] or "all nights", "passes": r["passes"], "recorded_minutes": round(minutes, 1) or "", "answered_at_random": r["answered"],
                         "kind": kind, "bat_passes": c["passes"], "from": c["from"], "to": c["to"]})
    return rows
