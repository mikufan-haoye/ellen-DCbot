"""YouTube:用 yt-dlp 搜尋與取得串流網址,再用 FFmpeg 推進語音頻道,每個伺服器各有一個佇列。"""
from __future__ import annotations

import asyncio
import logging
import shlex
import time
from collections import deque

import discord
from yt_dlp import YoutubeDL

import config
import music_common
from music_common import Track, ensure_voice, make_ffmpeg_audio

log = logging.getLogger("music.youtube")

# 搜尋只要標題等基本資料,不需要真的解析串流,所以用 extract_flat 加快速度
_SEARCH_OPTS = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
_INFO_OPTS = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
_STREAM_OPTS = {
    "format": "bestaudio/best", "quiet": True, "no_warnings": True,
    "noplaylist": True, "skip_download": True,
}
_FFMPEG_BEFORE = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"


# ───────── 搜尋 ─────────
def _search_sync(query: str, limit: int) -> list[Track]:
    if not query.strip():          # 空查詢會讓 yt-dlp 誤判成網址而報錯
        return []
    with YoutubeDL(_SEARCH_OPTS) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
    tracks = []
    for e in info.get("entries") or []:
        if not e or not e.get("id"):
            continue
        tracks.append(Track(
            source="youtube",
            title=e.get("title") or "(無標題)",
            artist=e.get("channel") or e.get("uploader") or "未知頻道",
            duration=int(e["duration"]) if e.get("duration") else None,
            url=f"https://www.youtube.com/watch?v={e['id']}",
            thumbnail=f"https://i.ytimg.com/vi/{e['id']}/hqdefault.jpg",
        ))
    return tracks


async def search(query: str) -> list[Track]:
    return await asyncio.to_thread(_search_sync, query, config.SEARCH_RESULT_COUNT)


def _resolve_sync(url: str) -> Track:
    with YoutubeDL(_INFO_OPTS) as ydl:
        e = ydl.extract_info(url, download=False)
    return Track(
        source="youtube",
        title=e.get("title") or "(無標題)",
        artist=e.get("channel") or e.get("uploader") or "未知頻道",
        duration=int(e["duration"]) if e.get("duration") else None,
        url=e.get("webpage_url") or url,
        thumbnail=e.get("thumbnail"),
    )


async def resolve_url(url: str) -> Track:
    """使用者直接給網址時,不用搜尋,直接解析成一首歌。"""
    return await asyncio.to_thread(_resolve_sync, url)


# ───────── 佇列與播放 ─────────
class _GuildQueue:
    def __init__(self):
        self.items: deque[Track] = deque()
        self.current: Track | None = None
        self.history: deque[Track] = deque(maxlen=50)   # 播過的歌,給「上一首」用
        self.loading = False        # 正在下載中
        self.rewinding = False      # 按了上一首:目前這首不要再記進歷史
        self.generation = 0         # 按停止/清空就加一,下載到一半的歌就不要播了
        self.lock = asyncio.Lock()


_queues: dict[int, _GuildQueue] = {}


def get_queue(guild_id: int) -> _GuildQueue:
    return _queues.setdefault(guild_id, _GuildQueue())


def clear_queue(guild_id: int) -> None:
    q = get_queue(guild_id)
    q.items.clear()
    q.history.clear()
    q.current = None
    q.rewinding = False
    q.generation += 1


# 離開 YouTube 模式(例如切去 Spotify)時,清空佇列
music_common.register_clear_hook("youtube", clear_queue)


def _stream_info_sync(page_url: str) -> tuple[str, dict]:
    """取得串流網址與 YouTube 要求的 HTTP 標頭(沒帶對標頭,FFmpeg 會被 403 擋掉)。"""
    with YoutubeDL(_STREAM_OPTS) as ydl:
        info = ydl.extract_info(page_url, download=False)
    return info["url"], dict(info.get("http_headers") or {})


def _ffmpeg_before(headers: dict | None) -> str:
    opts = _FFMPEG_BEFORE
    if headers:
        blob = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        opts += " -headers " + shlex.quote(blob)      # discord.py 會用 shlex.split 還原
    return opts


def _download_sync(page_url: str) -> str:
    """用 yt-dlp 自己下載音訊到暫存資料夾,回傳檔案路徑。yt-dlp 處理 YouTube 的限制最可靠。"""
    opts = {k: v for k, v in _STREAM_OPTS.items() if k != "skip_download"}
    opts.update({
        "outtmpl": str(config.CACHE_DIR / "%(id)s.%(ext)s"),
        "updatetime": False,            # 檔案時間用下載當下,清理舊檔才不會誤刪
        "noprogress": True, "retries": 3, "fragment_retries": 3,
    })
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(page_url, download=True)
        return ydl.prepare_filename(info)


def _cleanup_cache(max_age_hours: int = 24) -> None:
    now = time.time()
    try:
        for f in config.CACHE_DIR.glob("*"):
            if f.is_file() and now - f.stat().st_mtime > max_age_hours * 3600:
                f.unlink()
    except Exception as e:
        log.debug("清理暫存失敗:%s", e)


_cleanup_cache()


async def _make_source(track: Track) -> discord.PCMVolumeTransformer:
    if track.duration and track.duration <= config.YT_DOWNLOAD_MAX_SECONDS:
        path = await asyncio.to_thread(_download_sync, track.url)
        log.info("[YT] 已下載:%s", path)
        audio = make_ffmpeg_audio(path, options="-vn")
    else:                                # 太長或直播:改用串流
        stream, headers = await asyncio.to_thread(_stream_info_sync, track.url)
        audio = make_ffmpeg_audio(stream, before_options=_ffmpeg_before(headers), options="-vn")
    return discord.PCMVolumeTransformer(audio, volume=config.DEFAULT_VOLUME)


async def _start(vc: discord.VoiceClient, track: Track) -> bool:
    """開始播放一首歌。下載途中被停止就回傳 False;失敗會丟出例外。呼叫前要先拿到 q.lock。"""
    q = get_queue(vc.guild.id)
    generation = q.generation
    q.loading = True
    try:
        source = await _make_source(track)
    finally:
        q.loading = False
    if generation != q.generation or not vc.is_connected() or music_common.get_mode(vc.guild.id) != "youtube":
        source.cleanup()
        return False
    loop = asyncio.get_running_loop()
    started = time.monotonic()

    def _after(err):
        elapsed = time.monotonic() - started
        if err:
            log.error("[YT] 播放錯誤:%s", err)
        elif elapsed < 3:
            log.warning("[YT] 只播了 %.1f 秒就結束了(按了下一首的話可忽略),否則請看 ffmpeg.log", elapsed)
        # after 在播放執行緒被呼叫,要丟回事件迴圈處理下一首
        asyncio.run_coroutine_threadsafe(_play_next(vc), loop)

    vc.play(source, after=_after)
    q.current = track      # 要等 vc.play 成功才記錄,否則失敗後佇列會卡死
    log.info("[YT] 開始播放:%s", track.title)
    return True


async def _play_next(vc: discord.VoiceClient) -> None:
    gid = vc.guild.id
    q = get_queue(gid)
    async with q.lock:
        if music_common.get_mode(gid) != "youtube" or not vc.is_connected():
            return
        if vc.is_playing() or vc.is_paused():
            return
        if q.current is not None and not q.rewinding:
            q.history.append(q.current)
        q.current, q.rewinding = None, False
        while q.items:
            track = q.items.popleft()
            try:
                if await _start(vc, track):
                    break
                return
            except Exception as e:
                log.warning("取得串流失敗,跳過 %s:%s", track.title, e)
        # 播完了也保持 youtube 模式,這樣「上一首」還能用
    await music_common.notify_changed(gid)


async def enqueue(vc: discord.VoiceClient, track: Track, play_now: bool = False) -> int:
    """加入播放。回傳 0 表示馬上開始播,否則是佇列中的位置。"""
    music_common.switch_mode(vc, "youtube")
    q = get_queue(vc.guild.id)
    busy = q.loading or q.current is not None or vc.is_playing() or vc.is_paused()
    if not busy:
        async with q.lock:
            if q.current is None and not (vc.is_playing() or vc.is_paused()):
                try:
                    await _start(vc, track)  # 失敗會直接丟例外,讓呼叫端回報
                except Exception:
                    if q.items:              # 下載期間有人排了歌:接著播,不要卡住
                        asyncio.create_task(_play_next(vc))
                    raise
                return 0
    if play_now:                             # 插播:排到最前面,切掉目前這首
        q.items.appendleft(track)
        if vc.is_playing() or vc.is_paused():
            vc.stop()
            return 0
        return 1
    q.items.append(track)
    return len(q.items)


async def next_track(vc: discord.VoiceClient) -> str:
    q = get_queue(vc.guild.id)
    if q.loading:
        return "還在載入,等一下啦。"
    if not (vc.is_playing() or vc.is_paused()):
        return "目前沒有在播放。"
    had_next = bool(q.items)
    vc.stop()                               # _after 會自動接下一首
    return "下一首。" if had_next else "後面沒歌了,停下來了。"


async def previous_track(vc: discord.VoiceClient) -> str:
    q = get_queue(vc.guild.id)
    if q.loading:
        return "還在載入,等一下啦。"
    if q.current is None:                   # 全部播完了:重播最後一首
        if not q.history:
            return "沒有上一首。"
        music_common.set_mode(vc.guild.id, "youtube")
        q.items.appendleft(q.history.pop())
        await _play_next(vc)
        return "上一首。"
    had_previous = bool(q.history)
    q.items.appendleft(q.current)
    if had_previous:
        q.items.appendleft(q.history.pop())
    q.rewinding = True
    vc.stop()
    return "上一首。" if had_previous else "沒有上一首,從頭播這首。"


async def on_pick(interaction: discord.Interaction, track: Track, play_now: bool = False) -> str:
    """點歌面板選定歌曲後會呼叫這裡。"""
    vc = await ensure_voice(interaction.guild, interaction.user)
    pos = await enqueue(vc, track, play_now)
    if pos == 0:
        return f"開始播放:**{track.title}**"
    return f"已加入佇列(第 {pos} 首):**{track.title}**"
