"""命令列：serve（介面）、prepare（準備照片）、ingest（匯入推薦）、status。

prepare 與 ingest 會自己連 Lightroom，請先關掉 serve 再跑。
"""

import argparse
import json
import secrets
import socket
import sys
import threading
import webbrowser
from pathlib import Path

from photolooks import looks, recommend
from photolooks.engine import Engine
from photolooks.lr.gateway import LrGateway
from photolooks.lr.mcp_gateway import McpGateway
from photolooks.store import Store

ROOT = Path(__file__).resolve().parents[1]
PORT = 47831


def verified_params():
    """這台電腦自己測過就用自己的結果；沒有就用專案附的清單（在 16.0.1 實測）。"""
    own = ROOT / "data" / "environment.json"
    if own.exists():
        env = json.loads(own.read_text(encoding="utf-8"))["environment_id"]
        path = ROOT / "data" / "capabilities" / f"{env}.json"
        if path.exists():
            good = {k for k, v in json.loads(path.read_text(encoding="utf-8"))["params"].items() if v["verified"]}
            return lambda key: key in good
    good = set(json.loads((ROOT / "config" / "verified_params.json").read_text(encoding="utf-8"))["params"])
    return lambda key: key in good


def make_engine():
    store = Store(ROOT / "data" / "photolooks.sqlite", ROOT / "cache" / "img")
    return Engine(ROOT, lambda: LrGateway(McpGateway()), store, looks.load_all(ROOT / "seeds", ROOT / "looks"), verified_params(),
                  ROOT / "data" / "photolooks_copies.sqlite", recommend.recommend, recommend.match)


class SingleInstance:
    """鎖定檔確保同時只有一個程式在操作。"""

    def __enter__(self):
        import msvcrt
        path = ROOT / "data" / "photolooks.lock"
        path.parent.mkdir(exist_ok=True)
        self.f = open(path, "a+b")
        try:
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            sys.exit("PhotoLooks 已經在執行。請用已開啟的頁面，或先按介面上的「關閉」。")
        return self

    def __exit__(self, *_):
        self.f.close()


def free_port():
    for port in range(PORT, PORT + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    sys.exit("找不到可用的連接埠")


def serve(args):
    import uvicorn

    from photolooks.server import build
    engine, port, token = make_engine(), free_port(), secrets.token_urlsafe(24)
    keep = {v for s in engine.sessions.values() for v in s["images"].values()}
    keep |= {n["img"] for s in engine.sessions.values() for r in s["nodes"].values() for n in r.values() if n.get("img")}
    engine.store.trim(keep)
    engine.start()
    box = {}

    def stop():
        engine.stopping = True
        box["server"].should_exit = True

    box["server"] = uvicorn.Server(uvicorn.Config(build(engine, token, port, stop), host="127.0.0.1", port=port,
                                                 log_level="warning", timeout_graceful_shutdown=3))
    url = f"http://127.0.0.1:{port}/#t={token}"
    (ROOT / "data" / "serve_url.txt").write_text(url, encoding="utf-8")
    print("PhotoLooks 已啟動。這個視窗要留著；關掉視窗就會停止。")
    if not args.no_browser:
        threading.Timer(1, webbrowser.open, [url]).start()
    try:
        box["server"].run()
    finally:
        engine.stop()
        (ROOT / "data" / "serve_url.txt").unlink(missing_ok=True)


def with_engine(work):
    engine = make_engine()
    engine._connect()
    try:
        return work(engine)
    finally:
        engine.lr.mcp.close()
        engine.registry.close()


def prepare(args):
    def work(engine):
        ids = args.photo_id
        if not ids:
            ids = [int(p["id"]) for p in engine.lr.mcp.read("get_selected_photos").get("photos", [])]
            if len(ids) != 1:
                sys.exit(f"請在 Lightroom 只選一張照片（現在選了 {len(ids)} 張）")
        for i in ids:
            s = engine.prepare(i)
            print(json.dumps({"session_id": s["session_id"], "file": s["source"]["filename"], "state": s["state"],
                              "preview": str(engine.store.image(s["images"]["source"]))}, ensure_ascii=False))
    with_engine(work)


def ingest(args):
    def work(engine):
        proposal = json.loads(Path(args.proposal).read_text(encoding="utf-8"))
        engine.ingest(engine.sessions[args.session_id], proposal)
        print("已匯入", args.session_id)
    with_engine(work)


def prompt(args):
    """印出給 AI 的提示，供手動橋接使用。"""
    engine = make_engine()
    s = engine.sessions[args.session_id]
    image = engine.store.image(s["images"]["base"])
    print(image)
    print(recommend.build_prompt(engine.library, engine.snapshot(s, "base"), recommend.measure(image)))


def import_answer(args):
    """匯入在對話中產生的推薦；檢查規則與自動呼叫完全相同。"""
    engine = make_engine()
    s = engine.sessions[args.session_id]
    proposal, errors = recommend.check(json.loads(Path(args.answer).read_text(encoding="utf-8")), engine.library, engine.verified)
    if errors:
        sys.exit("不合規則：\n" + "\n".join(errors))
    engine.apply_recommendation(s, args.source, proposal, [{"via": "conversation"}])
    print(f"已匯入 {len(proposal['candidates'])} 個推薦")


def status(args):
    engine = make_engine()
    for s in engine.sessions.values():
        done = sum(len(v) for v in s["nodes"].values())
        print(s["session_id"], s["source"]["filename"], s["state"], f"{len(s['recipes'])} 個風格", f"{done} 張預覽", s["message"] or "")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="photolooks")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("serve")
    c.add_argument("--no-browser", action="store_true")
    c = sub.add_parser("prepare")
    c.add_argument("photo_id", type=int, nargs="*")
    c = sub.add_parser("ingest")
    c.add_argument("session_id")
    c.add_argument("proposal")
    c = sub.add_parser("prompt")
    c.add_argument("session_id")
    c = sub.add_parser("import-answer")
    c.add_argument("session_id")
    c.add_argument("answer")
    c.add_argument("--source", choices=recommend.providers(), default="claude")
    sub.add_parser("status")
    args = p.parse_args()
    if args.cmd in ("status", "prompt"):
        return {"status": status, "prompt": prompt}[args.cmd](args)
    with SingleInstance():
        {"serve": serve, "prepare": prepare, "ingest": ingest, "import-answer": import_answer}[args.cmd](args)


if __name__ == "__main__":
    main()
