"""斜線指令。大部分只是把參數組成文字,交給 features.handle,跟 @卡歐 同一套。"""
from __future__ import annotations

import logging
from typing import Literal

import discord
from discord import app_commands

import config
import features
import file_search
import tts
from tools import PANEL_SENT, PLAYER_SENT, ToolContext, execute_tool

log = logging.getLogger("slash")
_NONE = discord.AllowedMentions.none()


def can_manage(user) -> bool:
    perms = getattr(user, "guild_permissions", None)
    return user.id in config.ADMIN_IDS or bool(perms and perms.manage_channels)


def register(bot, agent) -> None:
    tree = bot.tree

    async def send(i: discord.Interaction, text: str, private: bool = False):
        for n in range(0, len(text), 1900):
            await i.followup.send(text[n:n + 1900], allowed_mentions=_NONE, ephemeral=private)

    async def run(i: discord.Interaction, text: str, private: bool = False):
        await i.response.defer(thinking=True, ephemeral=private)
        reply = await features.handle(i.user.id, i.channel_id, i.guild, i.user, can_manage(i.user), text)
        await send(i, "好。" if reply == "" else reply or "格式不對,用 /help 看範例。", private)

    def ctx_of(i: discord.Interaction) -> ToolContext:
        return ToolContext(bot, i.channel, i.user, i.guild, i.user.id in config.ADMIN_IDS)

    async def tool(i: discord.Interaction, name: str, args: dict):
        await i.response.defer(thinking=True)
        result = await execute_tool(name, args, ctx_of(i))
        await send(i, "好。" if result in (PANEL_SENT, PLAYER_SENT) else result)

    @tree.command(name="help", description=f"{config.BOT_NAME}會做什麼")
    async def help_(i: discord.Interaction):
        await run(i, "指令", True)

    @tree.command(name="roll", description="丟骰子")
    @app_commands.describe(expr="像 1d6、2d20+3")
    async def roll(i: discord.Interaction, expr: str = "1d6"):
        await run(i, expr)

    @tree.command(name="draw", description="抽籤(不填=抽運勢籤)")
    @app_commands.describe(options="用空格分開的選項")
    async def draw_(i: discord.Interaction, options: str = ""):
        await run(i, f"抽 {options}" if options else "抽籤")

    @tree.command(name="split", description="分組")
    @app_commands.describe(groups="分幾組", names="用空格分開的名字")
    async def split(i: discord.Interaction, groups: int, names: str):
        await run(i, f"分組 {groups} {names}")

    @tree.command(name="remind", description="設定提醒")
    @app_commands.describe(when="像 明天早上9點、10分鐘後、每天 23:00", what="要提醒什麼")
    async def remind(i: discord.Interaction, when: str, what: str):
        await run(i, f"提醒我 {when} {what}", True)

    @tree.command(name="reminders", description="看我的提醒")
    async def reminders_(i: discord.Interaction):
        await run(i, "提醒清單", True)

    @tree.command(name="unremind", description="取消提醒")
    async def unremind(i: discord.Interaction, number: int):
        await run(i, f"取消提醒 {number}", True)

    @tree.command(name="countdown", description="考試/活動倒數(不填=列出)")
    @app_commands.describe(date="像 1/10", name="像 期末考")
    async def countdown(i: discord.Interaction, date: str = "", name: str = ""):
        await run(i, f"倒數 {date} {name}" if date or name else "倒數")

    @tree.command(name="uncountdown", description="取消倒數")
    async def uncountdown(i: discord.Interaction, number: int):
        await run(i, f"取消倒數 {number}")

    @tree.command(name="weather", description="查天氣")
    async def weather_(i: discord.Interaction, city: str = "台北"):
        await run(i, f"天氣 {city}")

    @tree.command(name="dailyweather", description="每日天氣播報開關")
    @app_commands.describe(switch="開或關", time="像 07:30", city="像 台中")
    async def dailyweather(i: discord.Interaction, switch: Literal["開", "關"], time: str = "", city: str = ""):
        await run(i, f"每日天氣 {switch} {time} {city}".strip())

    @tree.command(name="tts", description="回覆要不要念出來")
    async def tts_(i: discord.Interaction, switch: Literal["開", "關"]):
        await run(i, f"語音 {switch}")

    @tree.command(name="say", description=f"叫{config.BOT_NAME}念一句話")
    async def say(i: discord.Interaction, text: str):
        await run(i, f"念 {text}", True)

    if config.MEMORY_ENABLED:
        @tree.command(name="memory", description=f"看{config.BOT_NAME}記得你什麼")
        async def memory(i: discord.Interaction):
            await run(i, "你記得什麼", True)

        @tree.command(name="remember", description=f"叫{config.BOT_NAME}記住一件事")
        async def remember(i: discord.Interaction, text: str):
            await run(i, f"記住 {text}", True)

        @tree.command(name="forget", description="忘掉一件事(填編號或 全部)")
        async def forget(i: discord.Interaction, what: str):
            await run(i, f"忘記 {what}", True)

        @tree.command(name="automemory", description="自動整理長期記憶開關")
        async def automemory(i: discord.Interaction, switch: Literal["開", "關"]):
            await run(i, f"自動記憶 {switch}", True)

    @tree.command(name="ask", description=f"跟{config.BOT_NAME}說話,可附圖片")
    async def ask(i: discord.Interaction, text: str, image: discord.Attachment | None = None):
        await i.response.defer(thinking=True)
        import vision
        images = await vision.load([image]) if image else []
        try:
            reply = await agent.reply(i.channel_id, i.user.display_name, text, ctx_of(i), images=images or None)
        except Exception:
            log.exception("/ask 失敗")
            reply = "……我這邊出了點問題,等一下再叫我。"
        await send(i, reply or "好。")
        if reply and i.guild and tts.enabled(i.guild.id):
            await tts.speak(i.guild, i.user, reply)

    @tree.command(name="play", description="點歌")
    async def play(i: discord.Interaction, query: str, source: Literal["youtube", "spotify"] = "youtube"):
        await tool(i, "search_music", {"source": source, "query": query})

    for name, action, desc in (("queue", "queue", "看播放佇列"), ("skip", "skip", "下一首"),
                               ("prev", "previous", "上一首"), ("pause", "pause", "暫停"),
                               ("resume", "resume", "繼續播放"), ("stop", "stop", "停止播放"),
                               ("leave", "leave", "離開語音頻道")):
        def make(action=action):
            async def cb(i: discord.Interaction):
                await tool(i, "music_control", {"action": action})
            return cb
        tree.add_command(app_commands.Command(name=name, description=desc, callback=make()))

    if not config.CLOUD_MODE:
        @tree.command(name="find", description="找電腦裡的檔案(限管理者)")
        async def find(i: discord.Interaction, keyword: str):
            if i.user.id not in config.ADMIN_IDS:
                await i.response.send_message("這個我不能幫你做。", ephemeral=True)
                return
            await i.response.defer(thinking=True)
            found = await file_search.search_and_show(i.channel, keyword)
            await send(i, "找到了。" if found else "找不到。")

    @tree.error
    async def on_error(i: discord.Interaction, error: Exception):
        log.error("斜線指令錯誤:%s", error, exc_info=error)
        try:
            msg = "出錯了,看一下紀錄。"
            if i.response.is_done():
                await i.followup.send(msg, ephemeral=True)
            else:
                await i.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass


async def sync(bot, guild) -> None:
    """同步到單一伺服器,幾乎立刻生效。"""
    try:
        bot.tree.copy_global_to(guild=guild)
        done = await bot.tree.sync(guild=guild)
        log.info("斜線指令已同步到 %s(%d 個)", guild.name, len(done))
    except discord.HTTPException as e:
        log.warning("斜線指令同步失敗(%s):%s。邀請連結要勾 applications.commands", guild.name, e)
