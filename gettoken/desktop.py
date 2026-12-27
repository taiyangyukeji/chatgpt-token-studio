"""Native Windows interface. All Tk operations stay on the UI thread."""
from datetime import datetime
import os
from pathlib import Path
import queue
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from .desktop_worker import LoginWorker, default_data_dir, default_output_dir
from .security import atomic_write
from .totp import CARD_FORMATS, decode_secret, parse_card
from .version import VERSION

BG = "#F3F6FB"
INK = "#17243B"
MUTED = "#6B7890"
BLUE = "#2563EB"
GREEN = "#16815D"
AMBER = "#B06B09"
RED = "#C34242"
GITHUB_URL = "https://github.com/taiyangyukeji/chatgpt-token-studio"
STEPS = ["解析卡密", "启动浏览器", "提交账号", "选择验证", "邮箱 / 2FA",
         "登录后等 10 秒", "保存完整内容"]
STEP_INDEX = {"opening": 1, "email": 2, "password": 3, "totp": 4,
              "mailbox": 4, "email_code": 4, "waiting": 5, "extract": 6}


def apply_window_icon(root, icon: Path):
    """设置窗口小图标，并立即同步任务栏大图标。"""
    try:
        root.iconbitmap(str(icon))
    except tk.TclError:
        pass
    apply_taskbar_icon(root, icon)


def apply_taskbar_icon(root, icon: Path):
    """Win32 WM_SETICON：Tk 映射窗口时会把大图标还原为内置图标。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetParent.argtypes = [ctypes.c_void_p]
        user32.GetParent.restype = ctypes.c_void_p
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                        ctypes.c_size_t, ctypes.c_size_t]
        user32.SendMessageW.restype = ctypes.c_size_t
        hwnd = ctypes.c_void_p(root.winfo_id())
        targets = [hwnd]
        wrapper = user32.GetParent(hwnd)
        if wrapper:
            targets.append(wrapper)
        handles = []
        for index, metric in ((0, 49), (1, 11)):  # ICON_SMALL, ICON_BIG
            side = user32.GetSystemMetrics(metric) or 32
            handle = user32.LoadImageW(None, str(icon), 1, side, side, 0x10)
            if not handle:
                continue
            handles.append(handle)
            for target in targets:
                user32.SendMessageW(target, 0x0080, index, handle)  # WM_SETICON
        root._icon_handles = handles
    except (OSError, AttributeError):
        pass


class TokenApp:
    def __init__(self, root, *, worker_factory=LoginWorker, data_dir=None, output_dir=None):
        self.root = root
        self.worker_factory = worker_factory
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.events = queue.Queue()
        self.worker = None
        self.busy = False
        self.closing = False
        self.raw_result = ""
        self.saved_path = None
        self.completed = []
        self.active_email = None
        self.active_succeeded = False
        self.stop_requested = False
        self.batch_total = 0
        self.batch_done = 0
        self.step_index = -1
        self.card = tk.StringVar()
        self.card_format = tk.StringVar(value=CARD_FORMATS["auto"])
        self.channel = tk.StringVar(value="Microsoft Edge")
        self.output_dir = tk.StringVar(value=str(output_dir or default_output_dir()))
        self.account = tk.StringVar(value="等待粘贴卡密")
        self.hint = tk.StringVar(value="支持四类卡密，可自动识别或手动选择格式。")
        self.status = tk.StringVar(value="准备就绪")
        self.current = tk.StringVar(value="粘贴卡密后，点击「开始提取」")
        self.result_meta = tk.StringVar(value="完整 session 原文 · 提取后自动保存 TXT")
        self.elapsed = tk.StringVar(value="")
        self.started_at = None
        self.root.title(f"ChatGPT Token Studio {VERSION}")
        self.root.configure(bg=BG)
        self.root.geometry("1160x900")
        self.root.minsize(1000, 880)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        assets = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "assets"
        icon = assets / "token.ico"
        if icon.exists():
            apply_window_icon(self.root, icon)
            # 窗口完成映射后 Tk 会改回内置图标，再设置一次任务栏图标。
            self.root.after(300, lambda: apply_taskbar_icon(self.root, icon))
        self.brand_logo = None
        try:
            logo = tk.PhotoImage(master=root, file=str(assets / "shandian.png"))
            self.brand_logo = logo.subsample(2, 2)
        except tk.TclError:
            pass  # Keep the brand name visible if the image is unavailable.
        self.brand_icon = None
        try:
            token_logo = tk.PhotoImage(master=root, file=str(assets / "token-brand.png"))
            self.brand_icon = token_logo.subsample(2, 2)
        except tk.TclError:
            pass
        self._styles()
        self._layout()
        self.card.trace_add("write", self._card_changed)
        self.card_format.trace_add("write", self._parse_preview)
        self.root.after(100, self.poll)

    def _styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(14, 9),
                        background="#EEF2F8", foreground=INK, borderwidth=0)
        style.map("TButton", background=[("active", "#DFE7F3"), ("disabled", "#F0F2F6")],
                  foreground=[("disabled", "#9AA6B8")])
        style.configure("Primary.TButton", background=BLUE, foreground="white",
                        font=("Microsoft YaHei UI", 11, "bold"), padding=(18, 12))
        style.map("Primary.TButton", background=[("active", "#1D4ED8"), ("disabled", "#BCCBEE")],
                  foreground=[("disabled", "white")])
        style.configure("TEntry", padding=10, fieldbackground="#F7F9FD", foreground=INK,
                        bordercolor="#DDE4EF", lightcolor="#DDE4EF", darkcolor="#DDE4EF")
        style.configure("TCombobox", padding=7, fieldbackground="#F7F9FD", foreground=INK)
        style.configure("TCheckbutton", background="white", foreground=MUTED,
                        font=("Microsoft YaHei UI", 9))
        style.configure("Blue.Horizontal.TProgressbar", background=BLUE, troughcolor="#E8EEF9",
                        borderwidth=0, thickness=5)

    def label(self, parent, text=None, *, variable=None, size=10, color=INK, bold=False, **kwargs):
        return tk.Label(parent, text=text, textvariable=variable, bg=parent.cget("bg"), fg=color,
                        font=("Microsoft YaHei UI", size, "bold" if bold else "normal"),
                        anchor="w", **kwargs)

    def link_label(self, parent, text, url, *, size=8, **kwargs):
        """蓝色下划线链接：单击后用系统默认浏览器打开 url。"""
        link = self.label(parent, text, size=size, color=BLUE, cursor="hand2",
                          justify="left", **kwargs)
        link.configure(font=("Microsoft YaHei UI", size, "underline"))
        link.bind("<Button-1>", lambda _event: self.open_url(url))
        link.bind("<Enter>", lambda _event: link.configure(fg="#1D4ED8"))
        link.bind("<Leave>", lambda _event: link.configure(fg=BLUE))
        return link

    def _layout(self):
        header = tk.Frame(self.root, bg=BG)
        header.grid(row=0, column=0, sticky="ew", padx=28, pady=(23, 18))
        if self.brand_logo:
            tk.Label(header, image=self.brand_logo, bg=BG, borderwidth=0).pack(side="left", padx=(0, 10))
        self.label(header, "闪电发卡", size=16, color=BLUE, bold=True).pack(side="left")
        tk.Frame(header, bg="#D4DEED", width=1, height=42).pack(side="left", padx=20)
        if self.brand_icon:
            tk.Label(header, image=self.brand_icon, bg=BG, borderwidth=0).pack(side="left", padx=(0, 10))
        self.label(header, "TOKEN STUDIO", size=16, color=BLUE, bold=True).pack(side="left")
        self.label(header, "ChatGPT完整登录Token本地提取，安全快捷放心。", size=10,
                   color=MUTED).pack(side="left", padx=(16, 0))
        self.badge = self.label(header, variable=self.status, size=10, color=BLUE, bold=True,
                                padx=14, pady=8)
        self.badge.configure(bg="#E6EEFF")
        self.badge.pack(side="right")

        body = tk.Frame(self.root, bg=BG)
        body.grid(row=1, column=0, sticky="nsew", padx=28)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg="white", padx=20, pady=18, width=338,
                        highlightbackground="#E2E8F2", highlightthickness=1)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        left.pack_propagate(False)
        self.label(left, "账号与提取", size=13, bold=True).pack(fill="x")
        card_heading = tk.Frame(left, bg="white")
        card_heading.pack(fill="x", pady=(17, 7))
        self.label(card_heading, "待提取卡密 · 一行一个", size=10, bold=True).pack(side="left")
        self.format_select = ttk.Combobox(left, textvariable=self.card_format,
                                         values=list(CARD_FORMATS.values()), state="readonly")
        self.format_select.pack(fill="x", pady=(0, 7))
        self.card_entry = self.text_box(left, height=5, font=("Consolas", 10), bg="#F7F9FD", expand=False)
        self.card_entry.configure(state="normal", wrap="none", undo=True)
        self.card_entry.bind("<<Modified>>", self._input_modified)
        self.card_entry.bind("<Control-a>", self._select_card)
        self.label(left, variable=self.hint, size=9, color=MUTED, wraplength=290, justify="left").pack(fill="x", pady=(7, 0))
        account_box = tk.Frame(left, bg="white")
        account_box.pack(fill="x", pady=(9, 0))
        self.label(account_box, variable=self.account, size=9, color=BLUE,
                   wraplength=270, justify="left").pack(fill="x")

        browser_row = tk.Frame(left, bg="white")
        browser_row.pack(fill="x", pady=(14, 0))
        self.label(browser_row, "浏览器", size=9, bold=True).pack(side="left", padx=(0, 8))
        self.browser_select = ttk.Combobox(browser_row, textvariable=self.channel, width=16,
                                          values=["Microsoft Edge", "Google Chrome"], state="readonly")
        self.browser_select.pack(side="right", fill="x", expand=True)
        buttons = tk.Frame(left, bg="white")
        buttons.pack(fill="x", pady=(13, 10))
        self.start_button = ttk.Button(buttons, text="开始提取", style="Primary.TButton", command=self.start,
                                       state="disabled")
        self.start_button.pack(side="left", fill="x", expand=True)
        self.stop_button = ttk.Button(buttons, text="停止", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=(8, 0))
        ttk.Separator(left).pack(fill="x", pady=(0, 9))
        self.label(left, "操作步骤", size=10, bold=True).pack(fill="x", pady=(0, 9))
        self.step_labels = []
        steps = tk.Frame(left, bg="white")
        steps.pack(fill="x")
        steps.columnconfigure((0, 1), weight=1)
        for index, name in enumerate(STEPS):
            row = tk.Frame(steps, bg="white")
            row.grid(row=index // 2, column=index % 2, sticky="w")
            marker = self.label(row, f"{index + 1:02d}", size=8, color="#A0AEC2", width=3)
            marker.pack(side="left")
            text = self.label(row, name, size=8, color=MUTED)
            text.pack(side="left")
            self.step_labels.append((marker, text))
        footer_info = tk.Frame(left, bg="white")
        footer_info.pack(side="bottom", fill="x", pady=(12, 0))
        self.label(footer_info, f"版本 v{VERSION}", size=8, color=MUTED).pack(anchor="w")
        self.label(footer_info, "支持系统：Windows 10 / 11（64 位）", size=8,
                   color=MUTED).pack(anchor="w", pady=(2, 0))
        self.github_link = self.link_label(footer_info, GITHUB_URL.replace("https://", ""),
                                           GITHUB_URL, wraplength=292)
        self.github_link.pack(anchor="w", pady=(2, 0))

        right = tk.Frame(body, bg=BG)
        right.grid(row=0, column=1, sticky="nsew")
        progress = tk.Frame(right, bg="white", padx=18, pady=14,
                            highlightbackground="#E2E8F2", highlightthickness=1)
        progress.pack(fill="x")
        top = tk.Frame(progress, bg="white")
        top.pack(fill="x")
        self.label(top, "当前步骤", size=9, color=MUTED).pack(side="left")
        self.label(top, variable=self.elapsed, size=9, color=MUTED).pack(side="right")
        self.label(progress, variable=self.current, size=11, bold=True, wraplength=670,
                   justify="left").pack(fill="x", pady=(7, 10))
        self.progress = ttk.Progressbar(progress, maximum=7, style="Blue.Horizontal.TProgressbar")
        self.progress.pack(fill="x")

        completed_box = tk.Frame(right, bg="white", padx=18, pady=12,
                                 highlightbackground="#E2E8F2", highlightthickness=1)
        completed_box.pack(fill="x", pady=(14, 0))
        self.completed_meta = tk.StringVar(value="已完成 0 项 · 点击邮箱打开 Token TXT")
        self.label(completed_box, variable=self.completed_meta, size=10, bold=True).pack(fill="x", pady=(0, 6))
        completed_row = tk.Frame(completed_box, bg="white")
        completed_row.pack(fill="both", expand=True)
        self.completed_list = tk.Listbox(completed_row, height=4, font=("Microsoft YaHei UI", 10),
                                        bg="#F7F9FD", fg=BLUE, relief="flat", cursor="hand2",
                                        exportselection=False, activestyle="underline")
        completed_scroll = ttk.Scrollbar(completed_row, command=self.completed_list.yview)
        completed_scroll.pack(side="right", fill="y")
        self.completed_list.configure(yscrollcommand=completed_scroll.set)
        self.completed_list.pack(fill="both", expand=True)
        self.completed_list.bind("<ButtonRelease-1>", self.open_completed)
        self.completed_list.bind("<Return>", self.open_completed)

        result = tk.Frame(right, bg="white", padx=18, pady=15,
                          highlightbackground="#E2E8F2", highlightthickness=1)
        result.pack(fill="both", expand=True, pady=(14, 0))
        toolbar = tk.Frame(result, bg="white")
        toolbar.pack(fill="x", pady=(0, 6))
        self.label(toolbar, "完整 Token 信息", size=12, bold=True).pack(side="left")
        self.copy_button = ttk.Button(toolbar, text="一键复制", command=self.copy_result, state="disabled")
        self.copy_button.pack(side="right")
        self.save_button = ttk.Button(toolbar, text="另存为 TXT", command=self.save_result, state="disabled")
        self.save_button.pack(side="right", padx=(0, 7))
        self.label(result, variable=self.result_meta, size=9, color=MUTED).pack(fill="x", pady=(0, 10))
        self.result_text = self.text_box(result, height=8, font=("Consolas", 10), bg="#F7F9FD")
        self._set_result("提取完成后，完整 Token 信息将显示在这里。\n\n粘贴卡密 → 点击开始提取 → 自动登录与 2FA → 自动保存 TXT", placeholder=True)
        log_header = tk.Frame(result, bg="white")
        log_header.pack(fill="x", pady=(12, 6))
        self.label(log_header, "运行记录", size=9, color=MUTED).pack(side="left")
        self.log_text = self.text_box(result, height=4, font=("Microsoft YaHei UI", 9), bg="white", expand=False)

        footer = tk.Frame(self.root, bg=BG)
        footer.grid(row=2, column=0, sticky="ew", padx=28, pady=(12, 17))
        self.label(footer, "TXT 保存位置", size=9, color=MUTED).pack(side="left", padx=(0, 10))
        self.folder_entry = ttk.Entry(footer, textvariable=self.output_dir, font=("Microsoft YaHei UI", 9))
        self.folder_entry.pack(side="left", fill="x", expand=True)
        self.folder_button = ttk.Button(footer, text="更改目录", command=self.choose_folder)
        self.folder_button.pack(side="left", padx=(8, 0))
        self.open_button = ttk.Button(footer, text="打开目录", command=self.open_folder)
        self.open_button.pack(side="left", padx=(8, 0))

    def text_box(self, parent, *, height, font, bg, expand=True):
        frame = tk.Frame(parent, bg=bg, highlightbackground="#E4EAF3", highlightthickness=1)
        frame.pack(fill="both" if expand else "x", expand=expand)
        text = tk.Text(frame, height=height, font=font, wrap="char", bg=bg, fg=INK,
                       relief="flat", padx=12, pady=10, borderwidth=0, undo=False,
                       selectbackground="#C7D9FF", state="disabled")
        scroll = ttk.Scrollbar(frame, command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        text.pack(fill="both", expand=True)
        text.bind("<Control-a>", lambda event: (text.tag_add("sel", "1.0", "end-1c"), "break")[-1])
        return text

    def _select_card(self, event):
        self.card_entry.tag_add("sel", "1.0", "end-1c")
        return "break"

    def _input_modified(self, event=None):
        if self.card_entry.edit_modified():
            self.card_entry.edit_modified(False)
            self.card.set(self.card_entry.get("1.0", "end-1c"))

    def _card_changed(self, *args):
        value = self.card.get()
        if self.card_entry.get("1.0", "end-1c") != value:
            state = self.card_entry.cget("state")
            self.card_entry.configure(state="normal")
            self.card_entry.delete("1.0", "end")
            self.card_entry.insert("1.0", value)
            self.card_entry.edit_reset()
            self.card_entry.edit_modified(False)
            self.card_entry.configure(state=state)
        self._parse_preview()

    def _card_lines(self):
        return [line.strip() for line in self.card.get().splitlines() if line.strip()]

    def _validated_cards(self):
        selected = next(key for key, label in CARD_FORMATS.items() if label == self.card_format.get())
        cards = self._card_lines()
        if not cards:
            raise ValueError("请粘贴卡密，一行一个。")
        credentials = []
        for index, card in enumerate(cards, 1):
            try:
                credentials.append(parse_card(card, selected))
            except ValueError as error:
                raise ValueError(f"第 {index} 项：{error}") from None
        return credentials

    def _ambiguous_four_fields(self):
        """四字段 2FA 卡密有两种字段顺序，自动识别无法区分。"""
        if self.card_format.get() != CARD_FORMATS["auto"]:
            return False
        for card in self._card_lines():
            parts = card.split("----")
            if len(parts) < 4:
                continue
            try:
                decode_secret(parts[3].strip())
            except ValueError:
                continue
            return True
        return False

    def _parse_preview(self, *args):
        if self.busy:
            return
        try:
            cards = self._validated_cards()
        except ValueError as error:
            self.account.set("等待粘贴卡密" if not self.card.get() else "卡密尚未通过校验")
            self.hint.set("支持四类卡密，可自动识别或手动选择格式。" if not self.card.get() else str(error))
            self.start_button.configure(state="disabled")
        else:
            self.account.set(f"共 {len(cards)} 项 · 首项：{cards[0]['email']}")
            hint = "按从上到下的顺序提取；含 2FA 优先用密码登录并验证 2FA。成功保存后移除卡密；失败时保留并暂停。"
            if self._ambiguous_four_fields():
                hint += "四字段 2FA 卡密按自动识别为密码在前；邮箱密码在前请手动选择对应格式。"
            self.hint.set(hint)
            self.start_button.configure(state="normal")

    def _credentials(self):
        selected = next(key for key, label in CARD_FORMATS.items() if label == self.card_format.get())
        return parse_card(self._card_lines()[0], selected)

    def start(self):
        if self.busy:
            return
        try:
            cards = self._validated_cards()
            folder = Path(self.output_dir.get().strip()).expanduser()
            if not self.output_dir.get().strip():
                raise ValueError("请选择 TXT 保存目录。")
        except ValueError as error:
            self.hint.set(str(error))
            return
        self.busy = True
        self.stop_requested = False
        self.batch_total = len(cards)
        self.batch_done = 0
        self.batch_folder = folder.resolve()
        self.started_at = datetime.now()
        self.raw_result = ""
        self.saved_path = None
        self._set_result("正在提取，请留意当前步骤；如需额外验证，请在浏览器中手动完成。", placeholder=True)
        self.result_meta.set("处理中 · 完成后自动保存 TXT")
        self.copy_button.configure(state="disabled")
        self.save_button.configure(state="disabled")
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.card_entry.configure(state="disabled")
        self.format_select.configure(state="disabled")
        self.browser_select.configure(state="disabled")
        self.folder_entry.configure(state="disabled")
        self.folder_button.configure(state="disabled")
        self._start_next()

    def _start_next(self):
        credentials = self._credentials()
        self.active_email = credentials["email"]
        self.active_succeeded = False
        self.account.set(f"第 {self.batch_done + 1}/{self.batch_total} 项 · {self.active_email}")
        self._status(f"提取中 {self.batch_done + 1}/{self.batch_total}", BLUE)
        self._step(0, "卡密解析完成，准备启动浏览器")
        self._log(f"开始提取 {self.active_email}（{self.batch_done + 1}/{self.batch_total}）。")
        self.worker = self.worker_factory(credentials=credentials, output_dir=self.batch_folder, data_dir=self.data_dir,
                                          channel="msedge" if self.channel.get() == "Microsoft Edge" else "chrome",
                                          events=self.events)
        self.worker.start()

    def _status(self, text, color):
        self.status.set(text)
        self.badge.configure(fg=color)

    def _step(self, index, text, complete=False):
        self.step_index = index
        self.current.set(text)
        self.progress["value"] = 7 if complete else index
        for number, (marker, label) in enumerate(self.step_labels):
            done = complete or number < index
            active = number == index and not complete
            marker.configure(text="✓" if done else f"{number + 1:02d}", fg=GREEN if done else BLUE if active else "#A0AEC2")
            label.configure(fg=GREEN if done else BLUE if active else MUTED)

    def _set_result(self, text, placeholder=False):
        self.result_text.configure(state="normal", fg=MUTED if placeholder else INK)
        self.result_text.delete("1.0", "end")
        self.result_text.insert("1.0", text)
        self.result_text.configure(state="disabled")

    def _log(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{datetime.now():%H:%M:%S}  {text}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def poll(self):
        try:
            while True:
                event, value = self.events.get_nowait()
                self.handle_event(event, value)
        except queue.Empty:
            pass
        if self.closing and not self.busy:
            self.root.destroy()
            return
        if self.busy and self.started_at:
            seconds = int((datetime.now() - self.started_at).total_seconds())
            self.elapsed.set(f"已用时 {seconds // 60:02d}:{seconds % 60:02d}")
        self.root.after(100, self.poll)

    def handle_event(self, event, value):
        if event == "step":
            code, text = value
            if code == "manual":
                self.current.set(text)
                self._status("需人工处理", AMBER)
            else:
                self._status("提取中", BLUE)
                self._step(STEP_INDEX.get(code, max(0, self.step_index)), text)
            self._log(text)
        elif event == "log":
            self._log(value)
        elif event == "result":
            self.raw_result, self.saved_path = value["raw"], Path(value["path"])
            self._set_result(self.raw_result)
            self.result_meta.set(f"完整原文 · {len(self.raw_result):,} 字符 · TXT 已保存")
            self.copy_button.configure(state="normal")
            self.save_button.configure(state="normal")
            self._step(6, "提取完成，完整内容已显示并保存为 TXT", complete=True)
            self._status("已完成", GREEN)
            self._log(f"TXT 已保存：{self.saved_path.name}")
            if self.active_email and not self.active_succeeded:
                self.active_succeeded = True
                self.batch_done += 1
                self.card.set("\n".join(self._card_lines()[1:]))
                self.completed.append((self.active_email, self.saved_path.resolve()))
                self.completed_list.insert("end", self.active_email)
                self.completed_list.see("end")
                self.completed_meta.set(f"已完成 {len(self.completed)} 项 · 点击邮箱打开 Token TXT")
        elif event in ("error", "cancelled"):
            self.current.set(value)
            self._status("提取失败" if event == "error" else "已停止", RED if event == "error" else MUTED)
            self._log(value)
            self.result_meta.set("未生成新的 Token 文件")
        elif event == "finished":
            if self.active_succeeded and self._card_lines() and not self.stop_requested and not self.closing:
                self._start_next()
                return
            self.busy = False
            self.stop_button.configure(state="disabled")
            self.card_entry.configure(state="normal")
            self.format_select.configure(state="readonly")
            self.browser_select.configure(state="readonly")
            self.folder_entry.configure(state="normal")
            self.folder_button.configure(state="normal")
            if self.active_succeeded and not self._card_lines():
                self._status("全部完成", GREEN)
                self.current.set(f"本批次 {self.batch_done}/{self.batch_total} 项已全部提取并保存 TXT")
            elif self.stop_requested and self._card_lines():
                self._status("已停止", MUTED)
                self.current.set("批量提取已停止，未完成的卡密已保留。")
            self.active_email = None
            self._parse_preview()

    def stop(self):
        if self.busy and self.worker:
            self.stop_requested = True
            self.current.set("正在停止并关闭本次无痕浏览器…")
            self.stop_button.configure(state="disabled")
            self.worker.cancel()

    def open_completed(self, event=None):
        if event is not None and event.type == tk.EventType.ButtonRelease:
            index = self.completed_list.nearest(event.y)
            bounds = self.completed_list.bbox(index)
            if bounds is None or not bounds[1] <= event.y < bounds[1] + bounds[3]:
                return
        else:
            selection = self.completed_list.curselection()
            if not selection:
                return
            index = selection[0]
        try:
            os.startfile(str(self.completed[index][1]))
        except OSError:
            messagebox.showerror("无法打开", "Token TXT 不存在、已移动或无法打开，请检查保存目录。", parent=self.root)

    def copy_result(self):
        if self.raw_result:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.raw_result)
            self.root.update_idletasks()
            self.copy_button.configure(text="已复制")
            self.root.after(2000, lambda: self.copy_button.configure(text="一键复制"))

    def save_result(self):
        if not self.raw_result:
            return
        filename = filedialog.asksaveasfilename(parent=self.root, title="保存完整 Token 内容",
                                                initialdir=self.output_dir.get(), initialfile="token.txt",
                                                defaultextension=".txt", filetypes=[("TXT 文档", "*.txt")])
        if filename:
            try:
                atomic_write(Path(filename), self.raw_result.encode("utf-8"))
            except OSError:
                messagebox.showerror("保存失败", "无法写入该位置，请选择其他目录。", parent=self.root)
            else:
                self.saved_path = Path(filename)
                self._log(f"完整内容已另存为：{self.saved_path.name}")

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.root, title="选择 TXT 保存目录")
        if folder:
            self.output_dir.set(folder)

    def open_folder(self):
        folder = self.saved_path.parent if self.saved_path else Path(self.output_dir.get())
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except OSError:
            messagebox.showerror("无法打开", "请检查保存目录。", parent=self.root)

    def open_url(self, url):
        try:
            webbrowser.open(url, new=2)
        except OSError:
            messagebox.showwarning("无法打开浏览器", f"请手动访问：{url}", parent=self.root)

    def close(self):
        if self.busy:
            self.closing = True
            self.stop()
        else:
            self.root.destroy()


def main():
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GetToken.TokenStudio")
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    TokenApp(root)
    root.mainloop()
