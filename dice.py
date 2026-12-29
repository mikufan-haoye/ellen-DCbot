"""丟骰子:@卡歐 1d6、2d20+3、1d8+1d6。純文字回覆,不經過 AI,所以結果一定是真的亂數。"""
from __future__ import annotations

import re
import secrets

MAX_DICE = 100       # 一次最多丟幾顆
MAX_SIDES = 1000     # 骰子最多幾面

_EXPR = re.compile(r"\d*d\d+(?:[+-](?:\d*d\d+|\d+))*", re.I)
_TERM = re.compile(r"([+-]?)(\d*)d(\d+)|([+-])(\d+)", re.I)


def roll(text: str) -> str | None:
    """看起來是骰子指令就回傳結果文字,否則回傳 None(交給聊天處理)。"""
    expr = re.sub(r"\s+", "", text or "").lower()
    if not _EXPR.fullmatch(expr) or len(expr) > 60:
        return None

    total, dice_count, parts = 0, 0, []
    for m in _TERM.finditer(expr):
        if m.group(3) is not None:                     # NdM
            sign = -1 if m.group(1) == "-" else 1
            n, sides = int(m.group(2) or 1), int(m.group(3))
            dice_count += n
            if n < 1 or sides < 2 or sides > MAX_SIDES or dice_count > MAX_DICE:
                return f"最多 {MAX_DICE} 顆、每顆 2 到 {MAX_SIDES} 面。"
            for _ in range(n):
                value = secrets.randbelow(sides) + 1
                total += sign * value
                parts.append((sign, value))
        else:                                          # +3 / -2
            sign = -1 if m.group(4) == "-" else 1
            value = int(m.group(5))
            total += sign * value
            parts.append((sign, value))

    if len(parts) == 1:
        return f"{expr} → {total}"
    detail = "".join(("-" if s < 0 else "+" if i else "") + str(v) for i, (s, v) in enumerate(parts))
    detail = re.sub(r"(?<=\d)([+-])", r" \1 ", detail)
    return f"{expr} → {detail} = {total}"
