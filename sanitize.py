"""把模型輸出清乾淨:濾掉 JSON、偽指令、括號工具描述、表情符號與顏文字。

這是最後一道保險。主要防線仍然是系統提示詞(config.OUTPUT_RULES)。
本檔不依賴其他套件,可以單獨測試。
"""
import re

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B50\u2B55\uFE0F\u200D]+")
# 括號裡含有典型顏文字符號,例如 (´･ω･`) (≧▽≦)
_KAOMOJI = re.compile(r"[（(][^（()）\n]{0,12}[≧≦▽∀ωДﾟ･´｀ˊˋ◕ʘ╥〒＾＞＜][^（()）\n]{0,12}[）)]")
# 偽指令列,例如:_agent_desktop -run xxx
_CLI_LINE = re.compile(r"(?m)^[ \t]*_\w+[ \t]+-{1,2}\w+.*$")
_EMPTY_FENCE = re.compile(r"```[a-zA-Z]*\s*```")
_NAME_PREFIX = re.compile(r"^\s*(?:卡歐|艾蓮)\s*[:：]\s*")
_JSON_KEY = re.compile(r'"[^"\n]+"\s*:')


def _strip_json_blobs(text: str) -> str:
    """移除像 {"name": ..., "parameters": {...}} 的大括號區塊(支援巢狀)。"""
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i] != "{":
            out.append(text[i])
            i += 1
            continue
        depth, j = 0, i
        while j < n:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j < n:                                   # 找到配對的 }
            if _JSON_KEY.search(text[i:j + 1]):     # 長得像 JSON -> 整段丟掉
                i = j + 1
                continue
            out.append(text[i])                     # 一般大括號文字:保留
            i += 1
            continue
        if re.match(r'\{\s*"', text[i:]):           # 殘缺的 JSON:丟掉剩下全部
            break
        out.append(text[i])
        i += 1
    return "".join(out)


def clean(text: str, tool_names: list[str]) -> str:
    text = _strip_json_blobs(text)
    text = _CLI_LINE.sub("", text)

    if tool_names:
        names = "|".join(re.escape(n) for n in sorted(tool_names, key=len, reverse=True))
        # 括號裡提到工具名稱或「呼叫 / 正在點擊」這類動作描述 -> 整個括號拿掉
        paren = re.compile(
            rf"[（(][^）)\n]*(?:{names}|工具|函式|函數|呼叫|調用|tool_call|正在|點擊|點開|按下|執行中)[^）)\n]*[）)]",
            re.I,
        )
        text = paren.sub("", text)
        # 落單的工具名稱(只比對英數字邊界,不影響旁邊的中文)
        text = re.sub(rf"(?<![A-Za-z0-9_])(?:{names})(?![A-Za-z0-9_])", "", text)

    text = _KAOMOJI.sub("", text)
    text = _EMOJI.sub("", text)
    text = _EMPTY_FENCE.sub("", text)
    text = _NAME_PREFIX.sub("", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
