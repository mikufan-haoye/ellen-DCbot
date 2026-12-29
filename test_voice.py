import asyncio
import logging
import math
import os
import struct
import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
bot = commands.Bot(command_prefix="!", intents=intents)


class BeepSource(discord.AudioSource):
    def __init__(self, seconds: int = 8):
        self.frames = 0
        self.max_frames = seconds * 50
        self.sample_idx = 0

    def read(self) -> bytes:
        if self.frames >= self.max_frames:
            return b""
        buf = bytearray()
        for _ in range(960):
            amp = 14000 if (self.frames % 50) < 25 else 0
            val = int(amp * math.sin(2 * math.pi * 440 * self.sample_idx / 48000))
            buf.extend(struct.pack("<hh", val, val))
            self.sample_idx += 1
        self.frames += 1
        return bytes(buf)


@bot.command(name="testvoice")
async def test_voice(ctx: commands.Context):
    if not ctx.author.voice or not ctx.author.voice.channel:
        await ctx.send("請先進入語音頻道。")
        return
    vc = ctx.guild.voice_client or await ctx.author.voice.channel.connect()
    await asyncio.sleep(1.5)

    if vc.is_playing():
        vc.stop()
    vc.play(BeepSource(8), after=lambda e: print(f"[播放結束] error={e}"))
    await asyncio.sleep(2.0)

    conn = getattr(vc, "_connection", None)
    player = getattr(vc, "_player", None)
    sess = getattr(conn, "dave_session", None)
    sess_info = {k: getattr(sess, k) for k in ("protocol_version", "epoch", "ready", "can_encrypt") if hasattr(sess, k)} if sess else {}
    conn_nums = {k: v for k, v in vars(conn).items() if isinstance(v, (int, bool, str)) and "token" not in k and "secret" not in k} if conn else {}
    player_loops = getattr(player, "loops", "N/A")

    print(f"[DIAG] player_loops={player_loops} | dave={sess_info}")
    print(f"[DIAG_CONN] {conn_nums}")
    await ctx.send("已發送 8 秒測試訊號。")


bot.run(os.getenv("DISCORD_TOKEN"))