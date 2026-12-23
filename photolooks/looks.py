"""風格庫：讀取 seeds/*.json（內建）與 looks/*.json（使用者存的），並依 Base 算出這張照片的 Target。

風格卡的 deltas 加在 Base 上，direct 直接指定（色輪、曲線）；mired 是色溫差，正值較暖。
"""

import json
from pathlib import Path

from photolooks import params
from photolooks.compile import half_away

ROOT = Path(__file__).resolve().parents[1]


def load_all(*folders):
    looks = {}
    for path in [p for f in folders or (ROOT / "seeds",) for p in sorted(Path(f).glob("*.json"))]:
        look = json.loads(path.read_text(encoding="utf-8"))
        for key in (*look["deltas"], *look["direct"]):
            if not params.writable(key):
                raise ValueError(f"{path.name}：不能使用 {key}")
        looks[look["look_id"]] = look
    return looks


def merge(look, custom):
    """本張客製：同一個鍵以 custom 為準。"""
    custom = custom or {}
    return {
        "deltas": {**look["deltas"], **custom.get("deltas", {})},
        "direct": {**look["direct"], **custom.get("direct", {})},
        "mired": custom.get("mired", look["mired"]),
    }


def build_target(base, spec, verified):
    """回傳 (target, warnings)。沒驗證過的參數移除並寫進 warnings。"""
    target, warnings = {}, []

    def put(key, value):
        if key not in base or not verified(key):
            warnings.append(f"{key} 不能用在這張照片，已略過")
            return
        if key in params.P:
            p = params.P[key]
            value = min(max(half_away(value, p.step), p.lo), p.hi)
        if value != base[key]:
            target[key] = value

    for key, d in spec["deltas"].items():
        if key == "Tint" and "Tint" not in base:
            key = "IncrementalTint"
        put(key, base.get(key, 0) + d)
    for key, v in spec["direct"].items():
        put(key, v)
    if spec["mired"]:
        if "Temperature" in base:
            put("Temperature", 1e6 / (1e6 / base["Temperature"] - spec["mired"]))
        else:
            put("IncrementalTemperature", base.get("IncrementalTemperature", 0) + spec["mired"])
            warnings.append("不是 RAW，色溫為近似值")
    return target, warnings
