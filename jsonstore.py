"""小型 JSON 存檔:一次換掉整個檔案,寫到一半斷電也不會壞。"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("store")


class JsonStore:
    def __init__(self, path: Path, default: dict):
        self.path = Path(path)
        self.data: dict = json.loads(json.dumps(default))
        if self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text("utf-8")))
            except Exception as e:                # 壞掉就改名保留
                broken = self.path.with_suffix(f".broken-{int(time.time())}.json")
                os.replace(self.path, broken)
                log.error("%s 讀取失敗(%s),已改名為 %s", self.path.name, e, broken.name)

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.error("%s 寫入失敗:%s", self.path.name, e)
