"""配方計算（PLAN.md 第 7 章）：由 Base、Target、X/Y/S 算出要寫入 Lightroom 的絕對值。"""

import math

from photolooks import params

ALGORITHM_VERSION = 1
HUE_PAIRS = {
    "SplitToningShadowHue": "SplitToningShadowSaturation",
    "SplitToningHighlightHue": "SplitToningHighlightSaturation",
    "ColorGradeMidtoneHue": "ColorGradeMidtoneSat",
    "ColorGradeGlobalHue": "ColorGradeGlobalSat",
}
SAT_TO_HUE = {s: h for h, s in HUE_PAIRS.items()}
AUX_MAIN = {
    "GrainSize": ("GrainAmount",), "GrainFrequency": ("GrainAmount",),
    **{f"PostCropVignette{k}": ("PostCropVignetteAmount",) for k in ("Midpoint", "Feather", "Roundness", "Style")},
    **{f"Parametric{k}Split": ("ParametricShadows", "ParametricDarks", "ParametricLights", "ParametricHighlights")
       for k in ("Shadow", "Midtone", "Highlight")},
}


def multipliers(x, y, s):
    a, b = x * s / 10000, y * s / 10000
    return a, b, max(a, b)


def half_away(v, step=1):
    """四捨五入，剛好一半時往遠離 0 的方向。先去掉浮點誤差。"""
    n = round(abs(v) / step, 9)
    r = math.floor(n + 0.5) * step
    r = math.copysign(r, v) if r else 0
    return int(r) if step == 1 else round(r, 2)


def clamp(key, v, clamped):
    p = params.P[key]
    if not p.lo <= v <= p.hi:
        clamped.append(key)
    return min(max(v, p.lo), p.hi)


def pchip(xs, ys, q):
    """單調三次插值（Fritsch–Carlson，與 SciPy 的 PCHIP 相同公式）。"""
    n = len(xs)
    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    d = [(ys[i + 1] - ys[i]) / h[i] for i in range(n - 1)]
    if n == 2:
        return ys[0] + d[0] * (q - xs[0])

    def edge(h0, h1, d0, d1):
        m = ((2 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
        if m * d0 <= 0:
            return 0
        return 3 * d0 if d0 * d1 <= 0 and abs(m) > 3 * abs(d0) else m

    m = [edge(h[0], h[1], d[0], d[1])]
    for i in range(1, n - 1):
        if d[i - 1] * d[i] <= 0:
            m.append(0)
        else:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m.append((w1 + w2) / (w1 / d[i - 1] + w2 / d[i]))
    m.append(edge(h[-1], h[-2], d[-1], d[-2]))
    i = max(0, min(n - 2, next((k for k in range(n - 1) if q <= xs[k + 1]), n - 2)))
    t = (q - xs[i]) / h[i]
    return ((1 + 2 * t) * (1 - t) ** 2 * ys[i] + t * (1 - t) ** 2 * h[i] * m[i]
            + t * t * (3 - 2 * t) * ys[i + 1] + t * t * (t - 1) * h[i] * m[i + 1])


def curve(base, target, m):
    if m == 0:
        return list(base)
    if m == 1:
        return list(target)
    bx, by, tx, ty = base[::2], base[1::2], target[::2], target[1::2]
    xs = sorted(set(bx) | set(tx))
    if len(xs) > 32:
        xs = [half_away(i * 255 / 16) for i in range(17)]
    out, last = [], 0
    for x in xs:
        yb = pchip(bx, by, x)
        y = min(255, max(0, half_away(yb + m * (pchip(tx, ty, x) - yb))))
        last = max(last, y)
        out += [x, last]
    return out


def compile_values(base, target, x, y, s):
    a, b, _ = multipliers(x, y, s)
    return compile_ab(base, target, a, b)


def compile_ab(base, target, a, b):
    """回傳 (要覆蓋在 Base 上的值, 超限的鍵)。a=b=0 時是空的：完全沿用 Base 原值。"""
    c = max(a, b)
    if a == b == 0:
        return {}, []
    out, clamped = {}, []
    for key, goal in target.items():
        if key in params.CURVES:
            out[key] = curve(base[key], goal, b if key == "ToneCurvePV2012" else a)
            continue
        if key in HUE_PAIRS or key in SAT_TO_HUE or key in params.COMPANIONS:
            continue  # 色輪在下面成對處理
        p, start = params.P[key], base[key]
        if key in AUX_MAIN:
            moved = any(target.get(k, base[k]) != base[k] for k in AUX_MAIN[key])
            out[key] = goal if moved and c else start
            continue
        m = {"a": a, "b": b, "c": c}[p.group]
        if m == 0:
            out[key] = start
        elif key == "Temperature":
            mired = 1e6 / start + m * (1e6 / goal - 1e6 / start)
            out[key] = half_away(clamp(key, 1e6 / mired if mired > 0 else p.hi + 1, clamped))
        else:
            out[key] = half_away(clamp(key, start + m * (goal - start), clamped), p.step)
    for hue, sat in HUE_PAIRS.items():
        if hue not in target and sat not in target:
            continue
        hb, sb, ht, st = base[hue], base[sat], target.get(hue, base[hue]), target.get(sat, base[sat])
        if a == 0:
            out[hue], out[sat] = hb, sb
            continue
        hb, ht = (ht if sb < 0.5 else hb), (hb if st < 0.5 <= sb else ht)
        vx = sb * math.cos(math.radians(hb)) * (1 - a) + st * math.cos(math.radians(ht)) * a
        vy = sb * math.sin(math.radians(hb)) * (1 - a) + st * math.sin(math.radians(ht)) * a
        size = math.hypot(vx, vy)
        out[hue] = half_away(math.degrees(math.atan2(vy, vx)) % 360) % 360 if size >= 0.5 else half_away(ht)
        out[sat] = half_away(clamp(sat, size, clamped))
    if any(k in out and out[k] != base[k] for k in params.CURVES):
        out["ToneCurveName2012"] = "Custom"
    if any(k in out and out[k] != base[k] for k in params.NEEDS_CUSTOM_WB):
        out["WhiteBalance"] = "Custom"
    return out, sorted(set(clamped))


def full_values(base, target, x, y, s):
    a, b, _ = multipliers(x, y, s)
    return full_ab(base, target, a, b)


def full_ab(base, target, a, b):
    """寫入用的完整絕對值：所有受管理的鍵，從 Base 出發，不會殘留上一個風格。"""
    values, clamped = compile_ab(base, target, a, b)
    full = {k: base[k] for k in (*params.P, *params.CURVES, *sorted(params.COMPANIONS)) if k in base}
    full.update(values)
    return full, clamped
