"""天氣(Open-Meteo,免金鑰、非商業免費)和每日定時播報。"""
from __future__ import annotations

import logging
import re
from datetime import timedelta

import discord
import httpx

import config
import reminders
from jsonstore import JsonStore

log = logging.getLogger("weather")
store = JsonStore(config.DATA_DIR / "weather.json", {"daily": {}})

CITIES = {
    "台北": (25.04, 121.56), "新北": (25.01, 121.46), "基隆": (25.13, 121.74), "桃園": (24.99, 121.30),
    "新竹": (24.81, 120.97), "苗栗": (24.56, 120.82), "台中": (24.15, 120.67), "彰化": (24.08, 120.54),
    "南投": (23.91, 120.68), "雲林": (23.71, 120.54), "嘉義": (23.48, 120.45), "台南": (23.00, 120.23),
    "高雄": (22.62, 120.31), "屏東": (22.67, 120.49), "宜蘭": (24.76, 121.75), "花蓮": (23.99, 121.60),
    "台東": (22.76, 121.14), "澎湖": (23.57, 119.58), "金門": (24.44, 118.32), "馬祖": (26.16, 119.95),
}
_CODES = {0: "晴", 1: "大致晴", 2: "多雲", 3: "陰", 45: "霧", 48: "霧", 51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
          61: "小雨", 63: "雨", 65: "大雨", 66: "凍雨", 67: "凍雨", 71: "小雪", 73: "雪", 75: "大雪",
          80: "陣雨", 81: "陣雨", 82: "強陣雨", 95: "雷雨", 96: "雷雨", 99: "雷雨"}


def find_city(name: str) -> str | None:
    name = name.strip().replace("臺", "台")
    name = re.sub(r"[市縣]$", "", name)
    return name if name in CITIES else None


async def report(city: str) -> str:
    lat, lon = CITIES[city]
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": lat, "longitude": lon, "timezone": "Asia/Taipei", "forecast_days": 2,
                "current": "temperature_2m,apparent_temperature,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"})
            r.raise_for_status()
            d = r.json()
        cur, day = d["current"], d["daily"]
        lines = [f"{city} 現在 {cur['temperature_2m']:.0f}°C(體感 {cur['apparent_temperature']:.0f}°C),"
                 f"{_CODES.get(cur['weather_code'], '')}"]
        for i, label in enumerate(("今天", "明天")):
            lines.append(f"{label} {day['temperature_2m_min'][i]:.0f}~{day['temperature_2m_max'][i]:.0f}°C,"
                         f"{_CODES.get(day['weather_code'][i], '')},降雨 {day['precipitation_probability_max'][i] or 0}%")
        if (day["precipitation_probability_max"][0] or 0) >= 50:
            lines.append("……要帶傘。")
        return "\n".join(lines)
    except Exception as e:
        log.warning("查天氣失敗:%r", e)
        return "天氣查不到,等一下再問。"


async def handle(channel_id: int, user_id: int, can_manage: bool, text: str) -> str | None:
    text = text.strip()
    if m := re.fullmatch(r"(?:每日|每天)天氣\s*(.*)", text):
        return _setting(channel_id, user_id, can_manage, m.group(1).strip())
    m = re.fullmatch(r"(?:今天)?天氣\s*(\S{0,4})", text) or re.fullmatch(r"(\S{2,3})(?:今天)?(?:的)?天氣(?:如何|怎樣)?[?？]?", text)
    if not m:
        return None
    arg = m.group(1)
    city = find_city(arg) if arg else (store.data["daily"].get(str(channel_id)) or {}).get("city")
    if not city:
        return None if arg else "哪裡的天氣?像這樣:天氣 台中"
    return await report(city)


def _setting(channel_id: int, user_id: int, can_manage: bool, arg: str) -> str:
    key = str(channel_id)
    cur = store.data["daily"].get(key)
    if not arg:
        return f"這個頻道每天 {cur['time']} 播報{cur['city']}天氣。" if cur else "這個頻道沒開。用:每日天氣 開 07:30 台北"
    if not can_manage:
        return "這個要管理者才能改。"
    if arg.startswith("關"):
        store.data["daily"].pop(key, None)
        store.save()
        return "每日天氣關掉了。"
    if not arg.startswith("開"):
        return "用法:每日天氣 開 07:30 台北 / 每日天氣 關"
    rest = arg[1:].strip()
    t = re.search(r"(\d{1,2})[:：](\d{2})", rest)
    hhmm = (cur or {}).get("time", "07:30")
    if t:
        if int(t.group(1)) > 23 or int(t.group(2)) > 59:
            return "時間格式像 07:30。"
        hhmm = f"{int(t.group(1)):02d}:{t.group(2)}"
        rest = rest.replace(t.group(0), "")
    city = find_city(rest) if rest.strip() else (cur or {}).get("city")
    if not city:
        return "要講哪個縣市,像:每日天氣 開 07:30 台北"
    now = reminders.now()
    last = now.date().isoformat() if f"{now:%H:%M}" >= hhmm else ""   # 今天時間過了就從明天開始
    store.data["daily"][key] = {"city": city, "time": hhmm, "user": user_id, "last": last}
    store.save()
    return f"好,每天 {hhmm} 在這裡播報{city}天氣。"


async def fire_due(bot: discord.Client) -> None:
    now = reminders.now()
    today = now.date().isoformat()
    for key, cfg in list(store.data["daily"].items()):
        hh, mm = map(int, cfg["time"].split(":"))
        due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cfg.get("last") == today or not due <= now <= due + timedelta(hours=3):
            continue
        cfg["last"] = today
        store.save()
        text = await report(cfg["city"])
        for n, name, _ in reminders.countdowns(cfg["user"], int(key))[:5]:
            text += f"\n{name}:{'就是今天' if n == 0 else f'還有 {n} 天'}"
        try:
            channel = bot.get_channel(int(key)) or await bot.fetch_channel(int(key))
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("每日天氣傳送失敗")
