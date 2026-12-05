"""
Plain-language reading of a backtest run, for the Kestrel Insights view.

Each pattern gets a verdict from fixed rules (shown on screen), using the 20-day horizon:
- "Held up": q below 0.05, at least 200 events, in the expected direction, positive in at least 70% of
  years and in at least two thirds of walk-forward test years.
- "Worth watching": q below 0.15 and positive in at least 60% of years, but not enough for "Held up".
- "Opposite of the usual reading": significant (q below 0.05) and consistent, but in the other direction.
- "No reliable edge": everything else.
These describe what happened after each pattern in the past. They are not predictions or trade signals.
"""
from __future__ import annotations

import math

PATTERNS = {
    "near_support": ("Near support", "the close came within half a typical daily move of a support zone", 1),
    "near_resistance": ("Near resistance", "the close came within half a typical daily move of a resistance zone", -1),
    "break_up": ("Break up", "a close cleared the top of a zone", 1),
    "break_down": ("Break down", "a close fell through the bottom of a zone", -1),
    "retest_up": ("Retest after break up", "price came back to a zone it had just broken upward", 1),
    "retest_down": ("Retest after break down", "price came back to a zone it had just broken downward", -1),
    "near_52w_high": ("Near 52-week high", "the close came within half a typical daily move of the 52-week high", -1),
    "near_52w_low": ("Near 52-week low", "the close came within half a typical daily move of the 52-week low", 1),
    "high_relvol": ("High relative volume", "volume was at least twice its 20-day median", 0),
}
OI_PATTERNS = {
    "long_buildup": ("Long buildup", "price rose and open interest rose 5% or more", 1),
    "short_buildup": ("Short buildup", "price fell and open interest rose 5% or more", -1),
    "short_covering": ("Short covering", "price rose and open interest fell 5% or more", 1),
    "long_unwinding": ("Long unwinding", "price fell and open interest fell 5% or more", -1),
}
TF_TEXT = {"D": "daily", "W": "weekly", "M": "monthly", "-": ""}
VERDICTS = ["Held up", "Worth watching", "Opposite of the usual reading", "No reliable edge"]
RULES = [
    "Held up: q below 0.05, at least 200 events, in the expected direction, positive in at least 70% of years "
    "and in at least two thirds of walk-forward test years.",
    "Worth watching: q below 0.15 and positive in at least 60% of years.",
    "Opposite of the usual reading: q below 0.05 and consistent, but in the other direction.",
    "No reliable edge: everything else.",
]


def _num(x):
    return x if isinstance(x, (int, float)) and not (isinstance(x, float) and math.isnan(x)) else None


def describe(label: str, tf: str) -> tuple[str, str, int]:
    if label in PATTERNS:
        name, what, d = PATTERNS[label]
    else:
        base, _, vol = label.rpartition("_")
        name, what, d = OI_PATTERNS.get(base, (label, label, 0))
        if vol == "bigvol":
            name, what = f"{name}, big volume", f"{what}, on futures turnover at least twice its 20-day median"
        elif vol == "ordvol":
            name, what = f"{name}, ordinary volume", f"{what}, on ordinary futures turnover"
    if TF_TEXT.get(tf):
        name, what = f"{name} ({TF_TEXT[tf]})", f"{what} on the {TF_TEXT[tf]} chart"
    return name, what, d


def _consistency(rows: list, label: str, tf: str, key_e: str, key_b: str) -> tuple[int, int]:
    n = pos = 0
    for r in rows:
        if r.get("label") == label and str(r.get("tf")) == str(tf):
            e, b = _num(r.get(key_e)), _num(r.get(key_b))
            if e is not None and b is not None:
                n += 1
                pos += 1 if e - b > 0 else 0
    return pos, n


def verdict(q, diff, n, yrs_pos, yrs, wf_pos, wf_n) -> str:
    if q is None or diff is None:
        return "No reliable edge"
    share = yrs_pos / yrs if yrs else 0.0
    wf_share = wf_pos / wf_n if wf_n else None
    if q < 0.05 and diff > 0 and n >= 200 and share >= 0.7 and (wf_share is None or wf_share >= 2 / 3):
        return "Held up"
    if q < 0.05 and diff < 0 and yrs and (1 - share) >= 0.7:
        return "Opposite of the usual reading"
    if q < 0.15 and diff > 0 and share >= 0.6:
        return "Worth watching"
    return "No reliable edge"


def _sentence(name, what, direction, ev, base, raw_e, raw_b, q, yrs_pos, yrs, wf_pos, wf_n, v):
    times = f"{int(ev):,} times" if ev else "a few times"
    if raw_e is not None and raw_b is not None:
        move = (f"over the next 20 trading days these stocks did {raw_e:+.1f}% against NIFTY on average, "
                f"compared with {raw_b:+.1f}% on comparable days")
    else:
        move = "the 20-day move relative to NIFTY differed little from comparable days"
    expect = {1: "The usual reading expects a rise.", -1: "The usual reading expects a fall.",
              0: "This pattern is about the size of the next move, not its direction."}[direction]
    chance = ("The difference is unlikely to be chance" if q is not None and q < 0.05 else
              "The difference is small enough to be chance") + (f" (q {q:.2f})." if q is not None else ".")
    cons = f" It beat comparable days in the expected direction in {yrs_pos} of {yrs} years" if yrs else ""
    cons += (f" and in {wf_pos} of {wf_n} out-of-sample test years." if wf_n else "." if yrs else "")
    return f"When {what} ({times} since 2016), {move}. {expect} {chance}{cons}"


def build(bt: dict) -> dict:
    """Insights from a views.backtest() result."""
    if not bt or not bt.get("available"):
        return {"available": False}
    summary = [r for r in bt.get("summary", []) if r.get("horizon") == 20]
    wf = {(r["label"], str(r["tf"])): r for r in bt.get("walkforward", [])}
    cards = []
    for r in summary:
        label, tf = r["label"], str(r["tf"])
        name, what, d = describe(label, tf)
        q, diff, n = _num(r.get("q")), _num(r.get("diff")), _num(r.get("n_events")) or 0
        yrs_pos, yrs = _consistency(bt.get("by_year", []), label, tf, "mean_event_h20", "mean_baseline_h20")
        w = wf.get((label, tf), {})
        wf_pos, wf_n = int(w.get("years_positive") or 0), int(w.get("test_years") or 0)
        v = verdict(q, diff, n, yrs_pos, yrs, wf_pos, wf_n)
        raw_e, raw_b = _num(r.get("exret_raw_event")), _num(r.get("exret_raw_baseline"))
        cards.append({"label": label, "tf": tf, "name": name, "verdict": v, "events": int(n),
                      "q": q, "diff_atr": diff, "years_positive": yrs_pos, "years": yrs,
                      "wf_positive": wf_pos, "wf_years": wf_n, "raw_event_pct": raw_e, "raw_baseline_pct": raw_b,
                      "text": _sentence(name, what, d, n, None, raw_e, raw_b, q, yrs_pos, yrs, wf_pos, wf_n, v)})
    cards.sort(key=lambda c: (VERDICTS.index(c["verdict"]), c["q"] if c["q"] is not None else 9))
    counts = {v: sum(1 for c in cards if c["verdict"] == v) for v in VERDICTS}
    held, watch, opp = counts["Held up"], counts["Worth watching"], counts["Opposite of the usual reading"]
    if held:
        headline = f"{held} of {len(cards)} patterns held up in past data."
    elif watch or opp:
        headline = f"None of the {len(cards)} patterns held up reliably; {watch} are worth watching and {opp} went the opposite way."
    else:
        headline = f"None of the {len(cards)} patterns showed a reliable edge in past data."
    vol_lines = []
    for r in bt.get("volume_effect", []):
        if r.get("horizon") != 20:
            continue
        q, d = _num(r.get("q")), _num(r.get("diff"))
        nm = OI_PATTERNS.get(r.get("pattern"), (r.get("pattern"),))[0]
        if q is not None and q < 0.05 and d is not None:
            vol_lines.append(f"{nm}: big futures volume made the pattern {'more' if d > 0 else 'less'} reliable (q {q:.2f}).")
        else:
            vol_lines.append(f"{nm}: big futures volume made no reliable difference" + (f" (q {q:.2f})." if q is not None else "."))
    warnings = [m for m in bt.get("meta", []) if "WARNING" in m or "Survivorship" in m or "survivorship" in m]
    return {"available": True, "run": bt.get("run"), "title": bt.get("title"), "holdout": bt.get("holdout"),
            "headline": headline, "counts": counts, "cards": cards, "volume": vol_lines,
            "warnings": warnings, "rules": RULES}
