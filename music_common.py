"""YouTube / Spotify 共用的部分:曲目資料結構、語音頻道連線、播放模式切換、點歌嵌入面板。"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import config
import discord

log = logging.getLogger("music")


@dataclass
class Track:
    source: str                   # "youtube" 或 "spotify"
    title: str
    artist: str
    duration: int | None          # 秒
    url: str                      # YouTube 影片網址,或 Spotify URI
    thumbnail: str | None = None
    requested_by: str = ""

    @property
    def link(self) -> str:
        if self.source == "spotify":
            return "https://open.spotify.com/track/" + self.url.split(":")[-1]
        return self.url


class VoiceError(Exception):
    """可預期的語音錯誤,訊息可以直接顯示給使用者。"""


def fmt_duration(sec: int | None) -> str:
    if not sec:
        return "?:??"
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ───────── 播放模式:同一時間一個伺服器只會有一種音源 ─────────
_mode: dict[int, str] = {}                              # guild_id -> "youtube" | "spotify"
_clear_hooks: dict[str, Callable[[int], None]] = {}     # 模式 -> 離開該模式時要做的清理


def register_clear_hook(mode: str, fn: Callable[[int], None]) -> None:
    _clear_hooks[mode] = fn


def get_mode(guild_id: int) -> str | None:
    return _mode.get(guild_id)


def set_mode(guild_id: int, mode: str | None) -> None:
    if mode is None:
        _mode.pop(guild_id, None)
    else:
        _mode[guild_id] = mode


def clear_mode_if(guild_id: int, mode: str) -> None:
    """只有目前模式還是 mode 時才清掉(避免舊音源結束時誤清新音源)。"""
    if _mode.get(guild_id) == mode:
        _mode.pop(guild_id, None)


def switch_mode(vc: discord.VoiceClient, new_mode: str) -> None:
    """切換音源:先清掉舊音源(YouTube 佇列、暫停本機 Spotify),再停止目前播放。"""
    gid = vc.guild.id
    if getattr(getattr(vc, "source", None), "is_tts", False):
        vc.stop()                          # 正在念稿:先停,不然歌會卡在佇列
    old = _mode.get(gid)
    if old and old != new_mode:
        hook = _clear_hooks.get(old)
        if hook:
            hook(gid)
        if vc.is_playing() or vc.is_paused():
            vc.stop()
    _mode[gid] = new_mode


# ───────── FFmpeg ─────────
def make_ffmpeg_audio(source: str, **kwargs) -> discord.FFmpegPCMAudio:
    """建立 FFmpeg 音源,並把 FFmpeg 的錯誤輸出寫進 ffmpeg.log。沒聲音時第一個要看的就是這個檔案。"""
    path = config.BASE_DIR / "ffmpeg.log"
    mode = "wb" if path.exists() and path.stat().st_size > 2_000_000 else "ab"   # 太大就重寫

    with open(path, mode) as err:
        err.write(f"\n=== {datetime.now():%m-%d %H:%M:%S} 新的 FFmpeg 程序 ===\n".encode("utf-8"))
        err.flush()
        return discord.FFmpegPCMAudio(source, executable=config.FFMPEG_PATH, stderr=err, **kwargs)


# ───────── 語音頻道 ─────────
def require_voice(member) -> discord.VoiceChannel:
    if not isinstance(member, discord.Member) or not member.voice or not member.voice.channel:
        raise VoiceError("使用者目前不在任何語音頻道裡。")
    return member.voice.channel


async def ensure_voice(guild: discord.Guild, member) -> discord.VoiceClient:
    """加入(或移動到)使用者所在的語音頻道。"""
    channel = require_voice(member)
    perms = channel.permissions_for(guild.me)
    if not perms.connect:
        raise VoiceError("機器人沒有「連線」這個語音頻道的權限。")
    if not perms.speak:
        raise VoiceError("機器人在這個語音頻道沒有「說話」權限,進去了也不會有聲音。"
                         "請到頻道權限讓機器人開啟「說話」。")
    vc = guild.voice_client
    if vc is not None and not vc.is_connected():
        await vc.disconnect(force=True)
        vc = None
    if vc is None:
        vc = await channel.connect()
        log.info("[VOICE] 已加入語音頻道:%s", channel.name)
    elif vc.channel.id != channel.id:
        # 跨頻道移動：停止舊頻道的播放並清空舊佇列，讓新頻道點的第一首歌直接開始播
        import music_spotify
        import music_youtube

        gid = guild.id
        old_mode = get_mode(gid)
        music_youtube.clear_queue(gid)
        if old_mode == "spotify":
            await music_spotify.control("pause")
        set_mode(gid, None)
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        await vc.move_to(channel)
        log.info("[VOICE] 已移動至新語音頻道並重置播放:%s", channel.name)
    return vc

# ───────── 點歌嵌入面板 ─────────
OnPick = Callable[[discord.Interaction, Track, bool], Awaitable[str]]

# 音樂狀態改變時要通知誰(控制面板在 music_player.py 註冊)
_change_listener: Callable[[int], Awaitable[None]] | None = None


def set_change_listener(fn: Callable[[int], Awaitable[None]]) -> None:
    global _change_listener
    _change_listener = fn


async def notify_changed(guild_id: int) -> None:
    if _change_listener:
        try:
            await _change_listener(guild_id)
        except Exception:
            log.exception("更新控制面板失敗")


def _color(source: str) -> int:
    return 0xFF0000 if source == "youtube" else 0x1DB954


def _safe(text: str) -> str:
    return text.replace("[", "(").replace("]", ")")


def _chosen_embed(track: Track) -> discord.Embed:
    e = discord.Embed(
        title="已選擇",
        description=f"[{_safe(track.title)}]({track.link})\n{track.artist} · {fmt_duration(track.duration)}",
        color=_color(track.source),
    )
    if track.thumbnail:
        e.set_thumbnail(url=track.thumbnail)
    return e


class TrackPickerView(discord.ui.View):
    """下拉選單 + 插播開關 + 取消。只有點歌的人或管理者能操作。"""

    def __init__(self, tracks: list[Track], requester_id: int, on_pick: OnPick):
        super().__init__(timeout=config.PICKER_TIMEOUT)
        self.tracks = tracks
        self.requester_id = requester_id
        self.on_pick = on_pick
        self.play_now = False
        self.message: discord.Message | None = None

        self.select = discord.ui.Select(
            placeholder="選一首(正在播歌的話會排進佇列)",
            options=[
                discord.SelectOption(
                    label=t.title[:100] or "(無標題)",
                    description=f"{t.artist} · {fmt_duration(t.duration)}"[:100],
                    value=str(i),
                )
                for i, t in enumerate(tracks)
            ],
        )
        self.select.callback = self._on_select
        self.add_item(self.select)

        self.now_button = discord.ui.Button(label="插播:關", style=discord.ButtonStyle.secondary)
        self.now_button.callback = self._on_toggle
        self.add_item(self.now_button)

        cancel = discord.ui.Button(label="取消", style=discord.ButtonStyle.secondary)
        cancel.callback = self._on_cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.requester_id or interaction.user.id in config.ADMIN_IDS:
            return True
        await interaction.response.send_message("這不是你的面板。", ephemeral=True)
        return False

    async def _on_toggle(self, interaction: discord.Interaction):
        self.play_now = not self.play_now
        self.now_button.label = "插播:開(立刻播)" if self.play_now else "插播:關"
        self.now_button.style = discord.ButtonStyle.primary if self.play_now else discord.ButtonStyle.secondary
        await interaction.response.edit_message(view=self)

    async def _on_select(self, interaction: discord.Interaction):
        track = self.tracks[int(self.select.values[0])]
        track.requested_by = interaction.user.display_name
        # 3 秒內一定要先回應互動,所以先把面板改成「已選擇」,再慢慢處理語音
        await interaction.response.edit_message(embed=_chosen_embed(track), view=None)
        self.stop()
        try:
            msg = await self.on_pick(interaction, track, self.play_now)
        except VoiceError as e:
            await interaction.followup.send(str(e))
            return
        except Exception as e:
            log.exception("播放失敗")
            await interaction.followup.send(f"播放失敗:{e}")
            return

        await interaction.followup.send(msg.replace("**", ""))
        if interaction.guild:
            import music_player
            await music_player.show(interaction.guild, interaction.channel)

    async def _on_cancel(self, interaction: discord.Interaction):
        await interaction.response.edit_message(content="取消了。", embed=None, view=None)
        self.stop()

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(content="(面板已逾時)", view=None)
            except discord.HTTPException:
                pass


async def send_picker(channel, requester, tracks: list[Track], on_pick: OnPick) -> None:
    label = "YouTube" if tracks[0].source == "youtube" else "Spotify"
    lines = [
        f"**{i + 1}.** {_safe(t.title)}\n└ {t.artist} · {fmt_duration(t.duration)}"
        for i, t in enumerate(tracks)
    ]
    embed = discord.Embed(title=f"{label} 搜尋結果", description="\n".join(lines), color=_color(tracks[0].source))
    embed.set_footer(text=f"{requester.display_name},請在 {config.PICKER_TIMEOUT} 秒內從下方選單挑歌")
    view = TrackPickerView(tracks, requester.id, on_pick)
    view.message = await channel.send(embed=embed, view=view)
