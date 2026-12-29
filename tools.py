"""所有「動作」工具。

流程:LLM 看到 TOOL_SCHEMAS -> 決定呼叫哪個工具 -> execute_tool() 檢查權限後執行 -> 結果文字回給 LLM。

新增工具只要三步:
  1. 寫一個 async 函式 (ctx, 參數..., **_)
  2. 加進 _HANDLERS
  3. 在 TOOL_SCHEMAS 加一筆說明
"""
from __future__ import annotations

import asyncio
import io
import locale
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path

import discord
import httpx
from bs4 import BeautifulSoup

import config
import file_search
import music_common
import music_player
import music_spotify
import music_youtube

log = logging.getLogger("tools")

# 打包成沒有 console 的 exe 時,執行 cmd 不要閃出黑色視窗
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

PANEL_SENT = "已在頻道送出點歌面板,等使用者自己挑選。"
PLAYER_SENT = "已經開始播放,控制面板已貼在頻道。"


# ───────── 執行情境 ─────────
@dataclass
class ToolContext:
    bot: discord.Client
    channel: discord.abc.Messageable
    author: discord.abc.User
    guild: discord.Guild | None
    is_admin: bool

    @classmethod
    def from_message(cls, bot: discord.Client, message: discord.Message) -> "ToolContext":
        return cls(bot, message.channel, message.author, message.guild,
                   message.author.id in config.ADMIN_IDS)


# ───────── 工具說明(給 LLM 看) ─────────
def _fn(name: str, desc: str, props: dict | None = None, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props or {}, "required": required or []},
    }}


TOOL_SCHEMAS = [
    _fn("open_application",
        "開啟電腦上的程式或遊戲(桌面捷徑、開始功能表、常用程式)。",
        {"name": {"type": "string", "description": "程式或遊戲名稱,例如 記事本、Steam、原神"}}, ["name"]),
    _fn("run_terminal",
        "在電腦上執行一行終端機(cmd)指令並取得輸出。",
        {"command": {"type": "string", "description": "要執行的指令"}}, ["command"]),
    _fn("fetch_webpage",
        "抓取網頁並回傳純文字內容,用來查資料。",
        {"url": {"type": "string", "description": "完整網址,以 http 或 https 開頭"}}, ["url"]),
    _fn("send_file",
        "把電腦上的檔案傳到目前的 Discord 頻道。",
        {"path": {"type": "string", "description": "檔案的完整路徑"}}, ["path"]),
    _fn("search_files",
        "在使用者的電腦資料夾裡找檔案或資料(比對檔名和檔案內容),結果會直接貼在頻道讓使用者點選。"
        "使用者要找檔案、筆記、作業、講義時用這個,不要用 run_terminal。",
        {"keyword": {"type": "string", "description": "關鍵字,多個用空格分開,例如 密碼學 期末"}}, ["keyword"]),
    _fn("take_screenshot", "擷取目前電腦螢幕並傳到頻道。"),
    _fn("control_computer",
        "用視覺方式操作電腦:看螢幕、移動滑鼠、點擊、打字。適合沒有現成指令的操作,例如操作某個軟體的介面。",
        {"task": {"type": "string", "description": "要完成的任務,描述越具體越好"}}, ["task"]),
    _fn("search_music",
        "搜尋歌曲並在頻道送出可點選的點歌面板,由使用者自己挑選要播哪一首。正在播歌時挑的歌會自動排進佇列。"
        "使用者想聽歌、點歌、放音樂或加入佇列時使用。query 一定要有內容,不能是空字串;"
        "使用者沒說要聽什麼,就先問他,不要呼叫。",
        {"source": {"type": "string", "enum": ["youtube", "spotify"],
                    "description": "youtube=網路串流;spotify=電腦上的 Spotify"},
         "query": {"type": "string", "description": "搜尋關鍵字(歌名、歌手),或 YouTube 網址"}},
        ["source", "query"]),
    _fn("music_control",
        "控制語音頻道裡的音樂播放。",
        {"action": {"type": "string",
                    "enum": ["pause", "resume", "skip", "previous", "stop", "leave", "now_playing", "queue"]}},
        ["action"]),
    _fn("play_spotify_liked",
        "播放使用者 Spotify 帳號裡「已按讚的歌曲（喜愛內容）」。"
        "使用者說要聽自己的喜愛歌曲、按讚歌單、收藏歌曲時呼叫。",
        {"shuffle": {"type": "boolean", "description": "是否隨機播放，預設 true"}}),
]

# 雲端版沒有你的電腦,只留這些
CLOUD_TOOLS = {"fetch_webpage", "search_music", "music_control"}
if config.CLOUD_MODE:
    TOOL_SCHEMAS = [s for s in TOOL_SCHEMAS if s["function"]["name"] in CLOUD_TOOLS]

TOOL_NAMES = [s["function"]["name"] for s in TOOL_SCHEMAS]
PUBLIC_TOOLS = {"search_music", "music_control", "play_spotify_liked"}
PUBLIC_TOOL_SCHEMAS = [s for s in TOOL_SCHEMAS if s["function"]["name"] in PUBLIC_TOOLS]

# ───────── open_application ─────────
def _norm(s: str) -> str:
    return re.sub(r"[\s\-_.()（）]+", "", s.lower())


def _shortcut_dirs() -> list[Path]:
    home = Path.home()
    public = Path(os.environ.get("PUBLIC", r"C:\Users\Public"))
    appdata = Path(os.environ.get("APPDATA", ""))
    progdata = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
    dirs = [
        home / "Desktop", home / "OneDrive" / "Desktop", public / "Desktop",
        appdata / "Microsoft/Windows/Start Menu/Programs",
        progdata / "Microsoft/Windows/Start Menu/Programs",
    ]
    return [d for d in dirs if d.exists()]


def _collect_shortcuts() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for d in _shortcut_dirs():                      # 桌面排在前面,同名時桌面優先
        for p in d.rglob("*"):
            if p.suffix.lower() in {".lnk", ".url", ".exe"}:
                found.setdefault(_norm(p.stem), p)
    return found


def _find_app(query: str) -> tuple[str, str]:
    q = _norm(query)
    for alias, target in config.APP_ALIASES.items():
        if _norm(alias) == q:
            return alias, target
    shortcuts = _collect_shortcuts()
    if q in shortcuts:
        return shortcuts[q].stem, str(shortcuts[q])
    contains = [k for k in shortcuts if len(k) >= 2 and (q in k or k in q)]
    if contains:
        k = min(contains, key=lambda x: abs(len(x) - len(q)))
        return shortcuts[k].stem, str(shortcuts[k])
    close = get_close_matches(q, list(shortcuts), n=1, cutoff=0.6)
    if close:
        return shortcuts[close[0]].stem, str(shortcuts[close[0]])
    names = sorted({p.stem for p in shortcuts.values()})[:40]
    raise LookupError(f"找不到「{query}」。目前找得到的程式有:{'、'.join(names)}")


async def open_application(ctx: ToolContext, name: str, **_) -> str:
    display, target = await asyncio.to_thread(_find_app, name)
    os.startfile(target)
    return f"已啟動:{display}"


# ───────── 終端機 ─────────
def _decode(data: bytes) -> str:
    for enc in ("utf-8", locale.getpreferredencoding(False)):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


async def run_shell(command: str, timeout: int | None = None) -> str:
    """直接執行指令(不過濾)。!cmd 手動指令用這個。"""
    timeout = timeout or config.SHELL_TIMEOUT
    proc = await asyncio.create_subprocess_shell(
        command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        cwd=str(Path.home()), creationflags=_NO_WINDOW,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return f"(超過 {timeout} 秒,已中止)"
    text = _decode(out).strip()
    if len(text) > 3000:
        text = text[:3000] + "\n...(輸出太長,已截斷)"
    return f"[結束代碼 {proc.returncode}]\n{text}" if text else f"[結束代碼 {proc.returncode}] (沒有輸出)"


async def run_terminal(ctx: ToolContext, command: str, **_) -> str:
    """LLM 發起的指令會先過黑名單。"""
    for pat in config.BLOCKED_COMMAND_PATTERNS:
        if re.search(pat, command, re.I):
            return "拒絕:這個指令被安全規則擋下了。"
    return await run_shell(command)


# ───────── 網頁 / 檔案 / 螢幕 ─────────
async def fetch_webpage(ctx: ToolContext, url: str, **_) -> str:
    if not re.match(r"^https?://", url):
        return "網址必須以 http 或 https 開頭。"
    async with httpx.AsyncClient(follow_redirects=True, timeout=15,
                                 headers={"User-Agent": "Mozilla/5.0"}) as client:
        r = await client.get(url)
        r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
    return f"標題:{title}\n內容:{text[:4000]}"


async def send_file(ctx: ToolContext, path: str, **_) -> str:
    p = Path(os.path.expandvars(os.path.expanduser(path)))
    if not p.is_file():
        return f"找不到檔案:{p}"
    if file_search.is_secret(p.resolve()):
        return "拒絕:這種檔案可能含有密碼或金鑰,不傳。"
    limit = ctx.guild.filesize_limit if ctx.guild else 10 * 1024 * 1024
    size = p.stat().st_size
    if size > limit:
        return f"檔案太大({size / 1048576:.1f} MB),超過這個頻道的上限 {limit / 1048576:.0f} MB。"
    await ctx.channel.send(file=discord.File(p))
    return f"已傳送:{p.name}"


async def search_files(ctx: ToolContext, keyword: str, **_) -> str:
    n = await file_search.search_and_show(ctx.channel, keyword.strip())
    if not n:
        return f"在允許搜尋的資料夾裡找不到「{keyword}」。"
    return f"找到 {n} 個,清單已經貼在頻道,自己點選就好。"


async def take_screenshot(ctx: ToolContext, **_) -> str:
    import desktop_agent             # 用到才載入,雲端版沒有螢幕也能啟動
    png = await asyncio.to_thread(desktop_agent.screenshot_png)
    await ctx.channel.send(file=discord.File(io.BytesIO(png), filename="screenshot.png"))
    return "已傳送螢幕截圖。"


async def control_computer(ctx: ToolContext, task: str, **_) -> str:
    import desktop_agent
    return await desktop_agent.run_task(task)


# ───────── 音樂 ─────────
async def search_music(ctx: ToolContext, source: str, query: str, **_) -> str:
    source = (source or "").lower()
    query = (query or "").strip()
    if not query:
        return "沒有收到歌名或關鍵字。請先問使用者想聽什麼,不要自己亂填。"
    if source not in ("youtube", "spotify"):
        return "來源只能是 youtube 或 spotify。"
    if ctx.guild is None:
        return "點歌只能在伺服器裡使用。"
    music_common.require_voice(ctx.author)          # 使用者不在語音頻道就直接報錯

    if source == "youtube" and re.match(r"^https?://", query):   # 給網址:不用挑,直接播或加入佇列
        track = await music_youtube.resolve_url(query)
        track.requested_by = ctx.author.display_name
        vc = await music_common.ensure_voice(ctx.guild, ctx.author)
        pos = await music_youtube.enqueue(vc, track)
        await music_player.show(ctx.guild, ctx.channel)
        return PLAYER_SENT if pos == 0 else f"已加入佇列第 {pos} 首:{track.title}"

    module = music_youtube if source == "youtube" else music_spotify
    tracks = await module.search(query)
    if not tracks:
        return "搜尋不到結果。"
    await music_common.send_picker(ctx.channel, ctx.author, tracks, module.on_pick)
    return PANEL_SENT

async def music_control(ctx: ToolContext, action: str, **_) -> str:
    guild = ctx.guild
    vc = guild.voice_client if guild else None
    if not vc or not vc.is_connected():
        return "目前沒有加入任何語音頻道。"

    if action == "now_playing":
        await music_player.show(guild, ctx.channel)
        return "控制面板已貼在頻道。"
    if action == "queue":
        return await music_player.queue_text(guild)
    if action not in ("pause", "resume", "skip", "previous", "stop", "leave"):
        return f"不支援的動作:{action}"

    result = await music_player.control(guild, action)
    await music_player.refresh(guild.id, force=True)
    return result


async def play_spotify_liked(ctx: ToolContext, shuffle: bool = True, **_) -> str:
    if ctx.guild is None:
        return "點歌只能在伺服器裡使用。"
    vc = await music_common.ensure_voice(ctx.guild, ctx.author)
    first_title, count = await music_spotify.play_liked(vc, shuffle=shuffle)
    await music_player.show(ctx.guild, ctx.channel)
    return PLAYER_SENT

_HANDLERS = {
    "open_application": open_application,
    "run_terminal": run_terminal,
    "fetch_webpage": fetch_webpage,
    "send_file": send_file,
    "search_files": search_files,
    "take_screenshot": take_screenshot,
    "control_computer": control_computer,
    "search_music": search_music,
    "music_control": music_control,
    "play_spotify_liked": play_spotify_liked,
}


# ───────── 統一入口(權限檢查 + 記錄) ─────────
async def execute_tool(name: str, args: dict, ctx: ToolContext | None) -> str:
    """工具名稱與細節只出現在這裡的 log,不會進入回覆文字。"""
    who = ctx.author.id if ctx else None
    log.info("[TOOL] %s %s (user=%s)", name, args, who)

    handler = _HANDLERS.get(name)
    if handler is None:
        return f"沒有這個動作:{name}"
    if ctx is None or (not ctx.is_admin and name not in PUBLIC_TOOLS):
        log.warning("[TOOL] 拒絕非管理者呼叫 %s (user=%s)", name, who)
        return "拒絕:沒有權限。"
    if config.CLOUD_MODE and (name not in CLOUD_TOOLS or args.get("source") == "spotify"):
        return "雲端版做不到這件事,要在電腦上跑才行。"
    try:
        result = await handler(ctx, **args)
    except music_common.VoiceError as e:
        result = str(e)
    except LookupError as e:
        result = str(e)
    except TypeError as e:
        result = f"參數有問題:{e}"
    except Exception as e:
        log.exception("[TOOL] %s 失敗", name)
        result = f"失敗:{e}"
    log.info("[TOOL] %s -> %s", name, result[:300])
    return result
