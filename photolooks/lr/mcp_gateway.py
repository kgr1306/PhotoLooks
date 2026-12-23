"""與現有 Lightroom MCP 伺服器的連線（PLAN.md 11.2，P0-09 最小版）。

只負責連線與第一層防護：工具白名單、編目白名單、只收數字 ID、逾時、重連。
「目標是不是登記過的副本」與「寫後讀回」由之後的 lr/gateway.py 負責，不在這裡。
"""

import asyncio
import hashlib
import json
import os
import shutil
import threading
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from photolooks import config

ROOT = Path(__file__).resolve().parents[2]
SERVER = Path.home() / "lightroom-mcp-main" / "server" / "dist" / "index.js"
WHITELIST = ROOT / "config" / "write_whitelist.json"
SIGNATURES = ROOT / "data" / "mcp_tools.json"
LOG = ROOT / "data" / "logs" / "mcp_server.log"

READ_TOOLS = frozenset({
    "get_catalog_info", "get_selected_photos", "get_photo_metadata", "export_photo_metadata",
    "export_develop_settings", "get_develop_range", "list_masks", "get_mask",
})
# remove_photos_from_catalog 需使用者同意，等清理 RENDER 的流程做好再放行
WRITE_TOOLS = frozenset({
    "create_virtual_copies", "set_develop_settings", "create_mask", "create_gradient_mask",
    "create_range_mask", "combine_mask", "invert_mask", "set_mask_adjustments", "delete_masks",
    "export_photos",
})
ID_KEYS = ("photo_id", "source_id")
ID_LIST_KEYS = ("photo_ids", "target_ids")


class GatewayError(Exception):
    """所有連線層錯誤的共同類別。"""


class ToolNotAllowed(GatewayError):
    pass


class CatalogNotAllowed(GatewayError):
    pass


class SignatureChanged(GatewayError):
    pass


class ToolFailed(GatewayError):
    """伺服器或外掛回報失敗。"""


class ConnectionLost(GatewayError):
    pass


class CallTimeout(GatewayError):
    pass


class WriteUncertain(GatewayError):
    """寫入已送出但沒收到結果。先讀回，不可直接重送。"""


def normalize(path):
    return os.path.normcase(os.path.realpath(path))


def load_whitelist(path=None):
    """允許寫入的編目。config.json 的 catalogs 優先；相對路徑從使用者資料夾算起。"""
    own = None if path else config.load().get("catalogs")
    names = own if own is not None else json.loads(Path(path or WHITELIST).read_text(encoding="utf-8"))["catalogs"]
    result = [str(Path.home() / Path(name).expanduser()) for name in names]
    if not result:
        raise GatewayError("寫入白名單是空的")
    return result


def server_command():
    """啟動 lightroom-mcp 的指令：config.json 指定的 > 使用者資料夾裡的原始碼 > npm 套件。"""
    own = config.load().get("lightroom_mcp")
    cmd = own or (["node", str(SERVER)] if SERVER.exists() else ["npx", "-y", "@mskalski/lightroom-mcp"])
    return [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]


def check_ids(args):
    """只收數字 ID。路徑會同時對應母片與所有副本，對象不明確。"""
    ids = [args[k] for k in ID_KEYS if k in args]
    for k in ID_LIST_KEYS:
        ids += args.get(k, [])
    ids += [item.get("photo_id") for item in args.get("items", [])]
    for value in ids:
        if type(value) is not int:
            raise ToolNotAllowed(f"照片只能用數字 ID 指定：{value!r}")


def signature(tools):
    """只取已放行工具的名稱與參數格式；說明文字改變不算。"""
    picked = {t["name"]: t["inputSchema"] for t in tools if t["name"] in READ_TOOLS | WRITE_TOOLS}
    text = json.dumps(picked, sort_keys=True, ensure_ascii=False)
    return {"hash": "sha256:" + hashlib.sha256(text.encode()).hexdigest(), "tools": picked}


class StdioTransport:
    """在背景執行緒維持一個 MCP 連線。連線的開與關都在同一個工作內完成。"""

    def __init__(self, catalogs, server=None, log=LOG):
        command = ["node", str(server)] if server else server_command()
        self.params = StdioServerParameters(
            command=command[0],
            args=[*command[1:], "--toolsets", "core,develop,masks"],
            env=dict(
                os.environ,
                LIGHTROOM_MCP_ALLOWED_CATALOGS=";".join(catalogs),
                LIGHTROOM_MCP_TIMEOUT_MS="180000",
            ),
        )
        self.log = Path(log)
        self.ready = threading.Event()
        self.error = None
        self.session = self.loop = self.stop = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        if not self.ready.wait(30):
            raise ConnectionLost("MCP 伺服器 30 秒內沒有回應")
        if self.error:
            raise ConnectionLost(f"MCP 伺服器無法啟動：{self.error!r}")

    def _run(self):
        try:
            asyncio.run(self._serve())
        except BaseException as e:  # 背景執行緒不得靜默結束
            self.error = e
        finally:
            self.session = None
            self.ready.set()

    async def _serve(self):
        self.loop, self.stop = asyncio.get_running_loop(), asyncio.Event()
        self.log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log, "a", encoding="utf-8") as errlog:
            async with stdio_client(self.params, errlog=errlog) as (r, w):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    self.session = session
                    self.ready.set()
                    await self.stop.wait()

    def _await(self, coro, timeout):
        future = asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, timeout), self.loop)
        try:
            return future.result(timeout + 5)
        except TimeoutError as e:
            raise CallTimeout(f"{timeout} 秒內沒有結果") from e
        except Exception as e:
            raise ConnectionLost(repr(e)) from e

    def list_tools(self):
        if not self.session:
            raise ConnectionLost("連線已中斷")
        result = self._await(self.session.list_tools(), 30)
        return [t.model_dump(by_alias=True, mode="json") for t in result.tools]

    def call(self, tool, args, timeout):
        """回傳 (is_error, 文字)。"""
        if not self.session:
            raise ConnectionLost("連線已中斷")
        r = self._await(self.session.call_tool(tool, args), timeout)
        return bool(r.is_error), "".join(getattr(c, "text", "") for c in r.content)

    def close(self):
        if self.loop and self.stop and self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.stop.set)
            self.thread.join(15)


class McpGateway:
    def __init__(self, catalogs=None, transport=StdioTransport, signatures=SIGNATURES):
        self.catalogs = catalogs or load_whitelist()
        self.factory = transport
        self.signatures = Path(signatures)
        self.lock = threading.RLock()  # 一次只送一個工作
        self.transport = None
        self.signature_ok = False
        self.connect()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def connect(self):
        self.close()
        self.transport = self.factory(self.catalogs)
        current = signature(self.transport.list_tools())
        if not self.signatures.exists():
            self.signatures.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.signatures.with_suffix(".tmp")
            tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.signatures)
        saved = json.loads(self.signatures.read_text(encoding="utf-8"))
        self.signature_ok = saved["hash"] == current["hash"]

    def close(self):
        if self.transport:
            self.transport.close()
            self.transport = None

    def catalog(self):
        return self.read("get_catalog_info")

    def read(self, tool, timeout=190, **args):
        """讀取。連線中斷時重連並重試一次；讀取重送沒有副作用。"""
        if tool not in READ_TOOLS:
            raise ToolNotAllowed(f"不是放行的讀取工具：{tool}")
        check_ids(args)
        with self.lock:
            try:
                return self._call(tool, args, timeout)
            except ConnectionLost:
                self.connect()
                return self._call(tool, args, timeout)

    def write(self, tool, timeout=190, **args):
        """寫入。每次都重新確認目前編目；送出後若沒收到結果，不重送。"""
        if tool not in WRITE_TOOLS:
            raise ToolNotAllowed(f"不是放行的寫入工具：{tool}")
        check_ids(args)
        with self.lock:
            path = self.catalog()["path"]  # 需要時在這裡重連，寫入尚未送出
            if normalize(path) not in {normalize(c) for c in self.catalogs}:
                raise CatalogNotAllowed(f"目前編目不在寫入白名單：{path}")
            if not self.signature_ok:
                raise SignatureChanged("工具格式與存檔不同，停止寫入")
            try:
                return self._call(tool, args, timeout)
            except (ConnectionLost, CallTimeout) as e:
                raise WriteUncertain(f"{tool} 已送出但結果不明，請先讀回：{e}") from e

    def _call(self, tool, args, timeout):
        if not self.transport:
            raise ConnectionLost("尚未連線")
        is_error, text = self.transport.call(tool, args, timeout)
        if is_error:
            raise ToolFailed(text)
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise ToolFailed(f"回傳不是 JSON：{text[:200]}") from e
