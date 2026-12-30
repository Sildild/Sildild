"""Local, independent Codex quota widget. Only observes window geometry."""

from pathlib import Path

LAUNCHER = Path(__file__).resolve().with_name("start.pyw")
import ctypes as C
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from collections import deque
from ctypes import wintypes as wt
from functools import lru_cache

import win32api as api
import win32con as wc
import win32gui as gui
import win32process as process
from live_model import ModelTracker
import probe
from monitor import base, db, root, scan
from PIL import Image, ImageDraw, ImageFont, ImageTk
from plan_ui import menu_plans
from plans import (
    comparison_label,
    calculate,
    load_config,
    plan_label,
    snapshot,
    turn_summary,
    units,
)
from report import stamp
from turn_usage import TurnWatcher, percent_text, weekly_labels, last_label, recover_weekly, estimate_label
from plans import percent_label, amount_range

user = C.windll.user32
kernel = C.windll.kernel32
try:
    user.SetProcessDpiAwarenessContext(C.c_void_p(-4))
except Exception:
    pass
cfgfile = base / "float-settings.json"
status = base / "float-status.json"


def log_error(*args):
    (base / "float-error.log").write_text(
        time.strftime("%c")
        + "\n"
        + ("".join(traceback.format_exception(*args)) if args else traceback.format_exc()),
        encoding="utf8",
    )


def sample(update=True):
    if update:
        scan()
    c = db()
    try:
        return snapshot(c, time.time())
    finally:
        c.close()


@lru_cache(None)
def font(sz, b):
    folder = os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts")
    for fn in (
        ("msyhbd.ttc" if b else "msyh.ttc"),
        "msyh.ttc",
        "simsun.ttc",
        "msjh.ttc",
        "segoeui.ttf",
    ):
        try:
            return ImageFont.truetype(os.path.join(folder, fn), sz * 3)
        except OSError:
            pass
    return ImageFont.load_default()


WIDGET_WIDTH = 248
CLOSE_BOX = (219, 8, 240, 30)
MINIMIZE_BOX = (192, 8, 213, 30)


def action_at(x, y, mini):
    for action, (left, top, right, bottom) in (("exit", CLOSE_BOX), ("minimize", MINIMIZE_BOX)):
        if action == "minimize" and mini:
            continue
        if left - 2 <= x <= right + 2 and top - 2 <= y <= bottom + 2:
            return action
    if not mini and 182 <= x <= 234 and 163 <= y <= 185:
        return "detect"
    in_badge = (166 <= x <= 213 and 8 <= y <= 30) if mini else (187 <= x <= 234 and 54 <= y <= 74)
    if in_badge:
        return "plan"
    return "expand" if mini else None


def render(data, mini, scale):
    w, h = WIDGET_WIDTH, 39 if mini else 240
    img = Image.new("RGB", (w * 3, h * 3), "#F9FBFC")
    g = ImageDraw.Draw(img)
    navy = "#162F43"
    muted = "#526679"
    rem = data.get("displayPercent", data.get("percent"))
    pc = percent_label(data)

    def fit(text, maximum, width):
        return next(
            (
                size
                for size in range(maximum, 8, -1)
                if font(size, True).getlength(text) <= width * 3
            ),
            9,
        )

    accent = "#08776C" if rem == None or rem > 20 else "#AD531D"

    def label(x, y, s, sz=12, col=navy, b=False, anchor="lm"):
        g.text((x * 3, y * 3), s, font=font(sz, b), fill=col, anchor=anchor)

    def line(x1, y1, x2, y2, col=muted):
        g.line((3 * x1, 3 * y1, 3 * x2, 3 * y2), fill=col, width=4)

    def box(x, y, X, Y, r, color):
        g.rounded_rectangle(tuple(int(v * 3) for v in (x, y, X, Y)), radius=r * 3, fill=color)

    g.rounded_rectangle((0, 0, w * 3 - 1, h * 3 - 1), radius=39, width=3, outline="#C4D4DB")

    def badge(x, y):
        demo = data.get("example")
        col = "#955100" if demo else "#006958"
        box(x, y - 10, x + 47, y + 10, 7, "#FFF0D5" if demo else "#DBF3EB")
        title = data.get("badge", "自动")
        label(x + 23.5, y, title, fit(title, 11, 42), col, True, "mm")

    def comparison(x, y, width):
        title = comparison_label(data)
        early = data.get("ratioEarly")
        box(x, y - 9, x + width, y + 9, 6, "#FFF0D5" if early else "#E4EDFC")
        label(
            x + width / 2,
            y,
            title,
            fit(title, 11, width - 2),
            "#975006" if early else "#285995",
            True,
            "mm",
        )

    if mini:
        comparison(3, 19, 40)
        label(45, 18, pc, fit(pc, 15, 65), accent, True)
        amt = units(data.get("estimate")).replace(" ", "") if rem is not None else "待更新"
        if data.get("estimateUpper") is not None:
            amt = "≈" + units(round((data["estimate"] + data["estimateUpper"]) / 2)).replace(" ", "")
        label(162, 19, amt, fit(amt, 11, 44), navy, True, "rm")
        badge(166, 19)
    else:
        label(14, 19, "Codex · 周余量", 11, navy, True)
        label(183, 19, pc, fit(pc, 18, 85), accent, True, "rm")
        box(*MINIMIZE_BOX, 7, "#E9EFF2")
        line(197, 19, 208, 19)
        box(14, 39, 234, 45, 3, "#DCE6EB")
        if rem:
            box(14, 39, 14 + max(3, 220 * rem / 100), 45, 3, accent)
        label(
            14,
            64,
            ("示例" if data.get("example") else "预估") + ("剩余" if rem is not None else "整周"),
            12,
            muted,
        )
        val = data.get("estimate") if rem is not None else data.get("week")
        amount = units(val).replace(" ", "") + (" Token" if val is not None else "")
        if data.get("estimateUpper") is not None:
            amount = amount_range(data)
        sz = next((x for x in (12, 11, 10, 9) if font(x, True).getlength(amount) <= 255), 9)
        label(180, 63, amount, sz, navy, True, "rm")
        badge(187, 64)
        line(14, 81, 234, 81, "#E2E9ED")
        left = (
            "重置 " + stamp(data["reset"])
            if data.get("live")
            else (
                "等待新周期"
                if data.get("reset")
                else "等待周额度日志"
                if data.get("waiting")
                else "同步中"
            )
        )
        label(14, 99, left, 11, muted)
        comparison(121, 99, 46)
        hint = (
            "示例"
            if data.get("example")
            else "手动"
            if data.get("manual")
            else "暂估"
            if data.get("ratioEarly")
            else "自动"
        )
        right = (
            time.strftime("%H:%M", time.localtime(data["asof"])) + " " + hint
            if data.get("live")
            else "点套餐切换"
        )
        label(
            234,
            99,
            "同步失败" if data.get("failed") else right,
            10,
            "#975006" if data.get("example") else muted,
            False,
            "rm",
        )
    if not mini:
        line(14, 115, 234, 115, "#E2E9ED")

        def row(y, caption, value, color=navy):
            label(14, y, caption, 10, muted)
            while len(value) > 2 and font(10, True).getlength(value) > 465:
                value = value[:-2] + "…"
            label(234, y, value, fit(value, 11, 156), color, True, "rm")

        requested = data.get("requested")
        reported = data.get("reported")
        row(130, "会话选择", data.get("uiModel") or "等待桌面会话")
        row(151, "最近用量日志", reported or requested or "未报告", "#08776C")
        label(14, 174, "路由", 10, muted)
        value = data.get("checkState", "未检测")
        while len(value) > 2 and font(10, True).getlength(value) > 330:
            value = value[:-2] + "…"
        label(
            173,
            174,
            value,
            fit(value, 11, 110),
            "#08776C" if value == "一小时内检测过" else muted,
            True,
            "rm",
        )
        busy = data.get("probeBusy")
        enabled = bool(data.get("uiModel") and not busy)
        box(182, 163, 234, 185, 7, "#1964CA" if enabled else "#E2EAF4")
        label(208, 174, "检测中" if busy else "检测", 11, "white" if enabled else muted, True, "mm")
        row(198, "会话指纹", data.get("probeLabel") or "未检测", "#315B99")
        line(14, 211, 234, 211, "#E2E9ED")
        if data.get("manual"):
            live_ratio = comparison_label({"ratio": data.get("observedRatio")})
            source = f"本机 {live_ratio} · {data.get('points', 0):g}%"
        elif data.get("live"):
            tokens = units(data.get("observed", 0)).replace(" ", "")
            source = f"本机 {tokens} · {data.get('points', 0):g}%"
        else:
            source = "本机用量"
        state = data.get("observedLabel") or "等待周读数"
        if data.get("gapWarning") and data.get("observedRatio") is not None:
            state += " · 跳读"
        elif data.get("observedEarly") and data.get("observedRatio") is not None:
            state += " · 暂估"
        label(14, 225, source, fit(source, 10, 123), muted)
        caution = data.get("observedEarly") or data.get("observedRatio") is None
        label(234, 225, state, fit(state, 10, 92), "#975006" if caution else "#08776C", True, "rm")
    box(*CLOSE_BOX, 7, "#FBE8E6")
    line(225, 14.5, 234, 23.5, "#AA403C")
    line(234, 14.5, 225, 23.5, "#AA403C")
    return img.resize((round(w * scale), round(h * scale)), Image.Resampling.LANCZOS)


def position(work, rect, w, h, gap):
    l, t, r, b = work
    if rect:
        x0, y0, x1, y1 = rect
        x = (
            x1 + gap
            if x1 + gap + w <= r
            else x0 - gap - w
            if x0 - gap - w >= l
            else min(x1, r) - gap - w
        )
        y = max(t, y0) + gap * 6
    else:
        x, y = r - w - gap, t + gap * 6
    return max(l, min(x, r - w)), max(t, min(y, b - h))


kernel.OpenProcess.restype = wt.HANDLE
kernel.QueryFullProcessImageNameW.argtypes = (wt.HANDLE, wt.DWORD, wt.LPWSTR, C.POINTER(wt.DWORD))
kernel.CloseHandle.argtypes = (wt.HANDLE,)


def is_host(pid):
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        buf = C.create_unicode_buffer(1024)
        length = wt.DWORD(1024)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buf, C.byref(length)):
            return False
        return os.path.basename(buf.value).lower() in ("chatgpt.exe", "codex.exe")
    finally:
        kernel.CloseHandle(handle)


def host():
    candidates = []
    front = gui.GetForegroundWindow()

    def each(hwnd, _):
        try:
            if not gui.IsWindowVisible(hwnd) or gui.GetWindow(hwnd, wc.GW_OWNER):
                return
            l, t, r, b = gui.GetWindowRect(hwnd)
            if (r - l < 310 or b - t < 210) and not gui.IsIconic(hwnd):
                return
            if is_host(process.GetWindowThreadProcessId(hwnd)[1]):
                candidates.append((hwnd == front, not gui.IsIconic(hwnd), (r - l) * (b - t), hwnd))
        except Exception:
            pass

    gui.EnumWindows(each, None)
    return max(candidates)[-1] if candidates else None


def workarea(pt):
    return api.GetMonitorInfo(api.MonitorFromPoint(pt, 2))["Work"]


TOAST_SECONDS = 6.0


def render_notice(turn, scale):
    w, h = 222, 126
    img = Image.new("RGB", (w * 3, h * 3), "#F9FBFC")
    draw = ImageDraw.Draw(img)

    def label(x, y, text, size, fill, bold=False, anchor="lm"):
        draw.text((x * 3, y * 3), text, fill=fill, font=font(size, bold), anchor=anchor)

    draw.rounded_rectangle((0, 0, w * 3 - 1, h * 3 - 1), radius=39, width=3, outline="#B6D7D2")
    label(14, 19, "本轮预估消耗", 12, "#162F43", True)
    label(
        176, 19, time.strftime("%H:%M:%S", time.localtime(turn["time"])), 10, "#627486", False, "rm"
    )
    for a, b in [(15, 23), (23, 15)]:
        draw.line((193 * 3, a * 3, 201 * 3, b * 3), fill="#526679", width=4)
    reading, note = weekly_labels(turn)
    figure = estimate_label(turn)
    size = next((s for s in (26, 23, 21, 18, 16) if font(s, True).getlength(figure) < 338), 14)
    label(14, 51, figure, size, "#08776C", True)
    label(207, 52, "示例周额" if turn.get("example") else "占周额度", 11, "#425E70", False, "rm")
    draw.line((42, 216, 624, 216), fill="#DEE8EC", width=3)
    text = f"本轮 {turn['tokens']:,} Token"
    label(14, 87, text, 11 if font(11, False).getlength(text) < 402 else 9, "#425E70")
    cached = (turn.get("weekly") or {}).get("cached")
    if cached is not None and turn.get("tokens"):
        label(208, 87, f"缓存 {cached/turn['tokens']:.1%}", 9, "#60798A", False, "rm")
    foot = "账号周已用  " + reading if "%" in reading else reading
    label(14, 108, foot, 10 if len(foot) <= 19 else 9, "#60798A")
    if "→" not in reading or note == "读数未变":
        label(208, 108, note, 9, "#60798A", False, "rm")
    return img.resize((round(w * scale), round(h * scale)), Image.Resampling.LANCZOS)


def notice_position(work, bounds, width, height, gap):
    l, t, r, b = work
    x0, y0, x1, y1 = bounds
    x = x1 - width if x0 + x1 > l + r else x0
    y = y1 + gap if y1 + gap + height <= b else y0 - gap - height
    return max(l, min(x, r - width)), max(t, min(y, b - height))


class Notice:
    """A temporary, non-activating tool window next to the existing widget."""

    def __init__(self, parent):
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title("Codex 本轮消耗")
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        self.panel = tk.Label(w, bd=0, highlightthickness=0, bg="#F9FBFC", cursor="hand2")
        self.panel.pack()
        self.panel.bind("<Button-1>", lambda e: self.hide())
        self.until = 0
        self.hwnd = None
        self.current = None
        self.scale = 0

    def hide(self):
        if self.current is not None:
            self.win.withdraw()
        self.until = 0
        self.current = None

    def show(self, turn, scale, work, bounds):
        self.current = turn
        self.until = time.monotonic() + TOAST_SECONDS
        self._draw(scale)
        self.move(scale, work, bounds, True)

    def _draw(self, scale):
        self.scale = scale
        img = render_notice(self.current, scale)
        self.width, self.height = img.size
        self.photo = ImageTk.PhotoImage(img)
        self.panel.configure(image=self.photo)
        self.win.geometry(f"{self.width}x{self.height}+0+0")
        self.win.update_idletasks()
        self.hwnd = gui.GetParent(self.win.winfo_id()) or self.win.winfo_id()
        style = gui.GetWindowLong(self.hwnd, wc.GWL_EXSTYLE)
        gui.SetWindowLong(self.hwnd, wc.GWL_EXSTYLE, style | wc.WS_EX_TOOLWINDOW | 0x08000000)
        radius = round(26 * scale)
        gui.SetWindowRgn(
            self.hwnd,
            gui.CreateRoundRectRgn(0, 0, self.width + 1, self.height + 1, radius, radius),
            True,
        )

    def move(self, scale, work, bounds, initial=False):
        if not self.current:
            return
        if time.monotonic() >= self.until:
            self.hide()
            return
        if scale != self.scale:
            self._draw(scale)
            initial = True
        x, y = notice_position(work, bounds, self.width, self.height, round(6 * scale))
        if initial:
            self.win.geometry(f"{self.width}x{self.height}{x:+d}{y:+d}")
            self.win.deiconify()
            self.win.update_idletasks()
        if initial or gui.GetWindowRect(self.hwnd)[:2] != (x, y):
            gui.SetWindowPos(
                self.hwnd,
                wc.HWND_TOPMOST,
                x,
                y,
                self.width,
                self.height,
                wc.SWP_NOACTIVATE | wc.SWP_SHOWWINDOW,
            )


class Widget:
    def __init__(self):
        self.win = tk.Tk()
        w = self.win
        w.withdraw()
        w.title("Codex 周额度浮窗")
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.report_callback_exception = log_error
        self.cv = tk.Label(w, bd=0, highlightthickness=0, bg="#F9FBFC", cursor="hand2")
        self.cv.pack()
        self.anchor = None
        self.mini = False
        self.only = False
        self.notify = True
        if cfgfile.exists():
            try:
                cfg = json.loads(cfgfile.read_text("utf8"))
                self.mini = cfg.get("mini", False)
                self.anchor = cfg.get("pos")
                self.only = cfg.get("only", False)
                self.notify = cfg.get("notify", True)
            except Exception:
                pass
        self.cfg = load_config()
        self.measured = {}
        self.data = calculate({}, self.cfg)
        self.check_at = 0
        self.drag = None
        self.result = queue.Queue()
        self.key = None
        self.shown = False
        self.last = 0
        self.target = None
        self.lastStatus = None
        self.scale = max(1, min(2, w.winfo_fpixels("1i") / 96))
        self.cv.bind("<Button-1>", self.begin)
        self.cv.bind("<B1-Motion>", self.move)
        self.cv.bind("<ButtonRelease-1>", self.end_drag)
        self.cv.bind("<Button-3>", self.menu)
        self.cv.bind("<Double-Button-1>", self.details)
        self.popup = False
        self.stopped = threading.Event()
        self.timer = None
        w.protocol("WM_DELETE_WINDOW", self.close)
        self.notice = Notice(w)
        self.pending = deque(maxlen=20)
        self.completed = queue.Queue()
        self.latest = None
        self.watcher = None
        self.model_info = {}
        self.probe_progress = ""
        self.probe_busy = False
        self.fprint = {}
        self.records = probe.load_records()
        self.bridge = probe.Bridge()
        self.active_chat = {}
        self.probe_key = None
        self.progress_until = 0
        threading.Thread(target=self.observe_window, daemon=True).start()
        try:
            prev = json.loads(status.read_text("utf8")).get("lastTurn")
            if isinstance(prev, dict) and all(
                isinstance(prev.get(k), (int, float)) for k in ("time", "tokens")
            ):
                weekly = prev.get("weekly")
                if not isinstance(weekly, dict) or "estimatedPoints" not in prev:
                    recovered = recover_weekly(root / "sessions", prev["time"], prev["tokens"])
                    if not weekly or recovered["state"] != "missing":
                        weekly = recovered
                self.latest = (prev if prev.get("estimatedPoints") is not None
                               else turn_summary(prev["time"], prev["tokens"], self.data, weekly))
        except (OSError, ValueError, AttributeError):
            pass
        threading.Thread(target=self.watch_turns, daemon=True).start()
        threading.Thread(target=self.poll, daemon=True).start()
        self.tick()
        w.mainloop()

    def close(self):
        # The watcher lives entirely inside this process. Exiting stops future alerts.
        if self.stopped.is_set():
            return
        self.stopped.set()
        self.bridge.close()
        self.drag = None
        self.pending.clear()
        if self.timer is not None:
            self.win.after_cancel(self.timer)
            self.timer = None
        self.notice.hide()
        self.win.withdraw()
        self.shown = False
        try:
            info = dict(
                self.lastStatus or {},
                visible=False,
                turnWatcher=False,
                turnVisible=False,
                turnPopup=False,
                lastTurn=self.latest,
            )
            status.write_text(json.dumps(info), encoding="utf8")
        except OSError:
            pass
        finally:
            self.win.destroy()

    def observe_window(self):
        while not self.stopped.is_set():
            h = self.target
            try:
                if (
                    h
                    and gui.IsWindow(h)
                    and is_host(process.GetWindowThreadProcessId(h)[1])
                    and not gui.IsIconic(h)
                ):
                    info = self.bridge("peek", h)
                    self.active_chat = dict(info, hwnd=h, seen=time.monotonic())
                else:
                    self.active_chat = {}
            except Exception:
                self.active_chat = {}
            self.stopped.wait(2)

    def current_chat(self):
        info = self.active_chat
        if info.get("hwnd") != self.target or time.monotonic() - info.get("seen", 0) > 6:
            return {}
        return info

    def fingerprint(self):
        if self.probe_busy:
            return
        active = self.current_chat()
        self.probe_key = active.get("key")
        self.progress_until = time.monotonic() + 6
        if not active or not active.get("model"):
            self.probe_progress = "请打开已有桌面会话"
            return
        h = active["hwnd"]
        if gui.GetForegroundWindow() != h:
            self.probe_progress = "请让目标会话保持前台"
            return
        if user.MessageBoxW(
            h, "检测会在当前 Codex 对话发送一条含三道题的消息，消耗额度并留下记录。"
            "首次需从 modeltool.cn 下载参考库。\n\n确认继续吗？",
            "可选的会话指纹检测", 0x00000121
        ) != 1:
            return
        if gui.GetForegroundWindow() != h or self.current_chat().get("key") != self.probe_key:
            self.probe_progress = "会话已切换，请重新检测"
            return
        self.probe_busy = True
        self.probe_progress = "核对当前会话"

        def work():
            try:
                record = probe.run(
                    self.bridge,
                    h,
                    active,
                    lambda msg: setattr(self, "probe_progress", msg),
                    self.stopped,
                )
                self.records = {**self.records, record["session"]: record}
                probe.report(self.records)
                self.probe_progress = ""
            except probe.Unavailable as e:
                self.probe_progress = str(e)
            except FileNotFoundError:
                self.probe_progress = "需 Node.js 22+"
            except subprocess.TimeoutExpired:
                self.probe_progress = "检测超时"
            except ValueError:
                self.probe_progress = "参考库或样本不适用"
            except Exception:
                self.probe_progress = "检测停止，请检查会话"
            finally:
                self.progress_until = time.monotonic() + 10
                self.probe_busy = False

        threading.Thread(target=work, daemon=True).start()

    def probe_label(self):
        active = self.current_chat()
        self.fprint, state = probe.status(self.records, active, time.time())
        self.data["checkState"] = state
        self.data["uiModel"] = active.get("model")
        if self.probe_progress and (self.probe_busy or time.monotonic() < self.progress_until):
            if active.get("key") == self.probe_key or not self.probe_busy:
                return self.probe_progress
            return "其他会话检测中"
        if not self.fprint:
            return "点击检测"
        stamp = time.strftime("%H:%M", time.localtime(self.fprint["time"]))
        return stamp + " ≈ " + self.fprint["top"][0]["model"]

    def watch_turns(self):
        tracker = ModelTracker(root / "sessions")
        while not self.stopped.is_set():
            try:
                if self.watcher is None:
                    self.watcher = TurnWatcher(root / "sessions")
                for event in self.watcher.poll():
                    if self.stopped.is_set():
                        return
                    self.completed.put(event)
            except Exception:
                log_error()
                self.stopped.wait(4)
            try:
                self.model_info = tracker.poll()
            except Exception:
                log_error()
            self.stopped.wait(1.25)

    def accept_turns(self):
        while not self.completed.empty():
            ended, tokens, weekly = self.completed.get()
            self.latest = turn_summary(ended, tokens, self.data, weekly)
            if self.notify:
                self.pending.append(self.latest)

    def change_notify(self):
        self.notify = not self.notify
        if not self.notify:
            self.pending.clear()
            self.notice.hide()
        self.save()

    def replay(self):
        if self.latest:
            self.notice.hide()
            self.pending.appendleft(self.latest)

    def display_notice(self, work, bounds):
        self.notice.move(self.scale, work, bounds)
        if self.pending and self.notice.current is None:
            self.notice.show(self.pending.popleft(), self.scale, work, bounds)

    def poll(self):
        while not self.stopped.is_set():
            try:
                self.result.put(sample())
            except Exception:
                log_error()
                self.result.put(None)
            self.stopped.wait(5)

    def save(self):
        cfgfile.write_text(
            json.dumps(dict(pos=self.anchor, mini=self.mini, only=self.only, notify=self.notify)),
            encoding="utf8",
        )

    def set_plan(self, cfg):
        old = self.data
        self.cfg = cfg
        self.data = calculate(self.measured, cfg)
        self.data.update(self.model_info)
        self.data["probeLabel"] = self.probe_label()
        # Freeze completed estimates when fresh usage arrives. An explicit
        # manual tier change still previews the same turn under the new tier.
        changed = old.get("selected", 0) != self.data.get("selected", 0) or (
            self.data.get("manual") and old.get("baseline") != self.data.get("baseline")
        )
        if self.latest and (changed or self.latest.get("estimatedPoints") is None):
            t = self.latest
            self.latest = turn_summary(t["time"], t["tokens"], self.data, t.get("weekly"))
        self.key = None

    def tick(self):
        self.timer = None
        if self.stopped.is_set():
            return
        try:
            while not self.result.empty():
                value = self.result.get()
                if value:
                    self.measured = value
                    self.set_plan(self.cfg)
                else:
                    self.data["failed"] = True
            if time.monotonic() >= self.check_at:
                self.check_at = time.monotonic() + 1
                cfg = load_config()
                if cfg != self.cfg:
                    self.set_plan(cfg)
            if self.measured.get("live") and time.time() >= self.measured["reset"]:
                self.measured.update(live=False, percent=None, displayPercent=None)
                self.set_plan(self.cfg)
            self.data.update(self.model_info)
            self.data["probeLabel"] = self.probe_label()
            self.data["probeBusy"] = self.probe_busy
            self.accept_turns()
            if not self.drag and not self.popup:
                self.place()
            elif self.notice.current and time.monotonic() >= self.notice.until:
                self.notice.hide()
        except Exception:
            log_error()
            self.target = None
        if not self.stopped.is_set():
            self.timer = self.win.after(320, self.tick)

    def place(self):
        if time.monotonic() - self.last > 2:
            self.target = host()
            self.last = time.monotonic()
        target = self.target
        if target and not gui.IsWindow(target):
            target = self.target = None
        if (
            self.only
            and target
            and gui.GetForegroundWindow() not in (target, getattr(self, "hwnd", 0))
        ) or (not self.anchor and target and gui.IsIconic(target)):
            if self.shown:
                self.win.withdraw()
                self.shown = False
            self.notice.hide()
            while self.pending and self.pending[0]["time"] < time.time() - 30:
                self.pending.popleft()
            return
        rect = gui.GetWindowRect(target) if target else None
        work = (
            workarea(tuple(self.anchor))
            if self.anchor
            else api.GetMonitorInfo(api.MonitorFromWindow(target, 2))["Work"]
            if target
            else workarea((0, 0))
        )
        if target and not self.anchor:
            try:
                self.scale = max(1, min(2.5, user.GetDpiForWindow(target) / 96))
            except Exception:
                pass
        key = (self.scale, self.mini, tuple(self.data.items()))
        refresh = key != self.key
        if refresh:
            img = render(self.data, self.mini, self.scale)
            self.W, self.H = img.size
            self.photo = ImageTk.PhotoImage(img)
            self.cv.configure(image=self.photo)
            self.key = key
        if self.anchor:
            x, y = self.anchor
            x = max(work[0], min(x, work[2] - self.W))
            y = max(work[1], min(y, work[3] - self.H))
        else:
            x, y = position(work, rect, self.W, self.H, round(13 * self.scale))
        if not self.shown or refresh:
            self.win.geometry(f"{self.W}x{self.H}+0+0" if not self.shown else f"{self.W}x{self.H}")
            self.win.update_idletasks()
            self.hwnd = gui.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            style = gui.GetWindowLong(self.hwnd, wc.GWL_EXSTYLE)
            gui.SetWindowLong(self.hwnd, wc.GWL_EXSTYLE, style | wc.WS_EX_TOOLWINDOW | 0x08000000)
            radius = round(26 * self.scale)
            gui.SetWindowRgn(
                self.hwnd,
                gui.CreateRoundRectRgn(0, 0, self.W + 1, self.H + 1, radius, radius),
                True,
            )
            if not self.shown:
                self.win.deiconify()
                self.win.update_idletasks()
                self.shown = True
        if refresh or gui.GetWindowRect(self.hwnd)[:2] != (x, y):
            gui.SetWindowPos(
                self.hwnd,
                wc.HWND_TOPMOST,
                x,
                y,
                self.W,
                self.H,
                wc.SWP_NOACTIVATE | wc.SWP_SHOWWINDOW,
            )
        self.display_notice(work, gui.GetWindowRect(self.hwnd))
        info = dict(
            **self.data,
            turnPopup=self.notify,
            turnWatcher=self.watcher is not None,
            lastTurn=self.latest,
            turnVisible=bool(self.notice.current),
            attached=bool(target and not self.anchor),
            visible=bool(gui.IsWindowVisible(self.hwnd)),
            bounds=gui.GetWindowRect(self.hwnd),
            mini=self.mini,
        )
        if info != self.lastStatus:
            status.write_text(json.dumps(info), encoding="utf8")
            self.lastStatus = info

    def begin(self, e):
        self.drag = (
            e.x_root,
            e.y_root,
            *gui.GetWindowRect(self.hwnd)[:2],
            e.x / self.scale,
            e.y / self.scale,
        )

    def move(self, e):
        if not self.drag:
            return
        a, b, x, y, _, _ = self.drag
        dx = e.x_root - a
        dy = e.y_root - b
        if abs(dx) + abs(dy) > 5:
            self.anchor = [x + dx, y + dy]
            gui.SetWindowPos(
                self.hwnd, wc.HWND_TOPMOST, x + dx, y + dy, 0, 0, wc.SWP_NOSIZE | wc.SWP_NOACTIVATE
            )

    def end_drag(self, e):
        if not self.drag:
            return
        a, b, _, _, x, y = self.drag
        self.drag = None
        if abs(e.x_root - a) + abs(e.y_root - b) <= 5:
            action = action_at(x, y, self.mini)
            if action != action_at(e.x / self.scale, e.y / self.scale, self.mini):
                return
            if action == "detect":
                self.fingerprint()
                return
            if action == "plan":
                self.menu(e, True)
                return
            if action == "exit":
                self.close()
                return
            if action in ("minimize", "expand"):
                self.toggle()
                return
        self.save()

    def toggle(self):
        self.mini = not self.mini
        self.save()
        self.place()

    def follow(self):
        self.anchor = None
        self.save()
        self.place()

    def mode(self):
        self.only = not self.only
        self.save()

    def details(self, e=None):
        if e and action_at(e.x / self.scale, e.y / self.scale, self.mini):
            self.begin(e)
            return
        self.drag = None
        cmd = ([sys.executable, "--dashboard"] if getattr(sys, "frozen", False)
               else [sys.executable, "-I", "-B", str(LAUNCHER), "--dashboard"])
        subprocess.Popen(cmd, cwd=base)

    def post(self, menu, e, below=False):
        self.popup = True
        try:
            x, y = e.x_root, e.y_root
            if below:
                x0, y0, x1, y1 = gui.GetWindowRect(self.hwnd)
                l, t, r, b = workarea((x, y))
                gap = round(6 * self.scale)
                height = round(265 * self.scale)
                x = max(l, min(x0, r - self.W))
                y = y1 + gap if y1 + gap + height <= b else max(t, y0 - height - gap)
            menu.tk_popup(x, y)
        finally:
            self.popup = False

    def menu(self, e, plans_only=False):
        if hasattr(self, "context_menu"):
            self.context_menu.destroy()
        menu = self.context_menu = tk.Menu(self.win, tearoff=False, font=("Microsoft YaHei UI", 10))
        plans = (
            menu if plans_only else tk.Menu(menu, tearoff=False, font=("Microsoft YaHei UI", 10))
        )
        menu_plans(self.win, plans, self.data, self.set_plan)
        if plans_only:
            return self.post(menu, e, below=True)
        menu.add_cascade(
            label="套餐选择    "
            + ("手动 · " if self.data["manual"] else "自动 · ")
            + self.data["plan"],
            menu=plans,
        )
        info = lambda s: menu.add_command(label=s, state="disabled")
        models = tk.Menu(menu, tearoff=False, font=("Microsoft YaHei UI", 10))
        menu.add_cascade(
            label="模型与指纹    " + (self.data.get("uiModel") or "待定位"), menu=models
        )

        def detail(t):
            models.add_command(label=t, state="disabled")

        ts = self.model_info.get("timestamp")
        if ts:
            detail("最近本机活动  " + time.strftime("%m-%d %H:%M:%S", time.localtime(ts)))
        for k, l in (("requested", "请求"), ("reported", "用量记录"), ("route", "改路事件")):
            detail(l + "    " + (self.model_info.get(k) or "未报告"))
        detail("日志无法验证隐藏的后端路由")
        if (
            self.model_info.get("requested")
            and self.model_info.get("reported")
            and self.model_info["requested"] != self.model_info["reported"]
        ):
            detail("注意：请求与用量记录不同，也可能是别名")
        models.add_separator()
        detail("点击检测会向当前会话发送一条含三组选数题的消息")
        if self.probe_busy:
            detail(self.probe_progress)
        record = self.fprint
        if record:
            detail(
                "本会话上次测试  "
                + record["requested"]
                + "  "
                + time.strftime("%m-%d %H:%M", time.localtime(record["time"]))
            )
            detail("有效样本 %s/3 · 参考模型 %s 个" % (record["valid"], record["count"]))
            for i, item in enumerate(record["top"], 1):
                wt = item.get("weight")
                detail(
                    str(i)
                    + ".  "
                    + item["model"]
                    + ("    %.1f%%" % (100 * wt) if wt is not None else "")
                )
            detail("库内相对权重，仅供比较")
        if self.data.get("logged"):
            info("日志套餐    " + plan_label(self.data["logged"]))
        raw = self.data.get("percent")
        if raw is not None:
            info(f"周余量原始读数    {raw:g}%")
            if self.data.get("percentEstimated"):
                info("近期用量超出小数估计，按一个百分点显示区间" if self.data.get("interval")
                     else "≈ 表示按本机 Token 用量估算的小数")
        info("整周估算    " + units(self.data["week"]) + "  ·  " + self.data["source"])
        if self.data.get("example"):
            info("按示例基准换算，可在套餐选择中校准")
        d = self.data
        ref = d.get("referenceWeek")
        if ref:
            origin = "自设基准" if d.get("referenceManual") else f"前 {d['referenceCount']} 段同档历史"
            info(f"比较基准    {ref:,} Token / 周 · {origin}")
        else:
            info("暂无同档历史，请在套餐选择中设置比较基准")
        if d.get("manual"):
            info("档位整周 ÷ 比较基准    " + comparison_label(d) + " · " + d["ratioSource"])
        if d.get("live"):
            info(f"本机累计    {d['observed']:,} Token · 已用 {100 - d['percent']:g}%")
            if d["observed"]:
                share = d["observedCached"] * 100 / d["observed"]
                info(f"缓存输入    {d['observedCached']:,} · 占 {share:.1f}%")
                info(f"新输入    {d['observedFresh']:,} · 输出 {d['observedOutput']:,}")
            if d.get("projection"):
                info(f"有效区间    本周 {d['cleanPoints']} 段 · 历史 {d['historyPoints']} 段")
                if d.get("usedPrior"):
                    info(f"本周样本权重 {min(100,d['cleanPoints']*10)}% · 同档历史补足其余")
                actual = comparison_label({"ratio": d.get("observedRatio")})
                info(f"折算整周    {units(d['projection'])} Token · {actual} · {d['observedLabel']}")
                if d["observed"] > d["calibrationTokens"]:
                    info(f"读数变化后新增    {d['observed']-d['calibrationTokens']:,} · 等待下次校准")
                if d.get("early"):
                    info("完整区间不足 10 段，当前为暂估")
            else:
                info("等待本机用量和周百分比同时推进")
            if d.get("gapCount"):
                info(f"出现 {d['gapCount']} 次跳读，共 {d['gapPoints']:g} 个百分点，已剔除")
            info("倍率仅反映本机每百分点的 Token 变化")
        menu.add_separator()
        flag = self.notify_flag = tk.BooleanVar(master=self.win, value=self.notify)
        menu.add_checkbutton(
            label="回复结束时弹出本轮用量", variable=flag, command=self.change_notify
        )
        last = ("    " + last_label(self.latest)) if self.latest else ""
        menu.add_command(
            label="查看上次用量" + last,
            command=self.replay,
            state="normal" if self.latest else "disabled",
        )
        if self.latest:
            stats = tk.Menu(menu, tearoff=False, font=("Microsoft YaHei UI", 10))
            menu.add_cascade(label="上次用量明细与换算", menu=stats)
            def entry(s):
                stats.add_command(label=s, state="disabled")
            t = self.latest
            value, note = weekly_labels(t)
            entry("本轮预估消耗    " + estimate_label(t) + " · 占周额度")
            entry(f"本轮期间 · 账号周已用    {value}    {note}")
            entry("账号读数可能包含其他会话，未变也可能有消耗")
            stats.add_separator()
            entry(f"本轮 Token    {t['tokens']:,}")
            cache = t["weekly"].get("cached")
            if cache is not None:
                entry(f"其中缓存输入    {cache:,}")
            if t.get("week"):
                kind = "示例" if t.get("example") else "预估"
                entry(f"本轮采用的{kind}整周 Token    {t['week']:,}")
                if t.get("mixAdjusted"):
                    entry("已按本机历史校正缓存输入、新输入和输出差异")
                else:
                    entry("按本轮 Token 与整周 Token 的比例换算")
                entry("Token 比例仅供换算，不能代表实际扣额")
        menu.add_separator()
        menu.add_command(label="打开用量明细", command=self.details)
        menu.add_command(label="展开" if self.mini else "收起为小条", command=self.toggle)
        menu.add_command(label="恢复跟随 Codex", command=self.follow)
        menu.add_command(
            label="切换为始终显示" if self.only else "仅在 Codex 前台显示", command=self.mode
        )
        menu.add_separator()
        menu.add_command(label="退出浮窗", command=self.close)
        self.post(menu, e)


if __name__ == "__main__":
    try:
        if "--test" in sys.argv:
            assert position((0, 0, 1920, 1080), (300, 80, 1200, 950), WIDGET_WIDTH, 118, 13) == (
                1213,
                158,
            )
            assert position((0, 0, 1920, 1080), (0, 0, 1920, 1080), WIDGET_WIDTH, 118, 13) == (
                1659,
                78,
            )
            assert action_at(195, 63, False) == "plan" and action_at(185, 17, True) == "plan"
            assert action_at(208, 174, False) == "detect"
            assert action_at(176, 174, False) is None
            assert action_at(208, 174, True) != "detect"
            assert action_at(208, 190, False) is None
            s = calculate(sample(False), load_config())
            print(s)
            for m in [False, True]:
                render(s, m, 1.5).save(base / ("mini.png" if m else "widget.png"))
        else:
            kernel.CreateMutexW.restype = wt.HANDLE
            lock = kernel.CreateMutexW(None, False, "Local\\CodexUsageWidget-PortableV1")
            if kernel.GetLastError() != 183:
                Widget()
    except Exception:
        log_error()
        raise
