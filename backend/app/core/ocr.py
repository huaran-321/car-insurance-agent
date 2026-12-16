"""百度 OCR（契约 8 节）：真实 API + 降级手动。
doc_type: vehicle_license_front / vehicle_license_back / id_card_front / id_card_back
recognize() 为同步函数（编排层用 asyncio.to_thread 调用），返回：
  {"ok": bool, "doc_type": str, "fields": {...英文键...}, "raw": {...中文键...},
   "confidence": float, "provider": "baidu"|"mock", "reason": str?}
失败（无 key/网络/配额/格式）不抛异常 → ok=False + reason，由编排层转手动追问（契约 9.4）。
每次调用：ocr_records 落库 + audit ocr_call 事件（契约 13.2，detail 按 9.5 脱敏）。
"""
import base64
import logging
import time
from pathlib import Path

import httpx

from app.shared import audit
from app.shared import db as dbmod
from app.shared.config import settings

log = logging.getLogger("ocr")

TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
VL_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/vehicle_license"
ID_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/idcard"

# 百度中文键 → 项目英文键（归一化）
FIELD_MAP = {
    "vehicle_license_front": {
        "车牌号": "plate", "号牌号码": "plate", "车辆类型": "vehicle_type", "所有人": "owner",
        "品牌型号": "brand_model", "使用性质": "use_nature", "车辆识别代号": "vin",
        "VIN码": "vin", "发动机号码": "engine_no", "注册日期": "register_date"},
    "vehicle_license_back": {
        "号牌号码": "plate", "档案编号": "file_no", "总质量": "total_mass",
        "核定载人数": "seats", "外廓尺寸": "dimension", "检验记录": "inspection",
        "准牵引总质量": "quasi_trailer_mass", "能量种类": "energy_type",
        "整备质量": "curb_weight", "备注": "remark"},
    "id_card_front": {
        "姓名": "name", "性别": "gender", "民族": "ethnicity", "住址": "address",
        "出生日期": "birth", "公民身份号码": "id_no"},
    "id_card_back": {
        "签发机关": "authority", "失效日期": "valid_until", "签发日期": "valid_from"},
}

MOCK_FIELDS = {
    "vehicle_license_front": {"plate": "冀A88888", "vehicle_type": "小型轿车", "owner": "张三",
                              "brand_model": "大众牌SVW71416QR", "use_nature": "非营运",
                              "vin": "LFV2A21J8N5012345", "engine_no": "E88231",
                              "register_date": "2023-06-15"},
    "vehicle_license_back": {"plate": "冀A88888", "file_no": "130100123456", "total_mass": "1830kg",
                             "seats": "5", "dimension": "4608X1806X1474mm",
                             "inspection": "2027-06有效", "energy_type": "汽油", "curb_weight": "1380kg"},
    "id_card_front": {"name": "张三", "gender": "男", "ethnicity": "汉",
                      "address": "河北省石家庄市长安区中山东路100号", "birth": "1990-03-07",
                      "id_no": "130102199003071234"},
    "id_card_back": {"authority": "石家庄市公安局", "valid_from": "2020-05-01", "valid_until": "2040-05-01"},
}

_token_cache = {"token": "", "exp": 0.0}


def get_token() -> str:
    """client_credentials 换 access_token，内存缓存到过期前 60s。"""
    now = time.time()
    if _token_cache["token"] and now < _token_cache["exp"] - 60:
        return _token_cache["token"]
    r = httpx.post(TOKEN_URL, params={"grant_type": "client_credentials",
                                      "client_id": settings.BAIDU_API_KEY,
                                      "client_secret": settings.BAIDU_SECRET_KEY},
                   timeout=settings.OCR_TIMEOUT)
    data = r.json()
    if "access_token" not in data:
        raise RuntimeError("baidu token failed: " + str(data)[:200])
    _token_cache["token"] = data["access_token"]
    _token_cache["exp"] = now + float(data.get("expires_in", 2592000))
    return _token_cache["token"]


def _call_baidu(doc_type: str, img_b64: str) -> dict:
    """返回百度 words_result（中文键 → {"words": ...}）。"""
    if doc_type.startswith("vehicle_license"):
        side = "front" if doc_type.endswith("front") else "back"
        url, form = VL_URL, {"image": img_b64, "vehicle_license_side": side, "probability": "true"}
    else:
        side = "front" if doc_type.endswith("front") else "back"
        url, form = ID_URL, {"image": img_b64, "id_card_side": side, "detect_direction": "false",
                             "probability": "true"}
    r = httpx.post(url, params={"access_token": get_token()}, data=form,
                   timeout=settings.OCR_TIMEOUT,
                   headers={"Content-Type": "application/x-www-form-urlencoded"})
    data = r.json()
    if "words_result" not in data:
        raise RuntimeError("baidu ocr failed: " + str(data)[:200])
    return data["words_result"]


def _normalize(doc_type: str, words_result: dict) -> tuple[dict, dict, float]:
    """words_result → (英文键 fields, 中文键 raw, 平均置信度)。"""
    fmap = FIELD_MAP.get(doc_type, {})
    fields, raw, probs = {}, {}, []
    for cn, item in words_result.items():
        val = item.get("words", "") if isinstance(item, dict) else str(item)
        raw[cn] = val
        key = fmap.get(cn)
        if key:
            fields[key] = val
        prob = (item or {}).get("probability", {}) if isinstance(item, dict) else {}
        if isinstance(prob, dict) and prob.get("average") is not None:
            probs.append(float(prob["average"]))
    conf = round(sum(probs) / len(probs), 4) if probs else 0.95
    return fields, raw, conf


def _mock(doc_type: str) -> dict:
    fields = dict(MOCK_FIELDS.get(doc_type, {}))
    return {"ok": True, "doc_type": doc_type, "fields": fields,
            "raw": {cn: fields.get(en, "") for cn, en in FIELD_MAP.get(doc_type, {}).items()},
            "confidence": 0.97, "provider": "mock"}


def recognize(conn, file_id: str, doc_type: str, actor: str = "system",
              request_id: str = None) -> dict:
    """主入口。conn 复用调用方事务；MOCK_OCR=1 或无 key 时走内置样例（演示可全程脱网）。"""
    t0 = time.time()
    if doc_type not in FIELD_MAP:
        return {"ok": False, "doc_type": doc_type, "fields": {}, "raw": {},
                "confidence": 0.0, "provider": "none", "reason": "不支持的证件类型:" + doc_type}

    result = None
    if settings.MOCK_OCR or not settings.BAIDU_API_KEY:
        result = _mock(doc_type)
        if not settings.MOCK_OCR:
            result["reason"] = "未配置百度OCR key，使用内置样例"
    else:
        row = dbmod.q1(conn, "SELECT path FROM files WHERE id=?", (file_id,))
        if row is None or not Path(row["path"]).exists():
            result = {"ok": False, "doc_type": doc_type, "fields": {}, "raw": {},
                      "confidence": 0.0, "provider": "baidu", "reason": "文件不存在:" + file_id}
        else:
            try:
                img_b64 = base64.b64encode(Path(row["path"]).read_bytes()).decode()
                wr = _call_baidu(doc_type, img_b64)
                fields, raw, conf = _normalize(doc_type, wr)
                if not fields:
                    result = {"ok": False, "doc_type": doc_type, "fields": {}, "raw": raw,
                              "confidence": conf, "provider": "baidu",
                              "reason": "未识别出关键字段，请拍摄清晰证件照或手动填写"}
                else:
                    result = {"ok": True, "doc_type": doc_type, "fields": fields, "raw": raw,
                              "confidence": conf, "provider": "baidu"}
            except Exception as exc:  # 网络/配额/格式 → 降级手动（契约 9.4）
                log.warning("baidu ocr error: %s", exc)
                result = {"ok": False, "doc_type": doc_type, "fields": {}, "raw": {},
                          "confidence": 0.0, "provider": "baidu",
                          "reason": "OCR服务异常，转手动填写:" + str(exc)[:120]}

    # 落库 + 审计
    sess_row = dbmod.q1(conn, "SELECT session_id FROM files WHERE id=?", (file_id,))
    session_id = sess_row["session_id"] if sess_row else None
    duration_ms = int((time.time() - t0) * 1000)
    dbmod.q1(conn,
             "INSERT INTO ocr_records(session_id,file_id,doc_type,provider,success,result_json,confidence,duration_ms,created_at)"
             " VALUES(?,?,?,?,?,?,?,?,?) RETURNING id",
             (session_id, file_id, doc_type, result["provider"], 1 if result["ok"] else 0,
              dbmod.dumps(result.get("fields", {})), result["confidence"], duration_ms,
              dbmod.now_iso()))
    detail = {"doc_type": doc_type, "provider": result["provider"],
              "confidence": result["confidence"], "duration_ms": duration_ms}
    for k in ("plate", "owner", "vin", "name"):
        if result.get("fields", {}).get(k):
            detail[k] = audit.mask_name(result["fields"][k]) if k in ("owner", "name") else result["fields"][k]
    if result["fields"].get("id_no"):
        detail["id_no"] = audit.mask_id_no(result["fields"]["id_no"])
    if not result["ok"]:
        detail["reason"] = result.get("reason", "")
    conn.commit()   # 先提交本事务：审计走独立 ORM 连接，未提交写锁会令其 busy 失败
    audit.emit("ocr_call", actor=actor, session_id=session_id,
               summary=("OCR成功 " if result["ok"] else "OCR失败 ") + doc_type,
               detail=detail, request_id=request_id, conn=conn)
    return result
