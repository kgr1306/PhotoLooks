import copy

import pytest

from photolooks.copies import CopyRegistry, NeedsUser
from photolooks.fingerprint import edit_fingerprint
from photolooks.lr.gateway import CheckFailed, LrGateway, Photo


class Crash(BaseException):
    pass


class FakeLr:
    """記憶體內的 Lightroom。photos: id -> [uuid, master_id, name, settings]"""

    def __init__(self):
        self.path = "test.lrcat"
        self.photos = {1: ["m1", 1, None, {"Exposure2012": 0}], 2: ["m2", 2, None, {"Exposure2012": 0}]}
        self.next, self.created, self.writes = 10, 0, []
        self.mcp = self

    def catalog(self):
        return self.path

    def identify(self, i):
        u, m, _, _ = self.photos[i]
        return Photo(i, u, m != i, m)

    def copy_ids(self, master):
        return sorted(i for i, p in self.photos.items() if p[1] == master and i != master)

    def copy_name(self, p):
        return self.photos[p.id][2]

    def settings(self, i):
        return self.photos[i][3]

    def add(self, source, name):
        s = self.photos[source]
        self.photos[self.next] = [f"u{self.next}", s[1], name, copy.deepcopy(s[3])]
        self.next += 1
        return self.next - 1

    def create_copy(self, source, name):
        self.created += 1
        self.add(source, name)

    def write(self, tool, photo_id, settings):
        self.writes.append(photo_id)
        self.photos[photo_id][3].update(settings)

    write_settings = LrGateway.write_settings


@pytest.fixture
def lr():
    return FakeLr()


@pytest.fixture
def reg(tmp_path):
    r = CopyRegistry(tmp_path / "t.sqlite")
    yield r
    r.close()


def crash_at(point):
    def check(name):
        if name == point:
            raise Crash
    return check


def test_reuse_same_copy(lr, reg):
    a, b = reg.ensure(lr, "s", "WORK", 1), reg.ensure(lr, "s", "WORK", 1)
    assert a["photo_id"] == b["photo_id"] == 10 and lr.created == 1


@pytest.mark.parametrize("point", ["before", "after"])
def test_crash_never_duplicates(lr, reg, point):
    with pytest.raises(Crash):
        reg.ensure(lr, "s", "WORK", 1, crash_at(point))
    assert reg.ensure(lr, "s", "WORK", 1)["state"] == "active"
    assert lr.created == 1 and len(lr.copy_ids(1)) == 1


def test_lookalike_names_not_claimed(lr, reg):
    lr.add(1, "PL-WORK-0000000000000000")
    with pytest.raises(Crash):
        reg.ensure(lr, "s", "WORK", 1, crash_at("before"))
    fake = lr.add(1, "PL-WORK-1111111111111111")
    assert reg.ensure(lr, "s", "WORK", 1)["photo_id"] not in (10, fake)


def pending(lr, reg):
    with pytest.raises(Crash):
        reg.ensure(lr, "s", "WORK", 1, crash_at("after"))
    return reg.db.execute("select * from copies").fetchone()


def test_two_with_same_name_is_orphan(lr, reg):
    r = pending(lr, reg)
    lr.add(1, r["name"])
    with pytest.raises(NeedsUser):
        reg.ensure(lr, "s", "WORK", 1)
    with pytest.raises(NeedsUser):  # 再試一次也不會偷偷新建
        reg.ensure(lr, "s", "WORK", 1)
    assert lr.created == 1


def test_changed_settings_is_orphan(lr, reg):
    pending(lr, reg)
    lr.photos[10][3]["Exposure2012"] = 1
    with pytest.raises(NeedsUser):
        reg.ensure(lr, "s", "WORK", 1)


def test_name_on_other_master_not_claimed(lr, reg):
    with pytest.raises(Crash):
        reg.ensure(lr, "s", "WORK", 1, crash_at("before"))
    r = reg.db.execute("select * from copies").fetchone()
    other = lr.add(2, r["name"])
    assert reg.ensure(lr, "s", "WORK", 1)["photo_id"] != other


def test_other_catalog_leaves_pending(lr, reg):
    r = pending(lr, reg)
    lr.path = "other.lrcat"
    with pytest.raises(CheckFailed):
        reg.resolve(lr, r["token"])
    assert reg.row(r["token"])["state"] == "creating"


def test_write_and_guards(lr, reg):
    pid = reg.ensure(lr, "s", "WORK", 1)["photo_id"]
    stranger = lr.add(1, "PL-WORK-2222222222222222")
    fp = edit_fingerprint(lr.settings(pid))
    for target in (1, 2, stranger):
        with pytest.raises(CheckFailed):
            lr.write_settings(reg, target, {"Exposure2012": 1}, fp)
    with pytest.raises(CheckFailed):
        lr.write_settings(reg, pid, {"Exposure2012": 1}, fp, roles=("RENDER",))
    assert lr.writes == []
    new = lr.write_settings(reg, pid, {"Exposure2012": 1}, fp)
    with pytest.raises(CheckFailed):  # 用過期的預期值
        lr.write_settings(reg, pid, {"Exposure2012": 2}, fp)
    assert lr.writes == [pid] and new != fp and lr.settings(1)["Exposure2012"] == 0


def test_replaced_photo_same_id_refused(lr, reg):
    pid = reg.ensure(lr, "s", "WORK", 1)["photo_id"]
    lr.photos[pid][0] = "someone-else"
    with pytest.raises(CheckFailed):
        reg.check_target(lr, pid, ("WORK",))


def test_fingerprint_rules():
    f = edit_fingerprint
    assert f({"a": 1, "b": 2.0}) == f({"b": 2, "a": 1.0})
    assert f({"a": None}) != f({}) and f({"a": 0}) != f({}) and f({"未知": 1}) != f({"未知": 2})
    x, y = f({"a": 1, "MaskGroupBasedCorrections": [1]}), f({"a": 1, "MaskGroupBasedCorrections": [2]})
    assert x["global"] == y["global"] and x["masks"] != y["masks"]


def test_temperature_needs_custom_wb(lr, reg):
    pid = reg.ensure(lr, "s", "WORK", 1)["photo_id"]
    fp = edit_fingerprint(lr.settings(pid))
    with pytest.raises(CheckFailed):
        lr.write_settings(reg, pid, {"Temperature": 6000}, fp)
    lr.write_settings(reg, pid, {"WhiteBalance": "Custom", "Temperature": 6000}, fp)


def test_out_of_range_never_sent(lr, reg):
    pid = reg.ensure(lr, "s", "WORK", 1)["photo_id"]
    with pytest.raises(CheckFailed):
        lr.write_settings(reg, pid, {"Exposure2012": 9}, edit_fingerprint(lr.settings(pid)))
    assert lr.writes == []
