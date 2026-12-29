"""抽籤、分組、今日運勢。"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import date

_FORTUNES = [("大吉", "今天可以出門。雖然我不想。"), ("中吉", "還不錯。適合吃點好的。"), ("小吉", "普通偏好。多睡一點會更好。"),
             ("吉", "照常過就行。"), ("末吉", "晚一點才會順。先躺著。"), ("凶", "別硬撐。今天適合耍廢。")]


def _options(s: str) -> list[str]:
    return [x for x in re.split(r"[\s,，、/]+", s.strip()) if x][:50]


def handle(user_id: int, text: str, today: date | None = None) -> str | None:
    text = text.strip()
    if text in ("今日運勢", "運勢"):
        h = hashlib.sha256(f"{user_id}-{today or date.today()}".encode()).digest()
        name, line = _FORTUNES[h[0] % len(_FORTUNES)]
        return f"今日運勢:{name}。{line}"
    if text == "抽籤":
        name, line = secrets.choice(_FORTUNES)
        return f"{name}。{line}"
    if m := re.fullmatch(r"分組\s+(\d+)\s*[組隊]?\s+(.+)", text, re.S):
        n, people = int(m.group(1)), _options(m.group(2))
        if not 2 <= n <= len(people):
            return "組數要在 2 到人數之間。"
        secrets.SystemRandom().shuffle(people)
        return "\n".join(f"第 {i + 1} 組:{'、'.join(people[i::n])}" for i in range(n))
    if m := re.fullmatch(r"抽(?:籤)?\s+(?:(\d+)\s*[個位人]\s+)?(.+)", text, re.S):
        items = _options(m.group(2))
        if len(items) < 2:
            return "至少給兩個選項,用空格分開。"
        k = min(int(m.group(1) or 1), len(items))
        return "抽到:" + "、".join(secrets.SystemRandom().sample(items, max(k, 1)))
    return None
