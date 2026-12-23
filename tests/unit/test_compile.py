"""測試向量在 vectors.md，由程式從規劃文件附錄 F 摘出，沒有手抄。"""

import re
from pathlib import Path

import pytest

from photolooks import looks, params
from photolooks.compile import compile_values, curve, full_values, half_away, multipliers

VECTORS = (Path(__file__).parent / "vectors.md").read_text(encoding="utf-8")
POINTS = [(100, 100, 0), (0, 0, 100), (100, 60, 80), (100, 90, 100), (100, 100, 100), (100, 100, 150)]
ROWS = {}
for line in VECTORS.splitlines():
    m = re.match(r"\| `(\w+)` \|(.*)\|$", line)
    if m and params.writable(m[1]):
        cells = [[int(float(v)) for v in c.split()] for c in m[2].split("|")]
        ROWS[m[1]] = [c if m[1] in params.CURVES else c[0] for c in cells]
BASE = {k: v[0] for k, v in ROWS.items()}
TARGET = {k: v[1] for k, v in ROWS.items()}


def test_vectors_were_found():
    assert len(ROWS) == 22


@pytest.mark.parametrize("i,xys", list(enumerate(POINTS)))
def test_vectors(i, xys):
    full, _ = full_values(BASE, TARGET, *xys)
    assert {k: full[k] for k in ROWS} == {k: v[i + 2] for k, v in ROWS.items()}


def test_zero_returns_nothing_to_change():
    for xys in ((100, 100, 0), (0, 0, 150)):
        assert compile_values(BASE, TARGET, *xys) == ({}, [])


def test_rounding_and_multipliers():
    assert [half_away(v) for v in (2.5, -2.5, 0.5, -0.4)] == [3, -3, 1, 0]
    assert multipliers(100, 60, 80) == (0.8, 0.48, 0.8)


def test_hue_crosses_zero_the_short_way():
    b = {"SplitToningShadowHue": 350, "SplitToningShadowSaturation": 20}
    t = {"SplitToningShadowHue": 10, "SplitToningShadowSaturation": 20}
    assert compile_values(b, t, 100, 0, 50)[0]["SplitToningShadowHue"] == 0


def test_colorless_target_keeps_base_hue():
    b = {"SplitToningShadowHue": 200, "SplitToningShadowSaturation": 20}
    out, _ = compile_values(b, {"SplitToningShadowSaturation": 0}, 100, 0, 50)
    assert out == {"SplitToningShadowHue": 200, "SplitToningShadowSaturation": 10}


def test_clamped_is_reported():
    out, clamped = compile_values({"Blacks2012": 0}, {"Blacks2012": -90}, 0, 100, 150)
    assert out == {"Blacks2012": -100} and clamped == ["Blacks2012"]


def test_long_curves_resampled_and_monotonic():
    base = [v for x in range(0, 256, 15) for v in (x, x)]
    target = [0, 10] + [v for x in range(7, 250, 9) for v in (x, min(255, x + 8))] + [255, 250]
    out = curve(base, target, 0.5)
    assert len(out) == 34 and out[0] == 0 and out[-2] == 255
    assert all(a <= b for a, b in zip(out[1::2], out[3::2])) and params.problem("ToneCurvePV2012", out) is None


def test_grain_follows_the_larger_axis():
    b, t = {"GrainAmount": 0, "GrainSize": 25}, {"GrainAmount": 20, "GrainSize": 40}
    assert compile_values(b, t, 100, 50, 100)[0] == {"GrainAmount": 20, "GrainSize": 40}


def test_library():
    lib = looks.load_all()
    assert len(lib) == 10 and sum(v["status"] == "confirmed" for v in lib.values()) == 5
    h = lib["snow-teal-orange"]
    assert h["deltas"]["Highlights2012"] == -45 and h["direct"]["ToneCurvePV2012"][:4] == [0, 2, 64, 56]
    base = {"Temperature": 5200, "Highlights2012": -80, "Tint": 0}
    target, warn = looks.build_target(base, {"deltas": {"Highlights2012": -45, "Dehaze": 3}, "direct": {}, "mired": 6}, lambda k: True)
    assert target == {"Highlights2012": -100, "Temperature": 5367} and len(warn) == 1
