"""本機網頁服務（PLAN.md 8.8、13.7）。只綁 127.0.0.1，需要啟動時產生的金鑰。"""

import asyncio
import hmac
import json
import re
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from photolooks import recommend
from photolooks.lr.mcp_gateway import GatewayError

WEB = Path(__file__).resolve().parents[1] / "web"
COOKIE = "photolooks"
STATE_KEYS = ("session_id", "state", "message", "source", "work", "baseline_version", "scene", "excluded", "render_mode",
              "recipes", "images", "nodes")


def build(engine, token, port, on_shutdown=lambda: None):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Guard(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            if request.headers.get("host") not in hosts:
                return JSONResponse({"error": "拒絕的來源"}, 403)
            origin = request.headers.get("origin")
            if origin and origin not in {f"http://{h}" for h in hosts}:
                return JSONResponse({"error": "拒絕的來源"}, 403)
            path = request.url.path
            if path.startswith(("/api/", "/img/")):
                sent = request.headers.get("x-photolooks-token") or request.cookies.get(COOKIE) or ""
                if not hmac.compare_digest(sent.encode(), token.encode()):
                    return JSONResponse({"error": "請從 start.cmd 開啟的頁面進入"}, 401)
                if request.method == "POST" and not request.headers.get("x-photolooks-token"):
                    return JSONResponse({"error": "缺少金鑰"}, 401)
            response = await call_next(request)
            response.headers["Cache-Control"] = "private, max-age=86400" if path.startswith("/img/") else "no-store"
            response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response

    async def index(request):
        return FileResponse(WEB / "index.html")

    async def auth(request):
        r = JSONResponse({"ok": True})
        r.set_cookie(COOKIE, token, httponly=True, samesite="strict")
        return r

    def request_view(s):
        row = engine.store.request(s["last_request"]) if s["last_request"] else None
        if not row:
            return None
        view = {"request_id": row["request_id"], "state": row["state"]}
        if row["result"]:
            result = json.loads(row["result"])
            view |= {k: result.get(k) for k in ("message", "detail", "code", "xys", "clamped")}
        view["recipe_id"] = json.loads(row["selection"])["recipe_id"]
        return view

    async def sessions(request):
        with engine.cv:
            items = [{"session_id": s["session_id"], "filename": s["source"]["filename"], "thumb": s["images"].get("source"),
                      "state": s["state"]} for s in engine.sessions.values() if s["state"] != "closed"]
        return JSONResponse({"sessions": items, "lightroom": engine.lr_state})

    async def session(request):
        s = engine.sessions[request.path_params["sid"]]
        with engine.cv:
            data = {k: s[k] for k in STATE_KEYS}
            data["recipes"] = [{k: v for k, v in r.items() if k not in ("spec", "compiled", "target")} for r in s["recipes"]]
            data["source"] = {"filename": s["source"]["filename"], "is_raw": s["source"]["is_raw"]}
            data = json.loads(json.dumps(data))
        data["recommend"] = s.get("recommend")
        data["request"] = request_view(s)
        data["lightroom"] = engine.lr_state
        data["favorites"] = engine.store.favorites()
        data["library"] = [{k: v.get(k) for k in ("look_id", "name", "status", "effect", "fits", "avoid", "direct")}
                           for v in engine.library.values()]
        return JSONResponse(data)

    async def events(request):
        loop, queue = asyncio.get_running_loop(), asyncio.Queue(maxsize=100)

        def push(sid):
            def put():
                if not queue.full():
                    queue.put_nowait(sid)
            loop.call_soon_threadsafe(put)

        async def stream():
            engine.listeners.append(push)
            try:
                yield "retry: 2000\n\n"
                quiet = 0
                while not engine.stopping:
                    try:
                        sid = await asyncio.wait_for(queue.get(), 1)
                        yield f"data: {json.dumps({'session_id': sid})}\n\n"
                    except TimeoutError:  # 每秒看一次是否要關閉，每 10 秒報平安
                        quiet += 1
                        if quiet % 10 == 0:
                            yield ": 還在\n\n"
            finally:
                engine.listeners.remove(push)
        return StreamingResponse(stream(), media_type="text/event-stream")

    def number(body, key, hi):
        v = body[key]
        if type(v) is not int or not 0 <= v <= hi:
            raise ValueError(f"{key} 必須是 0–{hi} 的整數")
        return v

    def xys(body):
        return number(body, "x", 100), number(body, "y", 100), number(body, "s", 150)

    async def upload(request):
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > 60 * 2**20:
                raise ValueError("參考圖不能超過 60 MB")
        return bytes(data)

    async def add_photos(request):
        return JSONResponse(await run_in_threadpool(engine.call, "add_selected", timeout=300))

    async def remove_look(request):
        engine.remove_look(request.path_params["look_id"])
        return JSONResponse({"ok": True})

    async def post(request):
        sid, action = request.path_params["sid"], request.path_params["action"]
        if sid not in engine.sessions:
            raise KeyError(sid)
        if action == "reference":
            return JSONResponse({"image": await run_in_threadpool(engine.set_reference, sid, await upload(request))})
        raw = await request.body()
        if len(raw) > 10_000:
            raise ValueError("內容太大")
        body = json.loads(raw or b"{}")
        if action in ("focus", "exact"):
            engine.focus(sid, body["recipe_id"], *xys(body), exact=action == "exact")
            return JSONResponse({"ok": True})
        if action == "confirm":
            if not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", body["request_id"]):
                raise ValueError("request_id 格式不對")
            return JSONResponse({"state": engine.confirm(sid, body["request_id"], body["recipe_id"], *xys(body))})
        if action == "cancel":
            return JSONResponse({"cancelled": engine.cancel(sid, body["request_id"])})
        if action == "render-mode":
            engine.set_mode(sid, body["mode"])
            return JSONResponse({"ok": True})
        if action == "use-look":
            return JSONResponse({"recipe_id": engine.use_look(sid, body["look_id"])})
        if action == "recommend":
            source = body["source"]
            if source not in recommend.providers():
                raise ValueError("不認得的推薦來源")
            ready = await run_in_threadpool(recommend.status, source)
            if not ready["ready"]:
                raise ValueError(ready["message"])
            (engine.match_reference if body.get("kind") == "reference" else engine.recommend)(sid, source)
            return JSONResponse({"ok": True})
        if action == "save-look":
            x, y, s = xys(body)
            return JSONResponse({"look_id": engine.save_look(sid, body["recipe_id"], body["name"], {"x": x, "y": y, "s": s})})
        if action == "resolve":
            if body["action"] not in ("abandon", "restore", "rebase"):
                raise ValueError("不認得的選項")
            return JSONResponse({"ok": await run_in_threadpool(engine.call, "resolve", sid, body["action"])})
        raise KeyError(action)

    async def sources(request):
        found = {}
        for k, v in recommend.providers().items():
            found[k] = {"label": v["label"], "vendor": v["vendor"], **await run_in_threadpool(recommend.status, k)}
        return JSONResponse(found)

    async def favorite(request):
        look = request.path_params["look_id"]
        if look not in engine.library:
            raise KeyError(look)
        engine.store.favorite(look, bool((await request.json())["on"]))
        return JSONResponse({"favorites": engine.store.favorites()})

    async def image(request):
        key = request.path_params["key"]
        path = engine.store.image(key) if re.fullmatch(r"[0-9a-f]{64}", key) else None
        return FileResponse(path, media_type="image/jpeg") if path else JSONResponse({"error": "沒有這張圖"}, 404)

    async def shutdown(request):
        asyncio.get_running_loop().call_later(0.3, on_shutdown)
        return JSONResponse({"ok": True})

    def handler(code):
        async def handle(request, exc):
            text = "找不到這個項目" if isinstance(exc, KeyError) else str(exc)
            return JSONResponse({"error": text}, code)
        return handle

    app = Starlette(
        routes=[
            Route("/", index), Route("/api/auth", auth, methods=["POST"]), Route("/api/sessions", sessions),
            Route("/api/events", events), Route("/api/recommenders", sources), Route("/api/shutdown", shutdown, methods=["POST"]),
            Route("/api/photos/add-selected", add_photos, methods=["POST"]), Route("/api/looks/{look_id}/remove", remove_look, methods=["POST"]),
            Route("/api/looks/{look_id}/favorite", favorite, methods=["POST"]), Route("/api/sessions/{sid}", session),
            Route("/api/sessions/{sid}/{action}", post, methods=["POST"]), Route("/img/{key}", image),
            Mount("/web", StaticFiles(directory=WEB)),
        ],
        exception_handlers={KeyError: handler(404), ValueError: handler(400), recommend.RecommendError: handler(400), GatewayError: handler(409), TimeoutError: handler(503)},
    )
    app.add_middleware(Guard)
    return app
