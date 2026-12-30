import datetime as dt


def stamp(t):
    return dt.datetime.fromtimestamp(t).strftime("%m-%d %H:%M")


def totals(c, t, u):
    return tuple(
        x or 0
        for x in c.execute(
            "select sum(inp+out),sum(inp-cache+out),sum(cache),sum(out),sum(reason),count(distinct session) from usage where t>? and t<=?",
            (t, u),
        ).fetchone()
    )


def windows(c):
    rows = []
    for t, plan, r, p in c.execute("select * from limits where plan!='?' order by t"):
        if not rows or plan != rows[-1][1] or abs(r - rows[-1][2]) > 300:
            rows.append([t, plan, r, p, t, p, 0])
        a = rows[-1]
        a[6] = max(a[6], a[5] - p)
        a[4:6] = [t, p]
    return rows
