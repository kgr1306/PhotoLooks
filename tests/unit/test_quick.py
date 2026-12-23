import json

import numpy as np
import pytest
from PIL import Image
from test_engine import rig  # noqa: F401

from photolooks import looks, quick

LIB = looks.load_all()


def photo(tmp_path, top, bottom):
    px = np.zeros((200, 300, 3), np.uint8)
    px[:100], px[100:] = top, bottom
    Image.fromarray(px).save(tmp_path / "p.png")
    return tmp_path / "p.png"


@pytest.mark.parametrize("top, bottom, scene", [
    ((70, 130, 210), (70, 110, 50), "clear"), ((8, 10, 16), (12, 12, 12), "night"), ((190, 192, 194), (90, 90, 90), "overcast"),
    ((70, 130, 210), (190, 80, 25), "autumn"), ((70, 130, 210), (70, 110, 50), "green"),
])
def test_scenes(tmp_path, top, bottom, scene):
    assert quick.scenes(photo(tmp_path, top, bottom))[scene] >= 0.7


def test_picks_fit_the_scene(tmp_path):
    names = lambda *c: [LIB[k]["name"] for k, _ in quick.pick(photo(tmp_path, *c), LIB)]  # noqa: E731
    day, night, autumn = names((70, 130, 210), (70, 110, 50)), names((8, 10, 16), (12, 12, 12)), names((70, 130, 210), (190, 80, 25))
    assert "星空鋼藍" not in day and night[0] == "星空鋼藍" and "紅葉底片" in autumn
    assert len(set(day)) == len(day) <= 3


def test_negation_and_unknown_words():
    found = {k: 0 for k in quick.SCENES} | {"autumn": 1, "snow": 0.2}
    assert quick.phrases("沒有紅葉的雪景、看不懂的東西", found) == [(0.2, "雪景")]


def test_dark_grey_is_not_dusk(tmp_path):
    p = photo(tmp_path, (50, 48, 46), (30, 38, 28))
    assert quick.scenes(p)["dusk"] == 0
    assert all("偏藍" not in why for _, why in quick.pick(p, LIB))


def test_small_library_and_missing_text(tmp_path):
    p = photo(tmp_path, (70, 130, 210), (70, 110, 50))
    assert quick.pick(p, {}) == []
    one = {**LIB["cyan-film"], "fits": "", "avoid": ""}
    assert len(quick.pick(p, {"x": one})) == 1


def test_appear_without_ai_and_can_be_refreshed(rig):  # noqa: F811
    rig.lr.read = lambda tool, **a: {"photos": [{"id": "1"}]}
    s = rig.e.sessions[rig.e.add_selected()["added"][0]]
    rig.run()
    first = [r for r in s["recipes"] if r["kind"] == "quick"]
    assert 1 <= len(first) <= 3 and [r["order"] for r in first] == list(range(len(first))) and all(r["reason"] for r in first)
    assert all(len(s["nodes"][r["recipe_id"]]) >= 1 for r in first)
    before = rig.lr.exports
    rig.e.quick_picks(s["session_id"])
    rig.run()
    assert rig.lr.exports == before  # 結果相同就不重算
    json.dumps(s["recipes"])
