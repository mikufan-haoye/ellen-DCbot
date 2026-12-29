"""讓卡歐在語音頻道把回覆念出來。預設 edge-tts(快、雲端也能用),也可接本機 BreezyVoice。"""
from __future__ import annotations

import asyncio
import logging
import re
import tempfile
from pathlib import Path

import discord
import httpx

import config
import music_common
import music_youtube
from jsonstore import JsonStore

log = logging.getLogger("tts")
store = JsonStore(config.DATA_DIR / "tts.json", {"on": []})
_locks: dict[int, asyncio.Lock] = {}
MAX_CHARS = 200


def enabled(guild_id: int) -> bool:
    return guild_id in store.data["on"]


def set_enabled(guild_id: int, on: bool) -> str:
    ids = set(store.data["on"])
    ids.add(guild_id) if on else ids.discard(guild_id)
    store.data["on"] = sorted(ids)
    store.save()
    return "好,你在語音頻道時我會念出來。" if on else "不念了,嘴巴休息。"


def clean_text(text: str) -> str:
    text = re.sub(r"```.*?```|https?://\S+|<[@#:a][^>]*>", "", text, flags=re.S)
    text = re.sub(r"[*_`~|>#]+", "", text)        # Markdown 符號不要念出來
    return re.sub(r"\s+", " ", text).strip()[:MAX_CHARS]


async def _edge(text: str, path: Path) -> None:
    import edge_tts
    await asyncio.wait_for(edge_tts.Communicate(text, config.TTS_VOICE, rate=config.TTS_RATE).save(str(path)), 30)


async def _breezy(text: str, path: Path) -> None:
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(config.BREEZY_URL.rstrip("/") + "/v1/audio/speech", json={"input": text})
        r.raise_for_status()
        path.write_bytes(r.content)


async def synthesize(text: str) -> Path:
    fd = tempfile.NamedTemporaryFile(prefix="kao_tts_", suffix=".audio", delete=False)
    fd.close()
    path = Path(fd.name)
    if config.TTS_PROVIDER == "breezy":
        try:
            await _breezy(text, path)
            return path
        except Exception as e:
            log.warning("BreezyVoice 沒回應(%r),改用 edge-tts", e)
    try:
        await _edge(text, path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _busy(vc: discord.VoiceClient) -> bool:
    """音樂在播、暫停中、或下載中就不插話。"""
    gid = vc.guild.id
    return (vc.is_playing() or vc.is_paused() or music_common.get_mode(gid) == "spotify"
            or bool(getattr(music_youtube.get_queue(gid), "loading", False)))


def stop_speaking(guild) -> None:
    """要放音樂前先閉嘴,不然歌會卡在佇列裡。"""
    vc = guild.voice_client
    if vc and getattr(vc.source, "is_tts", False):
        vc.stop()


async def speak(guild: discord.Guild, member, text: str) -> str:
    """回傳空字串代表有念;否則回傳沒念的原因。"""
    text = clean_text(text)
    if not text:
        return "沒有可以念的字。"
    async with _locks.setdefault(guild.id, asyncio.Lock()):
        path = None
        try:
            music_common.require_voice(member)
            vc = guild.voice_client
            if vc and _busy(vc) and not getattr(vc.source, "is_tts", False):
                return "現在在放音樂,不插嘴。"
            path = await synthesize(text)
            vc = await music_common.ensure_voice(guild, member)
            for _ in range(120):                       # 等上一句念完
                if not (vc.is_playing() and getattr(vc.source, "is_tts", False)):
                    break
                await asyncio.sleep(0.5)
            if _busy(vc):
                return "現在在放音樂,不插嘴。"
            source = discord.PCMVolumeTransformer(music_common.make_ffmpeg_audio(str(path)), 1.0)
            source.is_tts = True

            def _after(err, p=path):
                if err:
                    log.warning("念稿播放錯誤:%r", err)
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass

            vc.play(source, after=_after)
            path = None
            return ""
        except music_common.VoiceError as e:
            return str(e)
        except Exception as e:
            log.warning("念不出來:%r", e)
            return "念不出來,看一下紀錄。"
        finally:
            if path:
                path.unlink(missing_ok=True)
