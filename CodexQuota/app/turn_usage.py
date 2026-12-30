"""Read completed interactive turns from the local Codex logs. No chat text is saved."""

import datetime as dt
import json
import os
import time
from collections import deque
from pathlib import Path

CHUNK = 128 * 1024


def percent_text(tokens, week):
    """Percentage of an entire estimated week, independent of remaining balance."""
    if not week or week <= 0:
        return "待校准"
    pct = 100 * tokens / week
    if 0 < pct < 0.0001:
        return "<0.0001%"
    digits = 2 if pct >= 1 else 3 if pct >= 0.01 else 4
    return f"{pct:.{digits}f}%"


def _backwards(stream, end):
    """Reverse lines before the completion. Keep only short accounting records."""
    tail = b""
    while end:
        n = min(end, CHUNK)
        end -= n
        stream.seek(end)
        lines = stream.read(n).split(b"\n")
        if tail is not None and len(lines[-1]) + len(tail) <= CHUNK:
            lines[-1] += tail
        else:
            lines[-1] = None
        tail = lines[0]
        for i in range(len(lines) - 1, -1 if end == 0 else 0, -1):
            line = lines[i]
            if line and b'"token_usage_record"' in line[:160]:
                try:
                    value = json.loads(line)
                    if value.get("type") == "token_usage_record":
                        yield dict(value["payload"], type="token_usage_record")
                except (ValueError, KeyError, TypeError):
                    pass
                continue
            if not line or b'"event_msg"' not in line[:128]:
                continue
            if not any(
                s in line[:180]
                for s in (
                    b'"token_count"',
                    b'"task_started"',
                    b'"turn_aborted"',
                    b'"task_complete"',
                )
            ):
                continue
            try:
                obj = json.loads(line)
                if obj.get("type") == "event_msg":
                    yield obj["payload"]
            except (ValueError, KeyError):
                continue


def _usage(row):
    # Same accounting as the weekly monitor. Cached input and reasoning are subsets.
    if not row:
        return None
    return (
        (row.get("input_tokens") or 0) + (row.get("output_tokens") or 0)
        or row.get("total_tokens")
        or 0
    )


def weekly_sample(event):
    limits = event.get("rate_limits") or {}
    if not isinstance(limits, dict) or (limits.get("limit_id") or "codex") != "codex":
        return None
    for kind in ("primary", "secondary"):
        w = limits.get(kind)
        if not isinstance(w, dict) or w.get("window_minutes") != 10080:
            continue
        used, reset = w.get("used_percent"), w.get("resets_at")
        if (type(used) in (float, int) and 0 <= used <= 100 and
                type(reset) in (float, int) and 0 < reset < 32_503_680_000):
            return used, reset, limits.get("plan_type")
    return None


def weekly_change(samples):
    """Observed account readings inside one turn. Never attribute them to that turn."""
    if not samples:
        return {"state": "missing", "count": 0}
    first, reset, plan = samples[0]
    last = samples[-1][0]
    known = {p for _, _, p in samples if isinstance(p, str) and p}
    if len(known) > 1 or any(abs(r - reset) > 300 for _,r,_ in samples):
        state = "reset"
    elif len(samples) == 1:
        state = "single"
    elif any(a[0] > b[0] for a, b in zip(samples, samples[1:])):
        state = "corrected"
    else:
        state = "same" if first == last else "changed"
    return dict(state=state, count=len(samples), start=first, end=last)


def weekly_labels(turn):
    w = turn.get("weekly") or {}
    state = w.get("state")
    if state == "reset":
        return "周期切换", "分开统计"
    if state == "corrected":
        return "读数回调", "不作差"
    if state == "single":
        return f"{w['end']:g}%", "仅一次读数"
    if state in ("same", "changed"):
        a, b = w["start"], w["end"]
        return f"{a:g}% → {b:g}%", ("读数未变" if a == b else f"+{b-a:.4g} 个百分点")
    return "暂无周读数", "仅计 Token"


def estimate_label(turn):
    points = turn.get("estimatedPoints")
    if points is None:
        return "待校准"
    return "≈" + percent_text(points, 100)


def last_label(turn):
    return estimate_label(turn) if turn else ""


def turn_tokens(stream, end, turn_id, details=None):
    """Accumulate changes, including multiple tool calls, even when started mid-turn."""
    points = []
    direct = 0
    samples = []
    direct_cache = 0
    direct_output = 0
    responses = set()
    started = False
    previous = None
    for e in _backwards(stream, end):
        kind = e.get("type")
        if kind == "token_usage_record" and not started:
            if e.get("turn_id") and e["turn_id"] != turn_id:
                continue
            rid = e.get("response_id")
            if rid and rid in responses:
                continue
            if rid:
                responses.add(rid)
            direct += _usage(e.get("usage")) or 0
            direct_cache += (e.get("usage") or {}).get("cached_input_tokens") or 0
            direct_output += (e.get("usage") or {}).get("output_tokens") or 0
        elif kind == "token_count":
            if not started:
                reading = weekly_sample(e)
                if reading is not None:
                    samples.append(reading)
            info = e.get("info") or {}
            value = _usage(info.get("total_token_usage"))
            if value is None:
                continue
            if started:
                previous = value
                break
            points.append((value, _usage(info.get("last_token_usage"))))
        elif kind == "task_started":
            if started:
                break
            attrs = e.get("turn_attribution") or {}
            if (
                e.get("turn_id") != turn_id
                or attrs.get("parent_turn_id")
                or attrs.get("turn_trigger") not in (None, "composer", "user", "user_message")
            ):
                return 0
            started = True
        elif kind in ("turn_aborted", "task_complete") and not started:
            return 0
    if not started:
        return 0
    total = 0
    for current, last in reversed(points):
        if previous is None or current < previous:
            total += last or current
        else:
            total += current - previous
        previous = current
    if details is not None:
        details.update(weekly_change(samples[::-1]))
        if direct and direct >= total and 0 <= direct_cache <= direct:
            details["cached"] = direct_cache
            details["output"] = direct_output
    return max(direct, total)


def _interactive(stream):
    stream.seek(0)
    head = stream.readline(1024 * 1024)
    if not head.endswith(b"\n"):
        return None
    meta = json.loads(head)
    source = meta.get("payload", {}).get("source")
    return meta.get("type") == "session_meta" and source in (
        "vscode",
        "cli",
        "desktop",
        "codex_desktop",
        "chatgpt",
        "app_server",
    )


def _files(folder):
    # On Windows the directory listing already carries file sizes. Avoid a fresh
    # stat call per historical conversation on every refresh.
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        yield from _files(entry.path)
                    elif entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False):
                        yield entry.path, entry.stat().st_size
                except OSError:
                    continue
    except OSError:
        return


class TurnWatcher:
    """Track offsets separately from the weekly database; never replay old toasts."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.started = time.time()
        self.seen = deque(maxlen=512)
        self.offsets = dict(_files(self.directory))
        self.ignored = set()

    def poll(self):
        turns = []
        for path, size in _files(self.directory):
            if path in self.ignored:
                continue
            try:
                offset = self.offsets.get(path, 0)
                if size == offset:
                    continue
                if size < offset:
                    offset = 0
                with open(path, "rb") as stream:
                    interactive = _interactive(stream)
                    if interactive is None:
                        continue
                    if not interactive:
                        self.ignored.add(path)
                        continue
                    stream.seek(offset)
                    while offset < size:
                        start = offset
                        line = stream.readline()
                        if not line.endswith(b"\n"):
                            break
                        offset = stream.tell()
                        if b'"task_complete"' not in line[:180]:
                            continue
                        try:
                            obj = json.loads(line)
                            event = obj["payload"]
                            if (
                                obj.get("type") != "event_msg"
                                or event.get("type") != "task_complete"
                            ):
                                continue
                            tid = event["turn_id"]
                            if not tid or tid in self.seen:
                                continue
                            ended = dt.datetime.fromisoformat(
                                obj["timestamp"].replace("Z", "+00:00")
                            ).timestamp()
                            if ended < self.started - 1:
                                continue
                            details = {}
                            tokens = turn_tokens(stream, start, tid, details)
                            if tokens:
                                self.seen.append(tid)
                                turns.append((ended, tokens, details))
                        except (ValueError, KeyError, TypeError):
                            continue
                        finally:
                            stream.seek(offset)
                    self.offsets[path] = offset
            except (OSError, ValueError):
                continue
        return sorted(turns, key=lambda entry: entry[0])


def recover_weekly(folder, ended, tokens):
    """Read a legacy last-turn entry only on a timestamp and token match, without a toast."""
    watcher = TurnWatcher(folder)
    watcher.started = ended
    for path, size in list(watcher.offsets.items()):
        try:
            if os.stat(path).st_mtime >= ended - 1:
                watcher.offsets[path] = max(0, size - 8 * 1024 * 1024)
        except OSError:
            pass
    for stamp, amount, details in watcher.poll():
        if abs(stamp - ended) < .001 and amount == tokens:
            return details
    return weekly_change([])
