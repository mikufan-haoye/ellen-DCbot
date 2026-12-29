"""在電腦的指定資料夾裡找檔案:比對檔名/資料夾名,也會翻文字、PDF、Word、PowerPoint、Excel 的內容。

結果用面板顯示,可以直接「傳檔案 / 看內容 / 幫我摘要」。只有管理者能用。
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import discord

import config

log = logging.getLogger("files")

_SKIP_DIRS = {"node_modules", "__pycache__", "site-packages", "appdata", "venv", "env",
              "$recycle.bin", "system volume information"}
_TEXT_EXT = {".txt", ".md", ".py", ".java", ".c", ".cpp", ".h", ".cs", ".js", ".ts", ".html", ".css",
             ".json", ".csv", ".log", ".ini", ".yaml", ".yml", ".toml", ".bat", ".ps1", ".sql", ".tex"}
_DOC_EXT = {".pdf", ".docx", ".pptx", ".xlsx"}
# 這些可能含密碼或金鑰:不搜、不讀、不傳
_SECRET = re.compile(r"(^\.env|^\.spotify_cache|^id_(rsa|ed25519)|\.(pem|key|pfx|p12|kdbx)$|"
                     r"(client_secret|credentials?|tokens?)[\w.-]*\.(json|txt)$)", re.I)


@dataclass
class Hit:
    path: Path
    score: int
    mtime: float
    size: int
    snippet: str = ""


def is_secret(path: Path) -> bool:
    return bool(_SECRET.search(path.name))


def is_allowed(path: Path) -> bool:
    """只允許搜尋資料夾裡面、而且不是機密的檔案。"""
    try:
        real = path.resolve()
    except OSError:
        return False
    return not is_secret(real) and any(real.is_relative_to(r.resolve()) for r in config.SEARCH_DIRS)


def _walk(deadline: float):
    excluded = _SKIP_DIRS | {x.lower() for x in config.SEARCH_EXCLUDE}
    seen: set[str] = set()
    stack = [r for r in config.SEARCH_DIRS if r.is_dir()]
    while stack and time.monotonic() < deadline:
        folder = stack.pop()
        key = os.path.normcase(os.path.realpath(folder))
        if key in seen:
            continue
        seen.add(key)
        try:
            with os.scandir(folder) as entries:
                for e in entries:
                    if e.is_dir(follow_symlinks=False):
                        if not e.name.startswith(".") and e.name.lower() not in excluded:
                            stack.append(Path(e.path))
                    elif e.is_file(follow_symlinks=False) and not e.name.startswith("~$"):
                        p = Path(e.path)
                        if not is_secret(p):
                            try:
                                yield p, e.stat()
                            except OSError:
                                continue
        except OSError:
            continue


def read_text(path: Path, limit: int = 20000) -> str:
    """讀出檔案裡的文字。不支援的格式回傳空字串。"""
    ext = path.suffix.lower()
    try:
        if ext in _TEXT_EXT:
            raw = path.read_bytes()[: limit * 4]
            for enc in ("utf-8-sig", "cp950"):
                try:
                    return raw.decode(enc)[:limit]
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", errors="ignore")[:limit]
        out: list[str] = []
        size = 0

        def add(s: str) -> bool:
            nonlocal size
            if s:
                out.append(s)
                size += len(s)
            return size < limit

        if ext == ".pdf":
            from pypdf import PdfReader
            for page in PdfReader(str(path)).pages:
                if not add(page.extract_text() or ""):
                    break
        elif ext == ".docx":
            from docx import Document
            doc = Document(str(path))
            for p in doc.paragraphs:
                if not add(p.text):
                    break
            for table in doc.tables:
                for row in table.rows:
                    add(" ".join(c.text for c in row.cells))
        elif ext == ".pptx":
            from pptx import Presentation
            for slide in Presentation(str(path)).slides:
                for shape in slide.shapes:
                    if shape.has_text_frame and not add(shape.text_frame.text):
                        break
        elif ext == ".xlsx":
            from openpyxl import load_workbook
            book = load_workbook(str(path), read_only=True, data_only=True)
            try:
                for sheet in book:
                    for row in sheet.iter_rows(values_only=True):
                        if not add(" ".join(str(v) for v in row if v is not None)):
                            break
            finally:
                book.close()
        return "\n".join(out)[:limit]
    except ImportError as e:
        log.warning("讀 %s 需要套件 %s,請執行 update.bat", ext, e.name)
    except Exception as e:
        log.debug("讀不了 %s:%s", path, e)
    return ""


def search_sync(query: str, limit: int = 10) -> list[Hit]:
    words = [w.lower() for w in re.split(r"[\s,，、]+", query) if w]
    if not words:
        return []
    deadline = time.monotonic() + config.SEARCH_TIMEOUT
    hits: list[Hit] = []
    others: list[tuple[Path, os.stat_result]] = []

    for path, st in _walk(deadline):               # 第一輪:只看名字,很快
        name, full = path.name.lower(), str(path).lower()
        if all(w in name for w in words):
            hits.append(Hit(path, 3, st.st_mtime, st.st_size))
        elif all(w in full for w in words) and any(w in name for w in words):
            hits.append(Hit(path, 2, st.st_mtime, st.st_size))
        elif path.suffix.lower() in _TEXT_EXT | _DOC_EXT and st.st_size <= config.SEARCH_MAX_FILE_BYTES:
            others.append((path, st))

    if len(hits) < limit:                          # 第二輪:名字不夠才翻內容,新的檔案先翻
        for path, st in sorted(others, key=lambda x: -x[1].st_mtime):
            if time.monotonic() >= deadline or len(hits) >= limit * 3:
                break
            text = read_text(path, 100000)
            low = text.lower()
            if text and all(w in low for w in words):
                i = max(0, low.find(words[0]) - 30)
                hits.append(Hit(path, 1, st.st_mtime, st.st_size, " ".join(text[i:i + 90].split())))

    hits.sort(key=lambda h: (-h.score, -h.mtime))
    return hits[:limit]


def _size(n: int) -> str:
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{max(1, n // 1024)} KB"


def _short_folder(path: Path) -> str:
    for root in config.SEARCH_DIRS:
        if path.is_relative_to(root):
            return str(Path(root.name) / path.parent.relative_to(root))
    return path.parent.name


class FileView(discord.ui.View):
    """選一個檔案,再決定要傳、要看、還是要摘要。只有管理者能按。"""

    def __init__(self, hits: list[Hit], summarize):
        super().__init__(timeout=600)
        self.hits = hits
        self.summarize = summarize
        self.chosen: Hit | None = None
        self.select = discord.ui.Select(placeholder="先選一個檔案", options=[
            discord.SelectOption(label=f"{i + 1}. {h.path.name}"[:100],
                                 description=_short_folder(h.path)[:100], value=str(i))
            for i, h in enumerate(hits)], row=0)
        self.select.callback = self._on_select
        self.add_item(self.select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id in config.ADMIN_IDS:
            return True
        await interaction.response.send_message("這個你不能用。", ephemeral=True)
        return False

    async def _on_select(self, interaction: discord.Interaction):
        self.chosen = self.hits[int(self.select.values[0])]
        for i, opt in enumerate(self.select.options):
            opt.default = str(i) == self.select.values[0]
        await interaction.response.edit_message(view=self)

    async def _ready(self, interaction: discord.Interaction) -> Path | None:
        if self.chosen is None:
            await interaction.response.send_message("先從選單挑一個檔案。", ephemeral=True)
            return None
        if not self.chosen.path.is_file() or not is_allowed(self.chosen.path):
            await interaction.response.send_message("這個檔案不見了,或是不能讀。", ephemeral=True)
            return None
        await interaction.response.defer(thinking=True)
        return self.chosen.path

    @discord.ui.button(label="傳檔案", style=discord.ButtonStyle.primary, row=1)
    async def send_btn(self, interaction: discord.Interaction, _):
        if path := await self._ready(interaction):
            limit = interaction.guild.filesize_limit if interaction.guild else 10 * 1024 * 1024
            if path.stat().st_size > limit:
                await interaction.followup.send(f"檔案太大,超過上限 {_size(limit)}。")
                return
            await interaction.followup.send(file=discord.File(path))

    @discord.ui.button(label="看內容", style=discord.ButtonStyle.secondary, row=1)
    async def peek_btn(self, interaction: discord.Interaction, _):
        if path := await self._ready(interaction):
            text = await asyncio.to_thread(read_text, path, 6000)
            if not text.strip():
                await interaction.followup.send("這種檔案我讀不出文字。")
            elif len(text) <= 1800:
                await interaction.followup.send(f"**{path.name}**\n{text}",
                                                allowed_mentions=discord.AllowedMentions.none())
            else:
                data = io.BytesIO(text.encode("utf-8"))
                await interaction.followup.send(f"**{path.name}** 的前段內容:",
                                                file=discord.File(data, filename="preview.txt"))

    @discord.ui.button(label="幫我摘要", style=discord.ButtonStyle.success, row=1)
    async def sum_btn(self, interaction: discord.Interaction, _):
        if path := await self._ready(interaction):
            text = await asyncio.to_thread(read_text, path, 6000)
            if not text.strip():
                await interaction.followup.send("這種檔案我讀不出文字。")
                return
            try:
                out = await self.summarize(path.name, text)
            except Exception:
                log.exception("摘要失敗")
                out = "摘要失敗了,看一下記錄視窗。"
            await interaction.followup.send(out[:1900], allowed_mentions=discord.AllowedMentions.none())


_summarizer = None


def set_summarizer(fn) -> None:
    global _summarizer
    _summarizer = fn


async def search_and_show(channel, query: str) -> int:
    """搜尋並在頻道貼出結果面板,回傳找到幾個。"""
    hits = await asyncio.to_thread(search_sync, query)
    if not hits:
        return 0
    lines = []
    for i, h in enumerate(hits, 1):
        date = datetime.fromtimestamp(h.mtime).strftime("%Y-%m-%d")
        lines.append(f"**{i}.** {discord.utils.escape_markdown(h.path.name)}\n"
                     f"└ {_short_folder(h.path)} · {_size(h.size)} · {date}")
        if h.snippet:
            lines.append(f"　「{discord.utils.escape_markdown(h.snippet)}」")
    embed = discord.Embed(title=f"找到的檔案:{query}"[:250], description="\n".join(lines)[:4000], color=0x5865F2)
    await channel.send(embed=embed, view=FileView(hits, _summarizer))
    return len(hits)


_COMMAND = re.compile(r"^(?:幫我)?(?:找|搜尋|搜)(?:一下)?(?:電腦裡?面?的?)?(?:檔案|資料)[\s:：]+(.+)$")


def parse_command(text: str) -> str | None:
    """「找檔案 密碼學」這種固定說法直接搜,不靠 AI 猜。"""
    m = _COMMAND.match(text.strip())
    return m.group(1).strip() if m else None
