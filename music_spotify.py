"""Spotify:用 Web API 搜尋並控制「本機的 Spotify 軟體」,再用虛擬音源線把聲音轉播進語音頻道。

聲音路徑:
  本機 Spotify -> CABLE Input(虛擬喇叭) -> CABLE Output(虛擬麥克風) -> FFmpeg 擷取 -> Discord 語音

第一次使用請先單獨執行一次本檔做登入授權:  python music_spotify.py
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import ctypes
import discord
import spotipy
from spotipy.oauth2 import SpotifyOAuth

import config
import music_common
from music_common import Track, ensure_voice, make_ffmpeg_audio

log = logging.getLogger("music.spotify")

_SCOPE = "user-read-playback-state user-modify-playback-state user-library-read"
_sp: spotipy.Spotify | None = None


def _client() -> spotipy.Spotify:
    global _sp
    if _sp is None:
        if not (config.SPOTIFY_CLIENT_ID and config.SPOTIFY_CLIENT_SECRET):
            raise RuntimeError("尚未在 .env 設定 Spotify 的 client id / secret")
        _sp = spotipy.Spotify(auth_manager=SpotifyOAuth(
            client_id=config.SPOTIFY_CLIENT_ID,
            client_secret=config.SPOTIFY_CLIENT_SECRET,
            redirect_uri=config.SPOTIFY_REDIRECT_URI,
            scope=_SCOPE,
            cache_path=str(config.DATA_DIR / ".spotify_cache"),
            open_browser=True,
        ))
    return _sp


def _local_device_id(sp: spotipy.Spotify) -> str | None:
    """找出這台電腦上的 Spotify 裝置。"""
    devices = sp.devices().get("devices", [])
    if config.SPOTIFY_DEVICE_NAME:
        devices = [d for d in devices if d["name"].lower() == config.SPOTIFY_DEVICE_NAME.lower()]
    else:
        devices = [d for d in devices if d.get("type") == "Computer"]
    if not devices:
        return None
    active = [d for d in devices if d.get("is_active")]
    return (active or devices)[0]["id"]


# ───────── 搜尋 ─────────
def _search_sync(query: str, limit: int) -> list[Track]:
    res = _client().search(q=query, type="track", limit=min(limit, 10))   # 2026 起上限 10
    tracks = []
    for it in res["tracks"]["items"]:
        images = it["album"].get("images") or []
        tracks.append(Track(
            source="spotify",
            title=it["name"],
            artist=", ".join(a["name"] for a in it["artists"]),
            duration=it["duration_ms"] // 1000,
            url=it["uri"],
            thumbnail=images[0]["url"] if images else None,
        ))
    return tracks


async def search(query: str) -> list[Track]:
    return await asyncio.to_thread(_search_sync, query, config.SEARCH_RESULT_COUNT)


# ───────── 控制本機 Spotify ─────────
def _press_enter_key() -> None:
    vk_return = 0x0D
    keyeventf_keyup = 0x0002
    ctypes.windll.user32.keybd_event(vk_return, 0, 0, 0)
    time.sleep(0.05)
    ctypes.windll.user32.keybd_event(vk_return, 0, keyeventf_keyup, 0)


def _play_sync(uri: str) -> None:
    sp = _client()
    dev = _local_device_id(sp)
    if dev is None:                      # Spotify 沒開:幫忙開起來再找一次
        os.startfile("spotify:")
        time.sleep(6)
        dev = _local_device_id(sp)
    if dev is None:
        raise RuntimeError("找不到本機的 Spotify 裝置,請確認電腦上的 Spotify 已開啟並登入")
    try:
        sp.start_playback(device_id=dev, uris=[uri])
    except Exception:
        # 裝置閒置時先強制喚醒並轉移播放權限，再重試指定曲目
        sp.transfer_playback(device_id=dev, force_play=True)
        time.sleep(0.6)
        sp.start_playback(device_id=dev, uris=[uri])


async def play_track(track: Track) -> str:
    """回傳 "api" 表示用 API 直接播放,"uri" 表示退而求其次只幫忙開啟歌曲。"""
    try:
        await asyncio.to_thread(_play_sync, track.url)
        return "api"
    except Exception as e:
        log.warning("Spotify API 播放失敗(%s),改用開啟 URI", e)
        await asyncio.to_thread(os.startfile, track.url)
        await asyncio.sleep(1.5)
        await asyncio.to_thread(_press_enter_key)
        return "uri"
def _queue_sync(uri: str, start_now: bool) -> str:
    sp = _client()
    dev = _local_device_id(sp)
    if dev is None:
        os.startfile("spotify:")
        time.sleep(6)
        dev = _local_device_id(sp)
    if dev is None:
        raise RuntimeError("找不到本機的 Spotify 裝置,請確認電腦上的 Spotify 已開啟並登入")
    cur = sp.current_playback()
    if start_now or not cur or not cur.get("item"):
        _play_sync(uri)
        return "play"
    sp.add_to_queue(uri, device_id=dev)     # 暫停中也只排隊,不會把原本的歌蓋掉
    return "queue"


async def queue_track(track: Track, start_now: bool = False) -> str:
    """回傳 'queue' 表示已加入待播清單,'play' 表示直接開始播,'failed' 表示沒加成功。"""
    try:
        return await asyncio.to_thread(_queue_sync, track.url, start_now)
    except Exception as e:
        log.warning("Spotify 加入佇列失敗:%s", e)
        return "failed"


async def get_queue_info() -> tuple[str | None, list[str]]:
    """回傳 (目前播放曲目, 接下來待播清單)。"""
    def run() -> tuple[str | None, list[str]]:
        q_data = _client().queue()
        cur_item = q_data.get("currently_playing")
        cur_str = None
        if cur_item:
            artists = ", ".join(a["name"] for a in cur_item.get("artists", []))
            cur_str = f"{cur_item['name']} - {artists}"
        upcoming = []
        for it in q_data.get("queue", [])[:10]:
            artists = ", ".join(a["name"] for a in it.get("artists", []))
            upcoming.append(f"{it['name']} - {artists}")
        return cur_str, upcoming
    return await asyncio.to_thread(run)

async def control(action: str) -> tuple[bool, str]:
    """action: pause / resume / next / previous"""
    def run() -> tuple[bool, str]:
        sp = _client()
        dev = _local_device_id(sp)
        if dev is None:
            return False, "找不到本機的 Spotify 裝置，請確認 Spotify 已開啟。"
        try:
            if action == "pause":
                sp.pause_playback(device_id=dev)
            elif action == "resume":
                sp.start_playback(device_id=dev)
            elif action == "next":
                sp.next_track(device_id=dev)
            elif action == "previous":
                sp.previous_track(device_id=dev)
            return True, "操作成功"
        except Exception as e:
            log.warning("Spotify 控制 (%s) 失敗: %s", action, e)
            if "Restriction violated" in str(e):
                return False, "Spotify 目前沒有下一首可切換（單曲播放中且無待播清單）。"
            return False, f"Spotify 操作失敗: {e}"
    return await asyncio.to_thread(run)


async def now_playing() -> str | None:
    info = await playback_info()
    return f"{info['title']} - {info['artist']}" if info else None


async def playback_info() -> dict | None:
    """給控制面板用的目前播放狀態。"""
    def run():
        cur = _client().current_playback()
        if not cur or not cur.get("item"):
            return None
        it = cur["item"]
        images = (it.get("album") or {}).get("images") or []
        return {
            "title": it["name"],
            "artist": ", ".join(a["name"] for a in it.get("artists", [])),
            "duration": (it.get("duration_ms") or 0) // 1000,
            "thumbnail": images[0]["url"] if images else None,
            "playing": bool(cur.get("is_playing")),
        }
    return await asyncio.to_thread(run)


def _pause_in_background(_guild_id: int) -> None:
    def run():
        try:
            sp = _client()
            sp.pause_playback(device_id=_local_device_id(sp))
        except Exception as e:
            log.debug("暫停本機 Spotify 失敗:%s", e)
    threading.Thread(target=run, daemon=True).start()


# 切到 YouTube 時,把本機 Spotify 暫停,不然電腦還在自己播
music_common.register_clear_hook("spotify", _pause_in_background)


# ───────── 轉播進語音頻道 ─────────
_capture_id: dict[int, int] = {}
def start_capture(vc: discord.VoiceClient) -> None:
    """開始把虛擬音源線的聲音丟進語音頻道。已經在轉播就什麼都不做。"""
    music_common.switch_mode(vc, "spotify")
    if vc.is_playing() or vc.is_paused():
        return
    gid = vc.guild.id
    capture = make_ffmpeg_audio(
        f"audio={config.VIRTUAL_CABLE_DEVICE}",
        before_options="-f dshow -sample_rate 48000 -channels 2 -audio_buffer_size 50",
        options="-vn",
    )
    source = discord.PCMVolumeTransformer(capture, volume=config.RELAY_VOLUME)
    _capture_id[gid] = my_id = _capture_id.get(gid, 0) + 1
    started = time.monotonic()

    def _after(err):
        elapsed = time.monotonic() - started
        if err:
            log.error("[SP] 轉播錯誤:%s", err)
        elif elapsed < 3:
            log.warning("[SP] 轉播 %.1f 秒就結束了,通常是 VIRTUAL_CABLE_DEVICE 名稱不對,"
                        "或 FFmpeg 打不開該裝置,請看 ffmpeg.log", elapsed)
        if _capture_id.get(gid) == my_id:
            music_common.clear_mode_if(gid, "spotify")

    vc.play(source, after=_after)
    log.info("[SP] 開始轉播虛擬音源線:%s", config.VIRTUAL_CABLE_DEVICE)


async def on_pick(interaction: discord.Interaction, track: Track, play_now: bool = False) -> str:
    """點歌面板選定歌曲後會呼叫這裡。沒在轉播就直接播,轉播中就排隊(按了插播則直接換歌)。"""
    vc = await ensure_voice(interaction.guild, interaction.user)
    # 一定要在 start_capture 之前判斷,它會把模式改成 spotify
    idle = music_common.get_mode(vc.guild.id) != "spotify"
    start_capture(vc)                    # 先接上音源,才不會漏掉歌的開頭
    if idle or play_now:
        how = await play_track(track)
        log.info("[SP] 播放方式:%s(api=已叫本機 Spotify 播放,uri=只幫忙開啟)", how)
        if how == "api":
            return f"開始轉播:**{track.title}**"
        return f"已在電腦上開啟:**{track.title}**(沒辦法用 API 直接播放,可能要手動按播放)"
    how = await queue_track(track)
    if how == "queue":
        return f"已加入 Spotify 佇列:**{track.title}**"
    if how == "play":
        return f"開始轉播:**{track.title}**"
    return f"加入佇列失敗:**{track.title}**,請看記錄視窗。"

def _play_liked_sync(shuffle: bool = True, limit: int = 50) -> tuple[str, int]:
    sp = _client()
    dev = _local_device_id(sp)
    if dev is None:
        os.startfile("spotify:")
        time.sleep(6)
        dev = _local_device_id(sp)
    if dev is None:
        raise RuntimeError("找不到本機的 Spotify 裝置,請確認電腦上的 Spotify 已開啟並登入")

    res = sp.current_user_saved_tracks(limit=min(limit, 50))
    items = res.get("items") or []
    if not items:
        raise RuntimeError("你的 Spotify「已按讚的歌曲」清單是空的。")

    uris = [it["track"]["uri"] for it in items if it.get("track") and it["track"].get("uri")]
    if shuffle:
        import random
        random.shuffle(uris)

    first_track = items[0]["track"]
    for it in items:
        if it.get("track") and it["track"].get("uri") == uris[0]:
            first_track = it["track"]
            break

    artists = ", ".join(a["name"] for a in first_track.get("artists", []))
    first_title = f"{first_track['name']} - {artists}"

    try:
        sp.start_playback(device_id=dev, uris=uris)
    except Exception:
        sp.transfer_playback(device_id=dev, force_play=True)
        time.sleep(0.6)
        sp.start_playback(device_id=dev, uris=uris)

    return first_title, len(uris)


async def play_liked(vc: discord.VoiceClient, shuffle: bool = True) -> tuple[str, int]:
    """開始轉播並播放 Spotify 已按讚的歌曲，回傳 (第一首歌名, 載入首數)。"""
    start_capture(vc)
    first_title, count = await asyncio.to_thread(_play_liked_sync, shuffle, 50)
    log.info("[SP] 已開始播放喜愛內容（共 %d 首），首曲:%s", count, first_title)
    return first_title, count


if __name__ == "__main__":
    # 第一次授權用:會開瀏覽器請你登入並同意
    logging.basicConfig(level=logging.INFO)
    devs = _client().devices().get("devices", [])
    print("授權成功。目前看得到的 Spotify 裝置:", [d["name"] for d in devs] or "(沒有,請先開啟 Spotify)")

