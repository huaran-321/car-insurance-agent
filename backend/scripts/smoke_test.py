"""冒烟测试（契约 12.8 四步 + mock_ws 全剧本回放验证）。
先起服务：uvicorn app.main:app --port 8000 --workers 1，再跑：python scripts/smoke_test.py
可用 SMOKE_BASE 指定后端地址（如 http://192.168.1.50:8000）。"""
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

import httpx
import websockets

try:  # Windows GBK 控制台下中文/emoji 输出
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.getenv("SMOKE_BASE", "http://127.0.0.1:8000")
EXPECT_EVENTS = {"connected", "agent_message", "field_required", "ocr_result",
                 "stage_changed", "plan_updated", "quote_result",
                 "underwriting_result", "payment_redirect", "order_status",
                 "policy_issued"}


async def collect(ws, quiet_seconds=1.5, hard_cap=6.0):
    """收事件直到 quiet_seconds 内无新消息。"""
    got, elapsed = [], 0.0
    while elapsed < hard_cap:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=quiet_seconds)
            got.append(json.loads(raw))
            elapsed = 0.0
        except asyncio.TimeoutError:
            break
        except websockets.ConnectionClosed:
            break
        elapsed += quiet_seconds
    return got


async def main() -> int:
    failures = []
    async with httpx.AsyncClient(base_url=BASE, timeout=10) as http:
        # 1. healthz
        r = await http.get("/api/healthz")
        hz = r.json().get("data") or r.json()
        if r.status_code != 200 or hz.get("db") != "ok":
            failures.append(f"healthz: {r.status_code} {r.text[:120]}")
        else:
            print("[1/6] healthz OK:", json.dumps(hz.get("mock"), ensure_ascii=False))

        # 2. login
        r = await http.post("/api/auth/login", json={"username": "user01", "password": "123456"})
        if r.status_code != 200 or r.json().get("code") != 0:
            print("FATAL login failed:", r.status_code, r.text[:200]); return 1
        token = r.json()["data"]["token"]
        print("[2/6] login OK (user01)")
        h = {"Authorization": "Bearer " + token, "X-Request-Id": "smoke-" + uuid.uuid4().hex[:6]}

        # 3. create session + state
        r = await http.post("/api/sessions", headers=h, json={"plate": "冀A88888"})
        sid = r.json()["data"]["id"]
        r2 = await http.get(f"/api/sessions/{sid}/state", headers=h)
        stage = r2.json()["data"]["stage"]
        if stage != "collect_info":
            failures.append(f"initial stage={stage}")
        print(f"[3/6] session OK: id={sid} title={r.json()['data']['title']} stage={stage}")

        # 4. WS connect + play full script (9 inputs cover scenes 0..8)
        ws_url = BASE.replace("http://", "ws://") + f"/ws/chat/{sid}?token={token}"
        seen_types = set()
        env_count = 0
        last_mid = 0
        async with websockets.connect(ws_url) as ws:
            inputs = [
                {"type": "user_message", "data": {"text": "我要给冀A88888续保"}},
                {"type": "file_uploaded", "data": {"file_id": "fake1", "kind": "vehicle_license_front"}},
                {"type": "user_message", "data": {"text": "信息没错"}},
                {"type": "user_message", "data": {"text": "三者改200万"}},
                {"type": "action", "data": {"action": "confirm_plan", "plan_id": "A"}},
                {"type": "file_uploaded", "data": {"file_id": "fake2", "kind": "id_card_front"}},
                {"type": "action", "data": {"action": "confirm_quote", "quote_id": "Q-DEMO-001"}},
                {"type": "user_message", "data": {"text": "我付完了"}},
                {"type": "user_message", "data": {"text": "人工"}},
            ]
            first = True
            for msg in inputs:
                msg["request_id"] = uuid.uuid4().hex[:12]
                await ws.send(json.dumps(msg, ensure_ascii=False))
                events = await collect(ws)
                if first:
                    # connected 事件在第一条消息前就会到达
                    first = False
                for e in events:
                    env_count += 1
                    seen_types.add(e["type"])
                    last_mid = max(last_mid, e.get("mid", 0))
                print(f"    input {msg['type']:14s} -> {len(events):2d} events: "
                      + ",".join(sorted({e['type'] for e in events})))

            # 5. ping/pong + request_id 去重 + resume
            await ws.send(json.dumps({"type": "ping"}))
            evs = await collect(ws, quiet_seconds=1.0, hard_cap=2.0)
            if not any(e["type"] == "pong" for e in evs):
                failures.append("ping: no pong")
            dup_rid = uuid.uuid4().hex[:12]
            await ws.send(json.dumps({"type": "user_message", "data": {"text": "x"}, "request_id": dup_rid}))
            n1 = len(await collect(ws, quiet_seconds=1.0, hard_cap=3.0))
            await ws.send(json.dumps({"type": "user_message", "data": {"text": "x"}, "request_id": dup_rid}))
            n2 = len(await collect(ws, quiet_seconds=1.0, hard_cap=3.0))
            if n2 != 0:
                failures.append(f"dedup failed: duplicate request_id produced {n2} events")
            await ws.send(json.dumps({"type": "resume", "data": {"last_message_id": last_mid - 3}}))
            replay = await collect(ws, quiet_seconds=1.0, hard_cap=3.0)
            if len(replay) < 1:
                failures.append(f"resume replayed {len(replay)} events (expected >=1)")
            print(f"[5/6] ping/pong OK · dedup OK(重发0事件) · resume 补发 {len(replay)} 条")

        print(f"[4/6] ws script OK: {env_count} envelopes, types={len(seen_types)}")
        missing = EXPECT_EVENTS - seen_types
        if missing:
            failures.append(f"missing event types: {sorted(missing)}")
        if "stage_changed" in seen_types:
            pass

        # 6. messages persisted + final stage
        r3 = await http.get(f"/api/sessions/{sid}/messages", headers=h)
        msgs = r3.json()["data"]
        r4 = await http.get(f"/api/sessions/{sid}/state", headers=h)
        final_stage = r4.json()["data"]["stage"]
        if final_stage != "policy":
            failures.append(f"final stage={final_stage}, expected policy")
        if len(msgs) < 10:
            failures.append(f"messages persisted={len(msgs)}, expected >=10")
        print(f"[6/6] persistence OK: messages={len(msgs)} final_stage={final_stage}")

    if failures:
        print("\nSMOKE FAIL:")
        for f in failures:
            print("  -", f)
        return 1
    print("\nSMOKE PASS ✅  契约 12.8 四步 + mock 剧本全事件 + 去重/续传/落库 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
