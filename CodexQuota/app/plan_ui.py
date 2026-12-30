"""Shared plan controls for the native popup and the details window."""

import tkinter as tk
from tkinter import messagebox, ttk

from plans import (
    comparison_label,
    PRESETS,
    Config,
    calculate,
    key,
    load_config,
    plan_label,
    ratio_label,
    save_config,
    units,
)


def apply_choice(parent, new, changed):
    try:
        save_config(new)
    except OSError as exc:
        messagebox.showerror("无法保存套餐", str(exc), parent=parent)
        return False
    changed(new)
    return True


def menu_plans(parent, menu, data, changed):
    config = load_config()
    menu.selection = tk.StringVar(master=parent, value=str(float(config.multiplier)))
    if data["baselineSource"] == "示例基准":
        menu.add_command(label="以下档位按示例基准换算", state="disabled")
    menu.add_command(label="档位按 Plus 计算    右列为相对参考周额的倍数", state="disabled")

    def preview(n):
        result = calculate(data, config.choose(n))
        return "    " + units(result["week"]) + " / 周    " + comparison_label(result)

    for n, name in PRESETS.items():
        suffix = ""
        if n == 0 and data.get("logged"):
            suffix = " · " + plan_label(data["logged"])
            if data.get("inferred") and data["inferred"] != 1:
                suffix += " " + ratio_label(data["inferred"])
        if n:
            suffix = preview(n)
        menu.add_radiobutton(
            label=name + suffix,
            value=str(float(n)),
            variable=menu.selection,
            command=lambda n=n: apply_choice(parent, load_config().choose(n), changed),
        )
    if config.custom not in PRESETS:
        menu.add_radiobutton(
            label="自定义 " + ratio_label(config.custom) + preview(config.custom),
            value=str(float(config.custom)),
            variable=menu.selection,
            command=lambda: apply_choice(parent, load_config().choose(config.custom), changed),
        )
    menu.add_separator()
    menu.add_command(label="参考周额    " + units(data["referenceWeek"]) + " Token", state="disabled")
    menu.add_command(
        label="Plus · " + data["baselineSource"] + "  " + units(data["baseline"]), state="disabled"
    )
    menu.add_command(label="自定义倍数与基准…", command=lambda: configure(parent, data, changed))


def configure(parent, data, changed):
    cfg = load_config()
    w = tk.Toplevel(parent)
    w.title("套餐与周额度换算")
    w.configure(bg="#f3f7fa")
    w.attributes("-topmost", True)
    w.resizable(False, False)
    panel = tk.Frame(w, bg="#f3f7fa", padx=20, pady=16)
    panel.pack(fill="both", expand=True)

    def label(s, size=10, bold=False, col="#123449", **kwargs):
        return tk.Label(
            panel,
            text=s,
            bg="#f3f7fa",
            fg=col,
            font=("Microsoft YaHei UI", size, "bold" if bold else "normal"),
            anchor="w",
            justify="left",
            **kwargs,
        )

    label("周额度换算", 15, True).pack(fill="x")
    label("只影响本机预估。账号套餐、已用百分比和重置时间保持不变。", 9, col="#516777").pack(
        fill="x", pady=(3, 12)
    )
    mode = tk.StringVar(w, value=PRESETS.get(cfg.multiplier, "自定义"))
    multiple = tk.StringVar(w, value=f"{cfg.custom:g}")
    baseline = tk.StringVar(w, value=str(cfg.plus) if cfg.plus else "")
    reference = tk.StringVar(w, value=str(cfg.reference) if cfg.reference else "")
    error = tk.StringVar(w)
    total = tk.StringVar(w)
    label("套餐档位（以 Plus 为基准）", 10, True).pack(fill="x")
    row = tk.Frame(panel, bg="#f3f7fa")
    row.pack(fill="x", pady=(5, 10))
    box = ttk.Combobox(
        row, state="readonly", width=16, values=[*PRESETS.values(), "自定义"], textvariable=mode
    )
    box.pack(side="left")
    prefix = ttk.Label(row, text="  ×  ", background="#f3f7fa")
    entry = ttk.Entry(row, width=10, textvariable=multiple)
    logname = data.get("logged", "")
    code = key(logname)
    can_link = code in ("prolite", "pro", "promax")
    link = tk.BooleanVar(w, value=not cfg.multiplier and code in cfg.bindings)
    if can_link:
        linked = cfg.bindings.get(code)
        suffix = ("（已关联 " + ratio_label(linked) + "）") if linked else ""
        cb = tk.Checkbutton(
            panel,
            text="自动识别 " + plan_label(logname) + " 时使用此倍数" + suffix,
            variable=link,
            anchor="w",
            bg="#f3f7fa",
            font=("Microsoft YaHei UI", 9),
        )
        cb.pack(fill="x", pady=(0, 6))
        if linked and not cfg.multiplier:
            mode.set(PRESETS.get(linked, "自定义"))
            if linked not in PRESETS:
                multiple.set(f"{linked:g}")
    label("Plus 整周基准（Token）", 10, True).pack(fill="x")
    row = tk.Frame(panel, bg="#f3f7fa")
    row.pack(fill="x", pady=(5, 4))
    ttk.Entry(row, textvariable=baseline, width=22).pack(side="left")
    ttk.Button(row, text="恢复自动", command=lambda: baseline.set("")).pack(side="left", padx=7)
    measured = data.get("measured")
    hint = tk.StringVar(w)
    label("", 9, col="#516777", textvariable=hint).pack(fill="x")

    label("比较基准（正常一周的 Token 总量）", 10, True).pack(fill="x", pady=(10, 0))
    row = tk.Frame(panel, bg="#f3f7fa")
    row.pack(fill="x", pady=(5, 4))
    ttk.Entry(row, textvariable=reference, width=22).pack(side="left")
    ttk.Button(row, text="恢复自动", command=lambda: reference.set("")).pack(side="left", padx=7)
    learned = data.get("learnedReference")
    reftext = f"{round(learned):,} Token" if learned else "等待同套餐完整历史"
    label("留空时按同套餐历史估算，当前为 " + reftext, 9, col="#516777").pack(fill="x")

    def parse():
        n = next((k for k, v in PRESETS.items() if mode.get() == v), None)
        if n is None:
            try:
                n = float(multiple.get().strip())
            except ValueError:
                raise ValueError("请填写有效的自定义倍数")
            if not 0.01 <= n <= 999:
                raise ValueError("自定义倍数范围为 0.01 到 999")
        raw = baseline.get().strip().replace(",", "").replace("，", "").replace(" ", "")
        if raw and (not raw.isdecimal() or len(raw) > 13 or int(raw) < 1):
            raise ValueError("Plus 基准应为正整数，或留空恢复自动")
        ref = reference.get().strip().replace(",", "").replace("，", "").replace(" ", "")
        if ref and (not ref.isdecimal() or len(ref) > 13 or int(ref) < 1):
            raise ValueError("比较基准应为正整数，或留空恢复自动")
        obj = Config(n, int(raw or 0), n if n not in PRESETS else cfg.custom, cfg.bindings, int(ref or 0))
        if can_link:
            if link.get() and not n and not cfg.bindings.get(code):
                raise ValueError("要关联日志套餐，请先选择具体倍数")
            if link.get() and n:
                obj = obj.bind(logname, n).choose(0)
            elif not link.get():
                obj = obj.bind(logname, 0)
        return obj

    def calibrate():
        try:
            obj = parse()
            n = obj.multiplier or obj.bindings.get(code, 0)
            if not n:
                raise ValueError("请先选定本机当前套餐对应的倍数")
            baseline.set(str(max(1, round(measured / n))))
        except ValueError as e:
            error.set(str(e))

    if measured and not data.get("early") and not data.get("gapWarning"):
        ttk.Button(
            panel, text=f"用本机整周估算 {measured:,} ÷ 所选倍数校准", command=calibrate
        ).pack(anchor="w", pady=(6, 0))
    label("", 11, True, col="#006a60", textvariable=total).pack(fill="x", pady=(12, 0))
    label("", 9, col="#995019", textvariable=error).pack(fill="x", pady=(0, 5))

    def refresh(*args):
        if mode.get() == "自定义":
            prefix.pack(side="left")
            entry.pack(side="left")
        else:
            prefix.pack_forget()
            entry.pack_forget()
        try:
            current = parse()
            auto = calculate(data, Config(current.multiplier, 0, current.custom, current.bindings))
            hint.set(f"留空时采用{auto['baselineSource']} {auto['baseline']:,} Token。")
            result = calculate(data, current)
            n = result["week"]
            lbl = result["plan"]
            if not current.multiplier and result["inferred"] > 1:
                lbl += " " + ratio_label(result["inferred"])
            total.set(f"{lbl}   ·   " + (f"{n:,} Token / 周" if n else "待校准"))
            comparison = "相对参考周额 " + comparison_label(result)

            error.set(
                comparison + ("（示例，请校准）" if result["example"] else "（本机估算）")
            )
        except ValueError as e:
            total.set("暂不能换算")
            error.set(str(e))

    for v in (mode, multiple, baseline, link, reference):
        v.trace_add("write", refresh)
    refresh()

    def submit(*args):
        try:
            if apply_choice(w, parse(), changed):
                w.destroy()
        except ValueError as exc:
            error.set(str(exc))

    row = tk.Frame(panel, bg="#f3f7fa")
    row.pack(fill="x")
    ttk.Button(row, text="保存", command=submit).pack(side="right")
    ttk.Button(row, text="取消", command=w.destroy).pack(side="right", padx=7)
    w.bind("<Escape>", lambda event: w.destroy())
    w.bind("<Return>", submit)
    w.update_idletasks()
    w.minsize(w.winfo_reqwidth(), w.winfo_reqheight())
    # Tk interprets negative geometry as a distance from the opposite edge.
    # Position the native frame explicitly on multi-monitor Windows machines.
    import win32api, win32con, win32gui

    hwnd = win32gui.GetParent(w.winfo_id()) or w.winfo_id()
    a, b, c, d = win32gui.GetWindowRect(hwnd)
    width, height = c - a, d - b
    px, py = parent.winfo_rootx(), parent.winfo_rooty()
    pw, ph = parent.winfo_width(), parent.winfo_height()
    mon = win32api.MonitorFromPoint((px + pw // 2, py + ph // 2), 2)
    left, top, right, bottom = win32api.GetMonitorInfo(mon)["Work"]
    gap = max(8, round(w.winfo_fpixels("1i") / 8))
    x, y = px + (pw - width) // 2, py + (ph - height) // 2
    if parent.overrideredirect():
        y = py + ph + gap
        if y + height > bottom - gap:
            y = py - gap - height
            if y < top:
                x = px - gap - width if px - gap - width >= left else px + pw + gap
                y = py
    x = max(left + gap, min(x, right - gap - width))
    y = max(top + gap, min(y, bottom - gap - height))
    win32gui.SetWindowPos(
        hwnd, win32con.HWND_TOPMOST, x, y, 0, 0, win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
    )
    w.lift()
    w.focus_force()
    w.grab_set()
    w.wait_window()
