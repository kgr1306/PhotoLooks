"""副本登記、建立意圖、認領（PLAN.md 8.9、13.1、13.2）。

建立副本不能重送。所以先記意圖再建立，重啟後用五項條件認領；認不出來就標 orphan，不猜。
"""

import json
import secrets
import sqlite3
from datetime import datetime
from pathlib import Path

from photolooks.fingerprint import edit_fingerprint, identity_fingerprint
from photolooks.lr.gateway import CheckFailed

ROLES = ("WORK", "RENDER")
SCHEMA = """
create table if not exists copies (
    token text primary key,
    session_id text not null,
    role text not null check (role in ('WORK', 'RENDER')),
    state text not null check (state in
        ('creating', 'not_created', 'active', 'idle', 'cleanup_candidate', 'orphan', 'removed')),
    catalog text not null,
    name text not null,
    source_id integer not null, source_uuid text not null,
    master_id integer not null, master_uuid text not null,
    before_ids text not null, source_edit text not null,
    photo_id integer, uuid text, identity text,
    note text, created_at text not null, updated_at text not null
);
create unique index if not exists one_live_copy on copies (session_id, role, source_uuid, catalog)
    where state in ('creating', 'active', 'orphan');
create unique index if not exists one_owner on copies (catalog, uuid) where uuid is not null and state != 'removed';
"""


class NeedsUser(Exception):
    """無法證明哪個副本是本系統建立的，要請使用者決定。"""


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class CopyRegistry:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON"):
            self.db.execute(f"pragma {pragma}")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def row(self, token):
        return self.db.execute("select * from copies where token = ?", (token,)).fetchone()

    def _update(self, token, **values):
        values["updated_at"] = now()
        sets = ", ".join(f"{k} = ?" for k in values)
        self.db.execute(f"update copies set {sets} where token = ?", (*values.values(), token))

    def ensure(self, lr, session_id, role, source_id, checkpoint=lambda name: None):
        """回傳這個 session 的副本；已經有就沿用，上次中斷就先處理。checkpoint 只供中斷測試。"""
        if role not in ROLES:
            raise ValueError(role)
        catalog = lr.catalog()
        source = lr.identify(source_id)
        live = self.db.execute(
            "select * from copies where session_id = ? and role = ? and source_uuid = ? and catalog = ? "
            "and state in ('creating', 'active', 'orphan')", (session_id, role, source.uuid, catalog),
        ).fetchone()
        if live:
            state = self.resolve(lr, live["token"]) if live["state"] == "creating" else live["state"]
            if state == "active":
                self.check_target(lr, self.row(live["token"])["photo_id"], (role,))
                return self.row(live["token"])
            if state == "orphan":
                raise NeedsUser(self.row(live["token"])["note"])
        master = source if source.master_id == source.id else lr.identify(source.master_id)
        token = secrets.token_hex(8)
        name = f"PL-{role}-{token}"
        self.db.execute(
            "insert into copies (token, session_id, role, state, catalog, name, source_id, source_uuid, "
            "master_id, master_uuid, before_ids, source_edit, created_at, updated_at) "
            "values (?, ?, ?, 'creating', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (token, session_id, role, catalog, name, source.id, source.uuid, master.id, master.uuid,
             json.dumps(lr.copy_ids(master.id)), json.dumps(edit_fingerprint(lr.settings(source.id))), now(), now()),
        )
        checkpoint("before")
        lr.create_copy(source.id, name)
        checkpoint("after")
        if self.resolve(lr, token) != "active":
            raise NeedsUser(self.row(token)["note"] or "副本沒有建立成功")
        return self.row(token)

    def resolve(self, lr, token):
        """依 13.2 的五項條件處理一筆 creating，回傳新狀態。"""
        r = self.row(token)
        if r["state"] != "creating":
            return r["state"]
        if lr.catalog() != r["catalog"]:
            raise CheckFailed("目前編目與建立副本時不同，先不處理")
        master = lr.identify(r["master_id"])
        if master.uuid != r["master_uuid"] or master.is_copy:
            self._update(token, state="orphan", note="母片與紀錄不符")
            return "orphan"
        before = set(json.loads(r["before_ids"]))                                   # 條件 1
        new = [lr.identify(i) for i in lr.copy_ids(master.id) if i not in before]
        named = [p for p in new if p.master_id == master.id and lr.copy_name(p) == r["name"]]  # 條件 2、3
        if not named:
            self._update(token, state="not_created", note="沒有找到這次建立的副本")
            return "not_created"
        expected = json.loads(r["source_edit"])
        same = [p for p in named if edit_fingerprint(lr.settings(p.id)) == expected]  # 條件 4
        if len(named) != 1 or len(same) != 1:                                        # 條件 5
            ids = [p.id for p in named]
            self._update(token, state="orphan", note=f"找到 {ids}，設定相同的有 {len(same)} 個，無法認領")
            return "orphan"
        p = same[0]
        identity = identity_fingerprint(r["catalog"], r["source_uuid"], p.uuid, master.uuid, r["role"])
        self._update(token, state="active", photo_id=p.id, uuid=p.uuid, identity=identity, note=None)
        return "active"

    def check_target(self, lr, photo_id, roles):
        """13.1 第 1–4 項：編目、uuid、副本與母片、登記與角色。"""
        catalog = lr.catalog()
        r = self.db.execute(
            "select * from copies where catalog = ? and photo_id = ? and state = 'active'", (catalog, photo_id)
        ).fetchone()
        if not r:
            raise CheckFailed(f"照片 {photo_id} 不是登記過的副本")
        if r["role"] not in roles:
            raise CheckFailed(f"角色 {r['role']} 不允許這個動作")
        p = lr.identify(photo_id)
        if not p.is_copy or p.id in (r["source_id"], r["master_id"]):
            raise CheckFailed("目標是原圖或來源，不可寫入")
        if p.uuid != r["uuid"] or p.master_id != r["master_id"]:
            raise CheckFailed("uuid 或母片與登記不符")
        if identity_fingerprint(catalog, r["source_uuid"], p.uuid, r["master_uuid"], r["role"]) != r["identity"]:
            raise CheckFailed("身分指紋不符")
        return r
