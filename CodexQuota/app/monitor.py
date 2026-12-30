import datetime as dt
import json
import hashlib
import os
import sqlite3
from pathlib import Path

base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CodexQuotaWidget"
base.mkdir(parents=True, exist_ok=True)
os.chdir(base)
root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))


def db():
    c = sqlite3.connect(base / "usage.db", timeout=45)
    c.executescript("""pragma journal_mode=wal;
 create table if not exists files(name primary key,pos,last,model);
 create table if not exists usage(t real,session text, model text,inp integer,cache integer,out integer,reason integer,unique(t,inp,cache,out));
 create table if not exists limits(t real,plan text,reset integer,pct real,unique(t,reset,pct));
 create table if not exists config(start real);
 create table if not exists audit_pos(name text primary key,pos integer);
 create table if not exists usage_match(event blob primary key,item integer unique,single integer);
 create index if not exists usage_match_key on usage(session,inp,cache,out,reason,t);
 create index if not exists usage_time on usage(t);
 create index if not exists limits_by_time on limits(t);
 insert into config select strftime('%s','now') where not exists(select 1 from config);
 """)
    return c


KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")


def ingest_delta(c, name, stamp, model, delta):
    # The paired cumulative event can arrive many minutes later, after a tool returns.
    # A previous pass may already have saved its direct record at EOF.
    mate = c.execute(
        """SELECT a.event FROM usage u JOIN usage_match a ON a.item=u.rowid
           WHERE u.session=? AND u.inp=? AND u.cache=? AND u.out=? AND u.reason=?
           AND a.single=1 AND u.t<=? ORDER BY abs(u.t-?) LIMIT 1""",
        (name,*delta,stamp+1,stamp),
    ).fetchone()
    if mate:
        c.execute("UPDATE usage_match SET single=0 WHERE event=?",mate)
    else:
        c.execute("INSERT OR IGNORE INTO usage VALUES(?,?,?,?,?,?,?)",(stamp,name,model,*delta))


def reconcile(c, name, rows):
    # Count one response once. The regular cumulative event is sometimes
    # absent or unchanged on a context compaction. Keep those extra records.
    for event, stamp, model, delta in rows:
        if c.execute("SELECT 1 FROM usage_match WHERE event=?",(event,)).fetchone():
            continue
        item = c.execute(
            """SELECT u.rowid FROM usage u LEFT JOIN usage_match a ON a.item=u.rowid
               WHERE u.session=? AND u.inp=? AND u.cache=? AND u.out=? AND u.reason=?
               AND u.t>=? AND a.item IS NULL ORDER BY abs(u.t-?) LIMIT 1""",
            (name,*delta,stamp-1,stamp),
        ).fetchone()
        if not item:
            cur=c.execute("INSERT OR IGNORE INTO usage VALUES(?,?,?,?,?,?,?)",(stamp,name,model,*delta))
            if cur.rowcount != 1:
                continue
        c.execute("INSERT OR IGNORE INTO usage_match VALUES(?,?,?)",
                  (event, item[0] if item else cur.lastrowid, int(not item)))


def scan():
    c = db()
    for folder in ["sessions", "archived_sessions"]:
        for f in (root / folder).rglob("*.jsonl"):
            try:
                name = f.stem[-36:]
                with c:
                    pos, last, model = c.execute(
                        "select pos,last,model from files where name=?", (name,)
                    ).fetchone() or (0, "[]", "未知")
                    size = f.stat().st_size
                    audit = (c.execute("select pos from audit_pos where name=?", (name,)).fetchone() or (0,))[0]
                    if size == pos == audit:
                        continue
                    if size < pos:
                        pos, last, model = 0, "[]", "未知"
                    if size < audit:
                        audit = 0
                    prev = json.loads(last)
                    resume = pos
                    pos = min(audit, resume)
                    direct = []
                    with f.open("rb") as h:
                        h.seek(pos)
                        while pos < size:
                            l = h.readline()
                            if not l.endswith(b"\n"):
                                break
                            pos = h.tell()
                            is_record = b'"token_usage_record"' in l[:160]
                            if not is_record and (pos <= resume or (
                                b'"token_count"' not in l[:160] and b'"turn_context"' not in l[:100])):
                                continue
                            try:
                                e = json.loads(l)
                                p = e["payload"]
                                if e["type"] == "token_usage_record":
                                    if pos <= audit:
                                        continue
                                    use = p["usage"]
                                    values = tuple(use.get(k, 0) or 0 for k in KEYS)
                                    if not all(type(n) is int and 0 <= n < 2**60 for n in values):
                                        continue
                                    if not values[0] and not values[2]:
                                        continue
                                    ts = dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
                                    marker = p.get("response_id") or f"{name}:{e.get('ordinal')}:{ts}:{values}"
                                    event = hashlib.sha256(str(marker).encode()).digest()
                                    direct.append((event, ts, p.get("model") or model, values))
                                    continue
                                if pos <= resume:
                                    continue
                                if e["type"] == "turn_context":
                                    model = p.get("model") or model
                                    continue
                                if p.get("type") != "token_count":
                                    continue
                                t = dt.datetime.fromisoformat(
                                    e["timestamp"].replace("Z", "+00:00")
                                ).timestamp()
                                r = p.get("rate_limits") or {}
                                if (r.get("limit_id") or "codex") == "codex":
                                    for k in ("primary", "secondary"):
                                        w = r.get(k) or {}
                                        if (
                                            w.get("window_minutes") == 10080
                                            and type(w.get("resets_at")) in (int, float)
                                            and 0 < w["resets_at"] < 32_503_680_000
                                            and type(w.get("used_percent")) in (int, float)
                                            and 0 <= w["used_percent"] <= 100
                                        ):
                                            c.execute(
                                                "insert or ignore into limits values(?,?,?,?)",
                                                (
                                                    t,
                                                    r.get("plan_type") or "未知",
                                                    w["resets_at"],
                                                    w["used_percent"],
                                                ),
                                            )
                                info = p.get("info") or {}
                                u = info.get("total_token_usage")
                                if not u:
                                    continue
                                keys = KEYS
                                v = [u.get(k, 0) or 0 for k in keys]
                                if v == prev:
                                    continue
                                delta = (
                                    [a - b for a, b in zip(v, prev)]
                                    if prev and all(a >= b for a, b in zip(v, prev))
                                    else [
                                        (info.get("last_token_usage") or u).get(k, 0) or 0
                                        for k in keys
                                    ]
                                )
                                prev = v
                                if sum(delta) > 0:
                                    ingest_delta(c, name, t, model, delta)
                            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                                continue
                    reconcile(c, name, direct)
                    c.execute("insert or replace into audit_pos values(?,?)", (name,pos))
                    c.execute(
                        "insert or replace into files values(?,?,?,?)",
                        (name, pos, json.dumps(prev), model),
                    )
            except (PermissionError, FileNotFoundError):
                continue
    c.close()


if __name__ == "__main__":
    scan()
