from photolooks import env
from tools.check_commit import check


def test_raw_and_catalog_blocked():
    assert check("a/_X.ARW", b"x")
    assert check("c.lrcat", b"x")


def test_fake_key_blocked():
    fake = "AKIA" + "A" * 16
    assert check("notes.txt", fake.encode())


def test_large_and_stray_image_blocked():
    assert check("big.bin", b"0" * (2 * 1024 * 1024 + 1))
    assert check("shot.jpg", b"x")
    assert not check("docs/spec-v2/assets/a.jpg", b"x")


def test_user_path_blocked_except_plan():
    path = ("C:" + "\\Users\\" + "someone\\x").encode()
    assert check("docs/a.md", path)
    assert not check("PLAN.md", path)


def test_clean_text_passes():
    assert not check("a.py", b"print('hello')")


def test_environment_id_changes_with_build():
    base = {
        "lightroom": {"build": "1"},
        "mcp": {"server_hash": "a", "plugin_hash": "b"},
        "plbridge": None,
        "params_version": "1.0",
    }
    other = dict(base, lightroom={"build": "2"})
    assert env.environment_id(base) != env.environment_id(other)
