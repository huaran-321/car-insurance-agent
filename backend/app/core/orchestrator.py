"""C3 编排器：七阶段状态机 × DeepSeek Function Calling × 知识库注入。
职责：WS 消息 → 归一化 → 组装 system prompt（常驻规则+按消息检索注入）→
LLM 多轮工具循环（tools.py 硬校验兜底）→ 流式 agent_message + 落库 + 审计。
无 DEEPSEEK_API_KEY 且 MOCK_WS=0 时回落 mock_ws 剧本，保证演示不断链。"""
import asyncio
import json
import logging

from app.shared import audit
from app.shared import db as dbmod
from app.shared import kb
from app.shared.config import settings
from app.shared.errors import ApiError

from . import llm, state_machine as sm, tools

log = logging.getLogger("core.orchestrator")

MAX_TOOL_ROUNDS = 6        # 单条消息最多 6 轮工具循环，防 LLM 死循环
HISTORY_LIMIT = 24         # 注入最近 24 条历史消息
HISTORY_MAX_CHARS = 600    # 单条历史截断，防止超长粘贴把上下文撑爆

PERSONA = """你是"车险出单智能体"，服务保险业务员和车主，覆盖车险出单七阶段：
1收集信息 → 2智能推荐 → 3确认方案+身份证 → 4报价 → 5核保 → 6支付 → 7出单。
你的行为准则（硬约束，违反即错误）：
- 业务员口语必须翻译成标准术语并复述确认（如"交三"→交强险+三者险）。
- 一次最多追问3个字段；能查不问（有车牌/车架号先调 query_history）。
- 险种组合、三者保额、起保日绝不允许替用户默认，必须用户明确给出。
- 金额一律使用报价工具返回的数字，禁止自己编算。
- OCR结果必须口语化复述给用户确认；识别失败2次转人工。
- 每个阶段完成后才引导下一步；用户改方案就重新 make_plans。
- 超出车险知识边界、用户投诉、明确要求人工时调 request_handoff。
- 回复用中文口语，简洁友好，带适当emoji，每次不超过150字（报价明细复述除外）。"""

STAGE_GUIDE = {
    "collect_info": "当前阶段=收集信息。目标：拿到车辆信息（新车→引导上传行驶证正副页并调 ocr_recognize；老用户→要车牌/车架号调 query_history）。信息齐后与用户确认险种组合、三者保额档位、起保日，再调 make_plans。缺什么用 save_fields 的 ask_next 追问（≤3个）。老用户已查到上年保单、且明确说'沿用上年方案/就按去年那样买'时，**不要反问确认、不要复述后再问，直接调 make_plans(carry_over=true)**——它会跳过比价并进入身份证上传（需求允许老用户跳过智能推荐）。复述核对放在调用工具的同一轮回复里。",
    "recommend": "当前阶段=智能推荐。已有方案存于会话。目标：对比讲解方案，响应用户自然语言修改（改保额/换保司→重新 make_plans）。用户一旦选定方案（点按钮或口头说'选A''就这个''确认'），立即调用 confirm_plan——它会锁定方案并自动向用户弹出身份证上传卡；禁止只口头让用户上传身份证而不调 confirm_plan。",
    "confirm_identity": "当前阶段=确认方案+实名。目标：确认身份证已上传并 ocr_recognize 识别、复述核验，然后调 create_quote 正式报价。",
    "quote": "当前阶段=报价。目标：复述报价明细（交强/商业/合计/系数/有效期24h），用户确认后调 submit_underwriting。用户要改方案→重新 make_plans（会回退阶段）。",
    "underwriting": "当前阶段=核保。等待/处理核保结果：需补验车材料→引导上传后再次 submit_underwriting；拒绝→解释原因并可 request_handoff。",
    "payment": "当前阶段=支付。订单与支付链接已推送。用户说付完了→调 confirm_payment 核验；不要凭空宣布支付成功。",
    "policy": "当前阶段=出单（终态）。保单已生成。可回答保单相关问题、引导下载PDF；新需求提示开新会话。",
}


# ---------- 消息归一化与落库 ----------

def _persist(ctx, role: str, content: str, msg_type: str = "text", meta: dict | None = None):
    ctx.conn.execute(
        "INSERT INTO messages(session_id,role,content,msg_type,meta,request_id,created_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (ctx.session_id, role, content[:2000], msg_type,
         json.dumps(meta or {}, ensure_ascii=False), ctx.request_id, dbmod.now_iso()))
    ctx.conn.commit()


def _normalize(msg: dict) -> tuple[str, dict]:
    """WS 入站消息 → (给LLM看的文本, 落库meta)。"""
    mtype = msg.get("type", "")
    data = msg.get("data") or {}
    if mtype == "user_message":
        return str(data.get("content") or data.get("text") or ""), {}
    if mtype == "file_uploaded":
        kind = str(data.get("kind") or "")
        doc_type = str(data.get("doc_type") or "")
        if kind.startswith("inspection") or doc_type.startswith("inspection"):
            return (f"[系统事件] 用户上传了验车补充材料，file_id={data.get('file_id')}，"
                    f"kind={kind}。请立即调用 submit_materials 提交核保复核，不要调用 ocr_recognize。",
                    {"file_id": data.get("file_id"), "kind": kind})
        label = {"vehicle_license_front": "行驶证正页", "vehicle_license_back": "行驶证副页",
                 "id_card_front": "身份证正面", "id_card_back": "身份证反面"}.get(
            kind, kind or "文件")
        return (f"[系统事件] 用户上传了{label}，file_id={data.get('file_id')}，"
                f"kind={kind}。请立即调用 ocr_recognize 识别。",
                {"file_id": data.get("file_id"), "kind": kind})
    if mtype == "form_submit":
        return ("[系统事件] 用户提交了表单字段：" +
                json.dumps(data.get("fields") or {}, ensure_ascii=False) +
                "。请调用 save_fields 保存并复述确认。", {"fields": data.get("fields")})
    return str(data.get("content") or ""), {}


# ---------- system prompt 组装 ----------

def _history(conn, sid) -> list:
    # 只取 msg_type='text' 会漏掉编排器落库的 user_message（实测 259 条），LLM 因此看不到
    # 用户刚才说过什么，"就按上年方案"这类指代会失效
    rows = dbmod.qa(conn,
        "SELECT role,content FROM messages WHERE session_id=? AND role IN('user','assistant')"
        " AND (msg_type IN('text','user_message') OR msg_type IS NULL) AND content!=''"
        " ORDER BY id DESC LIMIT ?", (sid, HISTORY_LIMIT))
    out = [{"role": r["role"], "content": (r["content"] or "")[:HISTORY_MAX_CHARS]}
           for r in reversed(rows)]
    return out


def _system_prompt(conn, sess, user_text: str) -> str:
    sid = sess["id"]
    cf = tools._cf(conn, sid)
    collected = {k: v for k, v in cf.items() if not k.startswith("_")}
    if collected.get("id_no"):
        collected["id_no"] = audit.mask_id_no(str(collected["id_no"]))

    parts = [PERSONA, "", "## 当前会话状态",
             f"会话id: {sid}  阶段: {sess['stage']}  角色: {sess.get('role_label', '用户')}",
             "已收集字段(JSON): " + json.dumps(collected, ensure_ascii=False),
             ""]
    hist = cf.get("_history")
    if hist:
        parts.append("上年保单查询结果: " + json.dumps(
            {k: v for k, v in hist.items() if k != "raw"}, ensure_ascii=False))
    if cf.get("_plans"):
        parts.append("已生成方案: " + json.dumps(
            [{"plan_id": p["plan_id"], "insurer": p["insurer"]["name"],
              "items": [i["name"] + (f"({i['amount']//10000}万)" if i.get("amount") else "")
                        for i in p["items"]], "total": p["total"]} for p in cf["_plans"]],
            ensure_ascii=False))
    if cf.get("_quote"):
        q = cf["_quote"]
        parts.append(f"当前报价: quote_id={q['quote_id']} 合计={q['total']}元 有效期至={q['valid_until']}")
    if cf.get("_order"):
        parts.append("当前订单: " + json.dumps(cf["_order"], ensure_ascii=False))
    if cf.get("_policy"):
        parts.append("已出保单: " + json.dumps(cf["_policy"], ensure_ascii=False))

    parts += ["", "## 阶段指令", STAGE_GUIDE.get(sess["stage"], "")]

    # 知识库注入（C2）：险种表+收集规则常驻；场景全量；按用户话术检索注入
    parts += ["", "## 险种口语对照（常驻）", kb.coverage_system_block(conn)]
    parts += ["", "## 收集规则（常驻，硬约束）", kb.rules_system_block(conn)]
    scenes = dbmod.qa(conn, "SELECT colloquial, guidance FROM scenes ORDER BY scene_key")
    if scenes:
        parts += ["", "## 场景口语速查（常驻）"] + \
            [f"- {s['colloquial']}：{s['guidance']}" for s in scenes]
    hit = kb.lookup_block(conn, user_text)
    if hit:
        parts += ["", "## 与本条消息相关的知识（检索注入）", hit]
    cpb = kb.cp_block(conn, user_text)
    if cpb:
        parts += ["", "## 标准话术参考（含禁止回答事项）", cpb]

    parts += ["", "## 工具纪律",
              "- 只通过工具改数据：保存字段=save_fields，识别影像=ocr_recognize，查历史=query_history，出方案=make_plans，确认方案弹上传卡=confirm_plan，正式报价=create_quote，核保=submit_underwriting，补交验车材料=submit_materials，重新报价=refresh_quote，核验支付=confirm_payment，转人工=request_handoff。",
              "- 工具返回 ok=false 时，把 error 里的要求转达给用户或按 hint 处理，禁止绕过工具硬编。",
              "- 阶段推进由工具/前端 action 自动完成，你不要声称已推进阶段。"]
    return "\n".join(parts)


# ---------- action 确定性处理（不经 LLM） ----------

async def _handle_action(ctx, sess, data: dict) -> bool:
    """返回 True 表示已处理完毕（不再进 LLM）。"""
    act = str(data.get("action") or data.get("type") or "")
    conn, sid = ctx.conn, ctx.session_id

    if act == "confirm_plan":
        await tools.confirm_plan_flow(ctx)
        await _say(ctx, "方案已锁定✅ 请上传投保人身份证正反面照片，用于实名认证～")
        return True

    if act == "confirm_quote":
        out = await tools.execute(ctx, "submit_underwriting", {})
        if out.get("already_notified"):
            # 重复点击「确认报价」：卡片和话术都发过了，静默返回，不再刷屏
            return True
        if out.get("status") == "pass":
            await _say(ctx, "核保通过✅ 订单已生成，点上方链接完成支付，付完回来告诉我一声～")
        elif out.get("status") == "need_material":
            await _say(ctx, "核保要求补充验车材料📷 请按上方要求上传照片/视频，传完我立刻重新提交核保。")
        else:
            await _say(ctx, "核保未通过：" + str(out.get("reason") or out.get("error") or "未知原因") +
                       "。需要我帮您转人工协助吗？")
        return True

    if act == "resume_handoff":
        if (ctx.user or {}).get("role") == "user":
            await _say(ctx, "会话已转交人工客服，恢复服务需由客服在后台操作，请稍候～")
            return True
        conn.execute("UPDATE sessions SET status='active', updated_at=? WHERE id=?",
                     (dbmod.now_iso(), sid))
        conn.execute("UPDATE handoffs SET status='closed', closed_at=? WHERE session_id=? AND status='waiting'",
                     (dbmod.now_iso(), sid))
        conn.commit()
        audit.emit("handoff_closed", actor=ctx.user.get("username", "user"), session_id=sid,
                   summary="人工挂起解除", detail=None, request_id=ctx.request_id, conn=None)
        await ctx.send("handoff_closed", {"session_id": sid})
        await ctx.send("agent_resumed", {})
        await _say(ctx, "智能体已恢复服务，我们继续～")
        return True

    if act == "confirm_payment_done":
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        out2 = await tools.execute(ctx, "confirm_payment",
                                   {"order_id": payload.get("order_id") or ""})
        if out2.get("paid"):
            await _say(ctx, f"支付确认成功✅ 保单已生成：{out2.get('policy_no', '')}，"
                            "可在上方保单卡片查看明细并下载PDF～")
        elif out2.get("ok"):
            await _say(ctx, "还没有查到您的支付到账记录哦～ 请在收银台完成支付后再告诉我。")
        else:
            await _say(ctx, "核验支付时遇到问题：" + str(out2.get("error") or "未知错误"))
        return True

    if act == "request_quote":
        out2 = await tools.execute(ctx, "refresh_quote", {})
        if out2.get("ok"):
            await _say(ctx, f"已重新报价✅ 新合计 {out2.get('total')} 元，"
                            "请查看新报价卡片，确认后点击『确认报价』。")
        else:
            await _say(ctx, "重新报价失败：" + str(out2.get("error") or "请稍后再试"))
        return True
    return False


def _quick_replies(sess: dict) -> list[str]:
    """阶段化快捷选项（前端渲染成选择题按钮，用户仍可自由打字）。"""
    try:
        cf = json.loads(sess.get("collected_fields") or "{}")
    except (ValueError, TypeError):
        cf = {}
    stage = sess.get("stage")
    plans = cf.get("_plans") or []
    if stage == "collect_info":
        out = ["我要续保", "我要新车上牌", "三者保200万", "转人工"]
    elif stage == "recommend":
        out = [f"选方案{p.get('plan_id')}：{p.get('insurer')}" for p in plans[:3]]
        out += ["三者改300万", "换一组方案"]
    elif stage == "confirm_identity":
        out = ["身份证已上传，请识别", "稍后再传"]
    elif stage == "quote":
        out = ["确认报价", "三者改300万", "起保日改明天"]
    elif stage == "underwriting":
        out = ["验车材料已上传", "转人工协助"]
    elif stage == "payment":
        out = ["我付完了", "支付遇到问题"]
    else:
        out = ["查看保单明细", "结束会话"]
    return out[:4]


async def _say(ctx, text: str):
    """整体一条 agent_message（done=false 全文 + done 收尾），并落库。"""
    await ctx.send("agent_message", {"delta": text, "done": False})
    sess = dbmod.row_dict(dbmod.q1(ctx.conn,
        "SELECT id,user_id,plate,title,stage,status,collected_fields FROM sessions WHERE id=?",
        (ctx.session_id,))) or {}
    await ctx.send("agent_message", {"delta": "", "done": True,
                                     "quick_replies": _quick_replies(sess)})
    _persist(ctx, "assistant", text, "text")


# ---------- 主入口 ----------

_session_locks: dict = {}   # session_id -> asyncio.Lock：同会话消息串行化，防并发竞态


async def handle_message(ctx, msg: dict):
    lock = _session_locks.setdefault(ctx.session_id, asyncio.Lock())
    async with lock:
        return await _handle_message(ctx, msg)


async def _handle_message(ctx, msg: dict):
    mtype = msg.get("type", "")
    data = msg.get("data") or {}
    conn, sid = ctx.conn, ctx.session_id

    sess = dbmod.row_dict(dbmod.q1(conn,
        "SELECT id,user_id,plate,title,stage,status,collected_fields FROM sessions WHERE id=?",
        (sid,)))
    if sess is None:
        raise ApiError(40401, "会话不存在")

    # 上传文件与会话关联（前端只传文件本体，session_id/kind 由 WS 事件补齐）
    if mtype == "file_uploaded" and data.get("file_id"):
        conn.execute("UPDATE files SET session_id=?, kind=? WHERE id=?",
                     (sid, str(data.get("kind") or "generic"), str(data["file_id"])))
        conn.commit()

    # 9.8 转人工挂起：不自动应答（resume_handoff 除外）
    if sess["status"] == "handoff":
        act = str(data.get("action") or data.get("type") or "")
        if not (mtype == "action" and act == "resume_handoff"):
            # 前端发的是 {text}，_normalize 兼容 content/text —— 这里必须一致，
            # 否则挂起期间每条消息都落库成空串，客服面板全部过滤掉（=“客服收不到消息”）
            content = str(data.get("content") or data.get("text") or "").strip()
            _persist(ctx, "user", content[:500], mtype)
            audit.emit("user_message", actor="user", session_id=sid,
                       summary="挂起期间收到消息（实时转达人工客服，不自动应答）", detail=None,
                       request_id=ctx.request_id, conn=None)
            # 实时推送给正在旁观该会话的客服（前端仅 operator 角色渲染，避免用户自己重复看到）
            if mtype == "user_message" and content:
                await ctx.send("handoff_user_message",
                               {"content": content[:500], "sender": "user",
                                "ts": dbmod.now_iso()})
            await ctx.send("agent_paused", {"reason": "handoff"})
            return

    # 无 LLM 凭据 → 回落剧本模式（MOCK_WS=0 但没配 key 的兜底，保证演示）
    if not llm.llm_available():
        log.warning("DeepSeek 未配置，orchestrator 回落 mock_ws 剧本")
        from . import mock_ws
        await mock_ws.handle(ctx, msg)
        return

    if mtype == "action" and await _handle_action(ctx, sess, data):
        return

    user_text, meta = _normalize(msg)
    if not user_text:
        return
    _persist(ctx, "user", user_text, mtype, meta)
    audit.emit("user_message", actor="user", session_id=sid,
               summary=audit.mask_text(user_text[:80]), detail={"type": mtype},
               request_id=ctx.request_id, conn=None)

    messages = [{"role": "system", "content": _system_prompt(conn, sess, user_text)}]
    messages += _history(conn, sid)
    if messages[-1].get("content") != user_text:
        messages.append({"role": "user", "content": user_text})

    from .ws_gateway import hub   # 延迟导入避免循环（ws_gateway→orchestrator→tools）

    def on_delta(tok: str):
        hub.send_event_threadsafe(sid, "agent_message", {"delta": tok, "done": False})

    reply_parts = []
    used_tools = []
    for _ in range(MAX_TOOL_ROUNDS):
        result = await asyncio.to_thread(
            llm.chat, messages, tools.TOOLS_SPEC, on_delta,
            0.3, ctx.request_id, sid, ctx.user.get("username", "user"))
        content = result.get("content") or ""
        if content:
            reply_parts.append(content)
        tcs = result.get("tool_calls") or []
        if not tcs:
            break
        messages.append({"role": "assistant", "content": content or None,
                         "tool_calls": [{"id": t["id"], "type": "function",
                                         "function": {"name": t["name"],
                                                      "arguments": json.dumps(t["arguments"], ensure_ascii=False)}}
                                        for t in tcs]})
        for t in tcs:
            used_tools.append(t["name"])
            out = await tools.execute(ctx, t["name"], t["arguments"])
            messages.append({"role": "tool", "tool_call_id": t["id"],
                             "content": json.dumps(out, ensure_ascii=False)})
        # 工具改完状态后刷新 system prompt 里的会话状态（下一轮 LLM 看到最新事实）
        sess = dbmod.row_dict(dbmod.q1(conn,
            "SELECT id,user_id,plate,title,stage,status,collected_fields FROM sessions WHERE id=?",
            (sid,)))
        messages[0] = {"role": "system", "content": _system_prompt(conn, sess, user_text)}
    else:
        log.warning("session %s 工具循环达上限 %s 轮", sid, MAX_TOOL_ROUNDS)

    reply = "\n".join(p for p in reply_parts if p).strip()
    sess = dbmod.row_dict(dbmod.q1(conn,
        "SELECT id,user_id,plate,title,stage,status,collected_fields FROM sessions WHERE id=?",
        (sid,))) or sess
    await ctx.send("agent_message", {"delta": "", "done": True,
                                     "quick_replies": _quick_replies(sess)})
    if reply:
        _persist(ctx, "assistant", reply, "text")
        audit.emit("agent_message", actor="agent", session_id=sid,
                   summary=reply[:80], detail={"tools": used_tools},
                   request_id=ctx.request_id, conn=None)
