"""模型可以用的工具:查網頁、點歌、控制播放。"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import discord
import httpx
from bs4 import BeautifulSoup

import config
import music_common
import music_player
import music_youtube

log = logging.getLogger("tools")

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
    _fn("fetch_webpage",
        "抓取網頁並回傳純文字內容,用來查資料。",
        {"url": {"type": "string", "description": "完整網址,以 http 或 https 開頭"}}, ["url"]),
    _fn("search_music",
        "搜尋歌曲並在頻道送出可點選的點歌面板,由使用者自己挑選要播哪一首。正在播歌時挑的歌會自動排進佇列。"
        "使用者想聽歌、點歌、放音樂或加入佇列時使用。query 一定要有內容,不能是空字串;"
        "使用者沒說要聽什麼,就先問他,不要呼叫。",
        {"query": {"type": "string", "description": "搜尋關鍵字(歌名、歌手),或 YouTube 網址"}},
        ["query"]),
    _fn("music_control",
        "控制語音頻道裡的音樂播放。",
        {"action": {"type": "string",
                    "enum": ["pause", "resume", "skip", "previous", "stop", "leave", "now_playing", "queue"]}},
        ["action"]),
]

TOOL_NAMES = [s["function"]["name"] for s in TOOL_SCHEMAS]
PUBLIC_TOOLS = {"search_music", "music_control"}
PUBLIC_TOOL_SCHEMAS = [s for s in TOOL_SCHEMAS if s["function"]["name"] in PUBLIC_TOOLS]

# ───────── 網頁 ─────────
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


# ───────── 音樂 ─────────
async def search_music(ctx: ToolContext, query: str, **_) -> str:
    query = (query or "").strip()
    if not query:
        return "沒有收到歌名或關鍵字。請先問使用者想聽什麼,不要自己亂填。"
    if ctx.guild is None:
        return "點歌只能在伺服器裡使用。"
    music_common.require_voice(ctx.author)          # 使用者不在語音頻道就直接報錯

    if re.match(r"^https?://", query):   # 給網址:不用挑,直接播或加入佇列
        track = await music_youtube.resolve_url(query)
        track.requested_by = ctx.author.display_name
        vc = await music_common.ensure_voice(ctx.guild, ctx.author)
        pos = await music_youtube.enqueue(vc, track)
        await music_player.show(ctx.guild, ctx.channel)
        return PLAYER_SENT if pos == 0 else f"已加入佇列第 {pos} 首:{track.title}"

    tracks = await music_youtube.search(query)
    if not tracks:
        return "搜尋不到結果。"
    await music_common.send_picker(ctx.channel, ctx.author, tracks, music_youtube.on_pick)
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


_HANDLERS = {
    "fetch_webpage": fetch_webpage,
    "search_music": search_music,
    "music_control": music_control,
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
