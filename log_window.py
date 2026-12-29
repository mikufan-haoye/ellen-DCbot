"""執行記錄視窗(Tkinter)。

- logging 的訊息放進 queue,視窗每 100ms 取出來顯示,所以任何執行緒都能安全地寫 log。
- 依等級上色:錯誤紅、警告黃、工具呼叫青、模型切換紫。
- 可篩選(全部 / 警告以上 / 只看錯誤)、清除、儲存、複製全部。
"""
from __future__ import annotations

import ctypes
import logging
import queue
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:                      # 高 DPI 設定,要在建立 Tk 視窗之前呼叫,字才不會糊
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

BG, FG = "#1e1e1e", "#d4d4d4"
GREEN, YELLOW, RED, GRAY = "#98c379", "#e5c07b", "#ff6b6b", "#808080"


class _QueueHandler(logging.Handler):
    def __init__(self, q: queue.Queue):
        super().__init__()
        self.q = q

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.q.put_nowait((record.levelno, self.format(record)))
        except Exception:
            self.handleError(record)


class LogWindow:
    MAX_RECORDS = 5000      # 記憶體中保留幾筆(儲存/篩選用)
    MAX_LINES = 8000        # 視窗最多顯示幾行
    FILTERS = {"全部": logging.DEBUG, "警告以上": logging.WARNING, "只看錯誤": logging.ERROR}

    def __init__(self, title: str, on_close=None):
        self.q: queue.Queue = queue.Queue()
        self.records: list[tuple[int, str]] = []
        self.on_close = on_close                          # 使用者確認關閉時呼叫(要負責停止機器人)
        self.status_provider = lambda: ("啟動中…", YELLOW)
        self._closing = False
        self._close_done = threading.Event()

        self.root = tk.Tk()
        self.root.title(title)
        self.root.geometry("1000x600")
        self.root.minsize(640, 360)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.report_callback_exception = self._tk_exception

        self.handler = _QueueHandler(self.q)
        self.handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%m-%d %H:%M:%S")
        )
        self._build()
        self.root.after(100, self._tick)

    # ───────── 介面 ─────────
    def _build(self) -> None:
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", padx=8, pady=6)

        self.status_dot = tk.Label(bar, text="●", fg=YELLOW, bg=BG, font=("Segoe UI", 12))
        self.status_dot.pack(side="left")
        self.status_text = tk.Label(bar, text="啟動中…", fg=FG, bg=BG,
                                    font=("Microsoft JhengHei UI", 10, "bold"))
        self.status_text.pack(side="left", padx=(4, 16))

        tk.Button(bar, text="複製全部", command=self._copy_all).pack(side="right", padx=2)
        tk.Button(bar, text="儲存記錄", command=self._save).pack(side="right", padx=2)
        tk.Button(bar, text="清除", command=self._clear).pack(side="right", padx=2)

        self.autoscroll = tk.BooleanVar(value=True)
        tk.Checkbutton(bar, text="自動捲動", variable=self.autoscroll, bg=BG, fg=FG,
                       selectcolor=BG, activebackground=BG, activeforeground=FG).pack(side="right", padx=8)

        self.filter_var = tk.StringVar(value="全部")
        combo = ttk.Combobox(bar, textvariable=self.filter_var, values=list(self.FILTERS),
                             state="readonly", width=10)
        combo.pack(side="right")
        combo.bind("<<ComboboxSelected>>", lambda _e: self._refilter())
        tk.Label(bar, text="顯示:", fg=FG, bg=BG).pack(side="right", padx=(0, 4))

        frame = tk.Frame(self.root, bg=BG)
        frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.text = tk.Text(frame, bg=BG, fg=FG, insertbackground=FG, font=("Consolas", 10),
                            wrap="word", state="disabled", relief="flat", borderwidth=0)
        scroll = ttk.Scrollbar(frame, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)

        self.text.tag_configure("error", foreground=RED)
        self.text.tag_configure("warn", foreground=YELLOW)
        self.text.tag_configure("tool", foreground="#56b6c2")
        self.text.tag_configure("llm", foreground="#c678dd")
        self.text.tag_configure("debug", foreground=GRAY)

    # ───────── 顯示 ─────────
    @staticmethod
    def _tag(levelno: int, text: str) -> str | None:
        if levelno >= logging.ERROR:
            return "error"
        if levelno >= logging.WARNING:
            return "warn"
        if levelno <= logging.DEBUG:
            return "debug"
        if "[TOOL]" in text or "[AGENT]" in text:
            return "tool"
        if "[LLM]" in text:
            return "llm"
        return None

    def _insert(self, levelno: int, text: str) -> None:
        tag = self._tag(levelno, text)
        self.text.insert("end", text + "\n", (tag,) if tag else ())

    def _min_level(self) -> int:
        return self.FILTERS.get(self.filter_var.get(), logging.DEBUG)

    def _tick(self) -> None:
        batch = []
        try:
            while len(batch) < 300:
                batch.append(self.q.get_nowait())
        except queue.Empty:
            pass

        if batch:
            self.text.configure(state="normal")
            for levelno, text in batch:
                self.records.append((levelno, text))
                if levelno >= self._min_level():
                    self._insert(levelno, text)
            lines = int(self.text.index("end-1c").split(".")[0])
            if lines > self.MAX_LINES:
                self.text.delete("1.0", f"{lines - self.MAX_LINES}.0")
            self.text.configure(state="disabled")
            if len(self.records) > self.MAX_RECORDS:
                del self.records[: len(self.records) - self.MAX_RECORDS]
            if self.autoscroll.get():
                self.text.see("end")

        if not self._closing:
            try:
                label, color = self.status_provider()
                self.status_text.configure(text=label)
                self.status_dot.configure(fg=color)
            except Exception:
                pass

        if self._close_done.is_set():
            self.root.destroy()
            return
        self.root.after(100, self._tick)

    def _refilter(self) -> None:
        level = self._min_level()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        for levelno, text in self.records:
            if levelno >= level:
                self._insert(levelno, text)
        self.text.configure(state="disabled")
        if self.autoscroll.get():
            self.text.see("end")

    # ───────── 按鈕 ─────────
    def _clear(self) -> None:
        self.records.clear()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    def _save(self) -> None:
        path = filedialog.asksaveasfilename(
            defaultextension=".txt", filetypes=[("文字檔", "*.txt")],
            initialfile=f"kao_bot_log_{datetime.now():%Y%m%d_%H%M%S}.txt",
        )
        if path:
            Path(path).write_text("\n".join(t for _, t in self.records), encoding="utf-8")

    def _copy_all(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(t for _, t in self.records))

    # ───────── 關閉 ─────────
    def _on_close(self) -> None:
        if self._closing:
            return
        if not messagebox.askyesno("關閉", "要關閉機器人並結束程式嗎?"):
            return
        self._closing = True
        self.status_text.configure(text="關閉中…")
        self.status_dot.configure(fg=YELLOW)

        def work():
            try:
                if self.on_close:
                    self.on_close()
            except Exception:
                logging.getLogger("gui").exception("關閉機器人時發生錯誤")
            finally:
                self._close_done.set()

        threading.Thread(target=work, daemon=True).start()

    def _tk_exception(self, exc, val, tb) -> None:
        logging.getLogger("gui").error("視窗發生錯誤", exc_info=(exc, val, tb))

    def run(self) -> None:
        self.root.mainloop()
