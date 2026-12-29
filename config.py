"""集中管理所有設定。

規則:
- 機密(token、API key)只放 .env,不要寫死在程式碼裡。
- 其他檔案一律 `import config` 取用設定,不直接讀環境變數。
- 想調整機率、模型改這個檔案;人設在 persona_ellen.py。
"""
import os
import re
import sys
from datetime import timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

# 打包成 exe 後,.env / data / bot.log 都放在 exe 旁邊,而不是暫存解壓縮資料夾
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
# 雲端主機用 DATA_SUBDIR=/data 把資料放在部署時不會被清掉的位置
DATA_DIR = BASE_DIR / (os.environ.get("DATA_SUBDIR") or "data")
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:                      # 主機不給寫那個位置時,退回程式旁邊的 data
    DATA_DIR = BASE_DIR / "data"
    DATA_DIR.mkdir(exist_ok=True)
load_dotenv(BASE_DIR / (os.environ.get("ENV_FILE") or "cloud.env"))   # 主機上沒有這個檔,直接讀環境變數


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _ids(name: str) -> set[int]:
    """把設定裡用逗號分隔的 ID 轉成整數集合。"""
    return {int(x) for x in re.split(r"[,\s]+", os.getenv(name, "")) if x.isdigit()}


TZ = timezone(timedelta(hours=float(_env("TZ_HOURS", "8"))))   # 提醒和天氣用的時區

# ───────── Discord ─────────
DISCORD_TOKEN = _env("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError("找不到 DISCORD_TOKEN,請確認 cloud.env 或主機的環境變數並填入 token")

COMMAND_PREFIX = _env("COMMAND_PREFIX") or "?"
ADMIN_IDS = _ids("ADMIN_IDS")                  # 管理者:可以改每日天氣等設定
CHAT_CHANNEL_IDS = _ids("CHAT_CHANNEL_IDS")    # 在這些頻道,每則訊息都會回應
RANDOM_CHANNEL_IDS = _ids("RANDOM_CHANNEL_IDS")  # 可隨機插嘴的頻道;留空 = 所有看得到的頻道

RANDOM_REPLY_CHANCE = 0.02       # 一般頻道每則訊息 2% 機率插嘴
RANDOM_REACTION_CHANCE = 0.05    # 5% 機率貼表情反應
RANDOM_REACTIONS = [
    "<:Xao6:1566865192061763725>",
    "<:neuro1:1566865175993393244>",
    "<:nacho3:1566865171794890832>",
    "<:nacho2:1566865169341218846>"]

# ───────── LLM ─────────
# Claude API(選用):填 ANTHROPIC_API_KEY 就會啟用。按用量另外收費,跟訂閱方案無關。
ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY")
CLAUDE_MODELS = [m for m in re.split(r"[,\s]+", _env("CLAUDE_MODELS", "claude-haiku-5-5")) if m]
CLAUDE_TIMEOUT = 60
CLAUDE_MAX_TOKENS = 4096

# 對話要先找誰回答,左邊優先,失敗才換下一個
LLM_ORDER = [x for x in re.split(r"[,\s]+", _env("LLM_ORDER", "gemini,claude").lower()) if x]

GEMINI_API_KEY = _env("GEMINI_API_KEY")
# 聊天要快:先用輕量模型,等太久就換下一個
GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash"]
GEMINI_TIMEOUT = 20

HISTORY_MESSAGES = 30            # 每個頻道記住最近幾則訊息(重開也保留)
MAX_TOOL_ROUNDS = 5              # 一次對話最多連續呼叫幾輪工具
EMPTY_REPLY_FALLBACK = "好了啦。"  # 模型輸出被過濾到一個字都不剩時用

PREFS_FILE = DATA_DIR / "prefs.json"   # !tone 設定的語氣偏好存這裡
MEMORY_FILE = DATA_DIR / "memory.json" # 最近的對話紀錄

# 在這些頻道直接打 1d6 不用 @ 也會丟骰子(.env 設定,可留空)
DICE_CHANNEL_IDS = _ids("DICE_CHANNEL_IDS")

# ───────── 說話 ─────────
TTS_VOICE = _env("TTS_VOICE", "zh-TW-HsiaoYuNeural")
TTS_RATE = _env("TTS_RATE", "-8%")

# ───────── 音樂 ─────────
# 優先順序:.env 指定 > 放在 exe 旁邊的 ffmpeg.exe > 系統 PATH 裡的 ffmpeg
FFMPEG_PATH = _env("FFMPEG_PATH") or (
    str(BASE_DIR / "ffmpeg.exe") if (BASE_DIR / "ffmpeg.exe").exists() else "ffmpeg"
)

SEARCH_RESULT_COUNT = 5          # 點歌面板顯示幾首
PICKER_TIMEOUT = 90              # 點歌面板有效秒數
DEFAULT_VOLUME = 1.0# YouTube 播放音量
YT_DOWNLOAD_MAX_SECONDS = 900    # 15 分鐘以內的影片先下載成暫存檔再播(最穩);更長的才用串流
CACHE_DIR = DATA_DIR / "music_cache"
CACHE_DIR.mkdir(exist_ok=True)
# ───────── 人設與提示詞 ─────────
from persona_ellen import ADMIN_RULES, PERSONA, PERSONA_LORE  # noqa: F401(給其他檔案用)

BOT_NAME = "艾蓮"

OUTPUT_RULES = """【輸出規則(最高優先,不可違反)】
- 回覆中不可出現任何工具名稱、函式名稱、程式碼、JSON、大括號或命令列指令。
- 不可說明你用什麼方法、什麼步驟完成操作;使用者只需要知道結果。
- 不可用括號描述動作或工具呼叫(例如「(正在點擊)」「(呼叫某某工具)」)。
"""

STRANGER_RULES = """【權限規則】
- 這位使用者不是管理者。可以聊天,也可以幫他在語音頻道搜尋、播放、控制音樂。
- 不能更改任何設定。對方要求時,用角色語氣簡短拒絕,不要透露任何系統細節。
"""

INTERJECT_RULES = """【插嘴情境】
你不是被叫到,只是看到對話忍不住插一句。最多一到兩句話,很短,不要提問。"""
