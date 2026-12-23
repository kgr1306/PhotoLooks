"""秒推薦：只用照片的明暗與顏色，從濾鏡庫挑幾個。不連網、不用 AI，也不改濾鏡數值。

看得出顏色，看不懂內容：分得出藍天、綠地、紅葉、夜色，分不出街道或寵物。
"""

import re

import numpy as np
from PIL import Image

from photolooks.metrics import lab

# 場景 -> (濾鏡說明裡的用詞, 給使用者看的說法)
SCENES = {
    "night": ("夜|星空|星星|燈火|霓虹", "畫面很暗，像夜晚"),
    "day": ("白天|正午", ""),
    "dusk": ("黃昏|傍晚|晨昏|清晨|日落|入夜|藍調|暮", "光線偏暗偏藍"),
    "clear": ("晴|藍天|天空|高山|山稜|遠景", "有大片藍天"),
    "overcast": ("陰天|霧|雨|冷光", "天空灰白"),
    "snow": ("雪", "有大片白色"),
    "water": ("海|湖|河|水", "下方有藍綠色"),
    "green": ("草|樹|綠|森林|牧場|田|鄉間", "綠色多"),
    "autumn": ("紅葉|楓|秋", "橘紅色多"),
    "warm": ("暖|橘|棕|側光|黃色", "偏暖色"),
    "skin": ("人像|膚色|人物|臉", "中間有接近膚色的顏色"),
    "city": ("街|鐵道|城|村|聚落|室內", ""),
}


def ramp(v, full):
    return float(min(1, max(0, v / full)))


def scenes(path):
    """每個場景 0–1 的強度。"""
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((300, 300))
        c = lab(np.asarray(im, float) / 255)
    light, chroma, hue = c[..., 0], np.hypot(c[..., 1], c[..., 2]), np.degrees(np.arctan2(c[..., 2], c[..., 1])) % 360
    h, w = light.shape
    top, low = np.s_[: h // 3], np.s_[h // 2:]
    mid = np.s_[h // 5: h * 9 // 10, w // 5: w * 4 // 5]
    blue = (chroma > 10) & (hue > 190) & (hue < 300)
    s = {"night": ramp(24 - np.median(light[top]), 14)}
    s["day"] = 1 - s["night"]
    s["clear"] = ramp((blue & (light > 28))[top].mean(), 0.4) * (1 - s["night"])
    s["overcast"] = ramp(((light > 55) & (chroma < 10))[top].mean(), 0.6) * (1 - s["clear"])
    s["snow"] = ramp(((light > 72) & (chroma < 9))[h // 6:].mean(), 0.25) * 0.8
    s["water"] = ramp((blue | ((chroma > 8) & (hue > 160) & (hue < 191)))[low].mean(), 0.35) * 0.7
    s["green"] = ramp(((chroma > 6) & (hue > 95) & (hue < 165)).mean(), 0.25)
    s["autumn"] = ramp(((chroma > 32) & (hue > 25) & (hue < 82)).mean(), 0.15)
    s["warm"] = ramp(((chroma > 14) & (hue > 20) & (hue < 95)).mean(), 0.45)
    s["dusk"] = max(0.0, 1 - abs(float(np.median(light)) - 27) / 16) * ramp((blue & (light < 60)).mean(), 0.4) * (1 - 0.6 * s["clear"])
    s["skin"] = ramp(((chroma > 12) & (chroma < 38) & (hue > 35) & (hue < 75) & (light > 42) & (light < 85))[mid].mean(), 0.2) * (1 - 0.6 * s["autumn"]) * 0.6
    s["city"] = 0.15
    return {k: round(v, 2) for k, v in s.items()}


def phrases(text, found):
    """把「晴天高山、湖泊」拆成片語，每個片語取其中場景的最小值；看不懂的片語不計。回傳 [(分數, 片語)]。"""
    out = []
    for part in re.split(r"[、，,；;。/]|以及|或", text or ""):
        part = re.sub(r"沒有[^的]*的?", "", part)
        hit = [found[k] for k, (words, _) in SCENES.items() if re.search(words, part)]
        if hit:
            out.append((min(hit), part.strip()))
    return out


def score(look, found, liked=0):
    fit, avoid = ([v for v, _ in phrases(look.get(k), found)] for k in ("fits", "avoid"))
    good = 0.7 * max(fit) + 0.3 * sum(fit) / len(fit) if fit else 0.2
    prior = 0 if look["status"] == "trial" else 0.12
    return round(good - 0.8 * max(avoid, default=0) + prior + min(liked, 5) * 0.03, 3)


def likeness(a, b):
    """兩個濾鏡的數值有多像，-1～1。用來避免三個都差不多。"""
    keys = {*a["deltas"], *b["deltas"]}
    p, q = (np.array([v["deltas"].get(k, 0) for k in keys], float) for v in (a, b))
    size = np.linalg.norm(p) * np.linalg.norm(q)
    return float(p @ q / size) if size else 0.0


def pick(path, library, liked=None, count=3):
    """回傳 [(look_id, 理由)]，第一個最適合。"""
    found, liked = scenes(path), liked or {}
    left = {k: score(v, found, liked.get(k, 0)) for k, v in library.items()}
    chosen = []
    while left and len(chosen) < count:
        if chosen:  # 不湊數：明顯不適合的不推薦
            left = {k: v for k, v in left.items() if v > 0.13}
            if not left:
                break
        best = max(left, key=lambda k: left[k] - 0.25 * max((likeness(library[k], library[c]) for c in chosen), default=0))
        del left[best]
        chosen.append(best)
    seen = [SCENES[k][1] for k, v in sorted(found.items(), key=lambda kv: -kv[1]) if v >= 0.4 and SCENES[k][1]][:2]
    out = []
    for k in chosen:
        match = [text for v, text in sorted(phrases(library[k].get("fits"), found), key=lambda x: -x[0]) if v >= 0.4][:2]
        if match:
            out.append((k, f"這張{'、'.join(seen)}，和這個濾鏡適合的「{'、'.join(match)}」接近。" if seen else f"接近這個濾鏡適合的「{'、'.join(match)}」。"))
        else:
            out.append((k, f"這張{'、'.join(seen)}，這個濾鏡不是專門為這種場景做的，當作另一種選擇。" if seen
                        else "這張看不出明顯的場景，先挑可能接近的，請以畫面為準。"))
    return out
