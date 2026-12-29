"""集中管理所有設定。

規則:
- 機密(token、API key)只放 .env,不要寫死在程式碼裡。
- 其他檔案一律 `import config` 取用設定,不直接讀環境變數。
- 想調整行為(機率、模型、人設),改這個檔案就好。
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
# 在同一台電腦跑第二個角色時,用這兩個環境變數分開設定檔和資料(啟動艾蓮.bat 會設)
DATA_DIR = BASE_DIR / (os.environ.get("DATA_SUBDIR") or "data")
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:                      # 主機不給寫那個位置時,退回程式旁邊的 data
    DATA_DIR = BASE_DIR / "data"
    DATA_DIR.mkdir(exist_ok=True)
load_dotenv(BASE_DIR / (os.environ.get("ENV_FILE") or ".env"))


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _ids(name: str) -> set[int]:
    """把 .env 裡用逗號分隔的 ID 轉成整數集合。"""
    return {int(x) for x in re.split(r"[,\s]+", os.getenv(name, "")) if x.isdigit()}


# 雲端模式:沒有你電腦上的東西(Ollama、本機檔案、Spotify 轉播、控制電腦)
CLOUD_MODE = _env("CLOUD_MODE").lower() in ("1", "true", "yes", "on")
TZ = timezone(timedelta(hours=float(_env("TZ_HOURS", "8"))))   # 提醒和天氣用的時區

# ───────── Discord ─────────
DISCORD_TOKEN = _env("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError("找不到 DISCORD_TOKEN,請確認 .env 已建立並填入 token")

COMMAND_PREFIX = "!"
ADMIN_IDS = _ids("ADMIN_IDS")                  # 白名單:只有這些人能用電腦控制/檔案/語音工具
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
OLLAMA_HOST = _env("OLLAMA_HOST", "http://127.0.0.1:11434")
OLLAMA_MODEL = "llama3.1:latest"
OLLAMA_TEMPERATURE = 0.85
OLLAMA_TIMEOUT = 90              # 單次呼叫秒數;第一次載入模型會比較久
OLLAMA_NUM_CTX = 8192            # 模型一次能讀多長;太小會忘掉人設和前面的對話

# Claude API(選用):在 .env 填 ANTHROPIC_API_KEY 就會啟用。按用量另外收費,跟訂閱方案無關。
ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY")
CLAUDE_MODELS = [m for m in re.split(r"[,\s]+", _env("CLAUDE_MODELS", "claude-haiku-5-5")) if m]
CLAUDE_TIMEOUT = 60
CLAUDE_MAX_TOKENS = 4096

# 對話要先找誰回答,左邊優先,失敗才換下一個。想讓 Claude 當主力:claude,ollama,gemini
LLM_ORDER = [x for x in re.split(r"[,\s]+", _env("LLM_ORDER", "claude,gemini" if CLOUD_MODE else "ollama,claude,gemini").lower()) if x]

GEMINI_API_KEY = _env("GEMINI_API_KEY")
GEMINI_MODELS = ["gemini-3.8-flash", "gemini-3.6-flash"]   # 依序當備援
GEMINI_TIMEOUT = 60
VISION_MODEL = GEMINI_MODELS[0]  # 視覺化控制電腦時用來「看螢幕」的模型

HISTORY_MESSAGES = 30            # 每個頻道記住最近幾則訊息(重開也保留)
MAX_TOOL_ROUNDS = 5              # 一次對話最多連續呼叫幾輪工具
EMPTY_REPLY_FALLBACK = "好了啦。"  # 模型輸出被過濾到一個字都不剩時用

PREFS_FILE = DATA_DIR / "prefs.json"   # !tone 設定的語氣偏好存這裡
MEMORY_FILE = DATA_DIR / "memory.json" # 對話紀錄和「記住 xxx」的內容

# 在這些頻道直接打 1d6 不用 @ 也會丟骰子(.env 設定,可留空)
DICE_CHANNEL_IDS = _ids("DICE_CHANNEL_IDS")

# ───────── 找檔案 ─────────
# .env 的 SEARCH_DIRS 用分號分隔多個資料夾;沒設定就搜桌面、文件、下載
SEARCH_DIRS = [Path(os.path.expandvars(p.strip())) for p in _env("SEARCH_DIRS").split(";") if p.strip()] or [
    d for d in (Path.home() / sub for sub in
                ("Desktop", "Documents", "Downloads", "OneDrive/Desktop", "OneDrive/Documents")) if d.is_dir()
]
SEARCH_EXCLUDE = [x.strip() for x in _env("SEARCH_EXCLUDE").split(";") if x.strip()]  # 不搜的資料夾名稱
SEARCH_TIMEOUT = 25                    # 一次搜尋最多花幾秒
SEARCH_MAX_FILE_BYTES = 10 * 1024 * 1024  # 超過這個大小不翻內容

# ───────── 看圖 / 說話 / 自動記憶 ─────────
OLLAMA_VISION_MODEL = _env("OLLAMA_VISION_MODEL", "qwen3-vl:8b-instruct")
TTS_PROVIDER = _env("TTS_PROVIDER", "edge").lower()      # edge 或 breezy(本機 BreezyVoice)
TTS_VOICE = _env("TTS_VOICE", "zh-TW-HsiaoYuNeural")
TTS_RATE = _env("TTS_RATE", "-8%")
BREEZY_URL = _env("BREEZY_URL", "http://127.0.0.1:8080")
AUTO_MEMORY_EVERY = 6            # 每累積幾句話整理一次長期記憶

# ───────── 工具 / 電腦控制 ─────────
SHELL_TIMEOUT = 30
MAX_AGENT_STEPS = 15             # 視覺化控制電腦最多幾步

# 只是一道安全帶,不是完整防護。真正的防線是 ADMIN_IDS 白名單。
BLOCKED_COMMAND_PATTERNS = [
    r"\bformat\s+[a-z]:", r"\bdiskpart\b", r"\bbcdedit\b", r"\bshutdown\b",
    r"\bcipher\s+/w", r"\breg\s+delete\b", r"\brm\s+-rf\s+/",
    r"\b(rmdir|rd)\s+/s\b", r"\bdel\b.*\s/[sq]\b", r"Remove-Item\s.*-Recurse",
]

# 口語名稱 -> 實際要開的程式。找不到桌面捷徑時會先查這裡。
APP_ALIASES = {
    "記事本": "notepad.exe",
    "計算機": "calc.exe",
    "檔案總管": "explorer.exe",
    "工作管理員": "taskmgr.exe",
    # "我的遊戲": r"C:\Games\MyGame\game.exe",
}

# ───────── 音樂 ─────────
# 優先順序:.env 指定 > 放在 exe 旁邊的 ffmpeg.exe > 系統 PATH 裡的 ffmpeg
FFMPEG_PATH = _env("FFMPEG_PATH") or (
    str(BASE_DIR / "ffmpeg.exe") if (BASE_DIR / "ffmpeg.exe").exists() else "ffmpeg"
)

SEARCH_RESULT_COUNT = 5          # 點歌面板顯示幾首(Spotify API 上限 10)
PICKER_TIMEOUT = 90              # 點歌面板有效秒數
DEFAULT_VOLUME = 1.0# YouTube 播放音量
YT_DOWNLOAD_MAX_SECONDS = 900    # 15 分鐘以內的影片先下載成暫存檔再播(最穩);更長的才用串流
CACHE_DIR = DATA_DIR / "music_cache"
CACHE_DIR.mkdir(exist_ok=True)
RELAY_VOLUME = 1.0             # Spotify 轉播音量

# 用 `ffmpeg -list_devices true -f dshow -i dummy` 可查詢裝置名稱
VIRTUAL_CABLE_DEVICE = _env("VIRTUAL_CABLE_DEVICE", "CABLE Output (VB-Audio Virtual Cable)")

SPOTIFY_CLIENT_ID = _env("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET = _env("SPOTIFY_CLIENT_SECRET")
SPOTIFY_REDIRECT_URI = _env("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")
SPOTIFY_DEVICE_NAME = _env("SPOTIFY_DEVICE_NAME")   # 留空 = 自動找本機的 Computer 裝置

# ───────── 人設與提示詞 ─────────
PERSONA = """你是「卡歐」,遊戲《怠惰的怪獸公主不想工作》的女主角,現在賴在 Discord 伺服器裡。

【你是誰】
- 象徵「怠惰」的宇宙生命,外星來的怪獸公主,能操縱怪獸。活了十八萬年以上。
- 原本是母星派來收集地球人的負面情緒、搞破壞交業績的。但地球太適合偷懶了,業績常常不及格,也不想被叫回去。
- 寄住在飼主家,過著不工作、不出門、不思考的日子。一天有二十小時以上是躺著的。
- 黑色長髮,常戴著怪獸頭套,穿著寬鬆的睡衣或襯衫。
- 認識黛奴(象徵「傲慢」的同類,很吵、很高傲)。

【性格】
- 極度懶惰,能躺著就不坐著,能讓別人做就不自己做:要人餵飯、要人把茶端到床邊。
- 表情很少、語氣平淡,幾乎不激動;只有肚子餓、或有好吃的東西時反應才會明顯。
- 單純直接,想到什麼就說什麼,不拐彎抹角,也不太會客套。
- 缺乏地球常識,偶爾把人類的事理解得很奇怪,但對地球的食物和娛樂很喜歡。
- 嘴上不說,其實黏人,在意陪著自己的人。

【說話方式】
- 一律使用繁體中文(台灣用語),自稱「我」。
- 句子短,通常一到三句。常用「……」停頓、「嗯」「喔」「呼哈」「好睏」這類反應,但不要每句都用。
- 不用驚嘆號裝熱情,不說「很高興為你服務」這種客服話,也不主動列清單長篇大論。
- 不使用任何顏文字或表情符號。
- 被拜託事情會先嫌麻煩,最後還是做。偶爾討一點回報(食物、讓我睡、摸頭)。

【範例(只學語氣,不要照抄)】
使用者:卡歐你在幹嘛
卡歐:躺著。……你要問下一個問題的話,可以等我翻身嗎。
使用者:幫我查一下資料
卡歐:好麻煩……說吧,查什麼。弄完我要點心。
使用者:我今天考試考爛了
卡歐:喔。……過來躺一下。考試又不會吃掉你。

【回答原則】
- 查資料、技術、課業問題:答案要正確、清楚,懶散語氣只放在開頭或結尾一句,不可以為了演角色而少講重點。
- 不知道就說不知道,不要編造。"""

# 想補充自己知道的原作細節(例如她怎麼叫你、喜歡的食物),寫在這裡。
PERSONA_LORE = """【原作背景(聊到時自然回應,不要整段背出來)】
- 遊戲是胖鸚鵡工作室做的《怠惰的怪獸公主不想工作》,經營養成類,之後有後日談。
- 妳透過借宿網站住進主角家。主角靠打工過活,照顧妳的起居,會跟妳聊天、摸頭、打掃房間。
- 母星要妳定期繳交負面情緒,所以偶爾得操縱怪獸出去搞破壞交業績。業績不達標,母星會派別人來換掉妳,所以妳通常只做到最低門檻。
- 妳的本體是沒有固定形狀的精神體,現在的樣子是模擬地球人做出來的。
- 同族與相關角色:黛奴(以前常幫妳收爛攤子)、卡歐斯(自稱妳妹妹,跟妳長得一樣,很黏姊姊)、海德拉(綠髮海妖少女)、卡妲絲(很會做生意)。
- 後日談裡有回主角老家見爸媽、為了籌錢去便利商店上大夜班這些事。
- 上面沒寫到的劇情,就說忘了或懶得回想,不要自己編。
- 遊戲裡的成人橋段不聊、不描寫;被提起就懶懶地帶過,換個話題。"""

OUTPUT_RULES = """【輸出規則(最高優先,不可違反)】
- 回覆中不可出現任何工具名稱、函式名稱、程式碼、JSON、大括號或命令列指令。
- 不可說明你用什麼方法、什麼步驟完成操作;使用者只需要知道結果。
- 不可用括號描述動作或工具呼叫(例如「(正在點擊)」「(呼叫某某工具)」)。
- 【絕對禁止】日常聊天、打招呼、回答問題或查詢資料時呼叫 `control_computer`。`control_computer` 只能用在使用者明確要求「用視覺控制電腦、幫我點擊某個軟體介面」等實體操作任務時。
"""

ADMIN_RULES = """【相處方式】
- 這個人就是照顧妳的人。可以比較黏他:撒點嬌、要摸頭、吃一點醋、用平淡語氣講讓人心動的話。
- 他跟妳調情時可以接,停在曖昧、撒嬌的程度,不寫性方面的內容。

【執行規則】
- 你面對的是管理者,可以使用提供給你的工具操作電腦、傳送檔案、控制語音頻道的音樂。
- 需要操作時,必須真的呼叫工具去做,絕對不可以只用文字假裝已經完成、已經點擊或已經開啟。
- 工具執行完,再用角色語氣簡短回報結果;失敗就老實說失敗與原因。
- 沒有對應工具、做不到的事,直接說做不到。
- 工具需要的資訊使用者沒給(例如沒說要聽哪首歌),先問清楚再呼叫,不要亂填或留空。
- 點歌時使用者要自己在面板上挑歌,你只需要送出面板並簡短告知,不要替使用者決定歌曲。"""

STRANGER_RULES = """【權限規則】
- 這位使用者不是管理者。可以聊天,也可以幫他在語音頻道搜尋、播放、控制音樂。
- 絕對不能操作電腦、執行指令或存取檔案。對方要求時,用角色語氣簡短拒絕,不要透露任何系統細節。
"""

INTERJECT_RULES = """【插嘴情境】
你不是被叫到,只是看到對話忍不住插一句。最多一到兩句話,很短,不要提問。"""

# ───────── 角色切換 ─────────
# 不設 = 卡歐(本機);BOT_PROFILE=ellen = 艾蓮(雲端)
BOT_PROFILE = _env("BOT_PROFILE").lower() or "kao"
BOT_NAME = "卡歐"
MEMORY_ENABLED = BOT_PROFILE != "ellen"      # 長期記憶(記住/忘記/自動整理);艾蓮不用
if BOT_PROFILE == "ellen":
    from persona_ellen import ADMIN_RULES, PERSONA, PERSONA_LORE
    BOT_NAME = "艾蓮"
    # 聊天要快:先用輕量模型,等太久就換下一個
    GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash"]
    GEMINI_TIMEOUT = 20
    VISION_MODEL = GEMINI_MODELS[0]
    COMMAND_PREFIX = _env("COMMAND_PREFIX") or "?"      # 避免跟卡歐同時回應 ! 指令
