"""產生 data/environment.json（格式見 PLAN.md 5.9）。不連線、不啟動 Lightroom。"""

import hashlib
import json
import os
import platform
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARAMS_VERSION = "1.0"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_hash(folder):
    """相對路徑＋逐檔雜湊，排序後再雜湊。資料夾不存在時回傳 None。"""
    folder = Path(folder)
    if not folder.is_dir():
        return None
    lines = sorted(
        f"{p.relative_to(folder).as_posix()} {sha256_file(p)}"
        for p in folder.rglob("*")
        if p.is_file()
    )
    return "sha256:" + hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def run(*cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip() or None


def powershell(command):
    return run("powershell", "-NoProfile", "-Command", command)


def environment_id(data):
    key = [
        data["lightroom"]["build"],
        data["mcp"]["server_hash"],
        data["mcp"]["plugin_hash"],
        data["plbridge"],
        data["params_version"],
    ]
    return "env-" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:12]


def collect():
    home = Path.home()
    mcp = home / "lightroom-mcp-main"
    plugin = Path(os.environ["APPDATA"]) / "Adobe/Lightroom/Modules/LightroomMCP.lrplugin"
    exe = Path(r"C:\Program Files\Adobe\Adobe Lightroom Classic\Lightroom.exe")
    product = powershell(f"(Get-Item '{exe}').VersionInfo.ProductVersion") or ""
    version, _, build = product.partition(" (")
    node = run("node", "-v")
    lock = ROOT / "uv.lock"
    package = json.loads((mcp / "server/package.json").read_text(encoding="utf-8"))
    data = {
        "schema": "photolooks.environment",
        "schema_version": "1.0",
        "environment_id": None,
        "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "lightroom": {"version": version or None, "build": build.rstrip(")") or None},
        "mcp": {
            "version": package["version"],
            "git_commit": None,
            "server_hash": tree_hash(mcp / "server/dist"),
            "plugin_hash": tree_hash(plugin),
            "notes": "本機原始碼資料夾沒有 .git，commit 無法得知",
        },
        "plbridge": None,
        "python": platform.python_version(),
        "node": node.lstrip("v") if node else None,
        "uv_lock_hash": "sha256:" + sha256_file(lock) if lock.exists() else None,
        "photolooks_commit": run("git", "rev-parse", "--short", "HEAD"),
        "params_version": PARAMS_VERSION,
        "os": f"{platform.system()} {platform.version()}",
        "gpu_driver": powershell(
            "(Get-CimInstance Win32_VideoController | "
            "Where-Object Name -like '*NVIDIA*').DriverVersion"
        ),
    }
    data["environment_id"] = environment_id(data)
    return data


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    data = collect()
    out = ROOT / "data" / "environment.json"
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, out)
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
