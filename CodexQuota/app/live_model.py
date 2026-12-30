"""Read only model metadata from the most recently active interactive Codex turn."""

import datetime as dt
import heapq
import json
import os
import re
from pathlib import Path
from turn_usage import _interactive


def name(value):
    return (
        value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,96}", value) else ""
    )


def event(state, line):
    if not any(
        k in line[:200] for k in (b'"turn_context"', b'"token_usage_record"', b'"event_msg"')
    ):
        return
    if b'"event_msg"' in line[:150] and not any(
        k in line[:220]
        for k in (b'"task_started"', b'"task_complete"', b'"turn_aborted"', b'"model_reroute"')
    ):
        return
    try:
        row = json.loads(line)
        stamp = dt.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp()
        a = row["payload"]
        kind = a.get("type") if row["type"] == "event_msg" else row["type"]
        tid = a.get("turn_id")
        if kind not in (
            "task_started",
            "task_complete",
            "turn_aborted",
            "turn_context",
            "token_usage_record",
            "model_reroute",
        ):
            return
        if kind in ("task_started", "turn_context"):
            if tid != state.get("id") or kind == "task_started" or not tid:
                state.clear()
                state.update(id=tid, active=True)
            if kind == "task_started":
                attr = a.get("turn_attribution") or {}
                state["skip"] = bool(
                    attr.get("parent_turn_id")
                    or attr.get("turn_trigger") not in (None, "composer", "user", "user_message")
                )
            else:
                state["requested"] = name(a.get("model"))
        elif tid and state.get("id") and tid != state["id"]:
            return
        elif not tid and kind == "token_usage_record" and state.get("id"):
            return
        elif kind == "token_usage_record":
            model = name(a.get("model"))
            if model and model != "codex-auto-review":
                state["reported"] = model
                state.setdefault("id", tid)
            else:
                return
        elif kind == "model_reroute":
            state["route"] = name(a.get("to_model") or a.get("to"))
        else:
            state["active"] = False
        state["timestamp"] = stamp
    except (KeyError, TypeError, AttributeError, ValueError, OSError, OverflowError):
        pass


class ModelTracker:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.cache = {}

    def poll(self):
        def files(folder):
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                yield from files(entry.path)
                            elif entry.name.endswith(".jsonl") and entry.is_file(
                                follow_symlinks=False
                            ):
                                stat = entry.stat()
                                yield stat.st_mtime_ns, entry.path, stat.st_size
                        except OSError:
                            continue
            except OSError:
                return

        fresh = {}
        for mtime, p, size in heapq.nlargest(24, files(self.folder)):
            try:
                when, pos, state = self.cache.get(p, (None, 0, {}))
                if mtime == when and size == pos:
                    fresh[p] = (when, pos, state)
                    continue
                if state is None and size >= pos:
                    fresh[p] = (mtime, size, None)
                    continue
                with open(p, "rb") as f:
                    if not pos or size <= pos or state is None:
                        interactive = _interactive(f)
                        if interactive is None:
                            continue
                        if not interactive:
                            fresh[p] = (mtime, size, None)
                            continue
                        state = {}
                        pos = max(0, size - 4 * 1024 * 1024)
                        f.seek(pos)
                        if pos:
                            f.readline()
                    else:
                        f.seek(pos)
                    while f.tell() < size:
                        start = f.tell()
                        line = f.readline()
                        if not line.endswith(b"\n"):
                            f.seek(start)
                            break
                        event(state, line)
                    fresh[p] = (mtime, f.tell(), state)
            except (OSError, ValueError, AttributeError):
                continue
        self.cache = fresh
        items = [
            s
            for _, _, s in fresh.values()
            if s
            and not s.get("skip")
            and s.get("requested") != "codex-auto-review"
            and (s.get("requested") or s.get("reported"))
        ]
        current = max(items, key=lambda s: s.get("timestamp", 0), default={})
        return {
            k: current.get(k) for k in ("requested", "reported", "route", "timestamp", "active")
        }
