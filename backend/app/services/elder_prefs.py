"""老人端显示偏好的服务端归一与读写（A-18）。

前端 `lib/elderPrefs.ts` 已经有一份相同的归一规则；服务端不能直接相信客户端，
所以 PUT 时再按同一口径收一遍，返回给前端的就是可直接使用的值。
键名用下划线（`font_scale` / `voice_name` / `auto_speak`），与前端 localStorage 的
驼峰结构之间由前端做一次映射。
"""

from __future__ import annotations

import math
from typing import Any

FONT_SCALES = ("standard", "large", "xlarge")
RATE_MIN = 0.6
RATE_MAX = 1.2
RATE_DEFAULT = 0.9
VOICE_NAME_MAX = 100


def normalize_preferences(raw: Any) -> dict | None:
    """把任意输入归一成一份合法偏好。

    `None` 原样返回：表示该账号从未保存过偏好，前端应沿用本地值。
    其余非 dict（脏数据 / 旧格式）也当没有，不抛 4xx——偏好字段不应拦住作答。
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return None

    font_scale = raw.get("font_scale")
    if font_scale not in FONT_SCALES:
        font_scale = "standard"

    rate_raw = raw.get("rate")
    if isinstance(rate_raw, bool) or rate_raw is None or rate_raw == "":
        rate = RATE_DEFAULT
    else:
        try:
            number = float(rate_raw)
        except (TypeError, ValueError):
            number = RATE_DEFAULT
        if not math.isfinite(number):
            number = RATE_DEFAULT
        number = max(RATE_MIN, min(RATE_MAX, number))
        rate = round(number, 1)

    voice_raw = raw.get("voice_name")
    voice_name = voice_raw.strip()[:VOICE_NAME_MAX] if isinstance(voice_raw, str) else ""

    return {
        "font_scale": font_scale,
        "rate": rate,
        "voice_name": voice_name,
        "auto_speak": raw.get("auto_speak") is True,
    }
