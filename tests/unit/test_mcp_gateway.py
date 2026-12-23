import json

import pytest

from photolooks.lr import mcp_gateway as g

OK = r"C:\test\Test.lrcat"
TOOLS = [{"name": n, "inputSchema": {"type": "object"}} for n in ("get_catalog_info", "set_develop_settings")]


class Fake:
    """依序吐出 script 內的結果；例外會被丟出。"""

    def __init__(self, path=OK, script=(), tools=TOOLS):
        self.path, self.script, self.tools = path, list(script), tools
        self.calls, self.connects = [], 0

    def __call__(self, catalogs):
        self.connects += 1
        return self

    def list_tools(self):
        return self.tools

    def call(self, tool, args, timeout):
        self.calls.append(tool)
        if self.script:
            step = self.script.pop(0)
            if isinstance(step, Exception):
                raise step
            if step is not None:
                return step
        return False, json.dumps({"path": self.path})

    def close(self):
        pass


def make(tmp_path, fake):
    return g.McpGateway([OK], transport=fake, signatures=tmp_path / "sig.json")


def test_write_allowed_catalog(tmp_path):
    f = Fake()
    make(tmp_path, f).write("set_develop_settings", photo_id=1, settings={})
    assert f.calls == ["get_catalog_info", "set_develop_settings"]


@pytest.mark.parametrize("path", [r"D:\other\Lightroom Catalog.lrcat", r"C:\test\Test.lrcat.bak", r"C:\test"])
def test_write_other_catalog_never_sent(tmp_path, path):
    f = Fake(path=path)
    with pytest.raises(g.CatalogNotAllowed):
        make(tmp_path, f).write("set_develop_settings", photo_id=1, settings={})
    assert f.calls == ["get_catalog_info"]


@pytest.mark.parametrize("tool", ["undo_last_step", "match_photo_style", "remove_photos_from_catalog", "get_catalog_info"])
def test_unlisted_write_tool(tmp_path, tool):
    f = Fake()
    with pytest.raises(g.ToolNotAllowed):
        make(tmp_path, f).write(tool)
    assert f.calls == []


def test_write_tool_cannot_use_read(tmp_path):
    with pytest.raises(g.ToolNotAllowed):
        make(tmp_path, Fake()).read("set_develop_settings", photo_id=1)


@pytest.mark.parametrize("args", [
    {"photo_id": r"C:\a.ARW"}, {"photo_ids": [1, "2"]}, {"items": [{"photo_id": "x"}]}, {"items": [{}]}, {"photo_id": True},
])
def test_only_numeric_ids(tmp_path, args):
    f = Fake()
    with pytest.raises(g.ToolNotAllowed):
        make(tmp_path, f).write("set_develop_settings", **args)
    assert f.calls == []


def test_read_reconnects_once(tmp_path):
    f = Fake(script=[g.ConnectionLost("x")])
    assert make(tmp_path, f).catalog()["path"] == OK
    assert f.connects == 2


def test_read_gives_up_after_second_loss(tmp_path):
    f = Fake(script=[g.ConnectionLost("x"), g.ConnectionLost("x")])
    with pytest.raises(g.ConnectionLost):
        make(tmp_path, f).catalog()


@pytest.mark.parametrize("error", [g.ConnectionLost("x"), g.CallTimeout("x")])
def test_lost_write_is_not_resent(tmp_path, error):
    f = Fake(script=[None, error])
    with pytest.raises(g.WriteUncertain):
        make(tmp_path, f).write("set_develop_settings", photo_id=1, settings={})
    assert f.calls.count("set_develop_settings") == 1


def test_changed_signature_blocks_write_only(tmp_path):
    make(tmp_path, Fake())
    changed = Fake(tools=[TOOLS[0], {"name": "set_develop_settings", "inputSchema": {"type": "string"}}])
    gw = make(tmp_path, changed)
    assert gw.catalog()["path"] == OK
    with pytest.raises(g.SignatureChanged):
        gw.write("set_develop_settings", photo_id=1, settings={})


def test_plugin_error_is_reported(tmp_path):
    with pytest.raises(g.ToolFailed, match="boom"):
        make(tmp_path, Fake(script=[(True, "boom")])).catalog()


def test_whitelist_file_only_lists_test_catalog():
    assert [p.replace("\\", "/").split("/")[-1] for p in g.load_whitelist()] == ["PhotoLooksTest.lrcat"]
