"""音樂控制面板:上一首 / 播放暫停 / 下一首 / 停止 / 佇列。

每個伺服器只留一個面板,換歌時自動更新。按鈕和聊天指令都走這裡的 control()。
"""
from __future__ import annotations

import asyncio
import logging

import discord

import config
import music_common
import music_spotify
import music_youtube

log = logging.getLogger("music.player")

_panels: dict[int, discord.Message] = {}
_pollers: dict[int, asyncio.Task] = {}
_last: dict[int, dict] = {}            # 上次畫面的內容,沒變就不用編輯訊息


# ───────── 目前狀態 ─────────
async def _state(guild: discord.Guild) -> dict:
    gid = guild.id
    vc = guild.voice_client
    mode = music_common.get_mode(gid)
    st = {"source": None, "title": "目前沒有在播放", "artist": "", "duration": None, "thumbnail": None,
          "status": "已停止", "requester": "", "upcoming": [], "volume": 1.0}
    if not vc or not vc.is_connected():
        st["status"] = "已離開語音頻道"
        return st

    if mode == "youtube":
        q = music_youtube.get_queue(gid)
        st["source"] = "YouTube"
        st["volume"] = config.DEFAULT_VOLUME
        st["upcoming"] = [t.title for t in q.items]
        if t := q.current:
            st.update(title=t.title, artist=t.artist, duration=t.duration, thumbnail=t.thumbnail,
                      requester=t.requested_by, status="已暫停" if vc.is_paused() else "播放中")
        elif q.loading:
            st.update(title="載入中…", status="載入中")
        else:
            st.update(title="佇列播完了", status="已停止")
    elif mode == "spotify":
        st["source"] = "Spotify"
        st["volume"] = config.RELAY_VOLUME
        try:
            info = await music_spotify.playback_info()
            _, upcoming = await music_spotify.get_queue_info()
            st["upcoming"] = upcoming
        except Exception as e:
            log.warning("讀取 Spotify 狀態失敗:%s", e)
            info = None
        if info:
            st.update(title=info["title"], artist=info["artist"], duration=info["duration"],
                      thumbnail=info["thumbnail"], status="播放中" if info["playing"] else "已暫停")
        else:
            st.update(title="等待 Spotify…", status="轉播中")
    return st


def _embed(st: dict) -> discord.Embed:
    color = {"播放中": 0x57F287, "已暫停": 0xFEE75C}.get(st["status"], 0x99AAB5)
    e = discord.Embed(title=st["title"][:250], description=st["artist"][:300] or None, color=color)
    e.add_field(name="狀態", value=st["status"])
    e.add_field(name="來源", value=st["source"] or "-")
    if st["duration"]:
        e.add_field(name="長度", value=music_common.fmt_duration(st["duration"]))
    if st["upcoming"]:
        lines = [f"{i}. {t}"[:90] for i, t in enumerate(st["upcoming"][:3], 1)]
        if len(st["upcoming"]) > 3:
            lines.append(f"……還有 {len(st['upcoming']) - 3} 首")
        e.add_field(name="接下來", value="\n".join(lines), inline=False)
    if st["thumbnail"]:
        e.set_thumbnail(url=st["thumbnail"])
    if st["requester"]:
        e.set_footer(text=f"點播者:{st['requester']}")
    return e


async def queue_text(guild: discord.Guild) -> str:
    st = await _state(guild)
    if not st["source"]:
        return "目前佇列是空的。"
    lines = [f"正在播放:{st['title']}"]
    if st["upcoming"]:
        lines.append("待播佇列:")
        lines += [f"{i}. {t}" for i, t in enumerate(st["upcoming"][:10], 1)]
        if len(st["upcoming"]) > 10:
            lines.append(f"……還有 {len(st['upcoming']) - 10} 首")
    else:
        lines.append("後面沒有歌了。")
    return "\n".join(lines)[:1900]


# ───────── 控制 ─────────
async def control(guild: discord.Guild, action: str) -> str:
    """action: previous / toggle / pause / resume / skip / stop / leave"""
    vc = guild.voice_client if guild else None
    if not vc or not vc.is_connected():
        return "目前沒有加入任何語音頻道。"
    gid = guild.id
    mode = music_common.get_mode(gid)

    if action in ("stop", "leave"):
        music_youtube.clear_queue(gid)
        if mode == "spotify":
            await music_spotify.control("pause")
        music_common.set_mode(gid, None)
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        if action == "leave":
            await vc.disconnect()
            return "已離開語音頻道。"
        return "已停止播放。"

    if mode == "spotify":
        if action == "toggle":
            info = await music_spotify.playback_info()
            action = "pause" if info and info["playing"] else "resume"
        api = {"pause": "pause", "resume": "resume", "skip": "next", "previous": "previous"}[action]
        ok, msg = await music_spotify.control(api)
        if not ok:
            return msg
        await asyncio.sleep(0.8)            # Spotify 要一點時間才會回報新狀態
        return {"pause": "已暫停。", "resume": "繼續播放。", "next": "下一首。", "previous": "上一首。"}[api]

    if mode == "youtube":
        if action == "toggle":
            action = "resume" if vc.is_paused() else "pause"
        if action == "pause":
            vc.pause()
            return "已暫停。"
        if action == "resume":
            vc.resume()
            return "繼續播放。"
        if action == "skip":
            return await music_youtube.next_track(vc)
        if action == "previous":
            return await music_youtube.previous_track(vc)

    return "目前沒有在播放。"


# ───────── 面板 ─────────
class PlayerView(discord.ui.View):
    """按鈕都有固定 custom_id,機器人重開後舊面板還是按得動。"""

    def __init__(self):
        super().__init__(timeout=None)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        vc = interaction.guild.voice_client if interaction.guild else None
        voice = getattr(interaction.user, "voice", None)
        if interaction.user.id in config.ADMIN_IDS:
            return True
        if vc and voice and voice.channel and voice.channel.id == vc.channel.id:
            return True
        await interaction.response.send_message("要跟我在同一個語音頻道才能按。", ephemeral=True)
        return False

    async def _run(self, interaction: discord.Interaction, action: str):
        await interaction.response.defer()
        try:
            msg = await control(interaction.guild, action)
        except Exception as e:
            log.exception("控制失敗")
            msg = f"操作失敗:{e}"
        _panels[interaction.guild.id] = interaction.message
        await refresh(interaction.guild.id, force=True)
        if msg.startswith(("操作失敗", "Spotify", "找不到", "沒有", "還在", "目前", "後面")):
            await interaction.followup.send(msg, ephemeral=True)

    @discord.ui.button(emoji="⏮️", label="上一首", custom_id="kao:prev", row=0)
    async def prev_btn(self, interaction, _):
        await self._run(interaction, "previous")

    @discord.ui.button(emoji="⏯️", label="播放/暫停", style=discord.ButtonStyle.primary, custom_id="kao:toggle", row=0)
    async def toggle_btn(self, interaction, _):
        await self._run(interaction, "toggle")

    @discord.ui.button(emoji="⏭️", label="下一首", custom_id="kao:next", row=0)
    async def next_btn(self, interaction, _):
        await self._run(interaction, "skip")

    @discord.ui.button(emoji="⏹️", label="停止", style=discord.ButtonStyle.danger, custom_id="kao:stop", row=0)
    async def stop_btn(self, interaction, _):
        await self._run(interaction, "stop")

    @discord.ui.button(emoji="📜", label="佇列", custom_id="kao:queue", row=1)
    async def queue_btn(self, interaction, _):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(await queue_text(interaction.guild), ephemeral=True)


_guilds: dict[int, discord.Guild] = {}


async def refresh(guild_id: int, force: bool = False) -> None:
    """用目前狀態更新面板訊息。"""
    message, guild = _panels.get(guild_id), _guilds.get(guild_id)
    if guild is None and message is not None:
        guild = message.guild
    if not message or not guild:
        return
    st = await _state(guild)
    if not force and _last.get(guild_id) == st:
        return
    _last[guild_id] = st
    try:
        await message.edit(embed=_embed(st), view=PlayerView())
    except discord.NotFound:
        _panels.pop(guild_id, None)
    except discord.HTTPException as e:
        log.debug("更新面板失敗:%s", e)


async def _poll(guild_id: int) -> None:
    """Spotify 換歌不會通知我們,所以每幾秒看一次。"""
    while guild_id in _panels and music_common.get_mode(guild_id) == "spotify":
        await asyncio.sleep(7)
        try:
            await refresh(guild_id)
        except Exception:
            log.debug("輪詢失敗", exc_info=True)


async def show(guild: discord.Guild, channel) -> None:
    """在頻道最下面貼一個新的面板,舊的刪掉。"""
    gid = guild.id
    _guilds[gid] = guild
    st = await _state(guild)
    old = _panels.pop(gid, None)
    if old:
        try:
            await old.delete()
        except discord.HTTPException:
            pass
    _panels[gid] = await channel.send(embed=_embed(st), view=PlayerView())
    _last[gid] = st
    if music_common.get_mode(gid) == "spotify" and (gid not in _pollers or _pollers[gid].done()):
        _pollers[gid] = asyncio.create_task(_poll(gid))


music_common.set_change_listener(refresh)
