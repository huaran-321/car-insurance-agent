"""文件上传/访问（契约 33 号 + 9.5）：白名单类型、大小限制、HMAC 签名 URL。"""
import hashlib
import hmac
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, UploadFile, File, Form
from fastapi.responses import FileResponse

from app.shared import db as dbmod
from app.shared import security
from app.shared.config import settings
from app.shared.errors import ApiError, ok

router = APIRouter(prefix="/files", tags=["files"])

ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp", ".mp4"}
MAX_SIZE = {"image": 10 * 1024 * 1024, "video": 100 * 1024 * 1024}
# 只信扩展名决定的 MIME，绝不回写客户端 Content-Type（否则可用 text/html 造成同源存储型 XSS）
EXT_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".webp": "image/webp", ".mp4": "video/mp4"}
CHUNK = 1024 * 1024


async def _read_limited(file: UploadFile, limit: int) -> bytes | None:
    """分块读并在超限时立刻停止，避免先把整块 100MB 读进内存再判断。"""
    buf = bytearray()
    while True:
        chunk = await file.read(CHUNK)
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
        if len(buf) > limit:
            return None


def _sign(file_id: str, exp: int) -> str:
    msg = f"{file_id}:{exp}".encode()
    return hmac.new((settings.FILE_SIGN_SECRET + ":file").encode(), msg, hashlib.sha256).hexdigest()[:32]


def sign_file_url(file_id: str, ttl: int = 3600) -> str:
    exp = int(time.time()) + ttl
    return settings.public_url(f"/api/files/{file_id}?exp={exp}&sig={_sign(file_id, exp)}")


@router.post("/upload")
async def upload(file: UploadFile = File(...), session_id: str = Form(""),
                 kind: str = Form("generic"),
                 user: dict = Depends(security.current_user),
                 conn=Depends(dbmod.get_db)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        raise ApiError(40001, f"不支持的文件类型 {ext}，仅允许 {'/'.join(sorted(ALLOWED_EXT))}")
    limit = MAX_SIZE["video"] if ext == ".mp4" else MAX_SIZE["image"]
    data = await _read_limited(file, limit)
    if data is None:
        raise ApiError(40001, f"文件超过大小限制 {limit // 1024 // 1024}MB")
    if session_id:
        from app.core.router_sessions import get_session_or_403
        get_session_or_403(conn, session_id, user)
    fid = uuid.uuid4().hex
    dest = settings.UPLOAD_DIR / (fid + ext)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    conn.execute(
        "INSERT INTO files(id,session_id,kind,path,mime,size,created_at) VALUES(?,?,?,?,?,?,?)",
        (fid, session_id or None, kind, str(dest), EXT_MIME[ext], len(data), dbmod.now_iso()),
    )
    conn.commit()
    return ok({"file_id": fid, "kind": kind, "size": len(data),
               "url": sign_file_url(fid)})


@router.get("/{file_id}")
def get_file(file_id: str, exp: int = 0, sig: str = "", conn=Depends(dbmod.get_db)):
    if not exp or not hmac.compare_digest(sig, _sign(file_id, exp)) or exp < time.time():
        raise ApiError(40301, "签名无效或已过期")
    row = dbmod.q1(conn, "SELECT * FROM files WHERE id=?", (file_id,))
    if row is None or not Path(row["path"]).exists():
        raise ApiError(40401, "文件不存在")
    ext = Path(row["path"]).suffix.lower()
    media = EXT_MIME.get(ext, "application/octet-stream")
    return FileResponse(
        row["path"], media_type=media,
        headers={"X-Content-Type-Options": "nosniff",
                 "Content-Disposition": f'inline; filename="{file_id}{ext}"'})
