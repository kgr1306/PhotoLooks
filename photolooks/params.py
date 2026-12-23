"""參數表（PLAN.md 7.1）：分組、範圍、取整、讀回容差。這裡是唯一來源。

範圍以 P0-11 實測 16.0.1 的 get_develop_range 為準；色溫下限依計畫用 2000。
"""

from dataclasses import dataclass

COLORS = ("Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple", "Magenta")
CURVES = ("ToneCurvePV2012", "ToneCurvePV2012Red", "ToneCurvePV2012Green", "ToneCurvePV2012Blue")


@dataclass(frozen=True)
class Param:
    group: str  # a 色彩、b 色調、c 質感、aux 附屬
    lo: float
    hi: float
    tol: float = 0.5
    step: float = 1


P = {
    "Temperature": Param("a", 2000, 50000, 10),
    "Tint": Param("a", -150, 150),
    "Exposure2012": Param("b", -5, 5, 0.005, 0.01),
}
for _k in ("IncrementalTemperature", "IncrementalTint", "Saturation", "Vibrance", "SplitToningBalance",
           "ColorGradeShadowLum", "ColorGradeMidtoneLum", "ColorGradeHighlightLum", "ColorGradeGlobalLum"):
    P[_k] = Param("a", -100, 100)
for _g in ("Hue", "Saturation", "Luminance"):
    for _c in COLORS:
        P[f"{_g}Adjustment{_c}"] = Param("a", -100, 100)
for _k in ("SplitToningShadowHue", "SplitToningHighlightHue", "ColorGradeMidtoneHue", "ColorGradeGlobalHue"):
    P[_k] = Param("a", 0, 360, 1)
for _k in ("SplitToningShadowSaturation", "SplitToningHighlightSaturation", "ColorGradeMidtoneSat",
           "ColorGradeGlobalSat", "ColorGradeBlending"):
    P[_k] = Param("a", 0, 100)
for _k in ("Contrast2012", "Highlights2012", "Shadows2012", "Whites2012", "Blacks2012", "Clarity2012", "Dehaze",
           "Texture", "ParametricShadows", "ParametricDarks", "ParametricLights", "ParametricHighlights"):
    P[_k] = Param("b", -100, 100)
P["GrainAmount"] = Param("c", 0, 100)
P["PostCropVignetteAmount"] = Param("c", -100, 100)
P["PostCropVignetteRoundness"] = Param("aux", -100, 100)
P["PostCropVignetteStyle"] = Param("aux", 1, 3)
for _k in ("GrainSize", "GrainFrequency", "PostCropVignetteMidpoint", "PostCropVignetteFeather"):
    P[_k] = Param("aux", 0, 100)
P["ParametricShadowSplit"] = Param("aux", 10, 70)
P["ParametricMidtoneSplit"] = Param("aux", 20, 80)
P["ParametricHighlightSplit"] = Param("aux", 30, 90)

# 寫入上面的參數時 Lightroom 會連帶改變的鍵，還原時要一起寫回
COMPANIONS = {"WhiteBalance", "ToneCurveName2012"}
# P0-11 實測：白平衡仍是 As Shot 時單獨改這些鍵，會寫不進去或還原不完整
NEEDS_CUSTOM_WB = {"Temperature", "Tint", "IncrementalTemperature", "IncrementalTint"}


def writable(key):
    return key in P or key in CURVES or key in COMPANIONS


def problem(key, value):
    """值不合法時回傳原因，合法回傳 None。"""
    if not writable(key):
        return f"不受管理的鍵：{key}"
    if key in COMPANIONS:
        return None if isinstance(value, str) else f"{key} 必須是文字"
    if key in CURVES:
        xs = value[::2] if isinstance(value, list) else []
        ok = (4 <= len(xs) * 2 == len(value) <= 64 if xs else False) and all(
            type(v) is int and 0 <= v <= 255 for v in value
        ) and xs[0] == 0 and xs[-1] == 255 and all(a < b for a, b in zip(xs, xs[1:]))
        return None if ok else f"{key} 曲線格式不合法"
    p = P[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not p.lo <= value <= p.hi:
        return f"{key} 超出範圍 {p.lo}–{p.hi}：{value!r}"
    return None


def within(key, want, got):
    if key in CURVES:
        return isinstance(got, list) and len(got) == len(want) and all(abs(a - b) <= 1 for a, b in zip(want, got))
    if key in COMPANIONS:
        return want == got
    return isinstance(got, (int, float)) and abs(want - got) <= P[key].tol
