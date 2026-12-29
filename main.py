"""入口。負責:連上 Discord、判斷什麼時候該回話、手動指令(!cmd 等)。

真正的「腦」在 llm_agent.py,「手」在 tools.py。
啟動:  python main.py
"""
import asyncio
import logging
import random
import re
import sys

import discord
from discord.ext import commands, tasks

import config
import dice
import file_search
import features
import llm_agent
import memory_store
import music_player
import reminders
import slash
import tts
import vision
import weather
from tools import PANEL_SENT, PLAYER_SENT, ToolContext, execute_tool, run_shell

log = logging.getLogger("main")      # logging 的設定由啟動端負責(launcher.py 或下方的 __main__)

intents = discord.Intents.default()
intents.message_content = True          # 需要在開發者後台打開 Message Content Intent
bot = commands.Bot(command_prefix=config.COMMAND_PREFIX, intents=intents, help_command=None)
agent = llm_agent.LLMAgent()
file_search.set_summarizer(agent.summarize)
slash.register(bot, agent)
_background: set[asyncio.Task] = set()
_synced = False


def spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


@tasks.loop(seconds=20)
async def scheduler() -> None:
    for job in (reminders.fire_due, weather.fire_due):
        try:
            await job(bot)
        except Exception:
            log.exception("排程工作失敗")


@bot.listen("on_guild_join")
async def _sync_new(guild: discord.Guild) -> None:
    await slash.sync(bot, guild)


@bot.listen("on_connect")
async def _register_views() -> None:
    bot.add_view(music_player.PlayerView())      # 重開後,舊的控制面板按鈕還能用


# ───────── 小工具 ─────────
def admin_only():
    return commands.check(lambda ctx: ctx.author.id in config.ADMIN_IDS)


def strip_mention(text: str) -> str:
    return re.sub(rf"<@!?{bot.user.id}>|<@&\d+>", "", text).strip()


async def send_long(message: discord.Message, text: str) -> None:
    """Discord 單則上限 2000 字,超過就分段。"""
    chunks = [text[i:i + 1900] for i in range(0, len(text), 1900)] or [text]
    for i, chunk in enumerate(chunks):
        if i == 0:
            await message.reply(chunk, mention_author=False)
        else:
            await message.channel.send(chunk)


# ───────── 事件 ─────────
@bot.event
async def on_ready():
    log.info("已登入:%s (id=%s)", bot.user, bot.user.id)
    if not config.ADMIN_IDS:
        log.warning("ADMIN_IDS 是空的:沒有人能使用電腦控制與語音工具")
    if not config.GEMINI_API_KEY and not config.ANTHROPIC_API_KEY:
        log.warning("沒有 GEMINI_API_KEY / ANTHROPIC_API_KEY:本地模型失敗時不會有備援")
    if config.CLOUD_MODE:
        log.info("雲端模式:不使用本機檔案、電腦控制、Spotify")
    global _synced
    if not _synced:
        _synced = True
        for guild in bot.guilds:
            await slash.sync(bot, guild)
    if not scheduler.is_running():
        scheduler.start()


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # 以 ! 開頭 -> 交給手動指令處理
    if message.content.startswith(config.COMMAND_PREFIX):
        await bot.process_commands(message)
        return

    # Discord 有時候 @卡歐 會選到同名的「機器人身分組」,那個也算叫他
    own_role = message.guild.self_role if message.guild else None
    mentioned = bot.user in message.mentions or (own_role is not None and own_role in message.role_mentions)
    in_chat_channel = message.channel.id in config.CHAT_CHANNEL_IDS
    is_dm = isinstance(message.channel, discord.DMChannel)

    if mentioned or in_chat_channel or is_dm:
        await handle_chat(message)
    else:
        await maybe_interject(message)


async def handle_chat(message: discord.Message) -> None:
    text = strip_mention(message.content)
    has_image = vision.has_images(message.attachments)
    if not has_image and await handle_direct(message, text):
        return
    images = await vision.load(message.attachments) if has_image else []
    if not text:
        text = "(傳了圖片,沒說別的)" if images else "(對方只叫了你的名字,沒說別的)"
    ctx = ToolContext.from_message(bot, message)
    async with message.channel.typing():
        try:
            reply = await agent.reply(message.channel.id, message.author.display_name, text, ctx,
                                      images=images or None)
        except Exception:
            log.exception("所有模型都失敗")
            reply = "……我這邊出了點問題,等一下再叫我。"
    if reply:
        await send_long(message, reply)
    if reply and message.guild and tts.enabled(message.guild.id) and getattr(message.author, "voice", None):
        spawn(tts.speak(message.guild, message.author, reply))
    if config.MEMORY_ENABLED and not images:
        lines = memory_store.store.note(message.author.id, text)
        if lines:
            spawn(agent.extract_facts(message.author.id, lines))


async def handle_direct(message: discord.Message, text: str) -> bool:
    """固定格式的指令直接做,不經過 AI,比較可靠。"""
    reply = await features.handle(message.author.id, message.channel.id, message.guild, message.author,
                                  slash.can_manage(message.author), text)
    if reply is not None:
        if reply:
            await message.reply(reply[:1900], mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
        return True
    query = file_search.parse_command(text)
    if query:
        if config.CLOUD_MODE or message.author.id not in config.ADMIN_IDS:
            await message.reply("這個我不能幫你做。", mention_author=False)
            return True
        async with message.channel.typing():
            if not await file_search.search_and_show(message.channel, query):
                await message.reply("找不到。", mention_author=False)
        return True
    return False


async def maybe_interject(message: discord.Message) -> None:
    """一般頻道:偶爾貼表情、偶爾插嘴。插嘴時不給任何工具。"""
    if not message.guild or not message.content:
        return
    if reply := dice.roll(message.content) if message.channel.id in config.DICE_CHANNEL_IDS else None:
        await message.reply(reply, mention_author=False)
        return
    if config.RANDOM_CHANNEL_IDS and message.channel.id not in config.RANDOM_CHANNEL_IDS:
        return
    if random.random() < config.RANDOM_REACTION_CHANCE:
        try:
            await message.add_reaction(random.choice(config.RANDOM_REACTIONS))
        except discord.HTTPException:
            pass
    if random.random() < config.RANDOM_REPLY_CHANCE:
        try:
            reply = await agent.reply(message.channel.id, message.author.display_name,
                                      message.content, ctx=None, interject=True)
            await message.channel.send(reply)
        except Exception:
            log.exception("插嘴失敗")


@bot.event
async def on_command_error(ctx: commands.Context, error: Exception):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.CheckFailure):
        await ctx.reply("這個我不能幫你做。", mention_author=False)
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.reply("後面要接內容啦。", mention_author=False)
        return
    log.error("指令錯誤:%s", error, exc_info=error)


# ───────── 手動指令(全部限管理者) ─────────
@bot.command(name="cmd")
@admin_only()
async def cmd_(ctx: commands.Context, *, command: str):
    """!cmd dir  -> 直接在電腦上執行終端機指令,不經過 AI。"""
    if config.CLOUD_MODE:
        await ctx.reply("雲端版不能用。", mention_author=False)
        return
    async with ctx.typing():
        out = await run_shell(command)
    for i in range(0, len(out), 1900):
        await ctx.send(f"```\n{out[i:i + 1900]}\n```")


async def _search_panel(ctx: commands.Context, source: str, query: str) -> None:
    tctx = ToolContext.from_message(bot, ctx.message)
    result = await execute_tool("search_music", {"source": source, "query": query}, tctx)
    if result not in (PANEL_SENT, PLAYER_SENT):
        await ctx.reply(result, mention_author=False)


@bot.command(name="roll", aliases=["r"])
async def roll_cmd(ctx: commands.Context, *, expr: str = "1d6"):
    """!roll 2d6+1"""
    await ctx.reply(dice.roll(expr) or "格式像這樣:1d6、2d20+3", mention_author=False)


@bot.command(name="find")
@admin_only()
async def find_cmd(ctx: commands.Context, *, query: str):
    """!find 關鍵字 -> 找電腦裡的檔案"""
    if config.CLOUD_MODE:
        await ctx.reply("雲端版不能用。", mention_author=False)
        return
    async with ctx.typing():
        if not await file_search.search_and_show(ctx.channel, query):
            await ctx.reply("找不到。", mention_author=False)


@bot.command(name="yt")
async def yt(ctx: commands.Context, *, query: str):
    """!yt 關鍵字或網址 -> YouTube 點歌面板"""
    async with ctx.typing():
        await _search_panel(ctx, "youtube", query)


@bot.command(name="sp")
async def sp(ctx: commands.Context, *, query: str):
    """!sp 關鍵字 -> Spotify 點歌面板"""
    async with ctx.typing():
        await _search_panel(ctx, "spotify", query)


def _make_music_command(action: str):
    async def _cmd(ctx: commands.Context):
        result = await execute_tool("music_control", {"action": action}, ToolContext.from_message(bot, ctx.message))
        await ctx.reply(result, mention_author=False)
    return _cmd


for _name, _action in {"skip": "skip", "stop": "stop", "pause": "pause", "resume": "resume",
                       "leave": "leave", "np": "now_playing", "prev": "previous"}.items():
    bot.command(name=_name)(_make_music_command(_action))


@bot.command(name="tone")
@admin_only()
async def tone(ctx: commands.Context, *, text: str = ""):
    """!tone 說話再懶一點、多吐槽  /  !tone reset  /  !tone(查看目前設定)"""
    if not text:
        await ctx.reply(f"目前的語氣偏好:{agent.get_style() or '(沒有額外設定)'}", mention_author=False)
    elif text.strip().lower() in ("reset", "重設"):
        agent.set_style("")
        await ctx.reply("已恢復預設語氣。", mention_author=False)
    else:
        agent.set_style(text)
        await ctx.reply("記住了。", mention_author=False)


@bot.command(name="clear")
@admin_only()
async def clear(ctx: commands.Context):
    """!clear -> 清掉這個頻道的對話記憶"""
    agent.clear_history(ctx.channel.id)
    await ctx.reply("好,剛剛聊的我就當作沒發生過。", mention_author=False)
    
@bot.command(name="queue", aliases=["q"])
async def queue_cmd(ctx: commands.Context):
    """!queue 或 !q -> 查看目前播放與待播佇列"""
    result = await execute_tool("music_control", {"action": "queue"}, ToolContext.from_message(bot, ctx.message))
    await ctx.reply(result, mention_author=False)

@bot.command(name="like", aliases=["splike", "love"])
async def liked_cmd(ctx: commands.Context):
    """!like -> 播放本機 Spotify 已按讚的歌曲（喜愛內容）"""
    async with ctx.typing():
        tctx = ToolContext.from_message(bot, ctx.message)
        result = await execute_tool("play_spotify_liked", {"shuffle": True}, tctx)
        if result != PLAYER_SENT:
            await ctx.reply(result, mention_author=False)

# ───────── 啟動 / 停止(launcher.py 會在背景執行緒呼叫) ─────────
_loop: asyncio.AbstractEventLoop | None = None


async def _runner() -> None:
    global _loop
    _loop = asyncio.get_running_loop()
    async with bot:
        await bot.start(config.DISCORD_TOKEN)


def run() -> None:
    """啟動機器人(會一直阻塞到機器人關閉)。"""
    asyncio.run(_runner())


def stop(timeout: float = 10) -> None:
    """從別的執行緒要求機器人正常關閉。"""
    if _loop is not None and _loop.is_running():
        asyncio.run_coroutine_threadsafe(bot.close(), _loop).result(timeout)


if __name__ == "__main__":
    # 純終端機模式(沒有記錄視窗):python main.py
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(config.BASE_DIR / ("bot.log" if config.BOT_PROFILE == "kao" else f"{config.BOT_PROFILE}.log"),
                                      encoding="utf-8")],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("discord.voice_state").setLevel(logging.DEBUG)
    logging.getLogger("discord.player").setLevel(logging.DEBUG)
    run()
