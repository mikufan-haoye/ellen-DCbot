"""提醒和考試倒數。存在 data/reminders.json,重開不會忘;機器人沒開時錯過的,開機後補發。"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta

import discord

import config
from jsonstore import JsonStore

log = logging.getLogger("reminders")
store = JsonStore(config.DATA_DIR / "reminders.json", {"next_id": 1, "items": [], "countdowns": []})

MAX_PER_USER = 40
_CN = {"零": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM = r"(?:\d{1,4}|[零一二兩三四五六七八九十]{1,3})"


def now() -> datetime:
    return datetime.now(config.TZ)


def _int(s: str) -> int:
    if s.isdigit():
        return int(s)
    if "十" in s:
        a, b = s.split("十", 1)
        return (_CN.get(a, 1) if a else 1) * 10 + _CN.get(b, 0)
    return _CN[s]


_REL = re.compile(rf"(半個?小時|(?:{_NUM}\s*(?:秒鐘?|分鐘?|個?小時|天)\s*)+)\s*(?:之後|以後|後)")
_REL_PART = re.compile(rf"({_NUM})\s*(秒鐘?|分鐘?|個?小時|天)")
_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*(?:/|月)\s*(\d{1,2})\s*[日號]?")
_DAYWORD = re.compile(r"大後天|後天|明天|明早|明晚|今天|今晚")
_WEEK = re.compile(r"(下)?(?:週|周|星期|禮拜)([一二三四五六日天])")
_TIME = re.compile(rf"(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*({_NUM})\s*(?:[:：]\s*(\d{{2}})|[點点時](?:\s*(半)|\s*(\d{{1,2}})\s*分?)?)")


def parse_when(text: str, base: datetime | None = None) -> tuple[datetime | None, str, bool]:
    """從一句話裡找出時間。回傳 (時間, 剩下的內容, 是否每天)。"""
    base = base or now()
    daily = "每天" in text
    text = text.replace("每天", " ")

    if m := _REL.search(text):
        delta = timedelta()
        if m.group(1).startswith("半"):
            delta = timedelta(minutes=30)
        for n, unit in _REL_PART.findall(m.group(1)):
            key = "seconds" if "秒" in unit else "minutes" if "分" in unit else "hours" if "時" in unit else "days"
            delta += timedelta(**{key: _int(n)})
        if not delta or delta > timedelta(days=3650):
            return None, text, daily
        return base + delta, _clean(text[:m.start()] + " " + text[m.end():]), daily

    day: date | None = None
    period = None
    spans = []
    has_date = False
    if m := _DATE.search(text):
        try:
            day = date(base.year, int(m.group(1)), int(m.group(2)))
            if day < base.date():
                day = day.replace(year=base.year + 1)
        except ValueError:
            return None, text, daily
        spans.append(m.span())
        has_date = True
    elif m := _DAYWORD.search(text):
        word = m.group(0)
        day = base.date() + timedelta(days={"今": 0, "明": 1, "後": 2, "大": 3}[word[0]])
        period = "早上" if word.endswith("早") else "晚上" if word.endswith("晚") else None
        spans.append(m.span())
    elif m := _WEEK.search(text):
        target = "一二三四五六日".index(m.group(2).replace("天", "日"))
        ahead = (target - base.weekday()) % 7
        if m.group(1):
            ahead = 7 - base.weekday() + target
        day = base.date() + timedelta(days=ahead)
        spans.append(m.span())

    hour = minute = None
    if m := _TIME.search(text):
        period = m.group(1) or period
        hour = _int(m.group(2))
        minute = int(m.group(3)) if m.group(3) else 30 if m.group(4) else int(m.group(5) or 0)
        spans.append(m.span())
    if hour is None and day is None:
        return None, text, daily
    if hour is None:
        hour, minute = (21 if period == "晚上" else 9), 0
    if hour > 23 or minute > 59:
        return None, text, daily

    midnight = False
    if period in ("下午", "傍晚", "晚上") and hour < 12:
        hour += 12
    elif period in ("晚上",) and hour == 12:
        hour, midnight = 0, True
    elif period == "凌晨" and hour == 12:
        hour = 0
    elif period == "中午" and hour < 11:
        hour += 12

    when = datetime(*(day or base.date()).timetuple()[:3], hour, minute, tzinfo=config.TZ)
    if midnight:
        when += timedelta(days=1)
    if when <= base and not has_date:
        if day is None and not period and hour < 12 and when + timedelta(hours=12) > base:
            when += timedelta(hours=12)            # 下午三點說「9點」= 晚上九點
        elif day is None or day == base.date():
            when += timedelta(days=1)
        else:
            when += timedelta(days=7)              # 今天是週五又過了時間 -> 下週五

    for a, b in sorted(spans, reverse=True):
        text = text[:a] + " " + text[b:]
    return when, _clean(text), daily


def _clean(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip(" ,，。:：的")
    return re.sub(r"^(要|去記得|記得)\s*", "", s)


_ASK = re.compile(r"^(?:幫我|請|記得)?\s*(?P<a>.{0,30}?)\s*(?:請|要|記得)?提醒(?:一下)?我?\s*(?P<b>.*)$", re.S)


def _fmt(when: datetime) -> str:
    return f"{when:%m/%d}({'一二三四五六日'[when.weekday()]}) {when:%H:%M}"


def add(user_id: int, channel_id: int, when: datetime, what: str, daily: bool = False) -> str:
    if sum(r["user"] == user_id for r in store.data["items"]) >= MAX_PER_USER:
        return "提醒太多了,先取消幾個。"
    item = {"id": store.data["next_id"], "user": user_id, "channel": channel_id,
            "at": when.timestamp(), "text": what[:300] or "時間到了", "daily": daily}
    store.data["next_id"] += 1
    store.data["items"].append(item)
    store.save()
    return f"好。{'每天' if daily else ''}{_fmt(when)} 提醒你:{item['text']}(編號 {item['id']})"


def list_text(user_id: int) -> str:
    mine = sorted((r for r in store.data["items"] if r["user"] == user_id), key=lambda r: r["at"])
    if not mine:
        return "你沒有設任何提醒。"
    return "你的提醒:\n" + "\n".join(
        f"{r['id']}. {'每天 ' if r['daily'] else ''}{_fmt(datetime.fromtimestamp(r['at'], config.TZ))} {r['text']}"
        for r in mine)


def cancel(user_id: int, rid: int) -> str:
    for r in store.data["items"]:
        if r["id"] == rid and r["user"] == user_id:
            store.data["items"].remove(r)
            store.save()
            return f"取消了:{r['text']}"
    return "找不到這個編號的提醒。"


# ───────── 倒數 ─────────
def countdowns(user_id: int, channel_id: int | None = None) -> list[tuple[int, str, date]]:
    today = now().date()
    out = []
    for c in store.data["countdowns"]:
        d = date.fromisoformat(c["date"])
        if d >= today and (c["user"] == user_id or c["channel"] == channel_id):
            out.append(((d - today).days, c["name"], d))
    return sorted(out)


def countdown_text(user_id: int) -> str:
    items = countdowns(user_id)
    if not items:
        return "沒有倒數。用「倒數 1/10 期末考」新增。"
    return "倒數:\n" + "\n".join(
        f"{i}. {name}:{'就是今天' if n == 0 else f'還有 {n} 天'}({d:%m/%d})" for i, (n, name, d) in enumerate(items, 1))


def handle(user_id: int, channel_id: int, text: str) -> str | None:
    text = text.strip()
    if re.fullmatch(r"(提醒清單|我的提醒|提醒列表|提醒)", text):
        return list_text(user_id)
    if m := re.fullmatch(r"(?:取消|刪除)提醒\s*#?(\d+)", text):
        return cancel(user_id, int(m.group(1)))
    if text == "倒數":
        return countdown_text(user_id)
    if m := re.fullmatch(r"(?:取消|刪除)倒數\s*(\d+)", text):
        items = countdowns(user_id)
        i = int(m.group(1)) - 1
        if not 0 <= i < len(items):
            return "沒有這個編號。"
        _, name, d = items[i]
        store.data["countdowns"] = [c for c in store.data["countdowns"]
                                    if not (c["user"] == user_id and c["name"] == name and c["date"] == d.isoformat())]
        store.save()
        return f"取消倒數:{name}"
    if m := re.match(r"^倒數\s+(.+)$", text):
        when, name, _ = parse_when(m.group(1))
        if not when or not name:
            return "格式像這樣:倒數 1/10 期末考"
        store.data["countdowns"].append({"user": user_id, "channel": channel_id,
                                         "name": name[:80], "date": when.date().isoformat()})
        store.save()
        return f"好,{name} 還有 {(when.date() - now().date()).days} 天。"

    m = _ASK.match(text)
    if not m:
        return None
    before, after = m.group("a"), m.group("b")
    if before:                                  # 「提醒」前面只能是時間,免得把聊天當指令
        when, rest, _ = parse_when(before)
        if not when or rest:
            return None
    when, what, daily = parse_when(f"{before} {after}")
    if not when:
        return "什麼時候?像這樣:提醒我 明天早上9點 交作業、提醒我 10分鐘後 喝水"
    return add(user_id, channel_id, when, what, daily)


async def fire_due(bot: discord.Client) -> None:
    ts = now().timestamp()
    for r in [r for r in store.data["items"] if r["at"] <= ts]:
        late = "(補發)" if ts - r["at"] > 300 else ""
        msg = f"<@{r['user']}> 提醒{late}:{r['text']}"
        mentions = discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(r["user"])])
        try:
            channel = bot.get_channel(r["channel"]) or await bot.fetch_channel(r["channel"])
            await channel.send(msg, allowed_mentions=mentions)
        except discord.NotFound:
            log.warning("提醒 %s 的頻道不見了,丟棄", r["id"])
        except discord.Forbidden:
            log.warning("提醒 %s 沒有權限傳送,丟棄", r["id"])
        except Exception:
            log.exception("提醒 %s 傳送失敗,下一輪再試", r["id"])
            continue
        if r["daily"]:
            while r["at"] <= ts:
                r["at"] += 86400
        elif r in store.data["items"]:
            store.data["items"].remove(r)
        store.save()
