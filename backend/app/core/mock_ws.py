"""mock_ws 剧本回放（契约 C1）：MOCK_WS=1 时接管全部会话消息。
目的：第一周解锁 A —— 前端 7 种富卡片、进度条、全部 WS 事件类型都能收到真实形状的数据。
剧本 = 冀A88888 续保演示动线（契约 10 节演示剧本之一）。每次用户输入推进一幕；关键词分支优先。
所有事件走 hub.send_event：落 ring buffer（支持 resume 补差）并 fan-out。"""
import asyncio
import logging

from app.shared import db as dbmod
from app.shared.config import settings
from app.core import state_machine as sm

log = logging.getLogger("app.mock_ws")

_STATE: dict = {}   # session_id -> {"step": int}


def _st(sid: str) -> dict:
    return _STATE.setdefault(sid, {"step": 0})


async def _stream(ctx, text: str, chunk: int = 10):
    """模拟 LLM 流式输出：agent_message delta 分片 + done 收尾，并落库 messages。"""
    for i in range(0, len(text), chunk):
        await ctx.send("agent_message", {"delta": text[i:i + chunk], "done": False})
        await asyncio.sleep(0.04)
    await ctx.send("agent_message", {"delta": "", "done": True})
    ctx.conn.execute(
        "INSERT INTO messages(session_id,role,content,msg_type,meta,request_id,created_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (ctx.session_id, "assistant", text, "text", "{}", ctx.request_id, dbmod.now_iso()),
    )
    ctx.conn.commit()


def _persist_user(ctx, msg: dict):
    data = msg.get("data") or {}
    content = data.get("text") or data.get("content") or msg.get("type", "")
    ctx.conn.execute(
        "INSERT INTO messages(session_id,role,content,msg_type,meta,request_id,created_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (ctx.session_id, "user", str(content)[:500], msg.get("type", "text"), "{}",
         ctx.request_id, dbmod.now_iso()),
    )
    ctx.conn.commit()


async def _try_stage(ctx, to_stage: str, trigger: str):
    try:
        data = sm.transition(ctx.conn, ctx.session_id, to_stage, trigger, actor="mock")
        if data.get("changed"):
            await ctx.send("stage_changed", data)
    except Exception as e:   # 剧本乱序触发时不中断回放
        log.warning("mock transition to %s skipped: %s", to_stage, e)


def _plans():
    return [
        {"plan_id": "A", "name": "续保升级方案", "insurer": {"code": "picc", "name": "人保财险"},
         "items": [
             {"code": "jqx", "name": "交强险", "amount": None, "premium": "950.00"},
             {"code": "szx", "name": "第三者责任险", "amount": 2000000, "premium": "1880.00"},
             {"code": "csx", "name": "车损险", "amount": 135000, "premium": "1350.00"}],
         "commercial_total": "3230.00", "total": "4180.00", "tag": "推荐"},
        {"plan_id": "B", "name": "经济方案", "insurer": {"code": "pingan", "name": "平安财险"},
         "items": [
             {"code": "jqx", "name": "交强险", "amount": None, "premium": "950.00"},
             {"code": "szx", "name": "第三者责任险", "amount": 1000000, "premium": "1240.50"},
             {"code": "csx", "name": "车损险", "amount": 135000, "premium": "1060.00"}],
         "commercial_total": "2300.50", "total": "3250.50", "tag": "省钱"},
        {"plan_id": "C", "name": "全面保障方案", "insurer": {"code": "cpic", "name": "太保财险"},
         "items": [
             {"code": "jqx", "name": "交强险", "amount": None, "premium": "950.00"},
             {"code": "szx", "name": "第三者责任险", "amount": 3000000, "premium": "2360.00"},
             {"code": "csx", "name": "车损险", "amount": 135000, "premium": "1350.00"},
             {"code": "zwx", "name": "座位险", "amount": 50000, "premium": "180.00"},
             {"code": "ybw_szx", "name": "医保外三者责任险", "amount": None, "premium": "120.00"},
             {"code": "zzfw", "name": "增值服务包", "amount": None, "premium": "160.00"}],
         "commercial_total": "4170.00", "total": "5120.00", "tag": "全面"},
    ]


async def _scene(ctx, i: int, msg: dict):
    """第 i 幕。返回是否已处理。"""
    mtype = msg.get("type", "")
    if i == 0:
        await _stream(ctx, "您好，我是车险出单助手🚗 请上传行驶证照片（正页+副页），或直接告诉我车牌号/车架号，我帮您查去年的方案～")
        await ctx.send("field_required", {"fields": [
            {"key": "vehicle_license_front", "label": "行驶证正页", "required": True},
            {"key": "vehicle_license_back", "label": "行驶证副页", "required": True}],
            "max_ask": 2, "ask_style": "upload"})
    elif i == 1:
        await ctx.send("ocr_result", {"doc_type": "vehicle_license", "success": True,
            "fields": {"plate_number": "冀A88888", "owner": "张三",
                       "vin": "LFV2A21J8N5012345", "brand_model": "大众牌SVW71416QR",
                       "register_date": "2020-05-12", "use_nature": "非营运",
                       "engine_no": "EA211012345"},
            "confidence": 0.97, "provider": "mock"})
        await _stream(ctx, "识别到您的车辆信息：车牌 冀A88888，车主 张三，2020年5月上牌的大众轿车，非营运。信息都对吗？确认后我给您推荐方案～")
    elif i == 2:
        await _stream(ctx, "查到了！您去年在人保投保：交强险+三者100万+车损，商业险2300.50元，2026-11-30到期，全年没出险，NCD能打到0.7折👍 结合您的情况推荐3套方案：")
        await _try_stage(ctx, "recommend", "mock_script")
        await ctx.send("plan_updated", {"plans": _plans(), "reason": "上年人保续保折扣最优；三者建议提到200万（城市路况人伤赔付标准上涨）"})
    elif i == 3:
        plans = _plans()
        plans[1]["items"][1] = {"code": "szx", "name": "第三者责任险", "amount": 2000000, "premium": "1560.00"}
        plans[1]["commercial_total"] = "2620.00"
        plans[1]["total"] = "3570.00"
        await ctx.send("plan_updated", {"plans": plans, "changed_plan": "B",
                                        "change_note": "三者 100万 → 200万"})
        await _stream(ctx, "好的，已把经济方案的三者险调整到200万，总价变为3570.00元（只贵了319.5元，保障翻倍，很划算）。还需要调整别的吗？")
    elif i == 4:
        await _try_stage(ctx, "confirm_identity", "mock_script")
        await _stream(ctx, "方案已锁定✅ 请上传投保人身份证正反面照片，用于实名认证～")
        await ctx.send("field_required", {"fields": [
            {"key": "id_card_front", "label": "身份证正面", "required": True},
            {"key": "id_card_back", "label": "身份证反面", "required": True}],
            "max_ask": 2, "ask_style": "upload"})
    elif i == 5:
        await ctx.send("ocr_result", {"doc_type": "id_card", "success": True,
            "fields": {"name": "张三", "id_no": "110***********1234",
                       "address": "河北省石家庄市桥西区某街道1号", "validity": "2020.01-2040.01"},
            "confidence": 0.99, "provider": "mock"})
        await _stream(ctx, "实名信息核验通过：张三（身份证 110***********1234）。正在向保司发起报价…")
        await _try_stage(ctx, "quote", "mock_script")
        await ctx.send("quote_result", {"quote_id": "Q-DEMO-001", "success": True,
            "insurer": {"code": "picc", "name": "人保财险"},
            "valid_until": "报价时间+24h（演示）",
            "items": [
                {"code": "jqx", "name": "交强险", "premium": "950.00"},
                {"code": "szx", "name": "第三者责任险", "amount": 2000000, "premium": "1880.00"},
                {"code": "csx", "name": "车损险", "amount": 135000, "premium": "1350.00"}],
            "commercial_total": "3230.00", "jqx_premium": "950.00", "total": "4180.00",
            "factors": {"ncd": 0.7, "traffic_violation": 1.0, "insurer_pricing": 0.85}})
        await _stream(ctx, "报价成功🎉 交强险950元 + 商业险3230元 = 合计4180.00元（NCD 0.7 无出险优惠已生效）。报价24小时内有效，确认无误我就提交核保～")
    elif i == 6:
        await _try_stage(ctx, "underwriting", "mock_script")
        await _stream(ctx, "正在提交人保核保…")
        await asyncio.sleep(0.8)
        await ctx.send("underwriting_result", {"underwriting_id": "U-DEMO-001",
            "status": "success", "message": "自动核保通过，无需验车"})
        await _try_stage(ctx, "payment", "uw_passed")
        await ctx.send("payment_redirect", {"order_id": "O-DEMO-001", "amount": "4180.00",
            "payment_url": settings.public_url("/pay/O-DEMO-001?ptoken=demo-sign"),
            "channels": ["wechat", "alipay"], "expires_in": 900})
        await _stream(ctx, "核保通过✅ 订单已生成（O-DEMO-001，4180.00元）。点上方链接完成支付，付完回来告诉我一声就行～")
    elif i == 7:
        await ctx.send("order_status", {"order_id": "O-DEMO-001", "status": "paid",
                                        "paid_at": dbmod.now_iso(), "channel": "wechat"})
        await _try_stage(ctx, "policy", "payment_confirmed")
        await ctx.send("policy_issued", {"policy_no": "PDAA2026130100000123",
            "insurer": {"code": "picc", "name": "人保财险"},
            "policy_period": {"start": "2026-11-11", "end": "2027-11-10"},
            "total": "4180.00",
            "pdf_url": settings.public_url("/api/files/demo-policy.pdf?exp=0&sig=demo"),
            "items_summary": [{"name": "交强险", "premium": "950.00"},
                              {"name": "第三者责任险(200万)", "premium": "1880.00"},
                              {"name": "车损险", "premium": "1350.00"}]})
        await _stream(ctx, "支付成功🎉 保单已生成：PDAA2026130100000123，保一年（2026-11-11 起）。明细PDF可以下载了。本次投保全部完成，还需要别的服务吗？")
    else:
        await _stream(ctx, "演示剧本已播完～ 新建一个会话可以重新播放。真实对话能力（LLM编排）由 C3 实现。")
    return True


async def handle(ctx, msg: dict):
    """WS 网关入口：先查关键词分支，再按剧本推进。"""
    _persist_user(ctx, msg)
    data = msg.get("data") or {}
    text = str(data.get("text") or data.get("content") or "")

    if "人工" in text:
        await ctx.send("handoff_triggered", {"reason_code": 203,
            "reason_text": "用户主动要求转人工", "queue_position": 1,
            "tip": "已为您转接人工客服，请稍等…"})
        await ctx.send("agent_paused", {"reason": "handoff"})
        return
    if "恢复" in text:
        await ctx.send("agent_resumed", {})
        await _stream(ctx, "人工客服已归还会话，我继续为您服务～")
        return
    if "报错" in text:
        await ctx.send("error", {"code": 50201, "msg": "演示：上游服务调用失败（这是 mock 错误事件）"})
        return
    if msg.get("type") == "action" and data.get("action") == "cancel_order":
        await ctx.send("order_status", {"order_id": data.get("order_id", "O-DEMO-001"),
                                        "status": "cancelled"})
        return

    st = _st(ctx.session_id)
    await _scene(ctx, st["step"], msg)
    st["step"] += 1
