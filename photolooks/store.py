"""檔案與 SQLite 的讀寫（PLAN.md 13.6）。JSON 先寫暫存檔再改名；請求與快取以資料庫登記為準。"""

import hashlib
import json
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

SCHEMA = """
create table if not exists requests (
    request_id text primary key, session_id text not null, state text not null,
    selection text not null, before text, intent text, result text,
    created_at text not null, updated_at text not null
);
create table if not exists cache (
    cache_key text primary key, file text not null, sha256 text not null, size integer not null, used_at real not null
);
create table if not exists events (
    id integer primary key, kind text not null, request_id text, session_id text, data text not null, at text not null,
    unique (kind, request_id)
);
create table if not exists favorites (look_id text primary key, at text not null);
"""


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path, schema):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != schema or str(data.get("schema_version", "")).split(".")[0] != "1":
        raise ValueError(f"{Path(path).name} 的格式或版本不符")
    return data


class Store:
    def __init__(self, path, cache_dir):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON"):
            self.db.execute(f"pragma {pragma}")
        self.db.executescript(SCHEMA)

    def q(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def close(self):
        self.db.close()

    # 請求
    def add_request(self, selection):
        """同一個 request_id 只登記一次；回傳目前的紀錄。"""
        self.q("insert or ignore into requests (request_id, session_id, state, selection, created_at, updated_at) "
               "values (?, ?, 'submitted', ?, ?, ?)", selection["request_id"], selection["session_id"],
               json.dumps(selection, ensure_ascii=False), now(), now())
        return self.request(selection["request_id"])

    def request(self, request_id):
        rows = self.q("select * from requests where request_id = ?", request_id)
        return rows[0] if rows else None

    def set_request(self, request_id, expect, **values):
        """只在目前狀態符合 expect 時更新，避免取消與執行互相蓋掉。回傳是否更新成功。"""
        values["updated_at"] = now()
        with self.lock:
            cur = self.db.execute(
                f"update requests set {', '.join(f'{k} = ?' for k in values)} where request_id = ? and state = ?",
                (*values.values(), request_id, expect))
            return cur.rowcount == 1

    # 快取
    def put_image(self, key, path):
        data = Path(path).read_bytes()
        name = f"{key}.jpg"
        os.replace(path, self.cache_dir / name)
        self.q("insert or replace into cache values (?, ?, ?, ?, ?)", key, name, hashlib.sha256(data).hexdigest(),
               len(data), time.time())

    def image(self, key):
        """只回傳登記過、雜湊相符的圖；不符就刪掉重做。"""
        rows = self.q("select * from cache where cache_key = ?", key)
        if not rows:
            return None
        path = self.cache_dir / rows[0]["file"]
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != rows[0]["sha256"]:
            self.q("delete from cache where cache_key = ?", key)
            path.unlink(missing_ok=True)
            return None
        self.q("update cache set used_at = ? where cache_key = ?", time.time(), key)
        return path

    def trim(self, keep, limit=5 * 2**30, days=14):
        """清掉太久沒用或超過上限的圖；keep 內的不清。"""
        rows = self.q("select * from cache order by used_at")
        total = sum(r["size"] for r in rows)
        for r in rows:
            if r["cache_key"] in keep or (total <= limit and r["used_at"] > time.time() - days * 86400):
                continue
            (self.cache_dir / r["file"]).unlink(missing_ok=True)
            self.q("delete from cache where cache_key = ?", r["cache_key"])
            total -= r["size"]

    # 偏好與收藏
    def event(self, kind, session_id, data, request_id=None):
        self.q("insert or ignore into events (kind, request_id, session_id, data, at) values (?, ?, ?, ?, ?)",
               kind, request_id, session_id, json.dumps(data, ensure_ascii=False), now())

    def favorites(self):
        return [r["look_id"] for r in self.q("select look_id from favorites order by at")]

    def favorite(self, look_id, on):
        if on:
            self.q("insert or ignore into favorites values (?, ?)", look_id, now())
        else:
            self.q("delete from favorites where look_id = ?", look_id)
