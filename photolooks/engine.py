"""唯一操作 Lightroom 的背景執行緒：準備、渲染、寫回、復原（PLAN.md 8.2–8.6、13 章）。

介面執行緒只改記憶體狀態與登記請求；所有 Lightroom 動作都在 Engine 的執行緒依優先序執行。
"""

import hashlib
import io
import json
import secrets
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from PIL import Image

from photolooks import looks as look_lib
from photolooks import params, quick, recommend
from photolooks.commit import changed_keys, classify, differences
from photolooks.compile import ALGORITHM_VERSION, full_ab, multipliers
from photolooks.copies import CopyRegistry, NeedsUser
from photolooks.fingerprint import digest, edit_fingerprint, render_fingerprint
from photolooks.lr.gateway import CheckFailed
from photolooks.lr.mcp_gateway import CallTimeout, ConnectionLost, GatewayError, WriteUncertain
from photolooks.metrics import ciede2000, lab
from photolooks.store import now, read_json, write_json

EDGE = 1600
STEPS = (0, 0.5, 1, 1.5)
MODES = ("economy", "balanced", "full")
OUTPUT = {"format": "jpeg", "quality": 90, "edge": EDGE}
BASE_KEYS = {"Exposure2012", "Highlights2012", "Shadows2012", "Whites2012", "Blacks2012", "Temperature", "Tint",
             "IncrementalTemperature", "IncrementalTint"}
MESSAGES = {
    "LR": "連不上 Lightroom。請確認它開著，並點一下它的視窗。",
    "CATALOG": "Lightroom 開的不是這張照片所在的編目，先暫停。切回去後會自動繼續。",
}


def node_key(a, b):
    return f"{a:.4f},{b:.4f}"


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


class Engine:
    def __init__(self, root, connect, store, library, verified, copies_db, recommender=None, matcher=None):
        """connect() 回傳 LrGateway；verified(key) 查能力檔。"""
        self.root, self.connect, self.store = Path(root), connect, store
        self.library, self.verified, self.copies_db = library, verified, copies_db
        self.recommender, self.matcher = recommender, matcher
        self.cv = threading.Condition(threading.RLock())
        self.sessions, self.listeners = {}, []
        self.lr = self.registry = None
        self.lr_state = {"ok": False, "message": "正在連線到 Lightroom…"}
        self.stopping = False
        self.tasks = []  # 介面要求的一次性工作：(函式, 參數)
        self.retry_at = 0
        for path in sorted((self.root / "sessions").glob("*/session.json")):
            try:
                s = read_json(path, "photolooks.session")
                s.setdefault("focus", None)
                s["exact"] = None
                if (s.get("recommend") or {}).get("state") == "running":
                    s["recommend"] = {**s["recommend"], "state": "failed", "message": "上次推薦途中服務關閉了，請再按一次"}
                for r in s["recipes"]:  # 舊資料：先前的推薦都由 Claude 產生
                    r.setdefault("source", "claude" if r["rank"] else None)
                    r.setdefault("kind", "ai" if r["source"] else None)
                self.sessions[s["session_id"]] = s
            except (ValueError, KeyError):
                continue

    # ---- 共用 ----

    def folder(self, s):
        return self.root / "sessions" / s["session_id"]

    def save(self, s):
        with self.cv:  # 推薦與渲染在不同執行緒，不能同時寫同一個檔
            s["updated_at"] = now()
            keep = {k: v for k, v in s.items() if k not in ("focus", "exact")}
            write_json(self.folder(s) / "session.json", keep)

    def notify(self, s=None):
        for f in list(self.listeners):
            f(s["session_id"] if s else None)

    def snapshot(self, s, name):
        return json.loads((self.folder(s) / "snapshots" / f"{name}.json").read_text(encoding="utf-8"))

    def keep_snapshot(self, s, name, settings):
        write_json(self.folder(s) / "snapshots" / f"{name}.json", settings)

    def recipe(self, s, recipe_id):
        for r in s["recipes"]:
            if r["recipe_id"] == recipe_id:
                return r
        raise KeyError(recipe_id)

    # ---- 準備與匯入（在 Engine 執行緒或命令列呼叫） ----

    def prepare(self, photo_id):
        """建立或沿用這張照片的工作階段。同一張照片重跑不會多出副本。"""
        lr, catalog = self.lr, self.lr.catalog()
        source = lr.identify(photo_id)
        if self.registry.db.execute("select 1 from copies where catalog = ? and uuid = ?", (catalog, source.uuid)).fetchone():
            raise CheckFailed("選到的是 PhotoLooks 自己的工作副本，請改選原本的照片")
        for s in self.sessions.values():
            if s["source"]["uuid"] == source.uuid and s["catalog"] == catalog and s["state"] != "closed":
                return s
        info = lr.describe(photo_id)
        owner = f"src-{source.uuid}"
        work = self.registry.ensure(lr, owner, "WORK", photo_id)
        sid = f"pl-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        settings = lr.settings(work["photo_id"])
        original = lr.settings(photo_id)
        if edit_fingerprint(settings) != edit_fingerprint(original):
            raise NeedsUser("這張照片的工作副本已有修改過的內容，先不覆蓋")
        s = {
            "schema": "photolooks.session", "schema_version": "1.0", "session_id": sid, "created_at": now(),
            "state": "awaiting_proposal", "message": None, "epoch": 0, "catalog": catalog, "owner": owner,
            "source": {"photo_id": photo_id, "uuid": source.uuid, "hash": file_hash(info["path"]), **info},
            "work": {"photo_id": work["photo_id"], "uuid": work["uuid"], "name": work["name"]}, "render": None,
            "baseline_version": 0, "scene": {"tags": [], "note": ""}, "excluded": [], "render_mode": "balanced",
            "base_fixed": False, "recipes": [], "images": {}, "nodes": {}, "focus": None, "exact": None, "last_request": None,
        }
        self.keep_snapshot(s, "source", original)
        self.keep_snapshot(s, "work", settings)
        key = digest(["source", render_fingerprint(settings, s["source"]["hash"], info["build"], OUTPUT)])[7:]
        self.store.put_image(key, self._export(work["photo_id"]))
        s["images"]["source"] = key
        with self.cv:
            self.sessions[sid] = s
        self.save(s)
        return s

    def ingest(self, s, proposal):
        """匯入推薦：寫 Base 到 WORK、建立 RENDER、算出各風格的 Target。"""
        lr, work = self.lr, s["work"]["photo_id"]
        bad = set(proposal.get("base", {})) - BASE_KEYS
        if bad:
            raise ValueError(f"Base 不允許這些項目：{sorted(bad)}")
        if len(proposal["candidates"]) > 4:
            raise ValueError("候選最多 4 個")
        current = lr.settings(work)
        if edit_fingerprint(current) != edit_fingerprint(self.snapshot(s, "work")):
            raise CheckFailed("工作副本被改過，先不寫入 Base")
        put = {k: v for k, v in proposal.get("base", {}).items() if self.verified(k)}
        if current.get("WhiteBalance") != "Custom":  # P0-12：帶原值切成自訂，畫面不變
            keys = ("Temperature", "Tint") if "Temperature" in current else ("IncrementalTemperature", "IncrementalTint")
            put = {"WhiteBalance": "Custom", **{k: current[k] for k in keys}, **put}
        if put:
            lr.write_settings(self.registry, work, put, edit_fingerprint(current), roles=("WORK",))
        base = lr.settings(work)
        render = self.registry.ensure(lr, s["owner"], "RENDER", work)
        with self.cv:
            s["baseline_version"] += 1
            s["scene"], s["excluded"] = proposal.get("scene", s["scene"]), proposal.get("excluded", [])
            s["render"] = {"photo_id": render["photo_id"], "uuid": render["uuid"]}
            s["recipes"], s["nodes"] = [], {}
            self.keep_snapshot(s, "base", base)
            self.keep_snapshot(s, "work", base)
            for i, c in enumerate(proposal["candidates"]):
                self._add_recipe(s, base, c["look_id"], c, rank=i + 1, source=proposal.get("source", "claude"))
            s["base_fixed"] = bool(proposal["candidates"])
            s["images"].pop("base", None)
            if s["baseline_version"] == 1 and not proposal.get("base"):  # 只把白平衡切成自訂，畫面不變（P0-12），不必重算
                s["images"]["base"] = s["images"]["source"]
            s["state"], s["message"] = "ready", None
        self.save(s)
        write_json(self.folder(s) / "proposal.json", proposal)

    def add_selected(self):
        """把 Lightroom 目前選取的照片加進來；還沒有推薦，Base 就是照片原本的樣子。"""
        ids = [int(p["id"]) for p in self.lr.mcp.read("get_selected_photos", limit=11).get("photos", [])]
        if not 1 <= len(ids) <= 10:
            raise CheckFailed("請先在 Lightroom 選 1–10 張照片" + ("（現在選太多了，或沒有選取）" if ids else ""))
        added, problems = [], []
        for i in ids:
            try:
                s = self.prepare(i)
                if s["state"] == "awaiting_proposal":
                    self.ingest(s, {"candidates": []})
                    s["opened_at"] = time.time()  # 剛加入的先算
                added.append(s["session_id"])
            except (CheckFailed, NeedsUser) as e:
                problems.append(str(e))
        if not added:
            raise CheckFailed("；".join(dict.fromkeys(problems)))
        self.notify()
        return {"added": added, "problems": list(dict.fromkeys(problems))}

    def _add_recipe(self, s, base, look_id, custom, rank=None, source=None, kind="ai"):
        look = custom.get("look") or self.library[look_id]
        spec = look_lib.merge(look, custom.get("custom"))
        target, warnings = look_lib.build_target(base, spec, self.verified)
        content = digest([target, ALGORITHM_VERSION, sorted(params.P)])
        r = {
            "recipe_id": "-".join(filter(None, ("rcp", "ref" if kind == "reference" else None, source, look_id))),
            "source": source, "kind": kind if source else None, "recipe_version": s["baseline_version"], "look_id": look_id,
            "look_version": look["version"], "name": look["name"], "status": look["status"], "effect": custom.get("effect") or look["effect"],
            "fits": look["fits"], "avoid": look["avoid"], "limits": custom.get("limits", ""),
            "reason": custom.get("reason", ""), "why": custom.get("why", []), "rank": rank, "primary": rank == 1, "customized": bool(custom.get("custom")),
            "spec": spec, "target": target, "compiled": content, "suggested": custom.get("suggested") or look["suggested"], "warnings": warnings,
        }
        s["recipes"] = [x for x in s["recipes"] if x["recipe_id"] != r["recipe_id"]] + [r]
        s["nodes"][r["recipe_id"]] = {}
        return r

    # ---- 介面呼叫 ----

    def focus(self, sid, recipe_id, x, y, s_, exact=False):
        with self.cv:
            s = self.sessions[sid]
            self.recipe(s, recipe_id)
            s["focus"] = {"recipe_id": recipe_id, "x": x, "y": y, "s": s_, "at": time.time()}
            if exact:  # 只留最新一個要求
                s["exact"] = dict(s["focus"])
            self.cv.notify_all()

    def set_mode(self, sid, mode):
        if mode not in MODES:
            raise ValueError(mode)
        with self.cv:
            s = self.sessions[sid]
            s["render_mode"] = mode
            self.save(s)
            self.cv.notify_all()

    def use_look(self, sid, look_id):
        """不用 AI，直接把風格原始配方套到這張照片。"""
        with self.cv:
            s = self.sessions[sid]
            if s["state"] != "ready":
                raise CheckFailed("照片還沒準備好")
            for r in s["recipes"]:
                if r["look_id"] == look_id and not r.get("source"):
                    return r["recipe_id"]
            r = self._add_recipe(s, self.snapshot(s, "base"), look_id, {"reason": "直接套用風格原始配方，沒有為這張照片調整"})
            self.save(s)
            self.cv.notify_all()
        self.notify(s)
        return r["recipe_id"]

    def recommend(self, sid, source):
        """在背景請 AI 為這張照片設計濾鏡。只換掉同一來源的推薦，所以不同來源可以並排比較。"""
        self._start(sid, source, "ai", self._recommend)

    def match_reference(self, sid, source):
        """在背景請 AI 照參考圖設計濾鏡，成品出來後再比對修正一輪。"""
        if "reference" not in self.sessions[sid]["images"]:
            raise CheckFailed("請先加入參考圖")
        self._start(sid, source, "reference", self._match)

    def _start(self, sid, source, kind, job):
        with self.cv:
            s = self.sessions[sid]
            if s["state"] != "ready" or "base" not in s["images"]:
                raise CheckFailed("照片還沒準備好，請等第一張預覽出來")
            if (s.get("recommend") or {}).get("state") == "running":
                raise CheckFailed("推薦還在進行中")
            s["recommend"] = {"source": source, "kind": kind, "state": "running", "message": None}
            version, base, image = s["baseline_version"], self.snapshot(s, "base"), self.store.image(s["images"]["base"])
        self.notify(s)

        def work():
            done = {"source": source, "kind": kind, "state": "done", "message": None}
            try:
                done.update(job(s, source, version, base, image) or {})
            except Exception as e:
                done.update(state="failed", message=str(e)[:300])
            with self.cv:
                s["recommend"] = done
                self.save(s)
                self.cv.notify_all()
            self.notify(s)

        threading.Thread(target=work, daemon=True).start()

    def quick_picks(self, sid):
        """不用 AI，馬上從濾鏡庫挑幾個。底圖第一次算好時會自動做一次。"""
        with self.cv:
            s = self.sessions[sid]
            if s["state"] != "ready" or "base" not in s["images"]:
                raise CheckFailed("照片還沒準備好，請等第一張預覽出來")
            image, version, library = self.store.image(s["images"]["base"]), s["baseline_version"], dict(self.library)
        liked = {}
        for row in self.store.q("select data from events where kind = 'chosen'"):
            look = json.loads(row["data"]).get("look_id")
            liked[look] = liked.get(look, 0) + 1
        found = quick.pick(image, library, liked) if image else []
        with self.cv:
            self._same_base(s, version)
            s["quick_for"] = version
            want = [f"rcp-quick-{look}" for look, _ in found]
            for r in [r for r in s["recipes"] if r["kind"] == "quick" and r["recipe_id"] not in want]:
                s["recipes"].remove(r)
                s["nodes"].pop(r["recipe_id"], None)
            base, have = self.snapshot(s, "base"), {r["recipe_id"]: r for r in s["recipes"]}
            for i, (look, reason) in enumerate(found):  # 已經挑過的保留，預覽不必重算
                r = have.get(f"rcp-quick-{look}") or self._add_recipe(s, base, look, {}, source="quick", kind="quick")
                r["order"], r["reason"] = i, reason
            self.save(s)
            self.cv.notify_all()
        self.notify(s)

    def _untouched(self, s):
        """還沒有任何真正的推薦，也沒有套用過：這時才可以改基礎曝光。"""
        return all(r["kind"] == "quick" for r in s["recipes"]) and edit_fingerprint(self.snapshot(s, "work")) == edit_fingerprint(self.snapshot(s, "base"))

    def _same_base(self, s, version):
        if s["baseline_version"] != version:
            raise CheckFailed("底圖在推薦途中更新了，請再按一次")

    def _recommend(self, s, source, version, base, image):
        can_base = not s.get("base_fixed", True) and self._untouched(s)
        proposal, usage = self.recommender(source, image, dict(self.library), base, self.verified, can_base)
        change = recommend.raise_base(base, proposal.pop("base_change", {})) if can_base else {}
        with self.cv:
            self._same_base(s, version)
            if change and not self._untouched(s):  # AI 想的時候使用者已經套用了
                change = {}
        if change:  # 第一次推薦順便修基礎曝光；寫入由 Engine 執行緒做
            self.call("ingest", s, {"base": change, "candidates": []})
        with self.cv:
            self._same_base(s, version + bool(change))
            s["base_fixed"] = True
            return {"recipe_id": self.apply_recommendation(s, source, proposal, usage)}

    def apply_recommendation(self, s, source, proposal, usage=None):
        with self.cv:
            self._drop_recipes(s, source, "ai")
            base = self.snapshot(s, "base")
            made = [self._add_recipe(s, base, c["look_id"], c, rank=i + 1, source=source) for i, c in enumerate(proposal["candidates"])]
            if proposal.get("scene_note"):
                s["scene"] = {**s["scene"], "note": proposal["scene_note"]}
            self._keep_answer(s, source, {"proposal": proposal, "usage": usage})
            self.save(s)
            self.cv.notify_all()
        self.store.event("recommend", s["session_id"], {"source": source, "usage": usage})
        return made[0]["recipe_id"]

    def _drop_recipes(self, s, source, kind):
        for r in [r for r in s["recipes"] if r.get("source") == source and r["kind"] == kind]:
            s["recipes"].remove(r)
            s["nodes"].pop(r["recipe_id"], None)

    def _keep_answer(self, s, name, data):
        write_json(self.folder(s) / "proposals" / f"{name}-{datetime.now():%Y%m%d-%H%M%S-%f}.json", data)

    def _match(self, s, source, version, base, image):
        reference = self.store.image(s["images"]["reference"])
        goal = recommend.measure(reference)

        def put(c):
            with self.cv:
                self._same_base(s, version)
                self._drop_recipes(s, source, "reference")
                r = self._add_recipe(s, base, c["look_id"], c, source=source, kind="reference")
                self.save(s)
                self.cv.notify_all()
            return r

        def rendered(r):
            """等這一版的成品算好。"""
            key = node_key(*multipliers(*(r["suggested"][k] for k in "xys"))[:2])
            end = time.time() + 180
            with self.cv:
                while time.time() < end and not self.stopping:
                    self._same_base(s, version)
                    node = s["nodes"].get(r["recipe_id"], {}).get(key)
                    if node and node.get("img"):
                        return self.store.image(node["img"])
                    if node or s["state"] != "ready":
                        break
                    self.cv.wait(1)
            raise CheckFailed("成品沒有算出來")

        first, usage = self.matcher(source, image, reference, base, self.verified)
        r = put(first)
        with self.cv:
            s["recommend"] = {**s["recommend"], "recipe_id": r["recipe_id"], "stage": "第一版已出來，AI 正在拿成品和參考圖比對"}
        self.notify(s)
        note = None
        log = {"first": first, "usage": usage}
        try:
            shot = rendered(r)
            before = recommend.distance(recommend.measure(shot), goal)
            second, more = self.matcher(source, image, reference, base, self.verified, first, shot)
            log |= {"second": second, "usage": usage + more, "distance_first": before}
            if second["look_id"] != first["look_id"]:
                r = put(second)
                after = recommend.distance(recommend.measure(rendered(r)), goal)
                log["distance_second"] = after
                if after > before * 1.05:  # 修正後反而離更遠，退回第一版
                    r, note = put(first), "修正後反而更不像，所以保留第一版"
        except Exception as e:
            r, note = put(first), f"比對修正沒有完成，先保留第一版（{str(e)[:120]}）"
        self._keep_answer(s, f"ref-{source}", log)
        self.store.event("reference", s["session_id"], {"source": source, "usage": log["usage"]})
        return {"recipe_id": r["recipe_id"], "message": note}

    def set_reference(self, sid, data):
        s, im = self.sessions[sid], recommend.load_reference(data)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
        key = hashlib.sha256(buf.getvalue()).hexdigest()
        tmp = self.store.cache_dir / f"{key}.{secrets.token_hex(4)}.tmp"
        tmp.write_bytes(buf.getvalue())
        self.store.put_image(key, tmp)
        with self.cv:
            if (s.get("recommend") or {}).get("state") == "running":
                raise CheckFailed("AI 還在處理，等它做完再換參考圖")
            s["images"]["reference"] = key
            self.save(s)
        self.notify(s)
        return key

    # ---- 濾鏡庫 ----

    def save_look(self, sid, recipe_id, name, xys):
        """把這張照片上的濾鏡存進濾鏡庫，之後任何照片都能用。曝光只跟這張有關，不存。"""
        name = " ".join(str(name).split())
        if not 1 <= len(name) <= 20:
            raise ValueError("名稱要 1–20 個字")
        with self.cv:
            s = self.sessions[sid]
            r = self.recipe(s, recipe_id)
            if any(v["name"] == name for v in self.library.values()):
                raise ValueError(f"濾鏡庫已經有「{name}」，請換個名稱")
            if max(multipliers(*(xys[k] for k in "xys"))) == 0:
                raise ValueError("目前濃度是 0，等於沒有效果")
            spec = {**r["spec"], "deltas": {k: v for k, v in r["spec"]["deltas"].items() if k != "Exposure2012"}}
            look = {
                "schema": "photolooks.look", "schema_version": "1.0", "look_id": f"my-{digest([spec, name])[7:17]}", "version": 1,
                "name": name, "status": "saved", "source": f"{r['kind'] or 'library'}:{r['source'] or ''}", "created_at": now(),
                "effect": r["effect"], "fits": r.get("fits", ""), "avoid": r.get("avoid", ""), "known_failure": "",
                **spec, "suggested": {k: xys[k] for k in "xys"},
            }
            write_json(self.root / "looks" / f"{look['look_id']}.json", look)
            self.library[look["look_id"]] = look
            r["look_id"], r["name"], r["saved"], r["status"] = look["look_id"], name, True, "saved"
            self.save(s)
        self.notify()
        return look["look_id"]

    def remove_look(self, look_id):
        """只能移出使用者自己存的；檔案移到 looks/removed/，不刪除。"""
        with self.cv:
            if self.library[look_id]["status"] != "saved":
                raise ValueError("內建的濾鏡不能移出")
            path = self.root / "looks" / f"{look_id}.json"
            (path.parent / "removed").mkdir(exist_ok=True)
            path.replace(path.parent / "removed" / path.name)
            del self.library[look_id]
            for s in self.sessions.values():
                for r in s["recipes"]:
                    if r["look_id"] == look_id:
                        r["saved"], r["status"] = False, "new"
        self.store.favorite(look_id, False)
        self.notify()

    def confirm(self, sid, request_id, recipe_id, x, y, s_):
        with self.cv:
            s = self.sessions[sid]
            old = self.store.request(request_id)
            if old:
                return old["state"]
            r = self.recipe(s, recipe_id)
            busy = self.store.q("select 1 from requests where session_id = ? and state in ('submitted', 'applying')", sid)
            if s["state"] != "ready" or busy:
                raise CheckFailed("上一次套用還沒結束")
            t = datetime.now().astimezone()
            selection = {
                "schema": "photolooks.selection", "schema_version": "1.0", "session_id": sid, "request_id": request_id,
                "catalog_path": s["catalog"], "source_uuid": s["source"]["uuid"], "target_photo_id": str(s["work"]["photo_id"]),
                "target_uuid": s["work"]["uuid"], "baseline_version": s["baseline_version"], "recipe_id": recipe_id,
                "recipe_version": r["recipe_version"], "look_id": r["look_id"],
                "expected_before_edit_fingerprint": edit_fingerprint(self.snapshot(s, "work")),
                "xys": {"x": x, "y": y, "s": s_}, "source": r.get("source"), "suggested": r["suggested"], "mode": "auto_bridge",
                "confirmed_at": t.isoformat(timespec="seconds"),
                "expires_at": (t + timedelta(minutes=10)).isoformat(timespec="seconds"),
            }
            write_json(self.folder(s) / "requests" / request_id / "selection.json", selection)
            row = self.store.add_request(selection)
            s["last_request"], s["exact"], s["epoch"] = request_id, None, s["epoch"] + 1
            self.save(s)
            self.cv.notify_all()
        self.notify(s)
        return row["state"]

    def cancel(self, sid, request_id):
        ok = self.store.set_request(request_id, "submitted", state="cancelled")
        s = self.sessions[sid]
        if ok:
            self.store.event("cancelled", sid, {}, request_id)
        self.notify(s)
        return ok

    def call(self, name, *args, timeout=120):
        """從別的執行緒要求 Engine 執行緒做一件事，並等結果。"""
        box, done = {}, threading.Event()
        with self.cv:
            self.tasks.append((name, args, box, done))
            self.cv.notify_all()
        if not done.wait(timeout):
            raise TimeoutError("Lightroom 太久沒有回應")
        if "error" in box:
            raise box["error"]
        return box["value"]

    # ---- 背景執行緒 ----

    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def stop(self):
        with self.cv:
            self.stopping = True
            self.cv.notify_all()
        self.thread.join(60)

    def _set_lr(self, ok, message=None):
        state = {"ok": ok, "message": message}
        if state != self.lr_state:
            self.lr_state = state
            self.notify()

    def _connect(self):
        self.registry = self.registry or CopyRegistry(self.copies_db)
        self.lr = self.connect()
        self.lr.catalog()
        self._set_lr(True)
        self.recover()

    def run(self):
        while not self.stopping:
            try:
                if not self.lr:
                    if time.time() < self.retry_at:
                        self._idle(0.5)
                        continue
                    self._connect()
                if not self.step():
                    self._idle(1)
            except (ConnectionLost, CallTimeout, GatewayError) as e:
                self._drop(e)
        if self.lr:
            self.lr.mcp.close()
        if self.registry:
            self.registry.close()

    def _idle(self, seconds):
        with self.cv:
            if not self.stopping and not self.tasks:
                self.cv.wait(seconds)
            waiting = [t for t in self.tasks] if not self.lr else []
            if waiting:
                self.tasks.clear()
        for _, _, box, done in waiting:
            box["error"] = GatewayError(self.lr_state["message"] or MESSAGES["LR"])
            done.set()

    def _drop(self, error):
        if self.lr:
            try:
                self.lr.mcp.close()
            except Exception:
                pass
        self.lr = None
        self.retry_at = time.time() + 5
        self.last_error = repr(error)
        self._set_lr(False, MESSAGES["LR"])

    def step(self):
        """做一件最優先的事；沒事做回傳 False。"""
        if self.tasks:
            with self.cv:
                name, args, box, done = self.tasks.pop(0)
            try:
                box["value"] = getattr(self, name)(*args)
            except Exception as e:
                box["error"] = e
            done.set()
            return True
        rows = self.store.q("select * from requests where state = 'submitted' order by created_at limit 1")
        if rows:
            self.do_commit(rows[0])
            return True
        for s in list(self.sessions.values()):
            if s["state"] == "ready" and "base" in s["images"] and s.get("quick_for") != s["baseline_version"]:
                try:
                    self.quick_picks(s["session_id"])
                except Exception as e:  # 挑不出來不影響其他功能，也不要一直重試
                    s["quick_for"], self.last_error = s["baseline_version"], repr(e)
                return True
        catalog = None
        order = sorted(self.sessions.values(), key=lambda s: -max((s["focus"] or {}).get("at", 0), s.get("opened_at", 0)))
        for s in order:
            job = self.next_job(s)
            if not job:
                continue
            catalog = catalog or self.lr.catalog()
            if catalog != s["catalog"]:
                self._set_lr(False, MESSAGES["CATALOG"])
                continue
            self._set_lr(True)
            self.render_job(s, job)
            return True
        return False

    # ---- 渲染 ----

    def plan_nodes(self, s):
        """依優先序列出要有的取樣點：(配方或 None, a, b)。"""
        with self.cv:
            recipes = sorted(s["recipes"], key=lambda r: (r["rank"] or 50 + r.get("order", 49), r.get("source") != "claude"))
            f, mode = s["focus"], s["render_mode"]
        out = [(None, 0, 0)]
        sug = lambda r: multipliers(*(r["suggested"][k] for k in "xys"))[:2]  # noqa: E731
        current = next((r for r in recipes if f and r["recipe_id"] == f["recipe_id"]), recipes[0] if recipes else None)
        if current:
            out.append((current, *sug(current)))
            coarse = [(current, 1, 1), (current, 1, 0), (current, 0, 1)]  # 有這三張，整個方盤就能大致準確
            if f and any(f[k] != current["suggested"][k] for k in "xys"):
                out += coarse  # 使用者已經在拖了，先顧手上這個
        out += [(r, *sug(r)) for r in recipes if r is not current]
        if current:
            out += coarse
            if f and mode != "economy":
                a, b, _ = multipliers(f["x"], f["y"], f["s"])
                out += [(current, i, j) for i in self.corners(a) for j in self.corners(b)]
            if mode != "economy":
                grid = [(i, j) for i in STEPS for j in STEPS]
                grid.sort(key=lambda p: abs(p[0] - p[1]))  # 先對角線，S 滑桿最常走到
                out += [(current, i, j) for i, j in grid]
        if mode == "full":
            out += [(r, i, j) for r in recipes if r["kind"] != "quick" for i in STEPS for j in STEPS]
        return out

    @staticmethod
    def corners(v):
        low = max(x for x in STEPS if x <= v + 1e-9)
        return (low,) if abs(low - v) < 1e-9 else (low, min(x for x in STEPS if x > v))

    def next_job(self, s):
        if s["state"] != "ready":
            return None
        for i, (r, a, b) in enumerate(self.plan_nodes(s)):
            if a == b == 0:
                if "base" not in s["images"]:
                    return ("node", None, 0, 0)
                continue
            if node_key(a, b) not in s["nodes"].get(r["recipe_id"], {node_key(a, b): None}):
                # 建議值與目前格子先做，再輪到精確預覽
                if s["exact"] and i > len(s["recipes"]) + 10:
                    break
                return ("node", r, a, b)
        if s["exact"]:
            return ("exact",)
        return None

    def cache_key(self, s, r, a, b):
        base = render_fingerprint(self.snapshot(s, "base"), s["source"]["hash"], s["source"]["build"], OUTPUT)
        return digest([base, r["compiled"] if r else "base", f"{a:.4f}", f"{b:.4f}", OUTPUT])[7:]

    def render_job(self, s, job):
        with self.cv:
            if job[0] == "exact":
                want, s["exact"] = s["exact"], None
                if not want:
                    return
                r = next((x for x in s["recipes"] if x["recipe_id"] == want["recipe_id"]), None)
                if not r:
                    return
                a, b, _ = multipliers(want["x"], want["y"], want["s"])
            else:
                _, r, a, b = job
            version = s["baseline_version"]
        if a == b == 0:
            r = None
        key = self.cache_key(s, r, a, b)
        try:
            if not self.store.image(key):
                self._render(s, r, a, b, key)
            state = {"status": "ready", "img": key}
        except (CheckFailed, NeedsUser) as e:
            with self.cv:
                s["state"], s["message"] = "blocked", f"預覽停住了：{e}"
            self.save(s)
            return self.notify(s)
        except (ConnectionLost, CallTimeout, WriteUncertain):
            raise
        except GatewayError as e:
            state = {"status": "failed", "message": str(e)[:200]}
        with self.cv:
            if s["baseline_version"] != version or (r and r["recipe_id"] not in s["nodes"]):
                return  # 算圖途中底圖更新了，或這個風格被新的推薦換掉
            if r is None:
                if state["status"] == "ready":
                    s["images"]["base"] = key
                else:
                    s["state"], s["message"] = "blocked", state["message"]
            else:
                s["nodes"][r["recipe_id"]][node_key(a, b)] = state
                self._check_strength(s, r)
        self.save(s)
        self.notify(s)

    def _render(self, s, r, a, b, key):
        lr, pid = self.lr, s["render"]["photo_id"]
        base = self.snapshot(s, "base")
        values, _ = full_ab(base, r["target"] if r else {}, a, b)
        current = lr.settings(pid)
        # 受管理的鍵每次都整組覆寫；其他鍵與蒙版必須和 Base 相同，否則畫面不可信
        stray = [k for k in changed_keys(base, current) if not params.writable(k)]
        if stray:
            raise CheckFailed("預覽用副本被改過（" + "、".join(stray[:3]) + "）")
        lr.write_settings(self.registry, pid, values, edit_fingerprint(current), roles=("RENDER",))
        self.store.put_image(key, self._export(pid))

    def _export(self, pid):
        path = self.lr.export(pid, EDGE)
        kept = path.parent.parent / f"{path.parent.name}.jpg"
        path.replace(kept)
        shutil.rmtree(path.parent, ignore_errors=True)
        return kept

    def _check_strength(self, s, r):
        """S 50 與 100 差太少時提醒，不自動加重。"""
        text = "變化很小"
        nodes = s["nodes"][r["recipe_id"]]
        pair = [nodes.get(node_key(v, v), {}).get("img") for v in (0.5, 1)]
        if all(pair) and "strength" not in r:
            small = []
            for key in pair:
                with Image.open(self.store.image(key)) as im:
                    small.append(lab(np.asarray(im.convert("RGB").resize((240, 160)), float) / 255))
            r["strength"] = round(float(ciede2000(*small).mean()), 2)
            if r["strength"] < 2 and text not in r["warnings"]:
                r["warnings"].append(text)

    # ---- 寫回 ----

    def do_commit(self, row):
        sel = json.loads(row["selection"])
        rid, s = row["request_id"], self.sessions.get(sel["session_id"])

        def finish(expect, state, **more):
            result = {"schema": "photolooks.result", "schema_version": "1.0", "session_id": sel["session_id"], "request_id": rid,
                      "state": state, "finished_at": now(), "xys": sel["xys"], **more}
            if s:
                write_json(self.folder(s) / "requests" / rid / "result.json", result)
            self.store.set_request(rid, expect, state=state, result=json.dumps(result, ensure_ascii=False))
            if s:
                self.notify(s)

        if not s:
            return finish("submitted", "conflict", message="找不到這個工作階段")
        if datetime.fromisoformat(sel["expires_at"]) < datetime.now().astimezone():
            return finish("submitted", "expired", message="等太久了，請再按一次套用")
        try:
            r = self.recipe(s, sel["recipe_id"])
        except KeyError:
            return finish("submitted", "conflict", message="這個風格已經不在了，請重新選擇")
        if self.lr.catalog() != s["catalog"]:
            return finish("submitted", "conflict", message=MESSAGES["CATALOG"])
        if (sel["baseline_version"], sel["recipe_version"]) != (s["baseline_version"], r["recipe_version"]):
            return finish("submitted", "conflict", message="底圖已經更新，請重新確認")
        pid, expected = s["work"]["photo_id"], self.snapshot(s, "work")
        before = self.lr.settings(pid)
        if edit_fingerprint(before) != sel["expected_before_edit_fingerprint"]:
            return finish("submitted", "conflict", code="TARGET_CHANGED", change_origin="external_change",
                          message="這張工作副本在 Lightroom 裡被改過，所以沒有套用，也沒有覆蓋你的修改。",
                          detail=differences(expected, before))
        a, b, c = multipliers(*(sel["xys"][k] for k in "xys"))
        values, clamped = full_ab(self.snapshot(s, "base"), r["target"], a, b)
        write_json(self.folder(s) / "requests" / rid / "before.json", before)
        if not self.store.set_request(rid, "submitted", state="applying", before=json.dumps(before), intent=json.dumps(values)):
            return None  # 剛好被取消
        self.notify(s)
        try:
            self.lr.write_settings(self.registry, pid, values, edit_fingerprint(before), roles=("WORK",))
        except CheckFailed as e:
            return finish("applying", "conflict", message=f"沒有套用：{e}")
        except (WriteUncertain, ConnectionLost, CallTimeout):
            raise  # 重新連線後由 recover 讀現況判定
        except GatewayError:
            pass  # 讀回不符，下面統一判定
        return self.settle(s, rid, sel, before, values, extra={"effective": {"a": a, "b": b, "c": c}, "clamped": clamped})

    def settle(self, s, rid, sel, before, values, extra=None):
        """讀現況、判定、收尾。正常寫入與當機恢復共用。"""
        pid, extra = s["work"]["photo_id"], extra or {}
        self.registry.check_target(self.lr, pid, ("WORK",))
        after = self.lr.settings(pid)
        verdict = classify(before, values, after)

        def finish(state, **more):
            result = {"schema": "photolooks.result", "schema_version": "1.0", "session_id": s["session_id"], "request_id": rid,
                      "state": state, "finished_at": now(), "xys": sel["xys"], **extra, **more}
            write_json(self.folder(s) / "requests" / rid / "result.json", result)
            self.store.set_request(rid, "applying", state=state, result=json.dumps(result, ensure_ascii=False))
            self.notify(s)

        if verdict == "target":
            self.keep_snapshot(s, "work", after)
            readback = {k: after.get(k) for k in values}
            finish("verified", written=True, readback=readback, message="已寫回 Lightroom 並讀回確認")
            self.store.event("chosen", s["session_id"], {
                "look_id": sel["look_id"], "source": sel.get("source"), "xys": sel["xys"], "suggested": sel["suggested"], "scene": s["scene"].get("tags", []),
                "shown": [r["look_id"] for r in s["recipes"]]}, rid)
        elif verdict == "before":
            finish("rolled_back", written=False, message="Lightroom 沒有接受這次修改，照片維持原樣，可以再試一次")
        elif verdict == "system_partial":
            put = {k: before[k] for k in changed_keys(before, after)}
            try:
                self.lr.write_settings(self.registry, pid, put, edit_fingerprint(after), roles=("WORK",))
                ok = edit_fingerprint(self.lr.settings(pid)) == edit_fingerprint(before)
            except (CheckFailed, GatewayError):
                ok = False
            if ok:
                finish("rolled_back", written=False, message="只寫進一部分，已經還原到套用前")
            else:
                finish("needs_attention", message="只寫進一部分，而且無法確認還原。請到 Lightroom 查看這張副本。")
        else:
            finish("needs_attention", change_origin=verdict, detail=differences(before, after),
                   message="套用途中這張副本也被別的操作改過，無法判斷來源，所以停下來，沒有再覆蓋。")

    def recover(self):
        """重新連上後，處理做到一半的寫回。"""
        for row in self.store.q("select * from requests where state = 'applying'"):
            sel, s = json.loads(row["selection"]), None
            s = self.sessions.get(sel["session_id"])
            if not s or self.lr.catalog() != s["catalog"]:
                continue
            self.settle(s, row["request_id"], sel, json.loads(row["before"]), json.loads(row["intent"]))

    def resolve(self, sid, action):
        """工作副本被外部改過時的三個選項。"""
        s = self.sessions[sid]
        pid, last = s["work"]["photo_id"], self.snapshot(s, "work")
        self.registry.check_target(self.lr, pid, ("WORK",))
        current = self.lr.settings(pid)
        diff = changed_keys(last, current)
        if action == "abandon" or not diff:
            pass
        elif action == "restore":
            if not all(params.writable(k) and k in last for k in diff):
                raise CheckFailed("有些修改（例如蒙版）無法安全還原，請改選其他選項")
            self.keep_snapshot(s, f"user-{int(time.time())}", current)
            after = self.lr.write_settings(self.registry, pid, {k: last[k] for k in diff}, edit_fingerprint(current), roles=("WORK",))
            if after != edit_fingerprint(last):
                raise CheckFailed("還原後和上次狀態不完全相同，請到 Lightroom 查看")
        elif action == "rebase":
            self.keep_snapshot(s, "base", current)
            self.keep_snapshot(s, "work", current)
            if s["render"] and any(not params.writable(k) for k in changed_keys(current, self.lr.settings(s["render"]["photo_id"]))):
                self.registry.db.execute("update copies set state = 'idle' where uuid = ?", (s["render"]["uuid"],))
                row = self.registry.ensure(self.lr, s["owner"], "RENDER", pid)
                s["render"] = {"photo_id": row["photo_id"], "uuid": row["uuid"]}
            with self.cv:
                s["baseline_version"] += 1
                s["images"].pop("base", None)
                for r in list(s["recipes"]):
                    r["target"], r["warnings"] = look_lib.build_target(current, r["spec"], self.verified)
                    r["compiled"] = digest([r["target"], ALGORITHM_VERSION, sorted(params.P)])
                    r["recipe_version"] = s["baseline_version"]
                    r.pop("strength", None)
                    s["nodes"][r["recipe_id"]] = {}
        else:
            raise ValueError(action)
        with self.cv:
            if s["state"] == "blocked":
                s["state"], s["message"] = "ready", None
            s["last_request"] = None
        self.save(s)
        self.notify(s)
        return True
