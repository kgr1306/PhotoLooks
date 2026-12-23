"""用假的 Lightroom 測整個流程：準備、匯入、渲染、寫回、衝突、中斷恢復。"""

import json
import uuid

import pytest
from PIL import Image

from photolooks import looks, params
from photolooks.commit import classify
from photolooks.engine import Engine, node_key
from photolooks.lr.gateway import CheckFailed, LrGateway, Photo
from photolooks.lr.mcp_gateway import ConnectionLost
from photolooks.store import Store

BASE = {k: 0 for k in params.P} | {k: [0, 0, 255, 255] for k in params.CURVES} | {
    "Temperature": 5200, "Tint": 5, "WhiteBalance": "As Shot", "ToneCurveName2012": "Linear", "GrainSize": 25,
    "PostCropVignetteStyle": 1, "ParametricShadowSplit": 25, "ParametricMidtoneSplit": 50,
    "ParametricHighlightSplit": 75, "CropTop": 0, "MaskGroupBasedCorrections": []}
for _k in ("IncrementalTemperature", "IncrementalTint"):
    BASE.pop(_k)


class FakeLr:
    def __init__(self, tmp):
        raw = tmp / "a.ARW"
        raw.write_bytes(b"raw")
        self.tmp, self.raw, self.path, self.mcp = tmp, raw, "test", self
        self.photos = {1: ["m1", 1, None, json.loads(json.dumps(BASE))]}
        self.exports, self.writes, self.fail = 0, [], None

    def catalog(self):
        return self.path

    def close(self):
        pass

    def identify(self, i):
        u, m, _, _ = self.photos[i]
        return Photo(i, u, m != i, m)

    def copy_ids(self, master):
        return [i for i in self.photos if i != master]

    def copy_name(self, p):
        return self.photos[p.id][2]

    def settings(self, i):
        return json.loads(json.dumps(self.photos[i][3]))

    def describe(self, i):
        return {"filename": "a.ARW", "path": str(self.raw), "is_raw": True, "build": "x"}

    def create_copy(self, source, name):
        i = max(self.photos) + 1
        self.photos[i] = [f"u{i}", 1, name, self.settings(source)]

    def export(self, i, edge):
        self.exports += 1
        d = self.tmp / f"job{self.exports}"
        d.mkdir()
        s = self.photos[i][3]
        Image.new("RGB", (60, 40), (int(100 + s["Contrast2012"] / 2), 100, int(100 + s["Saturation"]))).save(d / "a.jpg")
        return d / "a.jpg"

    def write(self, tool, photo_id, settings):
        self.writes.append(photo_id)
        fail, self.fail = self.fail, None
        items = list(settings.items())
        if fail == "partial":
            items = [kv for kv in items if self.photos[photo_id][3][kv[0]] != kv[1]][:2]
        if fail != "lost_before":
            self.photos[photo_id][3].update(items)
        if fail in ("lost_before", "lost_after"):
            raise ConnectionLost("x")

    write_settings = LrGateway.write_settings


PROPOSAL = {"base": {"Shadows2012": 10}, "candidates": [
    {"look_id": "river-morning", "reason": "r"}, {"look_id": "soft-film", "reason": "r"}]}


class Rig:
    def __init__(self, tmp):
        self.tmp, self.lr = tmp, FakeLr(tmp)
        self.open()

    def open(self):
        self.store = Store(self.tmp / "db.sqlite", self.tmp / "img")
        self.e = Engine(self.tmp, lambda: self.lr, self.store, looks.load_all(), lambda k: True, self.tmp / "c.sqlite")
        self.e._connect()

    def reopen(self):
        self.e.registry.close()
        self.store.close()
        self.open()

    def run(self):
        for _ in range(400):
            if not self.e.step():
                return

    def ready(self):
        s = self.e.prepare(1)
        self.e.ingest(s, PROPOSAL)
        return s

    def commit(self, s, xys=(100, 60, 80), rid=None):
        rid = rid or str(uuid.uuid4())
        self.e.confirm(s["session_id"], rid, "rcp-claude-river-morning", *xys)
        self.run()
        return self.store.request(rid)

    @property
    def work(self):
        return self.lr.photos[2][3]


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.e.registry.close()
    r.store.close()


def test_prepare_twice_no_extra_copy(rig):
    a, b = rig.e.prepare(1), rig.e.prepare(1)
    assert a is b and len(rig.lr.photos) == 2
    with pytest.raises(CheckFailed):
        rig.e.prepare(2)  # 工作副本本身


def test_render_plan_and_modes(rig):
    s = rig.ready()
    rig.run()
    first, other = s["nodes"]["rcp-claude-river-morning"], s["nodes"]["rcp-claude-soft-film"]
    assert len(first) == 16 and len(other) == 1  # 15 格點＋建議值；另一個只有建議值
    assert rig.lr.photos[1][3] == BASE and rig.work["Contrast2012"] == 0
    before = rig.lr.exports
    rig.e.set_mode(s["session_id"], "full")
    rig.run()
    assert len(other) == 16 and rig.lr.exports == before + 15
    rig.lr.exports = 0
    rig.e.focus(s["session_id"], "rcp-claude-soft-film", 100, 100, 100)
    rig.run()
    assert rig.lr.exports == 0  # 全部來自快取


def test_economy_renders_three_key_images_only(rig):
    s = rig.ready()
    rig.e.set_mode(s["session_id"], "economy")
    rig.run()
    keys = {"1.0000,1.0000", "1.0000,0.0000", "0.0000,1.0000"}
    nodes = s["nodes"]["rcp-claude-river-morning"]
    assert keys <= nodes.keys() and len(nodes) == 4  # 另一張是建議值
    rig.e.focus(s["session_id"], "rcp-claude-river-morning", 70, 70, 100)
    rig.run()
    assert len(nodes) == 4


def test_dragging_gets_key_images_before_other_cards(rig):
    s = rig.ready()
    rig.e.focus(s["session_id"], "rcp-claude-soft-film", 60, 20, 100)
    order = [(r and r["recipe_id"], a, b) for r, a, b in rig.e.plan_nodes(s)]
    mine = "rcp-claude-soft-film"
    assert [o[0] for o in order[1:5]] == [mine] * 4 and {o[1:] for o in order[2:5]} == {(1, 1), (1, 0), (0, 1)}


def test_exact_keeps_only_latest(rig):
    s = rig.ready()
    rig.run()
    n = rig.lr.exports
    for x in range(1, 100):
        rig.e.focus(s["session_id"], "rcp-claude-river-morning", x, 33, 90, exact=True)
    rig.run()
    assert rig.lr.exports == n + 1
    assert node_key(99 * 90 / 10000, 33 * 90 / 10000) in s["nodes"]["rcp-claude-river-morning"]


def test_commit_verified_once(rig):
    s = rig.ready()
    rid = str(uuid.uuid4())
    for _ in range(10):
        assert rig.commit(s, rid=rid)["state"] == "verified"
    assert rig.work["Contrast2012"] == 3 and rig.work["Shadows2012"] == 16
    assert len(rig.store.q("select * from events where kind = 'chosen'")) == 1
    assert rig.lr.photos[1][3] == BASE
    assert rig.commit(s, (100, 100, 0))["state"] == "verified"  # 回到 Base
    assert rig.work == rig.e.snapshot(s, "base")


def test_commit_never_overwrites_manual_edit(rig):
    s = rig.ready()
    rig.work["Exposure2012"] = 0.35
    row = rig.commit(s)
    r = json.loads(row["result"])
    assert row["state"] == "conflict" and r["detail"] == [{"key": "Exposure2012", "expected": 0, "actual": 0.35}]
    assert rig.work["Exposure2012"] == 0.35 and rig.work["Contrast2012"] == 0
    rig.e.resolve(s["session_id"], "rebase")
    assert rig.commit(s)["state"] == "verified" and rig.work["Exposure2012"] == 0.35


def test_resolve_restore(rig):
    s = rig.ready()
    rig.work["Exposure2012"] = 0.35
    rig.e.resolve(s["session_id"], "restore")
    assert rig.work["Exposure2012"] == 0
    rig.work["CropTop"] = 0.1
    with pytest.raises(CheckFailed):
        rig.e.resolve(s["session_id"], "restore")


def test_partial_write_rolls_back(rig):
    s = rig.ready()
    before = rig.lr.settings(2)
    rig.lr.fail = "partial"
    assert rig.commit(s)["state"] == "rolled_back" and rig.work == before
    assert not rig.store.q("select * from events where kind = 'chosen'")


@pytest.mark.parametrize("fail,state", [("lost_before", "rolled_back"), ("lost_after", "verified")])
def test_crash_during_write(rig, fail, state):
    s = rig.ready()
    rig.lr.fail = fail
    rid = str(uuid.uuid4())
    with pytest.raises(ConnectionLost):
        rig.commit(s, rid=rid)
    writes = len(rig.lr.writes)
    rig.reopen()
    assert rig.store.request(rid)["state"] == state
    assert len(rig.lr.writes) == writes  # 恢復時沒有重送


def test_crash_then_manual_edit_needs_attention(rig):
    s = rig.ready()
    rid = str(uuid.uuid4())
    rig.lr.fail = "lost_after"
    with pytest.raises(ConnectionLost):
        rig.commit(s, rid=rid)
    rig.work["CropTop"] = 0.2
    rig.reopen()
    assert rig.store.request(rid)["state"] == "needs_attention" and rig.work["CropTop"] == 0.2


def test_other_catalog_and_cancel(rig):
    s = rig.ready()
    rid = str(uuid.uuid4())
    rig.e.confirm(s["session_id"], rid, "rcp-claude-river-morning", 100, 100, 100)
    with pytest.raises(CheckFailed):  # 還沒結束不能再送
        rig.e.confirm(s["session_id"], str(uuid.uuid4()), "rcp-claude-river-morning", 100, 100, 100)
    assert rig.e.cancel(s["session_id"], rid)
    rig.run()
    assert rig.work["Contrast2012"] == 0
    rig.lr.path = "other"
    assert rig.commit(s)["state"] == "conflict" and rig.work["Contrast2012"] == 0


def test_style_switch_leaves_nothing_behind(rig):
    s = rig.ready()
    rig.e.set_mode(s["session_id"], "full")
    rig.run()
    base = rig.e.snapshot(s, "base")
    s["images"].pop("base")
    rig.store.q("delete from cache")
    rig.run()
    assert rig.lr.photos[3][3] == base


def test_apply_plain_look_and_bad_proposal(rig):
    s = rig.ready()
    rid = rig.e.use_look(s["session_id"], "cyan-film")
    assert rid == rig.e.use_look(s["session_id"], "cyan-film") and len(s["recipes"]) == 3
    with pytest.raises(ValueError):
        rig.e.ingest(s, {"base": {"Saturation": 5}, "candidates": []})


def test_damaged_cache_is_redone(rig):
    s = rig.ready()
    rig.run()
    key = s["images"]["base"]
    (rig.tmp / "img" / f"{key}.jpg").write_bytes(b"bad")
    assert rig.store.image(key) is None


@pytest.mark.parametrize("now,verdict", [
    ({"a": 1, "b": 1, "z": 0}, "before"), ({"a": 5, "b": 6, "z": 0}, "target"), ({"a": 5, "b": 1, "z": 0}, "system_partial"),
    ({"a": 1, "b": 1, "z": 9}, "external_change"), ({"a": 5, "b": 1, "z": 9}, "unknown"), ({"a": 3, "b": 1, "z": 0}, "unknown"),
])
def test_classify(monkeypatch, now, verdict):
    monkeypatch.setattr(params, "within", lambda k, a, b: a == b)
    assert classify({"a": 1, "b": 1, "z": 0}, {"a": 5, "b": 6}, now) == verdict
