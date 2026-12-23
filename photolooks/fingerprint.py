"""三種指紋與正規化（PLAN.md 6.4）。

P0-10 時還沒有參數表，所以數字只統一整數與浮點的寫法，不取整；P1 有參數表後再加，並升版。
未知的鍵一律納入。排除清單目前是空的，只有 P0-11 證明會自己變的欄位才能加入。
"""

import hashlib
import json

FINGERPRINT_VERSION = 1
EXCLUDED = frozenset()


def normalize(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {str(k): normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(v) for v in value]
    return value


def digest(value):
    text = json.dumps(normalize(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_mask_key(key):
    return "MaskGroupBasedCorrections" in key or key.startswith("Mask")


def edit_fingerprint(settings):
    kept = {k: v for k, v in settings.items() if k not in EXCLUDED}
    return {
        "version": FINGERPRINT_VERSION,
        "global": digest({k: v for k, v in kept.items() if not is_mask_key(k)}),
        "masks": digest({k: v for k, v in kept.items() if is_mask_key(k)}),
    }


def identity_fingerprint(catalog, source_uuid, target_uuid, master_uuid, role):
    return digest([FINGERPRINT_VERSION, catalog, source_uuid, target_uuid, master_uuid, role])


def render_fingerprint(settings, source_hash, build, output):
    """output 是輸出設定；處理版本與蒙版狀態已在 settings 內。"""
    return digest([FINGERPRINT_VERSION, settings, source_hash, build, output])
