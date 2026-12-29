"""把 Discord 附件裡的圖片整理成模型讀得懂的格式。"""
from __future__ import annotations

import io
import logging

from PIL import Image

log = logging.getLogger("vision")
MAX_IMAGES, MAX_BYTES, MAX_SIDE = 3, 10 * 1024 * 1024, 1280


def _to_jpeg(raw: bytes) -> bytes:
    with Image.open(io.BytesIO(raw)) as im:
        im.seek(0)                                     # 動圖只看第一張
        im = im.convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=88)
        return out.getvalue()


def has_images(attachments) -> bool:
    return any((a.content_type or "").startswith("image/") for a in attachments)


async def load(attachments) -> list[bytes]:
    out = []
    for a in attachments:
        if len(out) >= MAX_IMAGES or not (a.content_type or "").startswith("image/") or a.size > MAX_BYTES:
            continue
        try:
            out.append(_to_jpeg(await a.read()))
        except Exception as e:
            log.warning("圖片讀不了:%r", e)
    return out
