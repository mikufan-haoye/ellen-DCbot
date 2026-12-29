"""exe 的入口:先開記錄視窗,再在背景執行緒啟動機器人。

為什麼要多這一層:
  打包成 exe(--windowed)之後沒有黑色的 console,啟動失敗時什麼都看不到。
  這裡先把視窗開起來,再去載入機器人,所以連「缺少模組」「沒有 token」這類
  啟動前的錯誤也會顯示在視窗裡。

開發時測試:  python launcher.py
打包:        執行 build.bat,會產生 KaoBot.exe
"""
import ctypes
import io
import logging
import os
import shutil
import sys
import threading
import traceback
from pathlib import Path

log = logging.getLogger("launcher")


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


# ───────── 避免重複開啟(兩個機器人同時在線會雙重回覆) ─────────
_mutex_handle = None


def _single_instance() -> bool:
    global _mutex_handle
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _mutex_handle = kernel32.CreateMutexW(None, False, "Local\\KaoBotSingleInstance")
        return ctypes.get_last_error() != 183          # 183 = ERROR_ALREADY_EXISTS
    except Exception:
        return True


# ───────── stdout/stderr 導向記錄視窗 ─────────
class _LogStream(io.TextIOBase):
    """沒有 console 時 sys.stdout 會是 None,第三方套件的 print 會出問題;這裡把它們導到 log。"""

    def __init__(self, logger: logging.Logger, level: int):
        self._logger, self._level, self._buf = logger, level, ""

    def write(self, s) -> int:
        s = str(s)
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._logger.log(self._level, line.rstrip())
        return len(s)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


def _setup_logging(window, base: Path) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    file_handler = logging.FileHandler(base / "bot.log", encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(window.handler)
    root.addHandler(file_handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)      # 每次呼叫 Ollama 都會洗一行,太吵
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    sys.stdout = _LogStream(logging.getLogger("stdout"), logging.INFO)
    sys.stderr = _LogStream(logging.getLogger("stderr"), logging.WARNING)
    threading.excepthook = lambda a: logging.getLogger("thread").error(
        "執行緒 %s 發生未處理的錯誤", a.thread.name if a.thread else "?",
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def _diagnostics(base: Path) -> None:
    """啟動時先列出環境狀態,出問題時第一眼就能看到缺什麼。"""
    log.info("卡歐 Bot 啟動 | Python %s | %s", sys.version.split()[0],
             "打包版" if getattr(sys, "frozen", False) else "開發版")
    log.info("資料夾:%s", base)
    log.info(".env:%s", "找到" if (base / ".env").exists() else "找不到(請放在上面這個資料夾)")
    ffmpeg = str(base / "ffmpeg.exe") if (base / "ffmpeg.exe").exists() else shutil.which("ffmpeg")
    log.info("FFmpeg:%s", ffmpeg or "找不到(語音播放會失敗)")
    log.info("Deno:%s", shutil.which("deno") or "找不到(YouTube 可能解析失敗)")


def _check_voice_libs() -> None:
    import importlib.util
    import discord
    log.info("discord.py 版本:%s", discord.__version__)
    for mod, why in (("nacl", "語音加密"), ("davey", "Discord 語音端對端加密(缺少會連不上或沒聲音)")):
        if importlib.util.find_spec(mod) is None:
            log.error("找不到 %s(%s),請 pip install -U \"discord.py[voice]\" davey", mod, why)


def _check_ollama(config) -> None:
    import httpx
    try:
        r = httpx.get(config.OLLAMA_HOST.rstrip("/") + "/api/tags", timeout=3)
        names = [m.get("name") for m in r.json().get("models", [])]
        if config.OLLAMA_MODEL in names:
            log.info("Ollama:連線正常,找得到 %s", config.OLLAMA_MODEL)
        else:
            log.warning("Ollama:連線正常,但沒有 %s(目前有:%s)", config.OLLAMA_MODEL, ", ".join(names) or "無")
    except Exception as e:
        log.warning("Ollama:連不上 %s(%s),對話會直接走 Gemini 備援", config.OLLAMA_HOST, e)


# ───────── 機器人執行緒 ─────────
class BotRunner:
    def __init__(self):
        self.thread: threading.Thread | None = None
        self.module = None
        self.failed = False

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="bot", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            log.info("載入模組中…")
            import main                      # 放在這裡才載入,載入失敗的錯誤才會出現在視窗
            self.module = main
            import config
            _check_voice_libs()
            if not config.ADMIN_IDS:
                log.warning("ADMIN_IDS 是空的:沒有人能使用電腦控制與語音工具")
            _check_ollama(config)
            log.info("連線 Discord 中…")
            main.run()
            log.info("機器人已停止。")
        except BaseException:
            self.failed = True
            log.exception("機器人啟動或執行時發生錯誤")

    def status(self) -> tuple[str, str]:
        if self.failed:
            return "發生錯誤(請看紅色訊息)", "#ff6b6b"
        if self.thread and not self.thread.is_alive():
            return "已停止", "#808080"
        if self.module is not None and self.module.bot.is_ready():
            return f"運作中:{self.module.bot.user}", "#98c379"
        return "啟動中…", "#e5c07b"

    def stop(self) -> None:
        if self.module is not None:
            self.module.stop()


def main() -> None:
    base = _base_dir()
    if not _single_instance():
        ctypes.windll.user32.MessageBoxW(0, "卡歐 Bot 已經在執行了。", "卡歐 Bot", 0x30)
        return

    from log_window import LogWindow
    runner = BotRunner()
    window = LogWindow("卡歐 Bot — 執行記錄", on_close=runner.stop)
    window.status_provider = runner.status
    _setup_logging(window, base)
    _diagnostics(base)
    runner.start()
    window.run()

    logging.shutdown()
    os._exit(0)          # 強制結束,避免有卡住的背景執行緒讓程式在背景殘留


if __name__ == "__main__":
    try:
        main()
    except Exception:
        text = traceback.format_exc()
        try:
            (_base_dir() / "startup_error.txt").write_text(text, encoding="utf-8")
            ctypes.windll.user32.MessageBoxW(0, text[-1500:], "卡歐 Bot 啟動失敗", 0x10)
        except Exception:
            pass
        os._exit(1)
