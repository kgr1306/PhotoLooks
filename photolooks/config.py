"""使用者設定 config.json（不進 Git）。沒有這個檔也能執行。範例見 config.example.json。"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path=None):
    path = Path(path or ROOT / "config.json")
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise ValueError(f"config.json 第 {e.lineno} 行格式錯誤：{e.msg}") from None
    if not isinstance(data, dict):
        raise ValueError("config.json 最外層要是 {}")
    return data
