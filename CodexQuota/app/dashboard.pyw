import csv
import ctypes
import os
import sys
import threading
import time
import tkinter as tk
import traceback
from tkinter import ttk

from monitor import base, db, scan
from plan_ui import apply_choice, configure
from plans import (
    PRESETS,
    calculate,
    load_config,
    plan_label,
    projection,
    ratio_label,
    comparison_label,
    snapshot,
    units,
)
from report import stamp, totals, windows
from plans import percent_label, amount_range

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except:
    pass
handle = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\CodexUsageDashboardPortableV1")
if ctypes.windll.kernel32.GetLastError() == 183:
    w = ctypes.windll.user32.FindWindowW(None, "Codex 本地额度监控")
    if w:
        ctypes.windll.user32.ShowWindow(w, 9)
        ctypes.windll.user32.SetForegroundWindow(w)
    sys.exit()
win = tk.Tk()
win.title("Codex 本地额度监控")
win.configure(bg="#eff4f8")
scale = win.winfo_fpixels("1i") / 96
win.tk.call("tk", "scaling", min(scale, 1.45) * 96 / 72)
ink = "#14314b"
accent = "#00776b"
bg = "#eff4f8"


def label(w, s="", size=10, color=ink, bold=False, back=bg):
    return tk.Label(
        w,
        text=s,
        bg=back,
        fg=color,
        font=("Microsoft YaHei UI", size, "bold" if bold else "normal"),
        anchor="w",
    )


def bar():
    f = tk.Frame(win, bg=bg)
    f.pack(fill="x", padx=18, pady=5)
    return f


top = bar()
title = label(top, "Codex   /   周额度", 16, ink, True)
title.pack(side="left")
state = label(top, "正在同步日志…", 9)
state.pack(side="right")
controls = bar()
label(controls, "换算套餐", 10, ink, True).pack(side="left")
choice = tk.StringVar(win)
combo = ttk.Combobox(controls, textvariable=choice, state="readonly", width=14)
combo.pack(side="left", padx=8)
pref = load_config()
latest = {}
data = calculate({}, pref)


def apply(cfg):
    global pref
    pref = cfg
    paint()


def change(event):
    name = choice.get()
    new = next((k for k, v in PRESETS.items() if v == name), pref.custom)
    if not apply_choice(win, load_config().choose(new), apply):
        paint()


combo.bind("<<ComboboxSelected>>", change)
ttk.Button(controls, text="自定义与校准", command=lambda: configure(win, data, apply)).pack(
    side="left", padx=2
)
source = label(controls, "", 9)
source.pack(side="left", padx=12)
cards = bar()
values = []
for i, txt in enumerate(["周额度剩余", "预估剩余 Token", "预估整周 Token", "本机观测 Token"]):
    f = tk.Frame(cards, bg="white", padx=12, pady=8)
    f.grid(row=0, column=i, sticky="nsew", padx=3)
    cards.columnconfigure(i, weight=1, uniform="same")
    label(f, txt, 10, ink, False, "white").pack(fill="x")
    l = label(f, "—", 14, accent, True, "white")
    l.pack(fill="x")
    values.append(l)
progress = ttk.Progressbar(bar(), maximum=100)
progress.pack(fill="x")
desc = label(bar(), size=10)
desc.pack(fill="x")
style = ttk.Style()
style.theme_use("clam")
style.configure(
    "Horizontal.TProgressbar",
    troughcolor="#dbe7ed",
    background=accent,
    bordercolor="#dbe7ed",
    lightcolor=accent,
    darkcolor=accent,
    thickness=8,
)
style.configure(
    "TButton", background="white", bordercolor="#cad9e1", foreground=ink, padding=(6, 4)
)
style.configure("TNotebook.Tab", padding=(12, 5), font=("Microsoft YaHei UI", 9))
style.map("TNotebook.Tab", background=[("selected", "white")], foreground=[("selected", accent)])
style.configure(
    "Treeview",
    font=("Microsoft YaHei UI", 10),
    rowheight=int(27 * min(scale, 1.45)),
    background="white",
    foreground=ink,
    fieldbackground="white",
)
style.configure(
    "Treeview.Heading",
    font=("Microsoft YaHei UI", 10, "bold"),
    foreground=ink,
    background="#e0ebf1",
)
tabs = ttk.Notebook(win)
tabs.pack(fill="both", expand=True, padx=18, pady=6)
trees = []
for name, cols, widths in [
    (
        " 周期对比 ",
        ["套餐", "观测开始", "最近观测", "已用变化", "累计 Token", "非缓存＋输出", "折算整周"],
        [78, 114, 114, 100, 128, 130, 135],
    ),
    (
        " 每日用量 ",
        ["日期", "会话数", "总 Token", "缓存输入", "新输入", "输出", "其中推理"],
        [110, 75, 138, 138, 110, 90, 92],
    ),
    (
        " 本周期按模型 ",
        ["模型", "会话数", "总 Token", "缓存输入", "新输入", "输出", "其中推理"],
        [160, 70, 125, 125, 93, 90, 90],
    ),
]:
    f = ttk.Frame(tabs)
    tabs.add(f, text=name)
    tree = ttk.Treeview(f, columns=cols, show="headings", height=8)
    for col, size in zip(cols, widths):
        tree.heading(col, text=col)
        tree.column(col, width=int(size * min(scale, 1.45)), minwidth=45, anchor="center")
    sb = ttk.Scrollbar(f, command=tree.yview)
    sb.pack(side="right", fill="y")
    tree.configure(yscrollcommand=sb.set)
    tree.pack(fill="both", expand=True)
    trees.append(tree)
tree0 = trees[0]
note = label(bar(), size=10, color=accent, bold=True)
note.pack(fill="x")
label(
    bar(),
    "预估数受模型、缓存和任务影响。切换套餐仅换算 Token，不会改动账号或历史记录。\n≈ 的小数按本机用量估算。示例基准仅供比较，可点「自定义与校准」替换。",
    9,
).pack(fill="x")
bt = bar()
busy = False


def export():
    path = base / ("用量明细-" + time.strftime("%Y%m%d-%H%M%S") + ".csv")
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)

        def safe(x):
            return (
                "'" + x if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@")) else x
            )

        w.writerow(
            [
                "日志套餐",
                "选择档位",
                "换算来源",
                "Plus 基准",
                "整周预估",
                "剩余预估",
                "原始剩余百分比",
            ]
        )
        w.writerow(
            [
                safe(data.get("logged")),
                choice.get(),
                data["source"],
                data["baseline"],
                data["week"],
                data["estimate"],
                data.get("percent"),
            ]
        )
        w.writerow([])
        for tree in trees:
            w.writerow(tree["columns"])
            for i in tree.get_children():
                w.writerow([safe(x) for x in tree.item(i)["values"]])
            w.writerow([])
    os.startfile(str(base))


def paint():
    global data
    data = calculate(latest, pref)
    options = list(PRESETS.values())
    if pref.custom not in PRESETS:
        options.append(ratio_label(pref.custom))
    combo.configure(values=options)
    choice.set(ratio_label(pref.multiplier))
    source.configure(
        text="Plus 基准  "
        + units(data["baseline"])
        + " Token / 周    ·    "
        + data["baselineSource"],
        fg="#9A5210" if data["example"] else ink,
    )
    logged = plan_label(data.get("logged"))
    title.configure(
        text="Codex   /   周额度" + ("   ·   日志 " + logged if data.get("logged") else "")
    )

    def fmt(n):
        return "—" if n is None else f"{n:,}"

    live = data.get("live")
    pct = data.get("displayPercent")
    for l, s in zip(
        values,
        [
            percent_label(data) if live else "等待更新",
            amount_range(data) if data.get("estimateUpper") is not None else fmt(data["estimate"]),
            fmt(data["week"]),
            fmt(data.get("periodTotal") if live else None),
        ],
    ):
        l.configure(text=s, font=("Microsoft YaHei UI", 11 if len(s) > 15 else 14, "bold"))
    for i in (1, 2):
        values[i].configure(fg="#995019" if data["example"] else accent)
    progress["value"] = pct if live else 0
    if live:
        desc.configure(
            text=f"日志余量 {data['percent']:g}%     ·     最近快照 {stamp(data['asof'])}     ·     重置 {stamp(data['reset'])}     ·     监控后新增 {data['added']:,} Token"
        )
    elif data.get("reset"):
        desc.configure(text=f"记录已于 {stamp(data['reset'])} 过期，等待新一轮 Codex 周额度记录。")
    else:
        desc.configure(text="请在本机登录 Codex 并完成一次任务。没有周额度日志时仅显示整周参考值。")
    if data["example"]:
        text = (
            "示例换算   ·   暂无可靠的 Plus 样本，当前以 1 亿 Token / 周为例。此数值并非官方额度。"
        )
    elif data["manual"]:
        text = f"手动换算   ·   {data['baseline']:,} × {data['multiplier']:g} = {data['week']:,} Token / 周"
    elif data["week"]:
        text = (
            "自动识别   ·   "
            + data["plan"]
            + (" " + ratio_label(data["inferred"]) if data["inferred"] > 1 else "")
            + "    "
            + data["source"]
            + "    "
            + units(data["week"])
            + " Token / 周"
        )
    else:
        text = "自动识别   ·   等待用量样本，或从上方选择一个倍数。"
    if data.get("observedRatio") is not None:
        ratio = comparison_label({"ratio": data["observedRatio"]})
        quality = " · 跳读" if data["gapWarning"] else " · 暂估" if data["observedEarly"] else ""
        text += f"    |    本机 {ratio} · {data['observedLabel']}{quality}"
    elif live:
        text += "    |    " + data["observedLabel"]
    note.configure(text=text, fg="#995019" if data["example"] or data.get("observedEarly") else accent)
    if latest:
        (base / "status.txt").write_text(
            " ".join(l.cget("text") for l in values) + " " + desc.cget("text") + " " + text,
            encoding="utf8",
        )


def display():
    global latest
    c = db()
    try:
        ws = windows(c)
        now = time.time()
        snap = snapshot(c, now, ws)
        start = c.execute("select start from config").fetchone()[0]
        snap["added"] = totals(c, start, now)[0]
        for tree in trees:
            tree.delete(*tree.get_children())
        for a, b, e, h, j, k, m in ws:
            v = totals(c, a, j)
            diff = k - h
            pred = projection(v[0], diff, m) if diff >= 10 else None
            if snap["live"] and a == ws[-1][0]:
                a, h, j = snap["startTime"], snap["startPercent"], snap["tokenTime"]
                v = totals(c, a, j)
                pred = snap["projection"]
            tree0.insert(
                "",
                0,
                values=(
                    plan_label(b),
                    stamp(a),
                    stamp(j),
                    f"{h:g}% → {k:g}%",
                    f"{v[0]:,}",
                    f"{v[1]:,}",
                    f"{pred:,}" if pred else "样本不足",
                ),
            )
        filters = [(trees[1], "date(t,'unixepoch','localtime')", "1", ())]
        if snap["live"]:
            snap["periodTotal"] = snap["observed"]
            filters.append((trees[2], "model", "t>? and t<=?", (snap["startTime"], snap["tokenTime"])))
        for tr, clause, test, args in filters:
            for row in c.execute(
                f"select {clause},count(distinct session),sum(inp+out),sum(cache),sum(inp-cache),sum(out),sum(reason) from usage where {test} group by 1 order by 1 desc",
                args,
            ):
                tr.insert("", "end", values=[row[0]] + [f"{x:,}" for x in row[1:]])
        latest = snap
    finally:
        c.close()
    state.configure(text="已同步  " + time.strftime("%H:%M:%S") + "   /   每 30 秒刷新")
    apply(load_config())


def sync_plan():
    try:
        config = load_config()
        expired = latest.get("live") and time.time() >= latest["reset"]
        if expired:
            latest.update(live=False, percent=None, displayPercent=None)
        if expired or config != pref:
            apply(config)
    finally:
        win.after(900, sync_plan)


def error():
    (base / "error.log").write_text(traceback.format_exc(), encoding="utf8")
    state.configure(text="同步失败，请查看 error.log")


def work():
    global busy
    if busy:
        return
    busy = True

    def worker():
        global busy
        try:
            scan()
            win.after(0, display)
        except Exception:
            error()
        finally:
            busy = False

    threading.Thread(target=worker, daemon=True).start()


def timer():
    work()
    win.after(30000, timer)


ttk.Button(bt, text="立即刷新", command=work).pack(side="left", padx=3)
ttk.Button(bt, text="导出 CSV", command=export).pack(side="left", padx=3)
ttk.Button(bt, text="打开目录", command=lambda: os.startfile(str(base))).pack(side="right")
win.report_callback_exception = lambda *a: error()
paint()
sync_plan()
timer()
win.mainloop()
