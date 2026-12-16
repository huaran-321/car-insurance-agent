"""DeepSeek 客户端（契约 9.4：流式，首 token 30s / 总 120s；9.1：50201 自动重试 1 次）。
同步实现（httpx.Client），编排层经 asyncio.to_thread 调用。
MOCK_LLM=1 或未配 key → llm_available()=False，编排层应回落 mock_ws 剧本（ws_gateway 已处理 MOCK_WS）。
每次调用 emit llm_call 审计（契约 13.2，消息只存前 200 字，契约 13.4）。
"""
import json
import logging
import time

import httpx

from app.shared import audit
from app.shared.config import settings
from app.shared.errors import ApiError

log = logging.getLogger("llm")

CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 30.0      # 首 token / chunk 间隔
TOTAL_TIMEOUT = 120.0    # 单次调用总时长


def llm_available() -> bool:
    return (not settings.MOCK_LLM) and bool(settings.DEEPSEEK_API_KEY)


def chat(messages: list[dict], tools: list[dict] | None = None,
         on_delta=None, temperature: float = 0.3,
         request_id: str | None = None, session_id: str | None = None,
         actor: str = "system") -> dict:
    """流式对话+function calling。
    返回 {"content": str|None, "tool_calls": [{"id","name","arguments":dict}],
           "usage": {...}, "finish_reason": str}
    on_delta(text) 每收到一个增量调用一次（编排层转 WS agent_message delta）。"""
    if not llm_available():
        raise ApiError(50001, "LLM 不可用：MOCK_LLM=1 或未配置 DEEPSEEK_API_KEY，请走 MOCK_WS=1 剧本")
    payload = {
        "model": settings.DEEPSEEK_MODEL,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": temperature,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    last_err: Exception | None = None
    emitted = False

    def _on_delta(text: str):
        nonlocal emitted
        emitted = True
        if on_delta:
            on_delta(text)

    for attempt in (1, 2):  # 契约 9.1：上游异常自动重试 1 次；已吐字则不重试（防重复文本）
        t0 = time.time()
        try:
            result = _stream_once(payload, _on_delta, t0)
            _audit_llm(result, messages, time.time() - t0, attempt, request_id, session_id, actor)
            return result
        except ApiError:
            raise
        except Exception as exc:
            last_err = exc
            log.warning("llm attempt %d failed: %s", attempt, exc)
            if emitted:
                break
    raise ApiError(50201, "上游 LLM 服务异常" + ("（输出中途断流）" if emitted else "（已自动重试1次）")
                   + ": " + str(last_err)[:120])


def _stream_once(payload: dict, on_delta, t0: float) -> dict:
    content_parts: list[str] = []
    tool_calls: dict[int, dict] = {}
    usage: dict = {}
    finish_reason = None
    url = settings.DEEPSEEK_BASE_URL.rstrip("/") + "/chat/completions"
    headers = {"Authorization": "Bearer " + settings.DEEPSEEK_API_KEY}
    with httpx.Client(timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT)) as client:
        with client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code != 200:
                body = resp.read().decode("utf-8", "replace")[:300]
                raise RuntimeError(f"HTTP {resp.status_code}: {body}")
            for line in resp.iter_lines():
                if time.time() - t0 > TOTAL_TIMEOUT:
                    raise RuntimeError("total timeout 120s exceeded")
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for ch in chunk.get("choices", []):
                    delta = ch.get("delta") or {}
                    if ch.get("finish_reason"):
                        finish_reason = ch["finish_reason"]
                    piece = delta.get("content")
                    if piece:
                        content_parts.append(piece)
                        if on_delta:
                            on_delta(piece)
                    for tc in delta.get("tool_calls") or []:
                        slot = tool_calls.setdefault(tc.get("index", 0),
                                                     {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
    calls = []
    for _, slot in sorted(tool_calls.items()):
        args_raw = slot["arguments"] or "{}"
        try:
            args = json.loads(args_raw)
        except json.JSONDecodeError:
            args = {"_raw": args_raw}
        calls.append({"id": slot["id"] or "call_" + str(len(calls)),
                      "name": slot["name"], "arguments": args, "_raw": args_raw})
    return {"content": "".join(content_parts) or None, "tool_calls": calls,
            "usage": usage, "finish_reason": finish_reason or "stop"}


def _audit_llm(result: dict, messages: list[dict], duration: float,
               attempt: int, request_id, session_id, actor) -> None:
    u = result.get("usage") or {}
    last_user = next((m.get("content", "") for m in reversed(messages)
                      if m.get("role") == "user"), "")
    detail = {
        "model": settings.DEEPSEEK_MODEL,
        "prompt_tokens": u.get("prompt_tokens", 0),
        "completion_tokens": u.get("completion_tokens", 0),
        "total_tokens": u.get("total_tokens", 0),
        "duration_ms": int(duration * 1000),
        "finish_reason": result.get("finish_reason"),
        "attempt": attempt,
        "n_tools": len(result.get("tool_calls") or []),
        "user_msg_head": str(last_user)[:200],  # 契约 13.4
        "reply_head": (result.get("content") or "")[:200],
    }
    try:
        audit.emit("llm_call", actor=actor, session_id=session_id,
                   summary="LLM调用 tokens=" + str(detail["total_tokens"]),
                   detail=detail, request_id=request_id)
    except Exception as exc:  # 审计失败不阻断主链路
        log.warning("audit llm_call failed: %s", exc)
