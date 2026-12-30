"""Use complete one-point intervals to estimate weekly capacity and equivalent spend."""
from functools import lru_cache
from statistics import median
from report import totals


def intervals(c, start, end, plan):
    # The first edge after each gap establishes a boundary, never a full observation.
    # A briefly stale lower reading cannot create a second copy of an existing edge.
    samples = []
    anchor, peak, last = None, None, None
    for stamp, pct in c.execute(
        "SELECT t,pct FROM limits WHERE t BETWEEN ? AND ? AND plan=? ORDER BY t,rowid",
        (start, end, plan),
    ):
        if last is None or stamp-last >= 300 or pct-peak > 1 or peak-pct > 2:
            peak, anchor = pct, None
        elif pct > peak:
            if anchor is not None and pct-peak == 1:
                total, noncached, cached, out, _, _ = totals(c, anchor, stamp)
                if total > 0 and noncached >= out >= 0 and cached >= 0:
                    samples.append((cached, noncached-out, out))
            peak, anchor = pct, stamp
        last = stamp
    return tuple(samples)


def dot(row, weights):
    return sum(x*y for x,y in zip(row, weights))


@lru_cache(maxsize=24)
def onefit(rows):
    # Normalize to same scale for a nonnegative regression. Seed with raw token shares.
    # Fit one unit per observed tick. Huber weights limit individual outliers.
    # Ridge regularization keeps weakly identified inputs near equal token cost.
    if len(rows) < 24:
        return None
    scale = [median(col) for col in zip(*rows)]
    if min(scale)<=0: return None
    X = [tuple(n/s for n,s in zip(row,scale)) for row in rows]
    ref = [v/sum(scale) for v in scale]
    b = ref.copy()
    for _ in range(8):
        residual=[sum(k*v for k,v in zip(b,x))-1 for x in X]
        weights=[.15 / max(.15,abs(r)) for r in residual]
        A=[[sum(w*x[i]*x[j] for w,x in zip(weights,X)) for j in range(3)] for i in range(3)]
        rhs=[sum(w*x[i] for w,x in zip(weights,X)) for i in range(3)]
        for i in range(3):
            A[i][i]+=1
            rhs[i]+=ref[i]
        for step in range(20):
            for i in range(3):
                v=rhs[i]-sum(A[i][j]*b[j] for j in range(3) if j!=i)
                b[i]=max(0,v/A[i][i])
    costs=[v/s for v,s in zip(b,scale)]
    if costs[0]<=0: return None
    return (costs[0],max(costs[0],costs[1]),max(costs[0],costs[2]))


def mix_weights(groups):
    # Take medians across prior periods so a long session cannot dominate the fit.
    fits = [s for g in groups if (s := onefit(g))]
    if len(fits)<2:
        return (1.,1.,1.)
    slopes=tuple(median(col) for col in zip(*fits))
    typical=median(dot(row,slopes)/sum(row) for g in groups if onefit(g) for row in g)
    return tuple(v/typical for v in slopes)


def center(values):
    data=sorted(values)
    cut=len(data)//5
    return sum(data[cut:len(data)-cut])/(len(data)-2*cut)


def capacity(rows, history, weights):
    """Estimate gross tokens. Normalize the mix adjustment to the same weekly budget."""
    recent=rows[-24:]
    if not recent:
        return history,weights
    # Phase out the historical prior over ten complete one-point intervals.
    blend=min(1.,len(recent)/10) if history else 1.
    prior=(history or 0)*(1-blend)
    raw=prior+blend*100*center([sum(v) for v in recent])
    scaled=prior+blend*100*center([dot(v,weights) for v in recent])
    return max(1,round(raw)),tuple(w*raw/scaled for w in weights)


def remaining(c, start, asof, used, week, live, weights=(1.,1.,1.)):
    if not live:
        return None, False
    raw = max(0.0, min(100.0, 100.0 - used))
    if raw == 0 or not week or week <= 0 or not raw.is_integer():
        return raw, False
    boundary = asof
    rows = c.execute(
        """SELECT t,pct FROM limits
                        WHERE t BETWEEN ? AND ? AND plan!='?' ORDER BY t DESC""",
        (start, asof),
    )
    for when, pct in rows:
        if pct != used:
            break
        boundary = when
    _, noncached, cached, out, _, _ = totals(c, boundary, asof)
    spent = dot((cached, noncached-out, out),weights)
    fraction = min(0.999, max(0.0, 100.0 * spent / week))
    return round(raw - fraction, 3), True


def remaining_label(value, estimated):
    if value is None:
        return "—"
    return ("≈" if estimated else "") + f"{value:.3f}%"
