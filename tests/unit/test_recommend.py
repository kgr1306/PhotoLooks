import io
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from PIL import Image
from test_engine import PROPOSAL, rig  # noqa: F401

from photolooks import looks, recommend
from photolooks.lr.gateway import CheckFailed

LIB = looks.load_all()


def answer(**change):
    c = {"look_id": "", "name": "雪谷青光", "reason": "適合", "effect": "偏青", "fits": "雪山", "avoid": "人像", "why": ["避免變硬"],
         "settings": [{"key": "Dehaze", "value": 6}, {"key": "mired", "value": -4}, {"key": "SplitToningShadowHue", "value": 200},
                      {"key": "SplitToningShadowSaturation", "value": 10}],
         "curve": [0, 10, 128, 130, 255, 245], "suggested": {"x": 90, "y": 80, "s": 100}}
    return {"scene_note": "雪山", "base": [], "candidates": [{**c, **change}]}


def test_new_filter():
    p, errors = recommend.check(answer(), LIB, lambda k: True)
    look = p["candidates"][0]["look"]
    assert not errors and look["look_id"].startswith("new-") and look["mired"] == -4 and look["deltas"] == {"Dehaze": 6}
    assert look["direct"]["SplitToningShadowHue"] == 200 and look["direct"]["ToneCurvePV2012"][-1] == 245


def test_may_reuse_library_filter():
    p, errors = recommend.check(answer(look_id="cyan-film", curve=[]), LIB, lambda k: True)
    c = p["candidates"][0]
    assert not errors and "look" not in c and c["custom"]["deltas"] == {"Dehaze": 6}


@pytest.mark.parametrize("change", [
    {"look_id": "made-up"}, {"reason": ""}, {"reason": "長" * 90}, {"suggested": {"x": 101, "y": 0, "s": 0}}, {"name": "長" * 15},
    {"suggested": {"x": 0, "y": 0, "s": 100}}, {"suggested": {"x": 50.5, "y": 50, "s": 100}}, {"settings": [], "curve": []},
    {"settings": [{"key": "CropTop", "value": 0}]}, {"settings": [{"key": "Dehaze", "value": 500}]},
    {"settings": [{"key": "Dehaze", "value": "6"}]}, {"settings": [{"key": "Exposure2012", "value": 0.3}]},
    {"settings": [{"key": "mired", "value": 90}]}, {"settings": [{"value": 1}]}, {"why": [""]},
    {"curve": [0, 0, 255]}, {"curve": [0, 50, 100, 20, 255, 255]}, {"curve": [10, 0, 255, 255]},
])
def test_bad_answers(change):
    assert recommend.check(answer(**change), LIB, lambda k: True)[1]


def test_unverified_and_shape():
    assert recommend.check(answer(), LIB, lambda k: k != "Dehaze")[1]
    for raw in (None, [], {}, {"candidates": []}, {"candidates": [1]}):
        assert recommend.check(raw, LIB, lambda k: True)[1]
    assert recommend.check({**answer(), "base": [{"key": "Dehaze", "value": 1}]}, LIB, lambda k: True)[1]
    assert recommend.raise_base({"Exposure2012": 4.9, "Shadows2012": 5}, {"Exposure2012": 0.5, "Shadows2012": 7}) == {"Exposure2012": 5, "Shadows2012": 12}


def test_asks_again_once_with_errors(tmp_path):
    Image.new("RGB", (60, 40), (90, 100, 120)).save(tmp_path / "a.jpg")
    seen = []

    def ask(source, folder, prompt, schema):
        seen.append(prompt)
        assert [p.name for p in folder.iterdir()] == ["photo.jpg"]
        return answer(look_id="made-up") if len(seen) == 1 else answer(), {}

    args = ("claude", tmp_path / "a.jpg", LIB, {"Exposure2012": 0}, lambda k: True)
    p, usage = recommend.recommend(*args, ask=ask)
    assert len(seen) == len(usage) == 2 and "made-up" in seen[1] and p["candidates"]
    with pytest.raises(recommend.RecommendError):
        recommend.recommend(*args, ask=lambda *a: (answer(look_id="made-up"), {}))


def wait(s):
    for _ in range(200):
        if s["recommend"]["state"] != "running":
            return
        time.sleep(0.01)


def test_sources_live_side_by_side(rig):  # noqa: F811
    s = rig.ready()
    rig.run()
    good = recommend.check(answer(), LIB, lambda k: True)[0]
    new = good["candidates"][0]["look_id"]
    rig.e.recommender = lambda *a: (dict(good), [{}])
    rig.e.recommend(s["session_id"], "codex")
    wait(s)
    rig.run()
    ids = {r["recipe_id"] for r in s["recipes"]}
    assert ids == {"rcp-claude-river-morning", "rcp-claude-soft-film", f"rcp-codex-{new}"}
    assert len(s["nodes"][f"rcp-codex-{new}"]) == 1 and len(rig.lr.photos) == 3
    rig.e.recommend(s["session_id"], "claude")
    wait(s)
    assert {r["recipe_id"] for r in s["recipes"]} == {f"rcp-codex-{new}", f"rcp-claude-{new}"}


def test_failure_keeps_old_recommendation(rig):  # noqa: F811
    s = rig.ready()
    rig.run()

    def boom(*a):
        raise recommend.RecommendError("沒登入")

    rig.e.recommender = boom
    rig.e.recommend(s["session_id"], "claude")
    wait(s)
    assert s["recommend"]["state"] == "failed" and len(s["recipes"]) == 2
    s["recommend"] = {"state": "running"}
    with pytest.raises(CheckFailed):
        rig.e.recommend(s["session_id"], "claude")


def test_prompt_has_no_private_path():
    text = recommend.build_prompt(LIB, {"Exposure2012": 0.3}, {})
    assert "Users" not in text and "ARW" not in text and json.dumps("cyan-film") in text


def pump(rig, s):  # noqa: F811
    """背景工作在等 Engine 執行緒時，由測試代跑。"""
    for _ in range(500):
        rig.run()
        if s["recommend"]["state"] != "running":
            return
        time.sleep(0.01)


def test_first_recommendation_fixes_base_once(rig):  # noqa: F811
    rig.lr.read = lambda tool, **a: {"photos": [{"id": "1"}]}
    got = rig.e.add_selected()
    s = rig.e.sessions[got["added"][0]]
    rig.run()
    assert s["state"] == "ready" and not s["recipes"] and rig.e.add_selected()["added"] == got["added"] and len(rig.lr.photos) == 3
    flags = []

    def ai(source, image, library, base, verified, can_base):
        flags.append(can_base)
        return recommend.check({**answer(), "base": [{"key": "Exposure2012", "value": 0.4}]}, library, verified)[0], [{}]

    rig.e.recommender = ai
    for _ in range(2):
        rig.e.recommend(s["session_id"], "claude")
        pump(rig, s)
        assert s["recommend"]["state"] == "done", s["recommend"]
        rig.run()
    assert flags == [True, False] and rig.e.snapshot(s, "base")["Exposure2012"] == 0.4 and rig.work["Exposure2012"] == 0.4
    assert rig.lr.photos[1][3]["Exposure2012"] == 0 and rig.work["Dehaze"] == 0


def test_too_many_selected(rig):  # noqa: F811
    for n in (0, 11):
        rig.lr.read = lambda tool, n=n, **a: {"photos": [{"id": "1"}] * n}
        with pytest.raises(CheckFailed):
            rig.e.add_selected()


def test_save_use_and_remove_look(rig, tmp_path):  # noqa: F811
    s = rig.ready()
    rig.run()
    p = recommend.check(answer(), LIB, lambda k: True)[0]
    p["candidates"][0]["look"]["deltas"]["Exposure2012"] = 0.5
    rid = rig.e.apply_recommendation(s, "claude", p)
    lid = rig.e.save_look(s["session_id"], rid, " 我的 雪谷 ", {"x": 80, "y": 70, "s": 90})
    look = looks.load_all(tmp_path / "looks")[lid]
    assert look["name"] == "我的 雪谷" and "Exposure2012" not in look["deltas"] and look["suggested"] == {"x": 80, "y": 70, "s": 90}
    with pytest.raises(ValueError):
        rig.e.save_look(s["session_id"], rid, "我的 雪谷", {"x": 80, "y": 70, "s": 90})
    assert rig.e.use_look(s["session_id"], lid) == f"rcp-{lid}"
    with pytest.raises(ValueError):
        rig.e.remove_look("cyan-film")
    rig.e.remove_look(lid)
    assert lid not in rig.e.library and (tmp_path / "looks" / "removed" / f"{lid}.json").exists()


def reference(size=(400, 300), color=(60, 120, 130)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def filt(name, dehaze):
    c = answer(name=name, settings=[{"key": "Contrast2012", "value": dehaze}])["candidates"][0]
    del c["look_id"]
    return recommend.check_match({**c, "limits": "場景不同"}, lambda k: True)[0]


@pytest.mark.parametrize("second, kept", [(30, "二"), (-90, "一")])
def test_reference_keeps_the_closer_version(rig, second, kept):  # noqa: F811
    s = rig.ready()
    rig.run()
    with pytest.raises(CheckFailed):
        rig.e.match_reference(s["session_id"], "claude")
    rig.e.set_reference(s["session_id"], reference(color=(130, 100, 100)))
    calls = []

    def ai(source, image, ref, base, verified, previous=None, result=None):
        calls.append(previous)
        return (filt("二", second) if previous else filt("一", 10)), [{}]

    rig.e.matcher = ai
    rig.e.match_reference(s["session_id"], "claude")
    pump(rig, s)
    assert s["recommend"]["state"] == "done", s["recommend"]
    made = [r for r in s["recipes"] if r["kind"] == "reference"]
    assert [r["name"] for r in made] == [kept] and s["recommend"]["recipe_id"] == made[0]["recipe_id"]
    assert len(calls) == 2 and len(s["recipes"]) == 3  # 原本的 AI 推薦還在


def test_reference_second_round_failure_keeps_first(rig):  # noqa: F811
    s = rig.ready()
    rig.run()
    rig.e.set_reference(s["session_id"], reference())

    def ai(*a):
        if len(a) > 5:
            raise recommend.RecommendError("額度用完")
        return filt("一", 10), [{}]

    rig.e.matcher = ai
    rig.e.match_reference(s["session_id"], "claude")
    pump(rig, s)
    assert s["recommend"]["state"] == "done" and "額度用完" in s["recommend"]["message"]
    assert [r["name"] for r in s["recipes"] if r["kind"] == "reference"] == ["一"]


def test_reference_image_checks():
    im = Image.new("RGB", (600, 500), (0, 0, 0))
    im.paste((90, 140, 150), (50, 60, 550, 440))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    assert recommend.load_reference(buf.getvalue()).size == (500, 380)
    sky = Image.new("RGB", (600, 500), (255, 255, 255))
    sky.paste((60, 80, 70), (0, 200, 600, 500))
    assert recommend.trim_border(sky).size == (600, 500)  # 亮白天空不是邊框
    for bad in (b"not an image", reference((100, 100))):
        with pytest.raises(recommend.RecommendError):
            recommend.load_reference(bad)


def test_match_sends_only_named_images(tmp_path):
    for n in "abc":
        Image.new("RGB", (60, 40), (90, 100, 120)).save(tmp_path / f"{n}.jpg")
    seen = []

    def ask(source, folder, prompt, schema):
        seen.append((sorted(p.name for p in folder.iterdir()), prompt))
        c = answer()["candidates"][0]
        del c["look_id"]
        return {**c, "limits": "無"}, {}

    a, b, c = (tmp_path / f"{n}.jpg" for n in "abc")
    first, _ = recommend.match("claude", a, b, {"Exposure2012": 0}, lambda k: True, ask=ask)
    recommend.match("claude", a, b, {"Exposure2012": 0}, lambda k: True, first, c, ask=ask)
    assert seen[0][0] == ["photo.jpg", "reference.jpg"] and seen[1][0] == ["photo.jpg", "reference.jpg", "result.jpg"]
    assert "第二輪" in seen[1][1] and "Users" not in seen[1][1]


def test_image_flag_never_swallows_stdin_marker(tmp_path, monkeypatch):
    cmds = []
    monkeypatch.setattr(recommend, "find", lambda s: s)
    monkeypatch.setattr(recommend, "run", lambda cmd, **k: cmds.append(cmd) or type("R", (), {"stdout": "", "stderr": "x"}))
    (tmp_path / "photo.jpg").write_bytes(b"")
    with pytest.raises(recommend.RecommendError):
        recommend.ask("codex", tmp_path, "p")
    i = cmds[0].index("--image")
    assert cmds[0][i + 2].startswith("--") and cmds[0][-1] == "-"


@pytest.fixture
def conf(tmp_path, monkeypatch):
    def write(data):
        (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(recommend.config, "ROOT", tmp_path)
    return write


def test_providers_can_be_changed(conf):
    assert set(recommend.providers()) == {"claude", "codex"}
    conf({"providers": {"codex": None, "claude": {"model": "m"}, "mine": {"type": "command", "command": ["python"]}}})
    p = recommend.providers()
    assert set(p) == {"claude", "mine"} and p["claude"]["model"] == "m" and p["claude"]["type"] == "claude" and p["mine"]["label"] == "mine"


@pytest.mark.parametrize("bad", [
    {"X y": {"type": "claude"}}, {"a": {"type": "nope"}}, {"a": {"type": "openai", "model": "m"}}, {"a": {"type": "command", "command": "python x"}},
    {"a": {"type": "openai", "model": "m", "base_url": "http://example.com/v1"}},
])
def test_bad_providers(conf, bad):
    conf({"providers": bad})
    with pytest.raises(ValueError):
        recommend.providers()


def test_openai_compatible_service(conf, tmp_path, monkeypatch):
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"], seen["auth"] = self.path, self.headers["Authorization"]
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if seen["body"]["model"] == "moved":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:9/x")
                self.end_headers()
                return
            text = json.dumps({"choices": [{"message": {"content": "```json\n" + json.dumps(answer()) + "\n```"}}], "usage": {"total_tokens": 5}})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    one = {"type": "openai", "base_url": f"http://127.0.0.1:{srv.server_port}/v1", "model": "m", "api_key_env": "PL_TEST_KEY"}
    conf({"providers": {"mine": one, "moved": {**one, "model": "moved"}}})
    monkeypatch.delenv("PL_TEST_KEY", raising=False)
    assert "PL_TEST_KEY" in recommend.status("mine")["message"]
    monkeypatch.setenv("PL_TEST_KEY", "k")
    assert recommend.status("mine")["ready"]
    Image.new("RGB", (60, 40), (90, 100, 120)).save(tmp_path / "a.jpg")
    p, usage = recommend.recommend("mine", tmp_path / "a.jpg", LIB, {}, lambda k: True)
    assert p["candidates"] and usage == [{"usage": {"total_tokens": 5}}] and seen["path"] == "/v1/chat/completions" and seen["auth"] == "Bearer k"
    kinds = [c["type"] for c in seen["body"]["messages"][0]["content"]]
    assert kinds == ["text", "image_url"] and seen["body"]["response_format"]["type"] == "json_schema"
    with pytest.raises(recommend.RecommendError):  # 不跟著轉址
        recommend.recommend("moved", tmp_path / "a.jpg", LIB, {}, lambda k: True)
    srv.shutdown()


def test_own_program(conf, tmp_path):
    script = tmp_path / "my_ai.py"
    script.write_text("import sys, os, json\nsys.stdin.reconfigure(encoding='utf-8')\nassert '調色師' in sys.stdin.read()\n"
                      "assert sorted(os.listdir()) == ['photo.jpg', 'schema.json']\nprint(" + repr(json.dumps(answer())) + ")", encoding="utf-8")
    conf({"providers": {"mine": {"type": "command", "command": [sys.executable, str(script)]}}})
    Image.new("RGB", (60, 40), (90, 100, 120)).save(tmp_path / "a.jpg")
    assert recommend.recommend("mine", tmp_path / "a.jpg", LIB, {}, lambda k: True)[0]["candidates"]


def test_taste_file(conf, tmp_path):
    assert "保留並突出" in recommend.build_prompt(LIB, {}, {})
    (tmp_path / "taste.md").write_text("只要黑白", encoding="utf-8")
    assert "只要黑白" in recommend.build_prompt(LIB, {}, {})
