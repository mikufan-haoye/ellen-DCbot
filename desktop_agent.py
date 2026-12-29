"""視覺化控制電腦的代理。

迴圈:截圖 -> 交給有視覺能力的模型(Gemini)看圖,回傳「下一個動作」 -> pyautogui 執行 -> 重複
直到模型回報完成、失敗或超過步數上限。

緊急停止:把滑鼠快速移到螢幕左上角(pyautogui 的 FAILSAFE)。
"""
from __future__ import annotations

import asyncio
import ctypes
import io
import json
import logging
import re
import time

import pyautogui
import pyperclip
from google import genai
from google.genai import types

import config

log = logging.getLogger("agent")

try:                                      # 讓座標與實際解析度一致(Windows 縮放比例不是 100% 時很重要)
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.3

_SYSTEM = """你是操作 Windows 電腦的代理。使用者給一個任務,你每一步會看到目前的螢幕截圖,並回傳「下一個」要做的單一動作。
只回傳一個 JSON 物件,不要任何其他文字。可用動作:
{"action":"click","x":數字,"y":數字}
{"action":"double_click","x":數字,"y":數字}
{"action":"right_click","x":數字,"y":數字}
{"action":"type","text":"要輸入的文字"}
{"action":"press","key":"enter"}
{"action":"hotkey","keys":["ctrl","l"]}
{"action":"scroll","amount":-5}
{"action":"wait","seconds":2}
{"action":"done","summary":"完成了什麼"}
{"action":"fail","reason":"為什麼做不到"}
座標 x、y 是千分比:螢幕左上角是 0,0,右下角是 1000,1000。scroll 負數代表往下捲。
一次只做一個動作。任務完成就立刻回傳 done。
不要做刪除檔案、付款、轉帳、送出帳號密碼等高風險操作,遇到請回傳 fail。"""

_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        if not config.GEMINI_API_KEY:
            raise RuntimeError("視覺化控制電腦需要 GEMINI_API_KEY(本地的 llama3.1 看不到畫面)")
        _client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _client


def screenshot_png() -> bytes:
    buf = io.BytesIO()
    pyautogui.screenshot().save(buf, format="PNG")
    return buf.getvalue()


def _screenshot_jpeg() -> bytes:
    img = pyautogui.screenshot().convert("RGB")
    img.thumbnail((1280, 1280))           # 縮小省 token;座標是千分比,不受影響
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def _parse(text: str | None) -> dict | None:
    if not text:
        return None
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if isinstance(obj, list) and obj:
        obj = obj[0]
    return obj if isinstance(obj, dict) else None


def _perform(a: dict) -> None:
    kind = a.get("action")
    w, h = pyautogui.size()
    if kind in ("click", "double_click", "right_click"):
        x, y = int(float(a["x"]) / 1000 * w), int(float(a["y"]) / 1000 * h)
        {"click": pyautogui.click, "double_click": pyautogui.doubleClick,
         "right_click": pyautogui.rightClick}[kind](x, y)
    elif kind == "type":
        pyperclip.copy(str(a["text"]))     # pyautogui 打不了中文,改走剪貼簿貼上
        pyautogui.hotkey("ctrl", "v")
    elif kind == "press":
        pyautogui.press(str(a["key"]))
    elif kind == "hotkey":
        pyautogui.hotkey(*[str(k) for k in a["keys"]])
    elif kind == "scroll":
        pyautogui.scroll(int(a["amount"]) * 100)
    elif kind == "wait":
        time.sleep(min(float(a.get("seconds", 1)), 10))
    else:
        raise ValueError(f"未知動作:{kind}")


def _run_task_sync(task: str) -> str:
    client = _get_client()
    done: list[str] = []
    for step in range(1, config.MAX_AGENT_STEPS + 1):
        history = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(done)) or "(尚未動作)"
        resp = client.models.generate_content(
            model=config.VISION_MODEL,
            contents=[
                types.Part.from_bytes(data=_screenshot_jpeg(), mime_type="image/jpeg"),
                f"任務:{task}\n已執行的動作:\n{history}\n請回傳下一個動作。",
            ],
            config=types.GenerateContentConfig(
                system_instruction=_SYSTEM, response_mime_type="application/json"
            ),
        )
        action = _parse(resp.text)
        log.info("[AGENT] 第 %d 步:%s", step, action)
        if action is None:
            return "代理回傳的格式有問題,已中止。"
        kind = action.get("action")
        if kind == "done":
            return action.get("summary") or "完成了。"
        if kind == "fail":
            return f"做不到:{action.get('reason', '原因不明')}"
        try:
            _perform(action)
        except pyautogui.FailSafeException:
            return "被使用者用滑鼠緊急中止了。"
        except Exception as e:
            log.warning("[AGENT] 動作執行失敗:%s", e)
            done.append(f"{json.dumps(action, ensure_ascii=False)}(執行失敗:{e})")
            continue
        done.append(json.dumps(action, ensure_ascii=False))
        time.sleep(1)                      # 等畫面反應
    return f"超過 {config.MAX_AGENT_STEPS} 步還沒完成,已中止。"


async def run_task(task: str) -> str:
    return await asyncio.to_thread(_run_task_sync, task)
