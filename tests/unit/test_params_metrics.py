import numpy as np
import pytest

from photolooks import params
from photolooks.metrics import ciede2000, lab

# Sharma 等人公開的 CIEDE2000 測試資料（節錄）
VECTORS = [
    ((50, 2.6772, -79.7751), (50, 0, -82.7485), 2.0425),
    ((50, 3.1571, -77.2803), (50, 0, -82.7485), 2.8615),
    ((50, 2.8361, -74.0200), (50, 0, -82.7485), 3.4412),
    ((50, -1.3802, -84.2814), (50, 0, -82.7485), 1.0000),
    ((50, 2.4900, -0.0010), (50, -2.4900, 0.0009), 7.1792),
    ((50, 2.5, 0), (73, 25, -18), 27.1492),
    ((60.2574, -34.0099, 36.2677), (60.4626, -34.1751, 39.4387), 1.2644),
    ((2.0776, 0.0795, -1.1350), (0.9033, -0.0636, -0.5514), 0.9082),
]


@pytest.mark.parametrize("a,b,want", VECTORS)
def test_ciede2000(a, b, want):
    assert float(ciede2000(np.array(a), np.array(b))) == pytest.approx(want, abs=1e-4)
    assert float(ciede2000(np.array(b), np.array(a))) == pytest.approx(want, abs=1e-4)


def test_lab_white_black():
    assert lab(np.array([1.0, 1, 1])) == pytest.approx([100, 0, 0], abs=1e-6)
    assert lab(np.array([0.0, 0, 0])) == pytest.approx([0, 0, 0], abs=1e-6)


@pytest.mark.parametrize("key,value", [
    ("Exposure2012", 5.1), ("Exposure2012", True), ("Exposure2012", None), ("CropTop", 0), ("CameraProfile", "x"),
    ("ToneCurvePV2012", [0, 0, 255]), ("ToneCurvePV2012", [0, 0, 128, 300, 255, 255]),
    ("ToneCurvePV2012", [0, 0, 128, 1, 128, 2, 255, 255]), ("ToneCurvePV2012", [1, 0, 255, 255]), ("ToneCurvePV2012", []),
])
def test_rejects(key, value):
    assert params.problem(key, value)


def test_accepts():
    assert params.problem("Exposure2012", -5) is None
    assert params.problem("ToneCurvePV2012", [0, 0, 128, 140, 255, 255]) is None
    assert params.within("Temperature", 5000, 5008) and not params.within("Tint", 5, 6)
