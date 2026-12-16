"""POST /api/auth/login · GET /api/auth/me（契约 5.1 总表 1~2 号）"""
import time

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.shared import audit
from app.shared import db as dbmod
from app.shared import security
from app.shared.errors import ApiError, ok

router = APIRouter(prefix="/auth", tags=["auth"])

_login_fails: dict = {}   # "username|ip" -> [count, window_start]；5 次失败锁 5 分钟（42901）


class LoginReq(BaseModel):
    username: str
    password: str


@router.post("/login")
def login(body: LoginReq, request: Request, conn=Depends(dbmod.get_db)):
    key = body.username + "|" + (request.client.host if request.client else "")
    now = time.time()
    rec = _login_fails.get(key)
    if rec and now - rec[1] < 300 and rec[0] >= 5:
        raise ApiError(42901, "失败次数过多，请 5 分钟后再试")
    row = dbmod.q1(conn, "SELECT * FROM users WHERE username=?", (body.username,))
    if row is None or not security.verify_password(body.password, row["password_hash"]):
        if rec and now - rec[1] < 300:
            rec[0] += 1
        else:
            _login_fails[key] = [1, now]
        raise ApiError(40101, "用户名或密码错误")
    _login_fails.pop(key, None)
    user = dict(row)
    token = security.create_token(user)
    audit.emit("login", actor=user["username"], summary="登录成功",
               detail={"role": user["role"]})
    return ok({"token": token,
               "user": {"id": user["id"], "username": user["username"],
                        "role": user["role"], "agent_id": user["agent_id"]}})


@router.get("/me")
def me(user: dict = Depends(security.current_user)):
    return ok(user)
