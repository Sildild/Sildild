"""Local quota estimates. Never change the percentage or reset from the service."""

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from monitor import base
from report import totals, windows
from week_precision import remaining, remaining_label, intervals, capacity, mix_weights, dot

SETTINGS = base / "plan-settings.json"
PRESETS = {0: "自动识别", 1: "Plus ×1", 5: "×5", 10: "×10", 20: "×20", 50: "×50"}
EXAMPLE = 100_000_000
NAMES = {
    "plus": "Plus",
    "prolite": "ProLite",
    "pro": "Pro",
    "promax": "ProMax",
    "free": "Free",
    "go": "Go",
    "team": "Team",
    "business": "Business",
    "enterprise": "Enterprise",
    "edu": "Edu",
    "unknown": "未知",
    "?": "未知",
}


# Do not infer usage multipliers from plan names or subscription prices.
def key(name):
    return (
        str(name or "")
        .casefold()
        .replace("_", "")
        .replace("-", "")
        .replace(" ", "")
        .replace("×", "x")
    )


def explicit_multiplier(name):
    code = key(name)
    if code == "plus":
        return 1
    for n in PRESETS:
        if n and code in (f"x{n}", f"{n}x", f"pro{n}x", f"prox{n}", f"plus{n}x", f"plusx{n}"):
            return n
    return 0


def plan_label(name):
    return NAMES.get(key(name), str(name or "未识别")[:24])


def ratio_label(n):
    return PRESETS.get(n, f"×{n:g}")


def units(n):
    if n is None:
        return "待校准"
    if n >= 1_000_000_000_000:
        return f"{n / 1e12:.2f} 万亿"
    if n >= 100_000_000:
        return f"{n / 1e8:.2f} 亿"
    if n >= 10_000:
        return f"{n / 1e4:.1f} 万"
    return f"{n:,}"


@dataclass(frozen=True)
class Config:
    multiplier: float = 0  # 0 means use the last logged plan
    plus: int = 0  # 0 means learn from Plus logs
    custom: float = 2
    bindings: dict = field(default_factory=dict)
    reference: int = 0  # Optional full-week token budget used only for comparison.

    def __post_init__(self):
        if not isinstance(self.bindings, dict) or any(
            k not in ("prolite", "pro", "promax") or not v for k, v in self.bindings.items()
        ):
            raise ValueError("请重新设置套餐关联")
        for n in (self.multiplier, self.custom, *self.bindings.values()):
            if (
                type(n) not in (int, float)
                or not 0 <= n <= 999
                or (n and n < 0.01)
                or round(n, 2) != n
            ):
                raise ValueError("倍数范围为 0.01 到 999，最多两位小数")
        if not self.custom:
            raise ValueError("自定义倍数必须大于 0")
        if type(self.reference) is not int or not 0 <= self.reference <= 1_000_000_000_000:
            raise ValueError("参考周额应为正整数，或留空自动学习")
        if type(self.plus) is not int or not 0 <= self.plus <= 1_000_000_000_000:
            raise ValueError("Plus 周基准应为 1 至 1 万亿之间的整数")

    def choose(self, n):
        return replace(self, multiplier=n, custom=self.custom if n in PRESETS else n)

    def bind(self, name, n):
        values = self.bindings.copy()
        if n:
            values[key(name)] = n
        else:
            values.pop(key(name), None)
        return replace(self, bindings=values)


def load_config():
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        return Config(**data)
    except (OSError, ValueError, TypeError, OverflowError):
        return Config()


def save_config(config):
    # Write a separate file so a position/notification change cannot undo a plan change.
    tmp = None
    try:
        with NamedTemporaryFile(dir=SETTINGS.parent, mode="w", delete=False, encoding="utf-8") as f:
            tmp = Path(f.name)
            json.dump(vars(config), f)
        os.replace(tmp, SETTINGS)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()


def projection(used, points, drop):
    if not used or points <= 0 or drop > 2:
        return None
    return round(used * 100 / points)


def snapshot(c, now, ws=None):
    """Return measurements independent of the selected plan. Used by both windows."""
    ws = windows(c) if ws is None else ws
    if not ws:
        return dict(waiting=True, percent=None, displayPercent=None, logged="", live=False)
    t, plan, r, p, u, z, drop = ws[-1]
    live = r > now
    name = key(plan)
    # A change of reset ID starts a window in report.windows. Also recover
    # from a quota reset with the same reset ID instead of disabling a week.
    edge, last, when0, gaps, skipped = t, p, t, 0, 0
    for when, pct in c.execute(
        "SELECT t,pct FROM limits WHERE t BETWEEN ? AND ? AND plan=? ORDER BY t,rowid",
        (t, u, plan),
    ):
        if last - pct > 2 or (last > 0 and pct == 0 and when - when0 >= 300):
            t, p, drop, gaps, skipped = when, pct, 0, 0, 0
        elif pct > last and when - when0 >= 300 and pct - last >= 2:
            gaps += 1
            skipped += pct - last
        if pct != last:
            edge = when
        last, when0 = pct, when
    # A zero initial snapshot may already include the first completed request.
    # Count it from the actual weekly boundary, never across an earlier period.
    if p == 0 and t == ws[-1][0] and r - 604800 <= t:
        t = max(r - 604800, ws[-2][4] if len(ws) > 1 else r - 604800)
    # Count token-only events between service quota updates without changing
    # the percentage we actually received or the last calibration timestamp.
    upto = u
    if live and now > u:
        upto = c.execute("SELECT MAX(t) FROM usage WHERE t>? AND t<=?", (u, now)).fetchone()[0] or u
    used, noncache, cache, output, reasoning, _ = totals(c, t, upto)
    points = z - p
    # Only completed percentage ticks are paired with their token count.
    # Later tokens still reduce the estimated remaining fraction.
    at_edge = used if edge == upto else totals(c, t, edge)[0]
    recent = projection(at_edge, points, drop) if live else None
    # Weight by percentage points, excluding anomalous, tiny and empty samples.
    by_plan = {}
    groups = []
    ref_tokens, ref_span, ref_count = 0, 0, 0
    for a, b, e, h, j, k, m in ws[:-1] if live else ws:
        if m > 2 or k - h < 50 or key(b) not in (name, "plus"):
            continue
        amount = totals(c, a, j)[0]
        if amount > 0:
            if key(b) == name:
                groups.append(intervals(c, a, j, b))
            if key(b) == name and ref_count < 2:
                ref_count += 1
                ref_tokens += amount
                ref_span += k - h
            stats = by_plan.setdefault(key(b), [0, 0])
            stats[0] += amount
            stats[1] += k - h

    def historical(code):
        raw, span = by_plan.get(code, (0, 0))
        return round(raw * 100 / span) if span else None

    hist = historical(name)
    historical_reference = ref_tokens * 100 / ref_span if ref_span else None
    clean = intervals(c, ws[-1][0] if t < ws[-1][0] else t, u, plan) if live else ()
    weights = mix_weights(groups)
    best, weights = capacity(clean, hist, weights)
    fallback = not clean and not gaps and not any(groups) and recent
    if not live:
        measured = None
    elif clean:
        measured = best
    elif fallback:
        measured = recent
    else:
        measured = hist
    # History can forecast a balance, but cannot on its own identify a change.
    projected = measured if live and (clean or fallback) else None
    quality_points = len(clean) if not fallback else points
    plus = measured if name == "plus" and quality_points >= 10 and measured else historical("plus")
    raw = max(0, min(100, 100 - z)) if live else None
    # Sub-percent interpolation uses observed consumption only, never a simulated tier.
    shown, approx = remaining(c, t, upto, z, measured, live, weights)
    # Saturated sub-percent interpolation is not a three-decimal observation.
    interval = bool(approx and raw - shown >= .998999)
    if interval:
        shown = max(0.0, raw - 1)
    return dict(
        waiting=False,
        logged=plan,
        live=live,
        reset=r,
        asof=u,
        startTime=t,
        tokenTime=upto,
        percent=raw,
        displayPercent=shown,
        percentEstimated=approx and shown != raw,
        interval=interval,
        projection=projected,
        measured=measured,
        early=bool(measured and quality_points < 10),
        cleanPoints=len(clean),
        qualityPoints=quality_points,
        historyPoints=sum(len(group) for group in groups if len(group) >= 24),
        historyOnly=bool(measured and projected is None),
        mixWeights=weights,
        usedPrior=bool(hist and len(clean) < 10 and not fallback),
        calibrationTokens=at_edge,
        calibrationTime=edge,
        startPercent=p,
        gapCount=gaps,
        gapPoints=skipped,
        learnedReference=historical_reference,
        referenceCount=ref_count,
        observed=used,
        observedCached=cache,
        observedFresh=noncache-output,
        observedOutput=output,
        observedReason=reasoning,
        drop=drop,
        points=points,
        plusSample=plus,
        historical=hist,
    )


def indication(ratio):
    if ratio is None:
        return "待估算"
    if ratio < 0.40:
        return "明显偏低"
    if ratio <= 0.60:
        return "约一半"
    if ratio < 0.80:
        return "偏低"
    if ratio <= 1.20:
        return "接近基准"
    if ratio < 1.80:
        return "偏高"
    if ratio <= 2.20:
        return "约双倍"
    return "高于双倍"


def percent_label(data):
    value = data.get("displayPercent", data.get("percent"))
    if data.get("interval") and value is not None:
        return f"≈{value:g}–{data['percent']:g}%"
    return remaining_label(value, data.get("percentEstimated", False))


def amount_range(data):
    low, high = data.get("estimate"), data.get("estimateUpper")
    if high is None:
        return units(low).replace(" ", "")
    a, b = units(low).split(), units(high).split()
    lower = a[0] if a[1:] == b[1:] else "".join(a)
    return (lower + "–" if a != b else "≈") + "".join(b)


def comparison_label(data):
    x = data.get("ratio")
    if x is None:
        return "×—"
    if x >= 1000:
        return "×999+"
    if x < 0.01:
        return "×<0.01"
    return f"×{x:.2f}" if x < 10 else f"×{x:.1f}"


def calculate(snap, cfg):
    """Recalculate on selection even if no new token_count event has arrived."""
    logged = snap.get("logged", "")
    inferred = explicit_multiplier(logged) or cfg.bindings.get(key(logged), 0)
    n = cfg.multiplier or inferred
    manual = bool(cfg.multiplier)
    # Only infer a Plus equivalent from a known or explicitly linked multiplier.
    derived = None
    if inferred and snap.get("measured") and not snap.get("early"):
        derived = max(1, round(snap["measured"] / inferred))
    base = cfg.plus or snap.get("plusSample") or derived
    source = "手动基准" if cfg.plus else "本机 Plus 样本" if base else "示例基准"
    if derived and not cfg.plus and not snap.get("plusSample"):
        source = "按日志档位折算"
    measured = snap.get("measured")
    reference = cfg.reference or snap.get("learnedReference")
    sample = False
    if not manual and measured and snap.get('live'):
        week = measured
        origin = ("同档历史暂估" if snap.get("historyOnly") else "历史与本周校准"
                  if snap.get("usedPrior") else "本周暂估" if snap.get("early") else "本周有效样本")
    elif not manual and snap.get("live") and reference and not (n and cfg.plus):
        week = round(reference)
        origin = "等待变化，暂用基准"
    elif n:
        week = max(1, round((base or EXAMPLE) * n))
        sample = not base
        origin = source
    else:
        week = None
        origin = "待校准"
    title = ratio_label(n) if manual else plan_label(logged) if logged else "自动识别"
    badge = "Plus" if n == 1 else ratio_label(n) if n else title if len(title) <= 7 else "自动"
    if not logged and not manual:
        badge = "选套餐"
    shown = snap.get("displayPercent")
    estimate = (
        round(week * shown / 100) if week and shown is not None and snap.get("live") else None
    )
    points = snap.get("points", 0)
    observed = snap.get("observed", 0)
    valid = snap.get("live") and points > 0 and observed > 0 and snap.get("drop", 0) <= 2
    actual = snap.get("projection") if valid else None
    # The real estimate always remains visible, even during plan preview.
    real_ratio = actual / reference if actual and reference else None
    simulated = manual
    comparing = week if simulated else actual
    ratio = comparing / reference if comparing and reference else None
    limited = bool(snap.get("gapCount")) and snap.get("gapPoints", 0) >= 0.1 * points
    low_sample = bool(actual and snap.get("qualityPoints", points) < 10)
    if not snap.get("live"):
        assessment = "等待周读数"
    elif not reference:
        assessment = "待设基准"
    elif not actual:
        assessment = "等待有效样本"
    else:
        assessment = indication(real_ratio)
    if simulated:
        origin_ratio = "示例换算" if sample else "档位换算"
    else:
        origin_ratio = "本周暂估" if low_sample else "本周实测折算"
    return dict(
        snap,
        inferred=inferred,
        selected=cfg.multiplier,
        multiplier=n,
        plan=title,
        badge=badge,
        baseline=base or EXAMPLE,
        baselineSource=source,
        source=origin,
        example=sample,
        week=week,
        estimate=estimate,
        estimateUpper=(round(week * snap["percent"] / 100)
                       if estimate is not None and snap.get("interval") else None),
        grossRatio=(observed * 100 / points / reference if valid and reference else None),
        manual=manual,
        referenceWeek=round(reference) if reference else None,
        referenceManual=bool(cfg.reference),
        referenceProjection=comparing,
        ratio=ratio,
        ratioSource=origin_ratio,
        ratioEarly=sample if simulated else low_sample,
        observedRatio=real_ratio,
        observedEarly=low_sample,
        observedLabel=assessment,
        ratioSimulated=simulated,
        gapWarning=limited,
    )


def turn_summary(ended, tokens, data, weekly=None):
    week = data.get("week")
    equivalent = tokens
    info = weekly or {}
    weights = data.get("mixWeights") or (1.,1.,1.)
    cached, output = info.get("cached"), info.get("output")
    if (not data.get("manual") and not data.get("example") and
            type(cached) is int and type(output) is int and 0 <= cached <= tokens-output <= tokens):
        equivalent = dot((cached, tokens-cached-output, output), weights)
    return dict(
        time=ended,
        tokens=tokens,
        week=week,
        plan=data.get("badge", "自动"),
        example=bool(data.get("example")),
        weekly=weekly or {"state": "missing", "count": 0},
        tokenShare=round(tokens * 100 / week, 8) if week else None,
        estimatedPoints=round(equivalent * 100 / week, 8) if week else None,
        mixAdjusted=abs(equivalent-tokens)>.001,
    )
