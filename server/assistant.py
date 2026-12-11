"""Week 4–6 natural-language assistant with restricted tools.

The runtime language model is an authorised OpenAI-compatible chat service
configured through server/.env (never committed):

    ASSISTANT_PROVIDER=openai            # or "mock" for offline parsing tests
    ASSISTANT_BASE_URL=https://...       # OpenAI-compatible endpoint
    ASSISTANT_API_KEY=...                # stays server-side only
    ASSISTANT_MODEL=...                  # chat model name
    ASSISTANT_VISION_MODEL=...           # optional; defaults to ASSISTANT_MODEL

Two restricted tools are exposed to the model:
  * query_latest      - read existing records only (SQLite history / live RAM)
  * request_capture   - create ONE on-demand task via the Week-2 pipeline

Every tool argument is validated against the devices table and a fixed
enum before execution.  The assistant never claims "已采集成功" without a
completed task linked to a fresh observation; a submitted task is reported
as waiting, with its request_id.  Sessions keep a bounded short-term
context; cancelling a session isolates late replies by reply_id (Week 6).
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field

MAX_SESSION_TURNS = 12          # bounded short-term context (course: 有限上下文)
SESSION_TTL_S = 30 * 60
TASK_WAIT_S = 12.0              # how long chat waits for real device completion
TASK_POLL_S = 0.5

SYSTEM_PROMPT = """你是 ESP32-S3-EYE 教学开发板的中文交互助手。你只能通过两个受限工具操作：
1. query_latest：读取服务器已保存的最近观测（不会触发设备动作）。
2. request_capture：请求设备执行一次新采集（capture_full_snapshot 传感器快照，或 capture_photo 拍一张照片）。

规则：
- “查看/上次/最近的数据”用 query_latest；“重新采集/拍一张/现在测一次”用 request_capture。
- 意图含糊（不知道要读旧数据还是新采集、不知道目标设备）时，不调用工具，向用户提出一个澄清问题。
- 只能使用给定的设备列表中的 device_id；用户要求其他设备或危险动作时拒绝并说明。
- 回复必须基于工具返回的真实结果，注明数据来源（历史/实时/本次采集）、采集时间与状态。
- 任务只是 submitted/received 时，如实说“已提交，等待设备完成”，绝不说“已采集成功”。
- 数据陈旧、来源失败或无定位硬件时如实说明不足，不编造数值或坐标。
- 回答简洁，面向课堂演示。"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "query_latest",
            "description": "读取该设备最近一条已保存观测（不触发新采集）",
            "parameters": {
                "type": "object",
                "properties": {
                    "device_id": {"type": "string", "description": "目标设备标识"},
                    "prefer": {"type": "string", "enum": ["live", "history"],
                               "description": "live=内存实时快照，history=SQLite 历史记录"},
                },
                "required": ["device_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_capture",
            "description": "创建一次按需采集任务，由设备真实执行后回传",
            "parameters": {
                "type": "object",
                "properties": {
                    "device_id": {"type": "string"},
                    "task_type": {"type": "string",
                                  "enum": ["capture_full_snapshot", "capture_photo"]},
                },
                "required": ["device_id", "task_type"],
            },
        },
    },
]


@dataclass
class Session:
    session_id: str
    messages: list = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancelled_reply_ids: set = field(default_factory=set)
    active_reply_id: str | None = None


class AssistantError(Exception):
    pass


class MockProvider:
    """Deterministic structured-output stand-in for offline parsing tests.

    It exercises the same tool-call path as the real provider but is clearly
    labelled in every reply; course evidence rules count it as parsing tests
    only, never as a real model call.
    """

    name = "mock"

    def chat(self, messages: list, tools: list) -> dict:
        # If the last turn is a tool result, produce the final summary instead
        # of calling tools again (mirrors a well-behaved real model).
        if messages and messages[-1].get("role") == "tool":
            try:
                result = json.loads(messages[-1].get("content") or "{}")
            except json.JSONDecodeError:
                result = {}
            if result.get("error"):
                return {"content": f"【mock 适配器】工具被拒绝：{result.get('detail', result['error'])}"}
            if "request_id" in result:
                status = result.get("status")
                if status == "completed":
                    return {"content": f"【mock 适配器】任务 {result['request_id'][:8]} 已完成（completed），结果已关联本次请求。"}
                return {"content": f"【mock 适配器】任务 {result['request_id'][:8]} 已提交，当前状态 {status}，等待设备完成；尚不能确认采集成功。"}
            sample = result.get("sample")
            if sample:
                stale = "（数据陈旧，仅表示未更新）" if result.get("stale") else ""
                return {"content": f"【mock 适配器】来源 {result.get('source')}：温度 {sample.get('temp_c')} °C，"
                                   f"采集时间戳 {sample.get('captured_at_ms')}{stale}。"}
            return {"content": "【mock 适配器】该设备尚无已存记录。"}
        text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                text = m.get("content") or ""
                break
        device = "s3eye-001"
        for m in messages:
            if m.get("role") == "system" and "可用设备：" in (m.get("content") or ""):
                seg = m["content"].split("可用设备：", 1)[1]
                device = seg.split("\n", 1)[0].split(",")[0].strip() or device
        lower = text.lower()
        # Only the CURRENT user turn drives intent; earlier turns (including
        # tool results) must not re-trigger captures in the bounded loop.
        if any(k in text for k in ("重新采集", "再采", "测一次", "采集一次")):
            return {"tool_calls": [{"name": "request_capture",
                                    "arguments": {"device_id": device,
                                                  "task_type": "capture_full_snapshot"}}]}
        if any(k in text for k in ("拍", "照片", "photo")):
            return {"tool_calls": [{"name": "request_capture",
                                    "arguments": {"device_id": device, "task_type": "capture_photo"}}]}
        if any(k in text for k in ("查看", "上次", "最近", "温度", "数据", "状态")):
            prefer = "live" if ("实时" in text or "live" in lower) else "history"
            return {"tool_calls": [{"name": "query_latest",
                                    "arguments": {"device_id": device, "prefer": prefer}}]}
        if "越界设备" in text:
            return {"tool_calls": [{"name": "query_latest",
                                    "arguments": {"device_id": "not-in-classroom"}}]}
        return {"content": "【mock 适配器】请说明要“查看最近数据”还是“重新采集一次”，以及目标设备。"}


class OpenAIProvider:
    """OpenAI-compatible chat completions via httpx; key stays server-side."""

    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str):
        if not base_url or not api_key or not model:
            raise AssistantError("ASSISTANT_BASE_URL / ASSISTANT_API_KEY / ASSISTANT_MODEL 未配置")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    def chat(self, messages: list, tools: list) -> dict:
        import httpx
        try:
            resp = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": self.model, "messages": messages, "tools": tools,
                      "tool_choice": "auto", "temperature": 0.2},
                timeout=60.0,
            )
        except httpx.HTTPError as exc:
            raise AssistantError(f"语言服务连接失败：{exc}") from exc
        if resp.status_code != 200:
            raise AssistantError(f"语言服务返回 {resp.status_code}: {resp.text[:200]}")
        msg = resp.json()["choices"][0]["message"]
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append({"name": tc["function"]["name"], "arguments": args,
                          "id": tc.get("id", str(uuid.uuid4()))})
        if calls:
            return {"tool_calls": calls, "raw": msg}
        return {"content": msg.get("content") or "", "raw": msg}


class Assistant:
    def __init__(self, store, provider):
        self.store = store
        self.provider = provider
        self.sessions: dict[str, Session] = {}

    # ---- session handling -------------------------------------------------
    def _session(self, session_id: str | None) -> Session:
        now = time.time()
        for sid in list(self.sessions):
            if now - self.sessions[sid].updated_at > SESSION_TTL_S:
                del self.sessions[sid]
        if session_id and session_id in self.sessions:
            return self.sessions[session_id]
        sid = session_id or uuid.uuid4().hex
        self.sessions[sid] = Session(session_id=sid)
        return self.sessions[sid]

    def cancel(self, session_id: str, reply_id: str | None = None) -> dict:
        s = self.sessions.get(session_id)
        if not s:
            return {"session_id": session_id, "cancelled": False, "detail": "会话不存在或已过期"}
        rid = reply_id or s.active_reply_id
        if rid:
            s.cancelled_reply_ids.add(rid)
        s.active_reply_id = None
        return {"session_id": session_id, "cancelled": True, "reply_id": rid}

    def reply_cancelled(self, session_id: str, reply_id: str) -> bool:
        s = self.sessions.get(session_id)
        return bool(s and reply_id in s.cancelled_reply_ids)

    # ---- restricted tool execution ----------------------------------------
    def _known_devices(self) -> list[str]:
        return [d["device_id"] for d in self.store.list_devices()]

    def _exec_tool(self, name: str, args: dict) -> dict:
        devices = self._known_devices()
        device_id = args.get("device_id")
        if device_id not in devices:
            return {"error": "device_not_allowed",
                    "detail": f"设备 {device_id!r} 不在教学白名单 {devices} 内，已拒绝执行"}
        if name == "query_latest":
            prefer = args.get("prefer", "history")
            if prefer not in ("live", "history"):
                return {"error": "bad_argument", "detail": "prefer 只能是 live 或 history"}
            if prefer == "live":
                sample = self.store.latest_live(device_id)
                if sample:
                    return {"source": "live", "sample": sample,
                            "note": "内存实时快照，掉电即失；received_at_ms 为服务器接收时间"}
            rows = self.store.query(None, None, device_id, 1)
            if not rows:
                return {"source": "history", "sample": None, "note": "该设备尚无已存记录"}
            # query() sorts ASC; take the newest explicitly
            newest = self.store.query(None, None, device_id, 100000)[-1]
            age_ms = int(time.time() * 1000) - (newest["captured_at_ms"] or newest["received_at_ms"])
            return {"source": "history", "sample": newest, "age_ms": age_ms,
                    "stale": age_ms > 30_000,
                    "note": "历史查询不触发设备动作；stale=true 表示数据超过30秒未更新"}
        if name == "request_capture":
            task_type = args.get("task_type")
            if task_type not in ("capture_full_snapshot", "capture_photo"):
                return {"error": "bad_argument", "detail": "task_type 越界"}
            task = self.store.create_task(device_id, task_type)
            rid = task["request_id"]
            deadline = time.time() + TASK_WAIT_S
            while time.time() < deadline:
                time.sleep(TASK_POLL_S)
                current = next((t for t in self.store.list_tasks(device_id)
                                if t["request_id"] == rid), None)
                if current and current["status"] in ("completed", "failed", "timeout"):
                    out = {"request_id": rid, "status": current["status"], "task": current}
                    if current["status"] == "completed" and current.get("telemetry_id"):
                        rows = self.store.query(None, None, device_id, 100000)
                        obs = next((r for r in rows if r["id"] == current["telemetry_id"]), None)
                        out["observation"] = obs
                    if current["status"] == "completed" and current.get("photo_id"):
                        out["photo_id"] = current["photo_id"]
                    return out
            current = next((t for t in self.store.list_tasks(device_id)
                            if t["request_id"] == rid), task)
            return {"request_id": rid, "status": current["status"],
                    "note": "任务已创建但设备尚未在等待窗口内完成；这不是采集成功，可稍后用 request_id 查询"}
        return {"error": "unknown_tool", "detail": f"工具 {name} 不在受限列表内"}

    # ---- one chat turn ------------------------------------------------------
    def chat(self, session_id: str | None, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            raise AssistantError("输入为空")
        if len(text) > 2000:
            raise AssistantError("输入过长（>2000字符）")
        s = self._session(session_id)
        reply_id = uuid.uuid4().hex
        s.active_reply_id = reply_id
        devices = self._known_devices() or ["s3eye-001"]
        system = SYSTEM_PROMPT + "\n可用设备：" + ",".join(devices)
        if not s.messages:
            s.messages.append({"role": "system", "content": system})
        else:
            s.messages[0] = {"role": "system", "content": system}
        s.messages.append({"role": "user", "content": text})
        tool_trace: list[dict] = []
        content = ""
        try:
            for _ in range(4):   # bounded tool loop
                out = self.provider.chat(s.messages, TOOLS)
                if "tool_calls" not in out:
                    content = out.get("content") or ""
                    s.messages.append({"role": "assistant", "content": content})
                    break
                # record the assistant tool-call turn in provider-neutral form
                s.messages.append({"role": "assistant", "content": None,
                                   "tool_calls": [{"id": c.get("id", str(uuid.uuid4())),
                                                   "type": "function",
                                                   "function": {"name": c["name"],
                                                                "arguments": json.dumps(c["arguments"],
                                                                                        ensure_ascii=False)}}
                                                  for c in out["tool_calls"]]})
                for c in out["tool_calls"]:
                    result = self._exec_tool(c["name"], c["arguments"])
                    tool_trace.append({"tool": c["name"], "arguments": c["arguments"],
                                       "result_summary": {k: v for k, v in result.items()
                                                          if k in ("source", "status", "request_id",
                                                                   "error", "stale", "age_ms", "photo_id")}})
                    s.messages.append({"role": "tool",
                                       "tool_call_id": c.get("id", ""),
                                       "content": json.dumps(result, ensure_ascii=False, default=str)})
            else:
                content = "工具调用轮数达到上限，已停止；请换个更明确的说法。"
        except AssistantError as exc:
            s.messages.append({"role": "assistant", "content": f"[服务不可用] {exc}"})
            s.updated_at = time.time()
            return {"session_id": s.session_id, "reply_id": reply_id,
                    "status": "provider_unavailable", "reply": f"语言服务暂不可用：{exc}。文字查询按钮仍可直接使用。",
                    "provider": self.provider.name, "tool_trace": tool_trace}
        # bounded context
        if len(s.messages) > MAX_SESSION_TURNS * 2 + 1:
            s.messages = [s.messages[0]] + s.messages[-(MAX_SESSION_TURNS * 2):]
        s.updated_at = time.time()
        cancelled = reply_id in s.cancelled_reply_ids
        return {"session_id": s.session_id, "reply_id": reply_id,
                "status": "cancelled" if cancelled else "ok",
                "reply": content, "provider": self.provider.name,
                "tool_trace": tool_trace,
                "mock_notice": "mock 适配器输出，仅用于解析测试，不计入真实模型调用证据"
                               if self.provider.name == "mock" else None}


def build_assistant(store, env: dict | None = None) -> Assistant:
    import os
    env = env if env is not None else os.environ
    provider_name = (env.get("ASSISTANT_PROVIDER") or "mock").lower()
    if provider_name == "openai":
        provider = OpenAIProvider(env.get("ASSISTANT_BASE_URL", ""),
                                  env.get("ASSISTANT_API_KEY", ""),
                                  env.get("ASSISTANT_MODEL", ""))
    else:
        provider = MockProvider()
    return Assistant(store, provider)