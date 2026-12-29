"""長期記憶:對話紀錄和「叫他記住的事」存在 data/memory.json,重開機器人也不會不見。"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

import config

log = logging.getLogger("memory")

MAX_FACTS = 50          # 每個人最多記幾件事
MAX_FACT_CHARS = 200


class MemoryStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or config.MEMORY_FILE)
        self.data: dict = {"history": {}, "facts": {}, "auto": {}, "pending": {}, "auto_on": {}}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text("utf-8"))
            self.data["history"] = dict(loaded.get("history", {}))
            for key in ("facts", "auto", "pending", "auto_on"):
                self.data[key] = dict(loaded.get(key, {}))
        except Exception as e:                     # 檔案壞掉:改名保留,不要直接覆蓋掉
            broken = self.path.with_suffix(f".broken-{int(time.time())}.json")
            os.replace(self.path, broken)
            log.error("記憶檔讀取失敗(%s),已改名為 %s", e, broken.name)

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
            os.replace(tmp, self.path)             # 一次換掉,寫到一半斷電也不會壞
        except OSError as e:
            log.error("記憶檔寫入失敗:%s", e)

    # ───────── 對話紀錄(每個頻道) ─────────
    def history(self, channel_id: int) -> list[dict]:
        return list(self.data["history"].get(str(channel_id), []))

    def add_turn(self, channel_id: int, user_line: str, reply: str) -> None:
        h = self.data["history"].setdefault(str(channel_id), [])
        h += [{"role": "user", "content": user_line}, {"role": "assistant", "content": reply}]
        del h[:-config.HISTORY_MESSAGES]
        self.save()

    def clear_history(self, channel_id: int) -> None:
        self.data["history"].pop(str(channel_id), None)
        self.save()

    # ───────── 記住的事(每個人) ─────────
    def facts(self, user_id: int) -> list[str]:
        return list(self.data["facts"].get(str(user_id), []))

    def add_fact(self, user_id: int, text: str) -> str:
        text = " ".join(text.split())[:MAX_FACT_CHARS]
        items = self.data["facts"].setdefault(str(user_id), [])
        if text in items:
            return "這個我本來就記著了。"
        if len(items) >= MAX_FACTS:
            return "記太多了,好麻煩。先叫我忘掉幾件。"
        items.append(text)
        self.save()
        return f"好,記住了:{text}"

    def forget(self, user_id: int, what: str) -> str:
        key = str(user_id)
        manual = self.data["facts"].get(key, [])
        auto = self.data["auto"].get(key, [])
        what = what.strip()
        if what.lower() in ("全部", "所有", "all"):
            for k in ("facts", "auto", "pending"):
                self.data[k].pop(key, None)
            self.save()
            return "你的事我全部忘掉了。"
        m = re.fullmatch(r"第?\s*(\d+)\s*[件個條]?", what)
        n = int(m.group(1)) if m else 0
        if 1 <= n <= len(manual):
            removed = manual.pop(n - 1)
        elif 0 < n - len(manual) <= len(auto):
            removed = auto.pop(n - len(manual) - 1)
        else:
            return "忘哪一件?先問「你記得什麼」看編號,再說「忘記 2」。"
        self.save()
        return f"忘掉了:{removed}"

    def list_text(self, user_id: int) -> str:
        manual, auto = self.facts(user_id), self.auto_facts(user_id)
        if not manual and not auto:
            return "你的事我還沒記任何東西。"
        lines = [f"{i}. {t}" for i, t in enumerate(manual, 1)]
        lines += [f"{i}. {t}(自己記的)" for i, t in enumerate(auto, len(manual) + 1)]
        return "我記著的:\n" + "\n".join(lines)

    # ───────── 自動整理的長期記憶 ─────────
    def auto_facts(self, user_id: int) -> list[str]:
        return list(self.data["auto"].get(str(user_id), []))

    def all_facts(self, user_id: int) -> list[str]:
        return self.facts(user_id) + self.auto_facts(user_id)

    def auto_enabled(self, user_id: int) -> bool:
        # 管理者預設開;其他人要自己打開
        return self.data["auto_on"].get(str(user_id), user_id in config.ADMIN_IDS)

    def set_auto(self, user_id: int, on: bool) -> str:
        self.data["auto_on"][str(user_id)] = on
        if not on:
            self.data["pending"].pop(str(user_id), None)
        self.save()
        return "好,我會自己記重要的事。用「你記得什麼」可以看。" if on else "不自己記了。已經記的還在,要清掉說「忘記全部」。"

    def note(self, user_id: int, text: str) -> list[str]:
        """累積使用者說的話;夠多了就整批拿出來整理。"""
        if not self.auto_enabled(user_id) or len(text) < 4:
            return []
        buf = self.data["pending"].setdefault(str(user_id), [])
        buf.append(text[:300])
        if len(buf) < config.AUTO_MEMORY_EVERY:
            self.save()
            return []
        self.data["pending"].pop(str(user_id))
        self.save()
        return buf

    def add_auto(self, user_id: int, facts: list[str]) -> None:
        if not self.auto_enabled(user_id):
            return
        known = self.all_facts(user_id)
        items = self.data["auto"].setdefault(str(user_id), [])
        for f in facts[:5]:
            f = " ".join(str(f).split())[:80]
            if f and f not in known and not _SENSITIVE.search(f):
                items.append(f)
                known.append(f)
        del items[:-30]
        self.save()


# 這類內容就算模型挑出來也不自動記
_SENSITIVE = re.compile(r"\d{6,}|密碼是|token|金鑰|身分證|身份證|護照|卡號|帳號|地址|住在.{0,8}[路街巷號]|電話|"
                        r"病|症|憂鬱|焦慮|診斷|吃藥|自殺|自殘|性向|同性戀|宗教|政黨|薪水|欠債", re.I)


_REMEMBER = re.compile(r"^(?:請|幫我)?(?:記住|記下來|記一下)[\s,，:：]*(.+)$", re.S)
_FORGET = re.compile(r"^(?:請)?(?:忘記|忘掉)[\s:：]*(全部|所有|all|第?\s*\d+\s*[件個條]?)$", re.I)
_LIST = re.compile(r"^(?:你)?(?:記得(?:我)?什麼|記了什麼|記憶清單|記憶)[?？]?$")

store = MemoryStore()


def handle_command(user_id: int, text: str) -> str | None:
    """是記憶指令就處理並回傳回覆,否則回傳 None。"""
    text = text.strip()
    if m := re.fullmatch(r"自動記憶\s*(開|關)", text):
        return store.set_auto(user_id, m.group(1) == "開")
    if _LIST.match(text):
        return store.list_text(user_id)
    if m := _FORGET.match(text):
        return store.forget(user_id, m.group(1))
    if m := _REMEMBER.match(text):
        return store.add_fact(user_id, m.group(1))
    return None
