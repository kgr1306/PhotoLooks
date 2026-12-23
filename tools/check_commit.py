"""提交前檢查（PLAN.md 14.2）。檢查暫存區內容，任一項不過就中止。"""

import re
import subprocess
import sys

MAX_BYTES = 2 * 1024 * 1024
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".gif", ".bmp", ".heic")
PHOTO_EXT = (".arw", ".dng", ".cr3", ".nef", ".raf", ".xmp", ".lrcat", ".lrcat-wal", ".lrcat-shm")
IMAGE_ALLOWED = ("docs/spec-v2/assets/", "seeds/", "tests/fixtures/synthetic/")
# 規劃文件原樣保存，內含本機路徑
PATH_EXEMPT = ("PLAN.md", "PLAN-v1.0.md", "docs/spec-v2/")

SECRET_PATTERNS = [
    re.compile(p)
    for p in (
        r"AKIA[0-9A-Z]{16}",
        r"sk-ant-[A-Za-z0-9_\-]{10,}",
        r"sk-[A-Za-z0-9]{20,}",
        r"gh[pousr]_[A-Za-z0-9]{20,}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][^'\"\s]{8,}['\"]",
    )
]
USER_PATH = re.compile(r"(?i)([a-z]:[\\/]+users[\\/]+|/c/users/)(?!public\b)[\w.\-]+")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def check(path, blob):
    low = path.lower()
    problems = []
    if low.endswith(PHOTO_EXT):
        problems.append("照片或編目檔")
    if len(blob) > MAX_BYTES:
        problems.append("檔案超過 2 MB")
    if low.endswith(IMAGE_EXT):
        if not path.startswith(IMAGE_ALLOWED):
            problems.append("圖片在允許位置以外")
        return problems
    text = blob.decode("utf-8", errors="ignore")
    if any(p.search(text) for p in SECRET_PATTERNS):
        problems.append("疑似金鑰")
    if not path.startswith(PATH_EXEMPT) and USER_PATH.search(text):
        problems.append("含使用者資料夾絕對路徑")
    return problems


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    names = git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    failed = False
    for path in filter(None, names.decode("utf-8").split("\0")):
        for problem in check(path, git("show", f":{path}")):
            print(f"提交中止：{path}：{problem}")
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
