# -*- coding: utf-8 -*-
"""IO/报警表生成器 —— 图形界面。"""
import json
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import core

# 拖拽使用 Tk 官方 tkdnd 扩展（tkinterdnd2），避免自建 WndProc 与 Tk 事件循环冲突
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD


    def _dnd_base():
        probe = TkinterDnD.Tk()
        probe.withdraw()
        probe.update_idletasks()
        probe.destroy()
        return TkinterDnD.Tk, True

    try:
        _BaseTk, DND_AVAILABLE = _dnd_base()
    except Exception:  # noqa: BLE001
        _BaseTk, DND_AVAILABLE = tk.Tk, False
except Exception:  # noqa: BLE001
    _BaseTk, DND_AVAILABLE = tk.Tk, False

APP_TITLE = "IO/报警表生成器"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                          "io_alarm_tool")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

TABS = (("alarm", "报警表"), ("input", "输入表"), ("output", "输出表"))
TYPE_NAMES = {"bus": "总线型", "pulse": "脉冲型"}


class ConflictDialog(tk.Toplevel):
    """冲突选择弹窗：每处冲突可选保留某条定义或忽略。"""

    def __init__(self, parent, conflicts):
        super().__init__(parent)
        self.title("冲突处理")
        self.geometry("800x620")
        self.minsize(680, 460)
        self.transient(parent)
        self.conflicts = conflicts
        self.result = None
        self.vars = []
        self.rows = []
        self.filter_var = tk.StringVar(value="all")
        self.table_counts = {}
        self._build()
        self.update_idletasks()
        self.lift()
        self.focus_force()
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._cancel)

    def _build(self):
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        conflicts = sum(1 for c in self.conflicts
                        if c.get("kind") not in ("placeholder", "desc"))
        placeholders = sum(1 for c in self.conflicts
                           if c.get("kind") == "placeholder")
        descs = sum(1 for c in self.conflicts if c.get("kind") == "desc")
        parts = []
        if conflicts:
            parts.append(f"{conflicts} 处冲突")
        if placeholders:
            parts.append(f"{placeholders} 个疑似占位点")
        if descs:
            parts.append(f"{descs} 行描述不一致")
        ttk.Label(outer, text="发现 " + "、".join(parts) + "，请逐项确认：",
                  font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        ttk.Label(outer,
                  text="点“取消”或关闭窗口 = 按默认处理（冲突优先保留非占位定义，"
                       "占位点清空为预留，描述差异保留原表）",
                  style="Hint.TLabel").pack(anchor="w", pady=(2, 8))

        counts = {"alarm": 0, "input": 0, "output": 0, "other": 0}
        for conflict in self.conflicts:
            table = self._table_of(conflict)
            counts[table] = counts.get(table, 0) + 1
        self.table_counts = counts
        filter_bar = ttk.Frame(outer)
        filter_bar.pack(fill="x", pady=(0, 2))
        ttk.Label(filter_bar, text="筛选：").pack(side="left")
        filters = [("all", "全部", len(self.conflicts)),
                   ("alarm", "报警表", counts["alarm"]),
                   ("input", "输入表", counts["input"]),
                   ("output", "输出表", counts["output"])]
        if counts.get("other"):
            filters.append(("other", "其他", counts["other"]))
        for value, label, count in filters:
            radio = ttk.Radiobutton(
                filter_bar, text=f"{label} ({count})", value=value,
                variable=self.filter_var, command=self._apply_filter)
            if value != "all" and count == 0:
                radio.state(["disabled"])
            radio.pack(side="left", padx=(0, 8))
        ttk.Label(outer, text="筛选只影响显示和下方批量按钮；未显示的项按默认处理。",
                  style="Hint.TLabel").pack(anchor="w", pady=(0, 6))

        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(body, borderwidth=0, highlightthickness=0)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        inner = ttk.Frame(self.canvas)
        window = self.canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda _e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(
            window, width=e.width))
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)

        for conflict in self.conflicts:
            is_placeholder = conflict.get("kind") == "placeholder"
            is_desc = conflict.get("kind") == "desc"
            title = " " + conflict["label"]
            if is_placeholder and conflict.get("reason"):
                title += f"（{conflict['reason']}）"
            if is_desc:
                title += " 描述不一致 "
            box = ttk.LabelFrame(inner, text=title + " ", padding=(10, 6))
            box.pack(fill="x", padx=4, pady=4)
            var = tk.StringVar(value=conflict["default"])
            self.vars.append(var)
            self.rows.append((self._table_of(conflict), box))
            if is_desc:
                ttk.Radiobutton(
                    box, value="__old__", variable=var,
                    text=f"保留原表描述：{conflict['old']}").pack(anchor="w")
                ttk.Radiobutton(
                    box, value="__new__", variable=var,
                    text=f"采用工程描述：{conflict['new']}").pack(anchor="w")
                ttk.Radiobutton(
                    box, value="__skip__", variable=var,
                    text="清空描述（保留该行和地址，按预留点处理）"
                ).pack(anchor="w")
                continue
            for entry in conflict["candidates"]:
                desc = entry["desc"] or "（无描述）"
                reason = (f"    [{entry['placeholder']}]"
                          if entry.get("placeholder") else "")
                if is_placeholder:
                    label = (f"保留该定义：{entry['name']}（第 {entry['line']} 行）"
                             f"    {desc}")
                else:
                    label = f"{entry['name']}（第 {entry['line']} 行）    {desc}{reason}"
                ttk.Radiobutton(box, value=entry["cid"], variable=var,
                                text=label).pack(anchor="w")
            ttk.Radiobutton(
                box, value="__skip__", variable=var,
                text=("清空描述（按预留点处理）" if is_placeholder
                      else "忽略该定义（该点保留为空/预留）")
            ).pack(anchor="w")

        if descs:
            desc_bar = ttk.Frame(outer)
            desc_bar.pack(fill="x", pady=(8, 0))
            ttk.Label(desc_bar, text="当前列表描述差异：").pack(side="left")
            ttk.Button(desc_bar, text="全部保留原表",
                       command=lambda: self._set_desc("__old__")).pack(side="left")
            ttk.Button(desc_bar, text="全部采用工程",
                       command=lambda: self._set_desc("__new__")).pack(side="left", padx=6)
            ttk.Button(desc_bar, text="全部清空",
                       command=lambda: self._set_desc("__skip__")).pack(side="left")

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="当前列表保留第一条",
                   command=self._all_first).pack(side="left")
        ttk.Button(buttons, text="当前列表忽略 / 清空",
                   command=self._all_skip).pack(side="left", padx=8)
        ttk.Button(buttons, text="取消（用默认）",
                   command=self._cancel).pack(side="right")
        ttk.Button(buttons, text="确定", style="Accent.TButton",
                   command=self._confirm).pack(side="right", padx=8)

    @staticmethod
    def _table_of(conflict):
        table = conflict.get("table")
        if table in ("alarm", "input", "output"):
            return table
        key = conflict.get("key")
        if conflict.get("kind") == "desc" and isinstance(key, tuple) and len(key) > 1:
            return key[1]
        if isinstance(key, tuple) and key:
            return {"io_in": "input", "io_out": "output",
                    "alarm": "alarm"}.get(key[0], "other")
        label = conflict.get("label", "")
        if label.startswith("报警"):
            return "alarm"
        if label.startswith("输入"):
            return "input"
        if label.startswith("输出"):
            return "output"
        return "other"

    def _apply_filter(self):
        current = self.filter_var.get()
        for _table, box in self.rows:
            box.pack_forget()
        for table, box in self.rows:
            if current == "all" or table == current:
                box.pack(fill="x", padx=4, pady=4)
        self.canvas.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(0)

    def _visible_items(self):
        current = self.filter_var.get()
        for conflict, var, (table, _box) in zip(self.conflicts, self.vars,
                                                self.rows):
            if current == "all" or table == current:
                yield conflict, var

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def _all_first(self):
        for conflict, var in self._visible_items():
            default = conflict["default"]
            if default == "__skip__" and conflict.get("candidates"):
                default = conflict["candidates"][0]["cid"]
            var.set(default)

    def _all_skip(self):
        for _conflict, var in self._visible_items():
            var.set("__skip__")

    def _set_desc(self, value):
        for conflict, var in self._visible_items():
            if conflict.get("kind") == "desc":
                var.set(value)

    def _confirm(self):
        choices = {}
        for conflict, var in zip(self.conflicts, self.vars):
            value = var.get()
            if conflict.get("kind") == "desc":
                choices[conflict["key"]] = {
                    "__new__": "new", "__skip__": "clear"}.get(value, "old")
            else:
                choices[conflict["key"]] = None if value == "__skip__" else value
        self.result = choices
        self._close()

    def _cancel(self):
        self.result = None
        self._close()

    def _close(self):
        try:
            self.canvas.unbind_all("<MouseWheel>")
        except tk.TclError:
            pass
        self.grab_release()
        self.destroy()


class HelpWindow(tk.Toplevel):
    """面向使用者的帮助窗口。"""

    def __init__(self, parent, on_manage=None):
        super().__init__(parent)
        self._on_manage = on_manage
        self.title("使用帮助")
        self.geometry("760x640")
        self.minsize(640, 480)
        self.transient(parent)
        outer = ttk.Frame(self, padding=(16, 12))
        outer.pack(fill="both", expand=True)
        text = tk.Text(outer, wrap="word", font=("Microsoft YaHei UI", 10),
                       relief="flat", padx=6, pady=4, background="#ffffff")
        scroll = ttk.Scrollbar(outer, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        text.tag_configure("h1", font=("Microsoft YaHei UI", 13, "bold"),
                           spacing1=4, spacing3=8)
        text.tag_configure("h2", font=("Microsoft YaHei UI", 11, "bold"),
                           spacing1=12, spacing3=4)
        text.tag_configure("body", font=("Microsoft YaHei UI", 10),
                           lmargin1=8, lmargin2=8, spacing3=3)
        text.tag_configure("bullet", font=("Microsoft YaHei UI", 10),
                           lmargin1=22, lmargin2=38, spacing3=3)
        text.tag_configure("example", font=("Microsoft YaHei UI", 9),
                           background="#f2f4f6", lmargin1=30, lmargin2=30,
                           spacing1=3, spacing3=8)
        self._fill(text)
        text.configure(state="disabled")
        bottom = ttk.Frame(self)
        bottom.pack(fill="x", padx=16, pady=(0, 12))
        ttk.Button(bottom, text="管理脉冲卡型号…",
                   command=self._manage_models).pack(side="left")
        ttk.Button(bottom, text="知道了", command=self.destroy).pack(side="right")
        self.update_idletasks()
        self.geometry(f"+{parent.winfo_rootx() + 70}+{parent.winfo_rooty() + 40}")

    def _manage_models(self):
        if self._on_manage:
            self._on_manage(self)

    def _fill(self, text):
        def add(content="", tag="body"):
            text.insert("end", content + "\n", tag)

        add("IO / 报警表生成器 — 使用帮助", "h1")
        add("根据工程里的两个头文件，自动生成上位机使用的三张表：")
        add("alarm.h → ErrorCode_App.csv（报警表）", "bullet")
        add("iodefine.h → InputDefine.csv（输入表）、OutputDefine.csv（输出表）", "bullet")
        add("生成的是 CSV 文件（GBK 编码），可直接导入上位机。")

        add("一、第一次使用（三步）", "h2")
        add("1. 点“浏览…”选择工程文件夹，或直接把文件夹拖进窗口。", "bullet")
        add("   程序会自动找到头文件，并识别总线/脉冲、主卡点数和扩展卡。", "bullet")
        add("2. 看一眼目录下方的识别结果，不对就手动修改。", "bullet")
        add("3. 点“生成预览”检查表格，确认后点“导出 CSV…”。", "bullet")

        add("二、各项含义", "h2")
        add("采集类型", "body")
        add("· 总线型：IO 地址连续（310、311、312…）。", "bullet")
        add("· 脉冲型：每张扩展卡地址间隔 8（310 → 318 → 326）。", "bullet")
        add("识别不准时可以手动切换。", "bullet")

        add("脉冲卡型号", "body")
        add("选择控制卡型号（G/P/E 系列），自动带出主卡输入/输出点数。", "bullet")
        add("选“自动”时由程序根据工程推断。", "bullet")

        add("主卡输入 / 主卡输出", "body")
        add("控制卡板子本身自带的 IO 点数，例如 HMC-P16 是 60 入 / 30 出。", "bullet")
        add("它决定“从第几个点开始算扩展卡”。", "bullet")
        add("总线型老工程识别不到时，可直接在这里手动填写；留空表示未知。", "bullet")

        add("输入卡容量 / 输出卡容量", "body")
        add("每张扩展卡的点数，按卡的顺序填写，多张卡用逗号分隔。", "bullet")
        add("一张 16 点卡 + 一张 32 点卡 → 输出卡容量填 16,32", "example")
        add("留空表示该方向没有扩展卡。", "bullet")
        add("总线型的 EtherCAT IO 卡也按 BSP 里的卡顺序填写。", "bullet")

        add("生成方式", "body")
        add("· 全新生成：新项目从零生成三张表。", "bullet")
        add("· 增量更新：保留已有表（手工改过的描述不会丢），只补新增点位。", "bullet")
        add("  下面的“已有表格目录”选择旧表所在的文件夹。", "bullet")
        add("  新增点的 Key 会自动沿用旧表写法（如 1#X1、EY1、EX1(1)、X1）。", "bullet")
        add("  旧表描述与工程对不上时，默认保留旧表，不会自动覆盖。", "bullet")

        add("自动补全空白描述", "body")
        add("只把空着的描述补上，不会覆盖已经写好的内容。", "bullet")

        add("冲突时弹窗选择", "body")
        add("勾选后，以下情况会弹窗逐项确认：", "bullet")
        add("· 多个定义抢同一个点；", "bullet")
        add("· 注释写了废弃/无用/预留；", "bullet")
        add("· 增量更新时，旧表描述与工程描述明显不符。", "bullet")
        add("描述差异可逐条选：保留原表 / 采用工程 / 清空；弹窗里有批量按钮。", "bullet")
        add("弹窗顶部可按报警表 / 输入表 / 输出表筛选，批量按钮只作用于当前列表。", "bullet")
        add("只是措辞不同（如“A端子视觉”与“前端子视觉”）不会弹窗。", "bullet")
        add("不勾选时：冲突优先保留有效定义；废弃点清空描述；旧表描述一律保留。", "bullet")

        add("生成内容", "body")
        add("只勾选需要的表；某张表失败不影响其他表，导出也只写成功且勾选的表。", "bullet")

        add("三、常见用法", "h2")
        add("· 新项目第一次：选“全新生成”，三张表都勾上。", "bullet")
        add("· 老项目增加点位：选“增量更新”，指向旧表文件夹，生成预览后导出。", "bullet")
        add("· 只想更新输入表：生成内容只勾“输入表”。", "bullet")
        add("· 已有表格路径不确定：先“生成预览”，程序会提示匹配度再决定。", "bullet")

        add("四、预览里的提示", "h2")
        add("· 红色行：超出配置容量的点，请核对扩展卡数量或 BSP 配置。", "bullet")
        add("· “未生成”：缺少对应头文件或解析失败，日志里有原因。", "bullet")
        add("· 日志区：说明本次做了什么、跳过了什么、有多少冲突或占位点。", "bullet")

        add("五、文件说明", "h2")
        add("· 输出：ErrorCode_App.csv、InputDefine.csv、OutputDefine.csv。", "bullet")
        add("· 覆盖同名文件前会自动备份为 .bak。", "bullet")

        add("六、型号配置", "h2")
        add("内置型号来自公司产品选型表。参数有更新或需要新增型号时，", "bullet")
        add("点下方“管理脉冲卡型号…”：可新增、修改，或恢复出厂配置。", "bullet")
        add("该入口放在帮助里，避免日常误触。", "bullet")


class CardModelManager(tk.Toplevel):
    """脉冲卡型号管理：新增、修改、删除自定义型号、恢复出厂。"""

    def __init__(self, parent, on_change=None):
        super().__init__(parent)
        self.title("脉冲卡型号管理")
        self.geometry("760x480")
        self.minsize(640, 400)
        self.transient(parent)
        self.on_change = on_change
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(
            outer,
            text="内置型号可修改但不可删除；“恢复出厂”会还原全部内置参数并删除自定义型号。",
            style="Hint.TLabel").pack(anchor="w", pady=(0, 8))
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        columns = ("name", "axes", "in_main", "out_main", "status")
        headings = {"name": "型号", "axes": "轴数", "in_main": "主卡输入",
                    "out_main": "主卡输出", "status": "来源"}
        widths = {"name": 240, "axes": 70, "in_main": 100, "out_main": 100,
                  "status": 90}
        self.tree = ttk.Treeview(body, columns=columns, show="headings",
                                 selectmode="browse")
        for col in columns:
            self.tree.heading(col, text=headings[col])
            self.tree.column(col, width=widths[col],
                             anchor="w" if col == "name" else "center")
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _event: self._edit())
        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="新增…", command=self._add).pack(side="left")
        ttk.Button(buttons, text="编辑…", command=self._edit).pack(side="left", padx=8)
        ttk.Button(buttons, text="删除", command=self._delete).pack(side="left")
        ttk.Button(buttons, text="恢复出厂…", command=self._restore).pack(
            side="left", padx=(24, 0))
        ttk.Button(buttons, text="关闭", command=self.destroy).pack(side="right")
        self._refresh()
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        for name in core.pulse_card_models():
            spec = core.PULSE_CARD_SPECS[name]
            self.tree.insert("", "end", iid=name,
                             values=(name, spec["axes"], spec["in_main"],
                                     spec["out_main"], core.card_spec_status(name)))

    def _selected(self):
        selection = self.tree.selection()
        return selection[0] if selection else None

    def _add(self):
        CardModelEditor(self, None, self._saved)

    def _edit(self):
        name = self._selected()
        if not name:
            messagebox.showwarning(APP_TITLE, "请先选择一个型号", parent=self)
            return
        CardModelEditor(self, name, self._saved)

    def _delete(self):
        name = self._selected()
        if not name:
            messagebox.showwarning(APP_TITLE, "请先选择一个型号", parent=self)
            return
        if name in core.BUILTIN_CARD_SPECS:
            messagebox.showinfo(
                APP_TITLE, "内置型号不能删除。\n如需还原参数，请用“恢复出厂”。",
                parent=self)
            return
        if not messagebox.askyesno("删除型号",
                                   f"确定删除自定义型号 {name} 吗？", parent=self):
            return
        core.PULSE_CARD_SPECS.pop(name, None)
        self._persist()
        self._refresh()
        self._notify()

    def _restore(self):
        if not messagebox.askyesno(
                "恢复出厂",
                "将还原所有内置型号参数，并删除全部自定义型号。\n确定继续吗？",
                parent=self, default=messagebox.NO):
            return
        core.reset_card_specs()
        self._refresh()
        self._notify()

    def _saved(self):
        self._persist()
        self._refresh()
        self._notify()

    def _persist(self):
        if not core.save_card_specs():
            messagebox.showwarning(
                APP_TITLE, "配置已应用，但保存到磁盘失败（下次启动可能丢失）。",
                parent=self)

    def _notify(self):
        if self.on_change:
            self.on_change()


class CardModelEditor(tk.Toplevel):
    """新增/编辑单个型号。"""

    def __init__(self, parent, name, on_saved):
        super().__init__(parent)
        self.title("编辑型号" if name else "新增型号")
        self.geometry("440x315")
        self.resizable(False, False)
        self.transient(parent)
        self.on_saved = on_saved
        self.original = name
        spec = core.PULSE_CARD_SPECS.get(name, {}) if name else {}
        self.name_var = tk.StringVar(value=name or "")
        self.axes_var = tk.StringVar(value=str(spec.get("axes", 0)))
        self.in_var = tk.StringVar(value=str(spec.get("in_main", 0)))
        self.out_var = tk.StringVar(value=str(spec.get("out_main", 0)))

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill="both", expand=True)
        entries = [("型号名称", self.name_var, True),
                   ("轴数", self.axes_var, False),
                   ("主卡输入", self.in_var, False),
                   ("主卡输出", self.out_var, False)]
        for index, (label, var, is_name) in enumerate(entries):
            ttk.Label(outer, text=label).grid(row=index, column=0, sticky="e", pady=6)
            if is_name:
                widget = ttk.Entry(outer, textvariable=var, width=30)
                if self.original is not None:
                    widget.configure(state="readonly")
            else:
                widget = ttk.Spinbox(outer, from_=0, to=128, width=10,
                                     textvariable=var)
            widget.grid(row=index, column=1, sticky="w", padx=(10, 0))
        ttk.Label(
            outer,
            text="型号名称用于工程路径/配置中的自动识别；轴数 0~64，主卡点数 0~128。",
            style="Hint.TLabel", wraplength=400).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(4, 0))
        buttons = ttk.Frame(outer)
        buttons.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        ttk.Button(buttons, text="保存", style="Accent.TButton",
                   command=self._save).pack(side="right")
        ttk.Button(buttons, text="取消", command=self.destroy).pack(
            side="right", padx=8)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _save(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showwarning(APP_TITLE, "请输入型号名称", parent=self)
            return
        if self.original is None:
            lowered = name.lower()
            if any(existing.lower() == lowered for existing in core.PULSE_CARD_SPECS):
                messagebox.showwarning(APP_TITLE, "该型号已存在", parent=self)
                return
        try:
            axes = int(self.axes_var.get())
            in_main = int(self.in_var.get())
            out_main = int(self.out_var.get())
        except (tk.TclError, ValueError):
            messagebox.showwarning(APP_TITLE, "轴数和主卡点数必须是整数", parent=self)
            return
        if self.original in core.BUILTIN_CARD_SPECS:
            series = core.BUILTIN_CARD_SPECS[self.original]["series"]
        elif self.original is not None:
            series = core.PULSE_CARD_SPECS[self.original].get("series", "自定义")
        else:
            series = "自定义"
        try:
            spec = core.normalize_card_spec(
                name, dict(series=series, axes=axes,
                           in_main=in_main, out_main=out_main))
        except ValueError as exc:
            messagebox.showwarning(APP_TITLE, str(exc), parent=self)
            return
        core.PULSE_CARD_SPECS[name] = spec
        self.on_saved()
        self.destroy()


class App(_BaseTk):
    def __init__(self):
        super().__init__()
        core.load_card_specs()
        self.title(APP_TITLE)
        self.geometry("1000x780")
        self.minsize(900, 650)
        self.result = None
        self.result_folder = None
        self.result_signature = None
        self.export_dir = None      # 最近一次导出 CSV 的目录
        self.project_root = None
        self.detection = None
        self.detected_folder = None
        self.main_unknown = False
        self.drop_enabled = False

        self._init_style()
        self._init_vars()
        self._build_ui()
        self._load_config()
        self._bind_param_traces()
        self._update_type_state()
        self._update_mode_state()
        if DND_AVAILABLE:
            try:
                self.drop_target_register(DND_FILES)
                self.dnd_bind("<<Drop>>", self._on_drop_event)
                self.drop_enabled = True
            except Exception:  # noqa: BLE001
                self.drop_enabled = False
        self.after(100, self._auto_detect)
        self.after(150, self._log_dnd_status)

    # ---------------- 样式 ----------------
    def _init_style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            style.theme_use("clam")
        base = ("Microsoft YaHei UI", 10)
        style.configure(".", font=base)
        style.configure("Treeview", font=("Microsoft YaHei UI", 9), rowheight=24)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 15, "bold"))
        style.configure("Hint.TLabel", foreground="#666666")
        style.configure("Ok.TLabel", foreground="#1a7f37")
        style.configure("Warn.TLabel", foreground="#b35900")
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"))

    # ---------------- 变量 ----------------
    def _init_vars(self):
        self.folder_var = tk.StringVar()
        self.type_var = tk.StringVar(value="bus")
        self.mode_var = tk.StringVar(value="fresh")
        self.existing_var = tk.StringVar()
        self.status_var = tk.StringVar(value="请选择工程目录")
        self.summary_var = tk.StringVar(value="")
        self.detect_var = tk.StringVar(value="尚未识别工程配置")
        self.fill_empty_var = tk.BooleanVar(value=True)
        self.conflict_popup_var = tk.BooleanVar(value=False)
        self.table_vars = {key: tk.BooleanVar(value=True) for key, _ in TABS}
        self.in_main_var = tk.StringVar(value="32")
        self.out_main_var = tk.StringVar(value="32")
        self.in_caps_var = tk.StringVar(value="32")
        self.out_caps_var = tk.StringVar(value="32,32")
        self.card_model_var = tk.StringVar(value="自动")
        self.card_hint_var = tk.StringVar(value="")
        # 用户是否手动改过卡参数；自动识别写入时不算
        self.params_edited = False
        self._applying_detection = False


    # ---------------- 布局 ----------------
    def _build_ui(self):
        outer = ttk.Frame(self, padding=(14, 10, 14, 8))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)

        header = ttk.Frame(outer)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(header, text="IO / 报警表生成器", style="Title.TLabel").pack(side="left")
        ttk.Label(header,
                  text="   alarm.h → ErrorCode_App.csv    iodefine.h → InputDefine.csv / OutputDefine.csv"
                       "    （支持把工程文件夹拖入窗口）",
                  style="Hint.TLabel").pack(side="left")
        ttk.Button(header, text="？ 帮助", command=self._show_help).pack(side="right")

        cfg = ttk.LabelFrame(outer, text=" 配置 ", padding=(12, 8, 12, 10))
        cfg.grid(row=1, column=0, sticky="ew")
        cfg.columnconfigure(1, weight=1)

        # 工程目录
        ttk.Label(cfg, text="工程目录").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(cfg, textvariable=self.folder_var).grid(
            row=0, column=1, sticky="ew", padx=8)
        ttk.Button(cfg, text="浏览…", width=8, command=self._browse_folder).grid(
            row=0, column=2, sticky="e")
        ttk.Button(cfg, text="自动识别", width=9, command=self._detect_and_apply).grid(
            row=0, column=3, sticky="e", padx=(6, 0))

        # 文件 / 识别状态
        self.file_status = ttk.Label(cfg, text="未检测", style="Hint.TLabel")
        self.file_status.grid(row=1, column=1, columnspan=3, sticky="w", padx=8, pady=(2, 0))
        self.detect_label = ttk.Label(cfg, textvariable=self.detect_var,
                                      style="Ok.TLabel", wraplength=880,
                                      justify="left")
        self.detect_label.grid(row=2, column=1, columnspan=3, sticky="w",
                               padx=8, pady=(2, 6))

        # 表格类型
        type_row = ttk.Frame(cfg)
        type_row.grid(row=3, column=0, columnspan=4, sticky="w", pady=2)
        ttk.Label(type_row, text="采集类型").pack(side="left")
        ttk.Radiobutton(type_row, text="总线型（地址连续）", value="bus",
                        variable=self.type_var, command=self._update_type_state).pack(
            side="left", padx=(10, 4))
        ttk.Radiobutton(type_row, text="脉冲型（每张卡 +8 地址）", value="pulse",
                        variable=self.type_var, command=self._update_type_state).pack(
            side="left", padx=(4, 0))

        # 卡参数：脉冲型用；总线型识别不到时也在这里手动兜底
        self.card_frame = ttk.Frame(cfg)
        self.card_frame.grid(row=4, column=0, columnspan=4, sticky="w", pady=(4, 6))

        model_label = ttk.Label(self.card_frame, text="脉冲卡型号")
        model_label.grid(row=0, column=0, sticky="e", padx=(0, 4))
        self.card_combo = ttk.Combobox(
            self.card_frame, textvariable=self.card_model_var, state="readonly",
            width=14, values=["自动"] + core.pulse_card_models())
        self.card_combo.grid(row=0, column=1, sticky="w")
        self.card_combo.bind("<<ComboboxSelected>>", self._on_card_model)
        model_hint = ttk.Label(self.card_frame, textvariable=self.card_hint_var,
                               style="Hint.TLabel")
        model_hint.grid(row=0, column=2, columnspan=8, sticky="w", padx=(10, 0))
        self.model_widgets = [model_label, self.card_combo, model_hint]

        specs = [("主卡输入", self.in_main_var), ("主卡输出", self.out_main_var)]
        for i, (label, var) in enumerate(specs):
            ttk.Label(self.card_frame, text=label).grid(
                row=1, column=i * 2, sticky="e", padx=(0 if i == 0 else 12, 4))
            ttk.Spinbox(self.card_frame, from_=0, to=256, width=5,
                        textvariable=var).grid(row=1, column=i * 2 + 1, sticky="w")

        ttk.Label(self.card_frame, text="输入卡容量").grid(
            row=1, column=4, sticky="e", padx=(16, 4))
        ttk.Entry(self.card_frame, textvariable=self.in_caps_var,
                  width=12).grid(row=1, column=5, sticky="w")
        ttk.Label(self.card_frame, text="输出卡容量").grid(
            row=1, column=6, sticky="e", padx=(16, 4))
        ttk.Entry(self.card_frame, textvariable=self.out_caps_var,
                  width=12).grid(row=1, column=7, sticky="w")
        self.card_param_hint = ttk.Label(self.card_frame, text="",
                                         style="Hint.TLabel")
        self.card_param_hint.grid(row=2, column=0, columnspan=8,
                                  sticky="w", pady=(4, 0))

        # 生成方式
        mode_row = ttk.Frame(cfg)
        mode_row.grid(row=5, column=0, columnspan=4, sticky="w", pady=2)
        ttk.Label(mode_row, text="生成方式").pack(side="left")
        ttk.Radiobutton(mode_row, text="全新生成", value="fresh",
                        variable=self.mode_var, command=self._update_mode_state).pack(
            side="left", padx=(10, 4))
        ttk.Radiobutton(mode_row, text="增量更新（导入已有表格）", value="merge",
                        variable=self.mode_var, command=self._update_mode_state).pack(
            side="left", padx=(4, 12))
        self.fill_empty_check = ttk.Checkbutton(
            mode_row, text="自动补全空白描述", variable=self.fill_empty_var)
        self.fill_empty_check.pack(side="left")
        self.conflict_popup_check = ttk.Checkbutton(
            mode_row, text="冲突时弹窗选择", variable=self.conflict_popup_var)
        self.conflict_popup_check.pack(side="left", padx=(12, 0))

        # 生成内容（三张表相互独立）
        table_row = ttk.Frame(cfg)
        table_row.grid(row=6, column=0, columnspan=4, sticky="w", pady=2)
        ttk.Label(table_row, text="生成内容").pack(side="left")
        for key, label in TABS:
            ttk.Checkbutton(table_row, text=label,
                            variable=self.table_vars[key]).pack(side="left", padx=(10, 0))
        ttk.Label(table_row, text="（可只生成其中一张，某张失败不影响其他表）",
                  style="Hint.TLabel").pack(side="left", padx=(12, 0))

        self.existing_row = ttk.Frame(cfg)
        self.existing_row.grid(row=7, column=0, columnspan=4, sticky="ew", pady=(2, 0))
        self.existing_row.columnconfigure(1, weight=1)
        ttk.Label(self.existing_row, text="已有表格目录").grid(row=0, column=0, sticky="w")
        self.existing_entry = ttk.Entry(self.existing_row, textvariable=self.existing_var)
        self.existing_entry.grid(row=0, column=1, sticky="ew", padx=8)
        self.existing_browse = ttk.Button(
            self.existing_row, text="浏览…", width=8, command=self._browse_existing)
        self.existing_browse.grid(row=0, column=2, sticky="e")

        # ---- 操作区 ----
        actions = ttk.Frame(outer)
        actions.grid(row=2, column=0, sticky="ew", pady=(10, 8))
        self.btn_generate = ttk.Button(actions, text="生成预览", style="Accent.TButton",
                                       command=self._generate)
        self.btn_generate.pack(side="left")
        self.btn_export = ttk.Button(actions, text="导出 CSV…", command=self._export,
                                     state="disabled")
        self.btn_export.pack(side="left", padx=8)
        ttk.Button(actions, text="打开目录", command=self._open_dir).pack(side="left")
        self.summary_label = ttk.Label(actions, textvariable=self.summary_var,
                                       style="Ok.TLabel")
        self.summary_label.pack(side="left", padx=14)

        # ---- 预览 ----
        self.notebook = ttk.Notebook(outer)
        self.notebook.grid(row=3, column=0, sticky="nsew")
        self.trees, self.frames = {}, {}
        for key, label in TABS:
            frame = ttk.Frame(self.notebook)
            self.notebook.add(frame, text=label)
            self.frames[key] = frame
            self.trees[key] = self._make_tree(frame, key)

        # ---- 日志 ----
        log_frame = ttk.LabelFrame(outer, text=" 日志 ", padding=(8, 6))
        log_frame.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        self.log_text = tk.Text(log_frame, height=6, wrap="word",
                                font=("Microsoft YaHei UI", 9), relief="flat",
                                background="#f7f7f7")
        scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.log_text.tag_configure("warn", foreground="#b35900")
        self.log_text.tag_configure("error", foreground="#c62828")
        self.log_text.tag_configure("ok", foreground="#1a7f37")
        self.log_text.configure(state="disabled")

    def _make_tree(self, parent, key):
        if key == "alarm":
            cols = (("key", "Key", 70), ("desc", "描述", 520),
                    ("addr", "地址", 90), ("bit", "位", 60))
        else:
            cols = (("id", "ID", 70), ("key", "Key", 110), ("desc", "描述", 470),
                    ("addr", "地址", 90), ("bit", "位", 60))
        container = ttk.Frame(parent)
        container.pack(fill="both", expand=True)
        tree = ttk.Treeview(container, columns=[c[0] for c in cols],
                            show="headings", selectmode="browse")
        for cid, title, width in cols:
            tree.heading(cid, text=title)
            anchor = "w" if cid == "desc" else "center"
            tree.column(cid, width=width, anchor=anchor, stretch=(cid == "desc"))
        tree.tag_configure("overflow", background="#fff1f0", foreground="#c62828")
        yscroll = ttk.Scrollbar(container, orient="vertical", command=tree.yview)
        xscroll = ttk.Scrollbar(container, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        container.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)
        return tree

    # ---------------- 状态联动 ----------------
    def _on_card_model(self, _event=None):
        spec = core.PULSE_CARD_SPECS.get(self.card_model_var.get())
        self._applying_detection = True
        try:
            if spec:
                self.in_main_var.set(spec["in_main"])
                self.out_main_var.set(spec["out_main"])
                self.card_hint_var.set(f"{spec['axes']} 轴")
                self.main_unknown = False
            else:
                self.card_hint_var.set("")
        finally:
            self._applying_detection = False
        self.params_edited = False

    def _bind_param_traces(self):
        """卡参数被用户改动后，视为手动指定，不再被自动识别结果盖住。"""
        for var in (self.in_main_var, self.out_main_var,
                    self.in_caps_var, self.out_caps_var):
            var.trace_add("write", self._on_card_param_edit)

    def _on_card_param_edit(self, *_args):
        if self._applying_detection:
            return
        self.params_edited = True

    def _update_type_state(self):
        pulse = self.type_var.get() == "pulse"
        self.card_combo.configure(state="readonly" if pulse else "disabled")
        for widget in self.model_widgets:
            if pulse:
                widget.grid()
            else:
                widget.grid_remove()
        self.card_param_hint.configure(
            text=("扩展卡按卡顺序填写容量，多张卡用逗号分隔（如 16,32）；留空表示无扩展卡"
                  if pulse else
                  "总线型：主卡点数与 IO 卡容量可手动填写；留空表示未知，"
                  "地址仍按连续规则生成"))

    def _update_mode_state(self):
        merge = self.mode_var.get() == "merge"
        state = "normal" if merge else "disabled"
        self.existing_entry.configure(state=state)
        self.existing_browse.configure(state=state)
        self.fill_empty_check.configure(state=state)

    # ---------------- 目录选择 / 拖拽 ----------------
    def _browse_folder(self):
        folder = filedialog.askdirectory(title="选择工程目录",
                                         initialdir=self.folder_var.get() or os.getcwd())
        if folder:
            self.folder_var.set(os.path.normpath(folder))
            self.project_root = None
            self._auto_detect(auto_mode=True)

    def _browse_existing(self):
        folder = filedialog.askdirectory(title="选择已有表格目录",
                                         initialdir=self.existing_var.get() or os.getcwd())
        if folder:
            self.existing_var.set(os.path.normpath(folder))

    def _log_dnd_status(self):
        if self.drop_enabled:
            self._log("拖拽已启用：可直接把工程文件夹拖入窗口", "ok")
        else:
            self._log("拖拽不可用（tkdnd 未加载）：请用“浏览…”选择工程目录", "warn")

    def _on_drop_event(self, event):
        try:
            paths = [path for path in self.tk.splitlist(event.data) if path]
        except Exception:  # noqa: BLE001
            paths = [event.data]
        if paths:
            self.after(10, lambda: self._on_drop(paths))
        return getattr(event, "action", None) or "copy"

    def _on_drop(self, paths):
        if not paths:
            return
        path = paths[0]
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        if core.is_drive_root(folder):
            messagebox.showwarning(APP_TITLE, "请拖入具体的工程文件夹，而不是整个磁盘")
            return
        self.folder_var.set(os.path.normpath(folder))
        self.project_root = None
        self._auto_detect(auto_mode=True)
        self._generate()

    # ---------------- 工程识别 ----------------
    def _auto_detect(self, auto_mode=False):
        folder = self.folder_var.get().strip()
        if not folder or not os.path.isdir(folder):
            return
        if core.is_drive_root(folder):
            self.file_status.configure(
                text="请选择具体的工程文件夹（不能是磁盘根目录）", style="Warn.TLabel")
            self.detect_var.set("")
            return
        self.status_var.set("正在识别工程…")
        self.update_idletasks()
        detection = core.detect_project(folder)
        self.detection = detection
        if detection["root"] and (auto_mode or not self.project_root):
            self.project_root = detection["root"]

        parts = []
        if detection["alarm_path"]:
            try:
                _, enc = core.read_text(detection["alarm_path"])
            except OSError:
                enc = "?"
            parts.append(f"✔ {os.path.basename(detection['alarm_path'])} [{enc}]")
        else:
            parts.append("✘ 未找到 alarm.h")
        if detection["iodefine_path"]:
            try:
                _, enc = core.read_text(detection["iodefine_path"])
            except OSError:
                enc = "?"
            parts.append(f"✔ {os.path.basename(detection['iodefine_path'])} [{enc}]")
        else:
            parts.append("✘ 未找到 iodefine.h")
        self.file_status.configure(
            text="    ".join(parts),
            style="Ok.TLabel" if (detection["alarm_path"] and detection["iodefine_path"])
            else "Warn.TLabel")

        self.detect_var.set(self._detection_text(detection))
        warning = (detection["type"] is None or
                   (detection["type"] == "pulse" and
                    (detection["in_main"] is None or detection["out_main"] is None)))
        self.detect_label.configure(style="Warn.TLabel" if warning else "Ok.TLabel")
        if auto_mode:
            self._apply_detection(detection)
            self._log("已识别：" + self._detection_text(detection))
            for note in detection["notes"]:
                self._log("⚠ " + note, "warn")

    @staticmethod
    def _detection_text(detection):
        def num(value):
            return "?" if value is None else str(value)

        if detection["type"]:
            text = TYPE_NAMES.get(detection["type"], detection["type"])
        else:
            text = "类型未识别"
        source = detection.get("source")
        if source:
            text += f"（BSP：{os.path.basename(source)}）"
        elif detection.get("structure"):
            text += "（工程结构）"
        if detection["type"] == "pulse":
            text += (f" · 主卡 输入{num(detection['in_main'])}/输出{num(detection['out_main'])}"
                     f" · 扩展输入 {detection['in_caps'] or '无'}"
                     f" · 扩展输出 {detection['out_caps'] or '无'}")
            if detection["in_main"] is None or detection["out_main"] is None:
                text += "（主卡点数未知，请手动填写）"
        elif detection["type"] == "bus":
            text += (f" · 主卡 输入{num(detection['in_main'])}/输出{num(detection['out_main'])}"
                     f" · IO 卡 输入 {detection['in_caps'] or '无'} 输出 {detection['out_caps'] or '无'}")
            if detection["in_main"] is None or detection["out_main"] is None:
                text += "（主卡点数未知，可在下方手动填写）"
        if detection.get("card_model"):
            text += f" · 卡型号 {detection['card_model']}"
        return text

    def _apply_detection(self, detection):
        folder = self.folder_var.get().strip()
        new_folder = folder != self.detected_folder
        self._applying_detection = True
        try:
            if detection["type"]:
                self.type_var.set(detection["type"])
                self._update_type_state()

            if detection["type"] == "pulse":
                for key, var in (("in_main", self.in_main_var),
                                 ("out_main", self.out_main_var)):
                    value = detection[key]
                    if value is not None:
                        var.set(value)
                    elif new_folder:
                        var.set(0)      # 未知主卡点数时置 0，避免沿用上一个工程的值
                in_caps = list(detection["in_caps"])
                out_caps = list(detection["out_caps"])
                self.in_caps_var.set(",".join(str(v) for v in in_caps))
                self.out_caps_var.set(",".join(str(v) for v in out_caps))
                self.main_unknown = (detection["in_main"] is None or
                                     detection["out_main"] is None)
                if detection.get("card_model"):
                    self.card_model_var.set(detection["card_model"])
                    spec = core.PULSE_CARD_SPECS.get(detection["card_model"])
                    self.card_hint_var.set(f"{spec['axes']} 轴" if spec else "")
                elif new_folder:
                    self.card_model_var.set("自动")
                    self.card_hint_var.set("")
            elif detection["type"] == "bus":
                # 自动识别的值只作为默认值填入，识别不到时留空供手动填写
                for key, var in (("in_main", self.in_main_var),
                                 ("out_main", self.out_main_var)):
                    value = detection[key]
                    if value is not None:
                        var.set(value)
                    elif new_folder:
                        var.set("")     # 留空 = 未知，避免沿用上一个工程的值
                self.in_caps_var.set(
                    ",".join(str(v) for v in detection["in_caps"]))
                self.out_caps_var.set(
                    ",".join(str(v) for v in detection["out_caps"]))
            else:
                self.main_unknown = False
                if new_folder:
                    # 工程结构和 BSP 都没识别出来：清空卡参数，避免沿用上一个工程的值
                    self.in_main_var.set("")
                    self.out_main_var.set("")
                    self.in_caps_var.set("")
                    self.out_caps_var.set("")
                    self.params_edited = False
            if detection["type"]:
                self.params_edited = False
        finally:
            self._applying_detection = False
        self.detected_folder = folder

        folder = self.folder_var.get().strip()
        has_tables = any(os.path.isfile(os.path.join(folder, name))
                         for name in ("ErrorCode_App.csv", "InputDefine.csv",
                                      "OutputDefine.csv"))
        self.existing_var.set(folder)
        self.mode_var.set("merge" if has_tables else "fresh")
        self._update_mode_state()

    def _detect_and_apply(self):
        self._auto_detect(auto_mode=True)

    # ---------------- 生成 ----------------
    @staticmethod
    def _existing_tables(base_dir, selected):
        found, missing = [], []
        for key in selected:
            path = core.find_file_ci(base_dir, core.TABLE_FILENAMES[key])
            (found if os.path.isfile(path) else missing).append(key)
        return found, missing

    @staticmethod
    def _assess_existing(target, base_dir, base_kwargs, selected):
        """用全新生成的表与已有表比对槽位匹配度。"""
        preview = core.generate(
            target, project_type=base_kwargs["project_type"],
            card_cfg=base_kwargs["card_cfg"], mode="fresh", tables=selected)
        assessments = []
        for key in selected:
            if preview["status"].get(key) != "ok":
                continue
            path = core.find_file_ci(base_dir, core.TABLE_FILENAMES[key])
            if not os.path.isfile(path):
                continue
            try:
                _, old_rows = core.read_csv_table(path)
            except Exception:  # noqa: BLE001
                continue
            stats = core.assess_merge(old_rows, preview["tables"][key])
            assessments.append((key, stats, core.merge_verdict(stats)))
        return assessments

    def _confirm_mismatch(self, issues):
        labels = dict(TABS)
        lines = []
        for key, stats in issues:
            line = (f"{labels[key]}：已有点位 {stats['existing']}，"
                    f"匹配 {stats['common']}（{stats['overlap'] * 100:.0f}%）")
            if stats["desc_compared"]:
                line += (f"，描述相同 {stats['desc_same']}/"
                         f"{stats['desc_compared']}")
            lines.append(line)
        message = ("已有表格与当前工程匹配度低或描述差异很大：\n\n"
                   + "\n".join(lines) +
                   "\n\n可能选错了“已有表格目录”。"
                   "继续会保留原表内容并合并新点位；取消可返回修改路径。\n\n"
                   "是否继续增量合并？")
        return messagebox.askyesno("已有表格可能不匹配", message,
                                   parent=self, default=messagebox.NO)

    @staticmethod
    def _parse_caps(text):
        text = (text or "").replace("，", ",").replace(" ", ",")
        caps = []
        for part in text.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                value = int(part)
            except ValueError:
                raise ValueError(f"扩展卡容量格式错误：{part}")
            if not 1 <= value <= 128:
                raise ValueError(f"扩展卡容量 {value} 超出 1~128")
            caps.append(value)
        return caps

    def _card_cfg(self):
        if self.type_var.get() == "pulse":
            try:
                in_main = int(self.in_main_var.get())
                out_main = int(self.out_main_var.get())
            except (tk.TclError, ValueError):
                raise ValueError("主卡输入/输出点数必须是整数")
            cfg = dict(in_main=in_main, out_main=out_main,
                       in_caps=self._parse_caps(self.in_caps_var.get()),
                       out_caps=self._parse_caps(self.out_caps_var.get()))
            if self.main_unknown:
                cfg["capacity_unknown"] = True
            return cfg

        # 总线型：识别成功且用户没改过参数时，直接采用识别结果（防止输入框里的
        # 旧值干扰）；用户手动改过，则以输入框为准。留空表示未知。
        detection = self.detection or {}
        if detection.get("type") == "bus" and not self.params_edited:
            in_main = detection.get("in_main")
            out_main = detection.get("out_main")
            in_caps = list(detection.get("in_caps") or [])
            out_caps = list(detection.get("out_caps") or [])
            cfg = dict(in_main=in_main, out_main=out_main,
                       in_caps=in_caps, out_caps=out_caps, from_bsp=True)
            if in_main is None or out_main is None:
                cfg["capacity_unknown"] = True
            return cfg

        try:
            in_main = self._optional_int(self.in_main_var)
            out_main = self._optional_int(self.out_main_var)
        except ValueError:
            raise ValueError("主卡输入/输出点数必须是整数，或留空表示未知")
        cfg = dict(in_main=in_main, out_main=out_main,
                   in_caps=self._parse_caps(self.in_caps_var.get()),
                   out_caps=self._parse_caps(self.out_caps_var.get()))
        if self.params_edited:
            cfg["from_bsp"] = True
            if in_main is None or out_main is None:
                cfg["capacity_unknown"] = True
        return cfg

    def _generate(self):
        folder = self.folder_var.get().strip()
        if not folder or not os.path.isdir(folder):
            messagebox.showwarning(APP_TITLE, "请先选择工程目录")
            return
        if core.is_drive_root(folder):
            messagebox.showwarning(APP_TITLE, "请选择具体的工程文件夹（不能是磁盘根目录）")
            return
        selected = [key for key, _ in TABS if self.table_vars[key].get()]
        if not selected:
            messagebox.showwarning(APP_TITLE, "请至少勾选一张要生成的表")
            return
        self._auto_detect()
        self._clear_log()
        used_choices = False
        try:
            card_cfg = self._card_cfg()
            target = self.project_root or folder
            base_dir = self.existing_var.get().strip() or folder
            base_kwargs = dict(
                project_type=self.type_var.get(),
                card_cfg=card_cfg,
                existing_dir=base_dir,
                fill_empty=self.fill_empty_var.get(),
                tables=selected,
                check_desc=self.conflict_popup_var.get())

            if self.mode_var.get() == "merge":
                found, missing = self._existing_tables(base_dir, selected)
                if not found:
                    if not messagebox.askyesno(
                            "未找到已有表格",
                            f"目录中未找到任何已有表格：\n{base_dir}\n\n"
                            "将按“全新生成”继续吗？\n"
                            "（如需保留原表，请选择正确的“已有表格目录”）",
                            parent=self, default=messagebox.NO):
                        return
                    self._log("增量更新：未找到任何已有表格，按全新生成", "warn")
                else:
                    self._log("增量更新：找到 " + "、".join(
                        core.TABLE_FILENAMES[key] for key in found), "ok")
                    if missing:
                        self._log("增量更新：未找到 " + "、".join(
                            core.TABLE_FILENAMES[key] for key in missing)
                            + "，这些表将按全新生成", "warn")
                    assessments = self._assess_existing(
                        target, base_dir, base_kwargs, selected)
                    labels = dict(TABS)
                    for key, stats, verdict in assessments:
                        self._log(
                            f"增量更新：{labels[key]}匹配 "
                            f"{stats['overlap'] * 100:.0f}%"
                            f"（已有 {stats['existing']} 点，"
                            f"匹配 {stats['common']} 点）",
                            "ok" if verdict == "ok" else "warn")
                    issues = [(key, stats) for key, stats, verdict in assessments
                              if verdict in ("warn", "danger")]
                    if issues and not self._confirm_mismatch(issues):
                        return

            result = core.generate(target, mode=self.mode_var.get(),
                                   progress=self._log, **base_kwargs)

            items = (result.get("conflicts", [])
                     + result.get("placeholders", [])
                     + result.get("desc_diffs", []))
            if self.conflict_popup_var.get() and items:
                dialog = ConflictDialog(self, items)
                self.wait_window(dialog)
                if dialog.result is not None:
                    self._clear_log()
                    result = core.generate(
                        target, mode=self.mode_var.get(), choices=dialog.result,
                        progress=self._log, **base_kwargs)
                    used_choices = True
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, str(exc))
            self._log("生成失败：" + str(exc), "error")
            return

        self.result = result
        self.result_folder = folder
        self.result_signature = self._current_signature()
        status = result.get("status", {})
        errors = result.get("errors", {})
        labels = dict(TABS)
        ok_tables = [key for key in selected if status.get(key) == "ok"]

        for warning in result["warnings"]:
            self._log("⚠ " + warning, "warn")
        for key, message in errors.items():
            self._log(f"✘ {labels.get(key, key)}：{message}", "error")
        self._fill_preview(result)
        self._save_config()

        info = result["info"]
        overflow = info.get("overflow_input", 0) + info.get("overflow_output", 0)
        skipped = info.get("skipped_input", 0) + info.get("skipped_output", 0)
        counts = {"alarm": info["alarm_rows"], "input": info["input_rows"],
                  "output": info["output_rows"]}
        parts = [f"{labels[key]} {counts[key]} 行" for key in ok_tables]
        if errors:
            parts.append(f"未生成 {len(errors)} 张")
        parts.append(f"警告 {len(result['warnings'])} 条")
        if overflow:
            parts.append(f"超限 {overflow} 点")
        if skipped:
            parts.append(f"跳过 {skipped} 点")
        if result.get("desc_diffs"):
            parts.append(f"描述差异 {len(result['desc_diffs'])} 行")
        self.summary_var.set(" · ".join(parts))
        self.summary_label.configure(
            style="Warn.TLabel"
            if (overflow or skipped or errors or result.get("desc_diffs"))
            else "Ok.TLabel")
        self.status_var.set("生成完成，可导出" if ok_tables else "生成失败")
        self.btn_export.configure(state="normal" if ok_tables else "disabled")
        if ok_tables:
            self._log(f"生成完成：轴 {info['axes']} 个；已生成 "
                      + "、".join(labels[key] for key in ok_tables), "ok")
        if errors:
            detail = "\n".join(f"· {labels.get(k, k)}：{v}" for k, v in errors.items())
            if ok_tables:
                messagebox.showwarning("部分表格未生成", detail + "\n\n其余表格已正常生成。")
            else:
                messagebox.showerror("生成失败", detail)
        conflicts = result.get("conflicts", [])
        if conflicts:
            self._log(f"冲突 {len(conflicts)} 处：" +
                      ("已按弹窗选择处理" if used_choices
                       else "按默认规则处理（优先保留非占位定义，全为占位则清空）"), "warn")
        placeholders = result.get("placeholders", [])
        if placeholders:
            self._log(
                f"疑似占位点 {len(placeholders)} 个（注释/段落含废弃、无用、预留等）：" +
                ("已按弹窗选择处理" if used_choices
                 else "默认按预留处理（已清空描述；勾选“冲突时弹窗选择”可逐项确认保留）"), "warn")
        desc_diffs = result.get("desc_diffs", [])
        if desc_diffs:
            updated = sum(result["stats"][k].get("desc_updated", 0)
                          for k in selected)
            cleared = sum(result["stats"][k].get("desc_cleared", 0)
                          for k in selected)
            if used_choices:
                msg = (f"描述不一致 {len(desc_diffs)} 行：已按弹窗选择处理"
                       f"（采用工程 {updated} 行、清空 {cleared} 行，其余保留原表）")
            else:
                msg = (f"描述不一致 {len(desc_diffs)} 行：默认保留原表描述"
                       f"（取消弹窗即按默认处理）")
            self._log(msg, "warn")
            for item in desc_diffs[:3]:
                self._log(
                    f"  · {item['label']} 原表「{item['old']}」/ 工程「{item['new']}」",
                    "warn")
            if len(desc_diffs) > 3:
                self._log(f"  · 另有 {len(desc_diffs) - 3} 行，详见弹窗", "warn")
        wording = result.get("desc_wording", 0)
        if wording:
            self._log(f"另有 {wording} 行仅措辞不同（相似度 ≥ 0.7），"
                      f"已保留原表、不弹窗", "ok")
        if overflow:
            self._log(f"⚠ 超出 BSP 容量的点：输入 {info['overflow_input']} 个，"
                      f"输出 {info['overflow_output']} 个（预览中标红，已按地址规则顺延）", "warn")
        if skipped:
            self._log(f"✘ 因地址越界/冲突跳过的点：输入 {info['skipped_input']} 个，"
                      f"输出 {info['skipped_output']} 个（详见上方提示）", "error")
        if self.type_var.get() == "pulse":
            self._log(f"扩展卡容量：输入 {card_cfg['in_caps'] or '无'}，"
                      f"输出 {card_cfg['out_caps'] or '无'}", "ok")
        if result["warnings"]:
            self._log(f"共 {len(result['warnings'])} 条提示，详见上方。", "warn")

    def _fill_preview(self, result):
        selected = set(result.get("selected") or [k for k, _ in TABS])
        status = result.get("status", {})
        for key, label in TABS:
            self.notebook.tab(self.frames[key],
                              state="normal" if key in selected else "hidden")
            tree = self.trees[key]
            tree.delete(*tree.get_children())
            rows = result["tables"][key]
            if key == "alarm":
                for row in rows:
                    tags = ("overflow",) if row.get("overflow") else ()
                    tree.insert("", "end", values=(row.get("key", ""), row.get("desc", ""),
                                                   row.get("addr", ""), row.get("bit", "")),
                                tags=tags)
            else:
                for row in rows:
                    tags = ("overflow",) if row.get("overflow") else ()
                    tree.insert("", "end", values=(row.get("id", ""), row.get("key", ""),
                                                   row.get("desc", ""), row.get("addr", ""),
                                                   row.get("bit", "")), tags=tags)
            text = (f"{label}（未生成）" if status.get(key) == "error"
                    else f"{label}（{len(rows)}）")
            self.notebook.tab(self.frames[key], text=text)

    # ---------------- 导出 ----------------
    def _current_signature(self):
        return (
            self.folder_var.get().strip(),
            self.project_root,
            self.type_var.get(),
            self.mode_var.get(),
            self.existing_var.get().strip(),
            self.fill_empty_var.get(),
            self.conflict_popup_var.get(),
            tuple(key for key, _ in TABS if self.table_vars[key].get()),
            self._int_or(self.in_main_var, -1),
            self._int_or(self.out_main_var, -1),
            self.in_caps_var.get().strip(),
            self.out_caps_var.get().strip(),
            self.card_model_var.get(),
        )

    def _export(self):
        if not self.result:
            messagebox.showinfo(APP_TITLE, "请先点击“生成预览”")
            return
        if self.result_signature != self._current_signature():
            if not messagebox.askyesno(
                    "设置已修改",
                    "生成参数或“已有表格目录”已经变化，当前预览不是最新结果。\n\n"
                    "是否重新生成预览后再导出？",
                    parent=self, default=messagebox.YES):
                return
            self._generate()
            if (not self.result or
                    self.result_signature != self._current_signature()):
                return
        status = self.result.get("status", {})
        export_keys = [key for key in self.result.get("selected", [])
                       if status.get(key) == "ok"]
        if not export_keys:
            messagebox.showwarning(APP_TITLE, "没有可导出的表格，请先解决生成错误")
            return
        initial = (self.export_dir if self.export_dir and os.path.isdir(self.export_dir)
                   else self.result_folder or os.getcwd())
        out_dir = filedialog.askdirectory(title="选择导出目录（通常为工程目录）",
                                          initialdir=initial)
        if not out_dir:
            return
        norm_dir = os.path.normpath(out_dir)
        targets = [os.path.join(norm_dir, core.TABLE_FILENAMES[key])
                   for key in export_keys]
        had_existing = any(os.path.isfile(path) for path in targets)
        labels = dict(TABS)
        failures = []
        try:
            written = core.export_tables(self.result, norm_dir, backup=True,
                                         keys=export_keys, errors=failures)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, f"导出失败：{exc}")
            return
        for key, message in failures:
            self._log(f"✘ {labels.get(key, key)}导出失败：{message}", "error")
        if not written:
            detail = "\n".join(f"· {labels.get(k, k)}：{msg}"
                               for k, msg in failures)
            messagebox.showerror("导出失败", detail or "没有可导出的表格")
            return
        names = "、".join(os.path.basename(p) for p in written)
        self.export_dir = norm_dir
        self._save_config()
        self._log("已导出：" + "，".join(written), "ok")
        lines = [f"已导出到：{out_dir}", "", names, ""]
        if failures:
            lines.append("导出失败：" + "；".join(
                f"{labels.get(k, k)}（{msg}）" for k, msg in failures))
            lines.append("")
        info = self.result.get("info", {})
        overflow = info.get("overflow_input", 0) + info.get("overflow_output", 0)
        skipped = info.get("skipped_input", 0) + info.get("skipped_output", 0)
        if overflow or skipped:
            lines.append(f"注意：超限 {overflow} 点，跳过 {skipped} 点，详见日志。")
            lines.append("")
        errors = self.result.get("errors", {})
        if errors:
            lines.append("未导出：" + "、".join(
                f"{labels.get(k, k)}（{v}）" for k, v in errors.items()))
            lines.append("")
        stats = self.result["stats"]
        if self.mode_var.get() == "merge":
            for key in export_keys:
                item = stats[key]
                line = (f"{labels[key]}：新增 {item['added']} 行，"
                        f"补全描述 {item['filled']} 行，保留 {item['kept']} 行"
                        + (f"，未匹配 {item['orphan']} 行" if item["orphan"] else ""))
                if item.get("desc_updated"):
                    line += f"，采用工程描述 {item['desc_updated']} 行"
                if item.get("desc_cleared"):
                    line += f"，清空描述 {item['desc_cleared']} 行"
                kept_desc = (item.get("desc_diff", 0)
                             - item.get("desc_updated", 0)
                             - item.get("desc_cleared", 0))
                if kept_desc > 0:
                    line += f"，描述不一致保留原表 {kept_desc} 行"
                lines.append(line)
            lines.append("")
        if had_existing:
            lines.append("原文件已备份为 .bak")
        if failures:
            messagebox.showwarning("部分表格未导出", "\n".join(lines))
        else:
            messagebox.showinfo("导出完成", "\n".join(lines))

    def _open_dir(self):
        # 优先打开最近一次导出的目录；还没导出过时才退回工程目录
        target = self.export_dir
        if not (target and os.path.isdir(target)):
            target = self.folder_var.get().strip()
        if target and os.path.isdir(target):
            os.startfile(target)

    # ---------------- 日志 / 配置 / 帮助 ----------------
    def _log(self, message, tag=None):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n", tag or ())
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _load_config(self):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            return
        self.folder_var.set(cfg.get("folder", ""))
        self.type_var.set(cfg.get("type", "bus"))
        self.mode_var.set(cfg.get("mode", "fresh"))
        self.existing_var.set(cfg.get("existing", ""))
        self.export_dir = cfg.get("export_dir") or None
        self.conflict_popup_var.set(bool(cfg.get("conflict_popup", False)))
        model = cfg.get("card_model", "自动")
        if model != "自动" and model not in core.PULSE_CARD_SPECS:
            model = "自动"
        self.card_model_var.set(model)
        spec = core.PULSE_CARD_SPECS.get(model)
        if spec:
            self.card_hint_var.set(f"{spec['axes']} 轴")
        saved_tables = cfg.get("tables")
        if isinstance(saved_tables, list):
            for key, var in self.table_vars.items():
                var.set(key in saved_tables)
        for name, var in (("in_main", self.in_main_var),
                          ("out_main", self.out_main_var)):
            try:
                var.set(int(cfg.get(name, var.get())))
            except (TypeError, ValueError):
                pass
        if "in_caps" in cfg or "out_caps" in cfg:
            self.in_caps_var.set(str(cfg.get("in_caps", "32")))
            self.out_caps_var.set(str(cfg.get("out_caps", "32,32")))
        else:
            # 兼容旧配置：每卡点数 + 卡数量
            try:
                size = int(cfg.get("card_size", 32) or 32)
                in_count = int(cfg.get("in_cards", 1) or 0)
                out_count = int(cfg.get("out_cards", 2) or 0)
                self.in_caps_var.set(",".join([str(size)] * in_count))
                self.out_caps_var.set(",".join([str(size)] * out_count))
            except (TypeError, ValueError):
                pass
        self._update_mode_state()

    def _save_config(self):
        cfg = dict(folder=self.folder_var.get(), type=self.type_var.get(),
                   mode=self.mode_var.get(), existing=self.existing_var.get(),
                   export_dir=self.export_dir or "",
                   conflict_popup=self.conflict_popup_var.get(),
                   card_model=self.card_model_var.get(),
                   tables=[key for key, _ in TABS if self.table_vars[key].get()],
                   in_main=self._int_or(self.in_main_var, 32),
                   out_main=self._int_or(self.out_main_var, 32),
                   in_caps=self.in_caps_var.get().strip(),
                   out_caps=self.out_caps_var.get().strip())
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    @staticmethod
    def _int_or(var, default):
        try:
            return int(var.get())
        except (tk.TclError, ValueError):
            return default

    @staticmethod
    def _optional_int(var):
        """空字符串表示“未知”，返回 None；其他情况必须能转成整数。"""
        text = str(var.get()).strip()
        return int(text) if text else None

    def _show_help(self):
        window = getattr(self, "_help_window", None)
        if window is not None and window.winfo_exists():
            window.lift()
            window.focus_force()
            return
        self._help_window = HelpWindow(self, on_manage=self._open_card_manager)

    def _open_card_manager(self, parent):
        CardModelManager(parent, on_change=self._refresh_card_models)

    def _refresh_card_models(self):
        current = self.card_model_var.get()
        values = ["自动"] + core.pulse_card_models()
        self.card_combo.configure(values=values)
        if current not in values:
            current = "自动"
            self.card_model_var.set(current)
        spec = core.PULSE_CARD_SPECS.get(current)
        self._applying_detection = True
        try:
            if spec:
                self.in_main_var.set(spec["in_main"])
                self.out_main_var.set(spec["out_main"])
                self.card_hint_var.set(f"{spec['axes']} 轴")
            else:
                self.card_hint_var.set("")
        finally:
            self._applying_detection = False
        self.params_edited = False


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
