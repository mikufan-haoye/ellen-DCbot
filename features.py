"""固定格式的指令(提醒、天氣、抽籤、語音、記憶、骰子)。

@卡歐 和斜線指令都走這裡,所以兩邊行為一樣,也不需要經過 AI。
"""
from __future__ import annotations

import re

import config
import dice
import draw
import memory_store
import reminders
import tts
import weather

HELP = """**可以這樣叫我**(前面 @我,或打 / 選指令)
骰子:1d6、2d20+3
抽籤:抽籤、今日運勢、抽 拉麵 火鍋 咖哩、分組 2 A B C D
提醒:提醒我 明天早上9點 交作業、10分鐘後提醒我喝水、每天 23:00 提醒我睡覺、提醒清單、取消提醒 1
倒數:倒數 1/10 期末考、倒數、取消倒數 1
天氣:天氣 台中、每日天氣 開 07:30 台北、每日天氣 關
語音:語音 開、語音 關、念 想講的話
記憶:記住…、你記得什麼、忘記 2、忘記全部、自動記憶 開/關
看圖:傳圖片時 @我
音樂:直接說想聽什麼,或 /play"""


async def handle(user_id: int, channel_id: int, guild, member, can_manage: bool, text: str) -> str | None:
    """是固定指令就回傳回覆文字,否則回傳 None。回傳空字串代表做完了、不用回話。"""
    text = text.strip()
    if not text:
        return None
    if text in ("指令", "幫助", "help", "你會什麼", "你會什麼?", "你會什麼？"):
        if config.MEMORY_ENABLED:
            return HELP
        return "\n".join(line for line in HELP.split("\n") if not line.startswith("記憶:"))
    reply = (dice.roll(text) or (memory_store.handle_command(user_id, text) if config.MEMORY_ENABLED else None)
             or draw.handle(user_id, text) or reminders.handle(user_id, channel_id, text))
    if reply is not None:
        return reply
    reply = await weather.handle(channel_id, user_id, can_manage, text)
    if reply is not None:
        return reply
    if m := re.fullmatch(r"語音\s*(開|關)", text):
        if guild is None:
            return "私訊沒辦法講話。"
        return tts.set_enabled(guild.id, m.group(1) == "開")
    if m := re.match(r"^[念唸][\s:：]+(.+)$", text, re.S):
        if guild is None:
            return "私訊沒辦法講話。"
        return await tts.speak(guild, member, m.group(1))
    return None
