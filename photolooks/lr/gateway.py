"""讀寫 Lightroom 的唯一入口：定位照片、完整讀回、寫前檢查、寫後讀回。

副本名稱不在 MCP 的回傳內，所以從編目檔唯讀查詢（只 SELECT，mode=ro）。
"""

import json
import sqlite3
import time
import uuid as uuidlib
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from photolooks import params
from photolooks.fingerprint import edit_fingerprint
from photolooks.lr.mcp_gateway import GatewayError, normalize

ROOT = Path(__file__).resolve().parents[2]


class CheckFailed(GatewayError):
    """寫入前檢查沒過，什麼都沒寫。"""


@dataclass(frozen=True)
class Photo:
    id: int
    uuid: str
    is_copy: bool
    master_id: int  # 母片自己時等於 id


class LrGateway:
    def __init__(self, mcp, tmp=ROOT / "cache" / "tmp"):
        self.mcp, self.tmp = mcp, Path(tmp)

    def catalog(self):
        return normalize(self.mcp.catalog()["path"])

    def _export(self, tool, ids):
        """這兩個工具只能寫檔回傳，所以寫到暫存檔，讀完就刪。"""
        self.tmp.mkdir(parents=True, exist_ok=True)
        path = self.tmp / f"read-{uuidlib.uuid4().hex}.json"
        try:
            self.mcp.read(tool, photo_ids=ids, destination=str(path))
            photos = json.loads(path.read_text(encoding="utf-8"))["photos"]
        finally:
            path.unlink(missing_ok=True)
        if [p["id"] for p in photos] != ids:
            raise GatewayError(f"回傳的照片與要求不符：{ids}")
        return photos

    def identify(self, photo_id):
        exported = self._export("export_photo_metadata", [photo_id])[0]
        meta = self.mcp.read("get_photo_metadata", photo_ids=[photo_id])["photos"][0]
        is_copy = meta["isVirtualCopy"]
        if exported["isVirtualCopy"] != is_copy:
            raise GatewayError("兩種讀取對是否為副本的結果不同")
        master = meta["virtualCopy"]["masterPhotoId"] if is_copy else photo_id
        return Photo(photo_id, exported["uuid"], is_copy, int(master))

    def copy_ids(self, master_id):
        meta = self.mcp.read("get_photo_metadata", photo_ids=[master_id])["photos"][0]
        return sorted(int(i) for i in (meta.get("virtualCopy") or {}).get("copyIds", []))

    def settings(self, photo_id):
        return self._export("export_develop_settings", [photo_id])[0]["settings"]

    def copy_name(self, photo, wait=5):
        """uuid 必須與 Lightroom 回報的相同；剛建立的副本可能稍晚才寫進編目檔。"""
        path = Path(self.mcp.catalog()["path"])
        end = time.monotonic() + wait
        while True:
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
            try:
                row = db.execute(
                    "select copyName, id_global from Adobe_images where id_local = ?", (photo.id,)
                ).fetchone()
            finally:
                db.close()
            if row and row[1] == photo.uuid:
                return row[0]
            if time.monotonic() > end:
                raise GatewayError(f"編目檔查不到副本 {photo.id}")
            time.sleep(0.2)

    def describe(self, photo_id):
        """檔名、路徑與 Lightroom build，供工作階段登記。"""
        meta = self.mcp.read("get_photo_metadata", photo_ids=[photo_id])["photos"][0]
        v = self.mcp.catalog()["lightroom_version"]
        return {"filename": meta["filename"], "path": meta["path"], "is_raw": meta.get("fileFormat") in ("RAW", "DNG"),
                "build": f'{v["major"]}.{v["minor"]}.{v["revision"]}.{v["build"]}'}

    def export(self, photo_id, edge=1600):
        """匯出 JPEG 到獨立暫存夾，確認能完整解碼後回傳路徑。由呼叫端移走。"""
        folder = self.tmp / f"job-{uuidlib.uuid4().hex}"
        r = self.mcp.write("export_photos", photo_ids=[photo_id], destination=str(folder), format="jpeg", quality=90,
                           width=edge, height=edge, settings={"removeLocationMetadata": True})
        files = list(folder.glob("*.jpg")) if folder.exists() else []
        if not r.get("success") or r.get("exported") != 1 or len(files) != 1:
            reason = (r.get("failed") or [{}])[0].get("reason", "沒有產生圖檔")
            raise GatewayError(f"匯出失敗：{reason}")
        with Image.open(files[0]) as im:
            im.load()
        return files[0]

    def create_copy(self, source_id, name):
        self.mcp.write("create_virtual_copies", photo_ids=[source_id], copy_name=name)

    def write_settings(self, registry, photo_id, settings, expected, roles=("WORK", "RENDER")):
        """13.1 的第 1–4、6、9 項。第 5、7、8 項要等請求與能力檔流程完成。"""
        bad = [m for m in (params.problem(k, v) for k, v in settings.items()) if m]
        if bad:
            raise CheckFailed("；".join(bad))
        registry.check_target(self, photo_id, roles)
        current = self.settings(photo_id)
        if params.NEEDS_CUSTOM_WB & settings.keys():
            if settings.get("WhiteBalance", current.get("WhiteBalance")) != "Custom":
                raise CheckFailed("改色溫或色調時，白平衡必須是 Custom")
        if edit_fingerprint(current) != expected:
            raise CheckFailed("目標的設定已被改過，與預期不同")
        self.mcp.write("set_develop_settings", photo_id=photo_id, settings=settings)
        after = self.settings(photo_id)
        wrong = {k: after.get(k) for k, v in settings.items() if not params.within(k, v, after.get(k))}
        if wrong:
            raise GatewayError(f"讀回與寫入不符：{wrong}")
        return edit_fingerprint(after)
