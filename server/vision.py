"""Week 8-9 vision analysis, user correction and proactive prompting.

Baseline task (course-mandated): frame usability / occlusion judgement on the
240x240 BMP uploaded by a capture_photo task.  A real OpenAI-compatible
vision model is called server-side; results keep label, raw score,
score_type and model version so an uncalibrated score is never presented as
a real-world accuracy.  Low-confidence or unknown output becomes an explicit
"cannot determine" (拒识), never an invented fact.

Week 9: an unusable frame raises ONE proactive prompt ("retake?") per device
with a cooldown; the user can confirm, ignore or correct, and Week 12
preferences can silence or restore these prompts.  All decisions are stored
so before/after reminder counts can be compared from real records.
"""
from __future__ import annotations

import base64
import json
import struct
import time
import uuid
import zlib
from pathlib import Path

VISION_PROMPT = """请判断这张图片作为环境照片是否可用。镜头被遮挡、全黑、严重模糊都算不可用。
只输出JSON：{"usable":true/false,"label":"clear"|"occluded"|"dark"|"blurred"|"unknown",
"score":0到1,"reason":"一句中文"}
score 是你对该判断的原始置信度（未经校准）。无法判断时 label="unknown"，
不要猜测场景内容，不要推断位置或人身风险。"""

# Ollama's native /api/chat rejected our PNG uploads in testing (the model
# answered "no image provided"), while the same frame encoded as JPEG was seen
# correctly.  Encode JPEG when a PIL-compatible encoder is available and fall
# back to PNG; the provider name records which one was used.
JPEG_QUALITY = 85

CONFIDENCE_FLOOR = 0.55          # below this -> reject (拒识), ask to retake
PROMPT_COOLDOWN_MS = 120_000     # one proactive prompt per device per 2 min


class VisionError(Exception):
    pass


def bmp_to_png(bmp: bytes) -> bytes:
    """Convert the firmware's 24-bit top-down BMP to PNG (stdlib only)."""
    if len(bmp) < 54 or bmp[:2] != b"BM":
        raise VisionError("不是 BMP 数据")
    width = struct.unpack_from("<i", bmp, 18)[0]
    height_raw = struct.unpack_from("<i", bmp, 22)[0]
    height = abs(height_raw)
    top_down = height_raw < 0
    offset = struct.unpack_from("<I", bmp, 10)[0]
    stride = (width * 3 + 3) & ~3
    rows = []
    for y in range(height):
        src_y = y if top_down else height - 1 - y
        row = bytearray()
        base = offset + src_y * stride
        for x in range(width):
            b, g, r = bmp[base + x * 3: base + x * 3 + 3]
            row += bytes((r, g, b))
        rows.append(b"\x00" + bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


class MockVisionProvider:
    """Offline stand-in: judges brightness/variance from actual pixels.

    This is a real computation on the real image but NOT a model call; every
    result is labelled provider="mock-heuristic" and course evidence rules
    count it as interface testing only.
    """

    name = "mock-heuristic"
    model_version = "heuristic-v1"

    def analyse(self, png_bytes: bytes, bmp: bytes) -> dict:
        width = struct.unpack_from("<i", bmp, 18)[0]
        height = abs(struct.unpack_from("<i", bmp, 22)[0])
        offset = struct.unpack_from("<I", bmp, 10)[0]
        stride = (width * 3 + 3) & ~3
        total, n, sq = 0, 0, 0.0
        for y in range(0, height, 4):
            base = offset + y * stride
            for x in range(0, width, 4):
                px = bmp[base + x * 3: base + x * 3 + 3]
                lum = (px[0] + px[1] + px[2]) / 3
                total += lum
                sq += lum * lum
                n += 1
        mean = total / max(1, n)
        var = sq / max(1, n) - mean * mean
        if mean < 12:
            return {"usable": False, "label": "dark", "score": 0.9,
                    "reason": f"画面平均亮度 {mean:.1f}，接近全黑（可能镜头被遮挡）"}
        if var < 25:
            return {"usable": False, "label": "occluded", "score": 0.75,
                    "reason": f"画面方差 {var:.1f}，几乎无纹理（可能遮挡或纯色）"}
        return {"usable": True, "label": "clear", "score": 0.8,
                "reason": f"亮度 {mean:.1f}、方差 {var:.1f}，画面有内容"}


class OpenAIVisionProvider:
    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str):
        if not base_url or not api_key or not model:
            raise VisionError("ASSISTANT_BASE_URL / ASSISTANT_API_KEY / ASSISTANT_VISION_MODEL 未配置")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_version = model
        # Local Ollama serves the same models on its native /api/chat, which
        # handles image input reliably (the /v1 shim dropped images in testing).
        self.ollama_native = "11434" in self.base_url

    def analyse(self, png_bytes: bytes, bmp: bytes) -> dict:
        import httpx
        payload, mime = png_bytes, "image/png"
        try:  # prefer JPEG for local Ollama (PNG was silently dropped in testing)
            from PIL import Image
            import io
            buf = io.BytesIO()
            Image.open(io.BytesIO(png_bytes)).convert("RGB").save(buf, "JPEG", quality=JPEG_QUALITY)
            payload, mime = buf.getvalue(), "image/jpeg"
        except Exception:
            pass
        b64 = base64.b64encode(payload).decode()
        try:
            if self.ollama_native:
                root = self.base_url.rsplit("/v1", 1)[0]
                resp = httpx.post(
                    f"{root}/api/chat",
                    json={"model": self.model_version, "stream": False,
                          "options": {"temperature": 0},
                          "messages": [{"role": "user", "content": VISION_PROMPT,
                                        "images": [b64]}]},
                    timeout=240.0,
                )
            else:
                resp = httpx.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={"model": self.model_version, "temperature": 0.0,
                          "messages": [{"role": "user", "content": [
                              {"type": "text", "text": VISION_PROMPT},
                              {"type": "image_url",
                               "image_url": {"url": f"data:{mime};base64,{b64}"}},
                          ]}]},
                    timeout=240.0,   # local vision models can take >90s cold
                )
        except httpx.HTTPError as exc:
            raise VisionError(f"视觉服务连接失败：{exc}") from exc
        if resp.status_code != 200:
            raise VisionError(f"视觉服务返回 {resp.status_code}: {resp.text[:200]}")
        if self.ollama_native:
            content = resp.json()["message"].get("content") or ""
        else:
            content = resp.json()["choices"][0]["message"].get("content") or ""
        # Local vision models occasionally answer "no image provided" for an
        # image that IS attached.  That is a non-answer, not a verdict: retry
        # once with a minimal prompt, and otherwise raise so the row is stored
        # as provider_unavailable instead of a fabricated "unusable" label.
        if "未提供图片" in content or "看不到图片" in content:
            try:
                if self.ollama_native:
                    root = self.base_url.rsplit("/v1", 1)[0]
                    resp = httpx.post(
                        f"{root}/api/chat",
                        json={"model": self.model_version, "stream": False,
                              "options": {"temperature": 0},
                              "messages": [{"role": "user",
                                            "content": "这张图片是否可用？",
                                            "images": [b64]}]},
                        timeout=240.0,
                    )
                else:
                    resp = httpx.post(
                        f"{self.base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                        json={"model": self.model_version, "temperature": 0.0,
                              "messages": [{"role": "user", "content": [
                                  {"type": "text", "text": "这张图片是否可用？"},
                                  {"type": "image_url",
                                   "image_url": {"url": f"data:{mime};base64,{b64}"}},
                              ]}]},
                        timeout=240.0,
                    )
                if self.ollama_native:
                    content = resp.json()["message"].get("content") or ""
                else:
                    content = resp.json()["choices"][0]["message"].get("content") or ""
            except httpx.HTTPError:
                pass
            if "未提供图片" in content or "看不到图片" in content:
                raise VisionError("视觉模型未接收到图像（模型自述看不到图片），本次不作为判断结果")
        # Local models often wrap JSON in ```json fences; strip them first.
        fenced = content.strip()
        if fenced.startswith("```"):
            fenced = fenced.split("\n", 1)[-1]
            if fenced.rstrip().endswith("```"):
                fenced = fenced.rstrip()[:-3]
            content = fenced
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end <= start:
            raise VisionError(f"视觉模型输出不是结构化 JSON：{content[:120]}")
        try:
            data = json.loads(content[start:end + 1])
        except json.JSONDecodeError as exc:
            raise VisionError(f"视觉结果解析失败：{exc}") from exc
        label = str(data.get("label", "unknown"))
        if label not in ("clear", "occluded", "dark", "blurred", "unknown"):
            label = "unknown"
        try:
            score = max(0.0, min(1.0, float(data.get("score", 0.0))))
        except (TypeError, ValueError):
            score = 0.0
        return {"usable": bool(data.get("usable")) and label != "unknown",
                "label": label, "score": score,
                "reason": str(data.get("reason", ""))[:240]}


SCHEMA = """
CREATE TABLE IF NOT EXISTS vision_results (
  id INTEGER PRIMARY KEY,
  photo_id INTEGER NOT NULL,
  request_id TEXT NOT NULL,
  device_id TEXT NOT NULL,
  provider TEXT NOT NULL,
  model_version TEXT NOT NULL,
  label TEXT NOT NULL,
  score REAL NOT NULL,
  score_type TEXT NOT NULL DEFAULT 'model_raw',
  usable INTEGER NOT NULL,
  rejected INTEGER NOT NULL DEFAULT 0,
  reason TEXT,
  status TEXT NOT NULL,
  error TEXT,
  created_at_ms INTEGER NOT NULL,
  UNIQUE(photo_id, provider, model_version)
);
CREATE TABLE IF NOT EXISTS vision_corrections (
  id INTEGER PRIMARY KEY,
  vision_result_id INTEGER NOT NULL,
  corrected_label TEXT NOT NULL,
  corrected_usable INTEGER NOT NULL,
  note TEXT,
  created_at_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS proactive_prompts (
  id INTEGER PRIMARY KEY,
  prompt_id TEXT NOT NULL UNIQUE,
  device_id TEXT NOT NULL,
  trigger_kind TEXT NOT NULL,
  vision_result_id INTEGER,
  message TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  user_action TEXT,
  acted_at_ms INTEGER,
  created_at_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS prompts_device_time_idx ON proactive_prompts(device_id, created_at_ms DESC);
CREATE TABLE IF NOT EXISTS preferences (
  id INTEGER PRIMARY KEY,
  device_id TEXT NOT NULL,
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  version INTEGER NOT NULL,
  created_at_ms INTEGER NOT NULL,
  UNIQUE(device_id, key, version)
);
"""

DEFAULT_PREFERENCES = {"proactive_prompts_enabled": "1", "prompt_cooldown_ms": str(PROMPT_COOLDOWN_MS)}


class VisionService:
    def __init__(self, store, provider):
        self.store = store
        self.provider = provider
        with store.connect() as conn:
            conn.executescript(SCHEMA)

    # ---- analysis -----------------------------------------------------------
    def analyse_photo(self, photo_id: int) -> dict:
        with self.store.connect() as conn:
            photo = conn.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
        if not photo:
            raise VisionError("照片不存在或已过期")
        path = self.store.photo_dir / photo["storage_name"]
        bmp = path.read_bytes()
        now = int(time.time() * 1000)
        try:
            png = bmp_to_png(bmp)
            out = self.provider.analyse(png, bmp)
            rejected = (out["score"] < CONFIDENCE_FLOOR) or out["label"] == "unknown"
            row = {
                "photo_id": photo_id, "request_id": photo["request_id"],
                "device_id": photo["device_id"], "provider": self.provider.name,
                "model_version": self.provider.model_version,
                "label": out["label"], "score": out["score"],
                "usable": 0 if rejected else int(out["usable"]),
                "rejected": int(rejected), "reason": out["reason"],
                "status": "ok", "error": None, "created_at_ms": now,
            }
        except VisionError as exc:
            row = {
                "photo_id": photo_id, "request_id": photo["request_id"],
                "device_id": photo["device_id"], "provider": self.provider.name,
                "model_version": getattr(self.provider, "model_version", "unknown"),
                "label": "unknown", "score": 0.0, "usable": 0, "rejected": 1,
                "reason": None, "status": "provider_unavailable",
                "error": str(exc)[:240], "created_at_ms": now,
            }
        with self.store.connect() as conn:
            conn.execute(
                "INSERT INTO vision_results(photo_id,request_id,device_id,provider,model_version,"
                "label,score,usable,rejected,reason,status,error,created_at_ms) "
                "VALUES(:photo_id,:request_id,:device_id,:provider,:model_version,:label,:score,"
                ":usable,:rejected,:reason,:status,:error,:created_at_ms) "
                "ON CONFLICT(photo_id,provider,model_version) DO UPDATE SET "
                "label=excluded.label, score=excluded.score, usable=excluded.usable, "
                "rejected=excluded.rejected, reason=excluded.reason, status=excluded.status, "
                "error=excluded.error, created_at_ms=excluded.created_at_ms", row)
            saved = dict(conn.execute(
                "SELECT * FROM vision_results WHERE photo_id=? AND provider=? AND model_version=?",
                (photo_id, row["provider"], row["model_version"])).fetchone())
        prompt = None
        if row["status"] == "ok" and (row["rejected"] or not row["usable"]):
            prompt = self.maybe_prompt(row["device_id"], saved["id"])
        saved["prompt"] = prompt
        return saved

    def list_results(self, device_id: str | None = None) -> list[dict]:
        with self.store.connect() as conn:
            if device_id:
                rows = conn.execute("SELECT * FROM vision_results WHERE device_id=? "
                                    "ORDER BY created_at_ms DESC LIMIT 100", (device_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM vision_results ORDER BY created_at_ms DESC LIMIT 100").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                corr = conn.execute("SELECT * FROM vision_corrections WHERE vision_result_id=? "
                                    "ORDER BY created_at_ms DESC LIMIT 1", (r["id"],)).fetchone()
                d["correction"] = dict(corr) if corr else None
                out.append(d)
            return out

    def correct(self, vision_result_id: int, label: str, usable: bool, note: str) -> dict:
        if label not in ("clear", "occluded", "dark", "blurred", "unknown"):
            raise VisionError("纠正标签越界")
        with self.store.connect() as conn:
            exists = conn.execute("SELECT id FROM vision_results WHERE id=?", (vision_result_id,)).fetchone()
            if not exists:
                raise VisionError("视觉结果不存在")
            conn.execute("INSERT INTO vision_corrections(vision_result_id,corrected_label,"
                         "corrected_usable,note,created_at_ms) VALUES(?,?,?,?,?)",
                         (vision_result_id, label, int(usable), note[:240], int(time.time() * 1000)))
            return dict(conn.execute("SELECT * FROM vision_corrections WHERE vision_result_id=? "
                                     "ORDER BY created_at_ms DESC LIMIT 1", (vision_result_id,)).fetchone())

    # ---- Week 12 preferences (versioned, revertible) -------------------------
    def get_preferences(self, device_id: str) -> dict:
        with self.store.connect() as conn:
            rows = conn.execute(
                "SELECT p.key, p.value, p.version FROM preferences p JOIN "
                "(SELECT key, MAX(version) AS v FROM preferences WHERE device_id=? GROUP BY key) m "
                "ON p.key=m.key AND p.version=m.v WHERE p.device_id=?", (device_id, device_id)).fetchall()
        prefs = dict(DEFAULT_PREFERENCES)
        prefs.update({r["key"]: r["value"] for r in rows})
        return prefs

    def set_preference(self, device_id: str, key: str, value: str) -> dict:
        if key not in DEFAULT_PREFERENCES:
            raise VisionError(f"偏好 {key} 不在受控列表内")
        if key == "proactive_prompts_enabled" and value not in ("0", "1"):
            raise VisionError("值只能是 0 或 1")
        if key == "prompt_cooldown_ms":
            try:
                if not 0 <= int(value) <= 3600_000:
                    raise ValueError
            except ValueError as exc:
                raise VisionError("冷却时间需在 0–3600000 ms") from exc
        now = int(time.time() * 1000)
        with self.store.connect() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM preferences WHERE device_id=? AND key=?",
                               (device_id, key)).fetchone()
            version = (row["v"] or 0) + 1
            conn.execute("INSERT INTO preferences(device_id,key,value,version,created_at_ms) "
                         "VALUES(?,?,?,?,?)", (device_id, key, value, version, now))
        return {"device_id": device_id, "key": key, "value": value, "version": version}

    def reset_preferences(self, device_id: str) -> dict:
        out = []
        for key, value in DEFAULT_PREFERENCES.items():
            out.append(self.set_preference(device_id, key, value))
        return {"device_id": device_id, "restored": out, "defaults": DEFAULT_PREFERENCES}

    def preference_history(self, device_id: str) -> list[dict]:
        with self.store.connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM preferences WHERE device_id=? ORDER BY version DESC LIMIT 100",
                (device_id,))]

    # ---- Week 9 proactive prompt with dedup + cooldown -----------------------
    def maybe_prompt(self, device_id: str, vision_result_id: int) -> dict | None:
        prefs = self.get_preferences(device_id)
        if prefs["proactive_prompts_enabled"] != "1":
            return {"suppressed": "user_disabled"}
        now = int(time.time() * 1000)
        cooldown = int(prefs["prompt_cooldown_ms"])
        with self.store.connect() as conn:
            recent = conn.execute(
                "SELECT * FROM proactive_prompts WHERE device_id=? AND created_at_ms>? "
                "ORDER BY created_at_ms DESC LIMIT 1", (device_id, now - cooldown)).fetchone()
            if recent:
                return {"suppressed": "cooldown", "previous_prompt_id": recent["prompt_id"]}
            prompt = {
                "prompt_id": uuid.uuid4().hex, "device_id": device_id,
                "trigger_kind": "frame_unusable", "vision_result_id": vision_result_id,
                "message": "刚拍摄的画面可能不可用（遮挡/过暗/无法判断）。要重新拍一张吗？",
                "status": "pending", "created_at_ms": now,
            }
            conn.execute(
                "INSERT INTO proactive_prompts(prompt_id,device_id,trigger_kind,vision_result_id,"
                "message,status,created_at_ms) VALUES(:prompt_id,:device_id,:trigger_kind,"
                ":vision_result_id,:message,:status,:created_at_ms)", prompt)
        return prompt

    def act_on_prompt(self, prompt_id: str, action: str) -> dict:
        if action not in ("confirm_retake", "ignore", "later", "disable_prompts", "restore_defaults"):
            raise VisionError("动作越界")
        now = int(time.time() * 1000)
        with self.store.connect() as conn:
            row = conn.execute("SELECT * FROM proactive_prompts WHERE prompt_id=?", (prompt_id,)).fetchone()
            if not row:
                raise VisionError("询问不存在")
            if row["status"] != "pending":
                return dict(row)   # duplicate action is idempotent
            status = {"confirm_retake": "confirmed", "ignore": "ignored", "later": "deferred",
                      "disable_prompts": "ignored", "restore_defaults": "ignored"}[action]
            conn.execute("UPDATE proactive_prompts SET status=?, user_action=?, acted_at_ms=? "
                         "WHERE prompt_id=?", (status, action, now, prompt_id))
            saved = dict(conn.execute("SELECT * FROM proactive_prompts WHERE prompt_id=?",
                                      (prompt_id,)).fetchone())
        device = saved["device_id"]
        if action == "disable_prompts":
            self.set_preference(device, "proactive_prompts_enabled", "0")
        elif action == "restore_defaults":
            self.reset_preferences(device)
        elif action == "confirm_retake":
            task = self.store.create_task(device, "capture_photo")
            saved["retake_request_id"] = task["request_id"]
        return saved

    def list_prompts(self, device_id: str | None = None) -> list[dict]:
        with self.store.connect() as conn:
            if device_id:
                rows = conn.execute("SELECT * FROM proactive_prompts WHERE device_id=? "
                                    "ORDER BY created_at_ms DESC LIMIT 100", (device_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM proactive_prompts ORDER BY created_at_ms DESC LIMIT 100").fetchall()
            return [dict(r) for r in rows]

    def prompt_stats(self, device_id: str) -> dict:
        """Before/after comparison material for Week 12 (real records only)."""
        with self.store.connect() as conn:
            rows = conn.execute("SELECT status, user_action, COUNT(*) AS n FROM proactive_prompts "
                                "WHERE device_id=? GROUP BY status, user_action", (device_id,)).fetchall()
        return {"device_id": device_id,
                "by_status": [dict(r) for r in rows],
                "preferences": self.get_preferences(device_id)}


def build_vision(store, env: dict | None = None) -> VisionService:
    import os
    env = env if env is not None else os.environ
    provider_name = (env.get("ASSISTANT_PROVIDER") or "mock").lower()
    if provider_name == "openai":
        provider = OpenAIVisionProvider(
            env.get("ASSISTANT_BASE_URL", ""), env.get("ASSISTANT_API_KEY", ""),
            env.get("ASSISTANT_VISION_MODEL") or env.get("ASSISTANT_MODEL", ""))
    else:
        provider = MockVisionProvider()
    return VisionService(store, provider)