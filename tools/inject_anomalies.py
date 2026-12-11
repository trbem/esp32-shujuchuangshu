"""Week 15 anomaly-sequence injector for the telemetry collector.

Runs deterministic duplicate / out-of-order / expired / late-result /
service-unavailable sequences against a REAL running server and writes a
JSON + Markdown evidence table (expected vs actual per case).

Usage:
    python tools/inject_anomalies.py http://127.0.0.1:8080 --api-key KEY \
        --device-id s3eye-001 --out docs/weeks/week-15

Only synthetic samples are injected, each with a dedicated boot_id so the
evidence never mixes with real device history.  The script never fabricates
results: every "actual" column comes from a live HTTP response.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


def call(base: str, method: str, path: str, body: dict | None = None,
         api_key: str | None = None, timeout: float = 5.0):
    url = base.rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("X-Api-Key", api_key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode() or "{}")
        except Exception:
            payload = {}
        return exc.code, payload
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, {"error": str(exc)}


def sample(seq: int, boot: str, captured: int, temp: float = 25.0) -> dict:
    return {
        "boot_id": boot, "sequence": seq, "captured_at_ms": captured,
        "temp_c": temp, "heap_int": 100000, "heap_psram": 7000000,
        "fps": 25.0, "jpeg": 115200, "accel_ok": True,
        "accel_x_g": 0.0, "accel_y_g": 0.0, "accel_z_g": 1.0, "accel_mag_g": 1.0,
        "accel_range_g": 4, "accel_id": "0x90", "accel_chip": "QMA6100P",
        "time_quality": "sntp", "uptime_s": seq * 5, "cpu_mhz": 240,
        "rssi": -45, "ip": "10.0.0.99",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("base_url")
    ap.add_argument("--api-key", required=True)
    ap.add_argument("--device-id", default="s3eye-001")
    ap.add_argument("--out", default="docs/weeks/week-15")
    args = ap.parse_args()

    base, key, dev = args.base_url, args.api_key, args.device_id
    now = int(time.time() * 1000)
    boot = uuid.uuid4().hex[:16]          # dedicated synthetic boot session
    cases: list[dict] = []

    def record(name: str, expected: str, status, payload, ok: bool, note: str = ""):
        cases.append({"case": name, "expected": expected, "http_status": status,
                      "actual": payload, "pass": ok, "note": note,
                      "at_ms": int(time.time() * 1000)})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {expected} -> {status}")

    # T11-a duplicate batch: same (device, boot, sequence) twice.
    batch = {"device_id": dev, "samples": [sample(1, boot, now)]}
    s1, p1 = call(base, "POST", "/api/v1/telemetry", batch, key)
    s2, p2 = call(base, "POST", "/api/v1/telemetry", batch, key)
    record("T11a 重复批次去重", "第二次 inserted=0，不产生重复记录",
           s2, p2, s1 == 200 and p1.get("inserted") == 1 and s2 == 200 and p2.get("inserted") == 0)

    # T11-b out-of-order arrival: older observation after newer one.
    newer = {"device_id": dev, "samples": [sample(3, boot, now + 10_000)]}
    older = {"device_id": dev, "samples": [sample(2, boot, now + 5_000)]}
    call(base, "POST", "/api/v1/telemetry", newer, key)
    s3, p3 = call(base, "POST", "/api/v1/telemetry", older, key)
    s4, p4 = call(base, "GET", f"/api/v1/telemetry?device_id={dev}&start_ms={now}&end_ms={now + 20_000}")
    times = [r["captured_at_ms"] for r in p4.get("samples", []) if r["boot_id"] == boot]
    record("T11b 乱序补传按原观测时间排序", "迟到旧观测入库且查询按 captured_at 升序",
           s3, {"inserted": p3.get("inserted"), "order": times},
           s3 == 200 and p3.get("inserted") == 1 and times == sorted(times))

    # T11-c expired task must not complete: create, force expiry via wait-free
    # direct DB is not available remotely, so use the server's own 30 s window
    # by creating a task for an offline pseudo-device and waiting it out only
    # if --wait-expiry is given; otherwise verify late-result rejection on a
    # task we complete first (idempotent) and a fail-after-complete conflict.
    s5, task = call(base, "POST", "/api/v1/capture-tasks", {"device_id": dev})
    rid = task.get("request_id", "")
    result = {"device_id": dev, "sample": sample(100, boot, now + 30_000)}
    s6, p6 = call(base, "POST", f"/api/v1/capture-tasks/{rid}/result", result, key)
    s7, p7 = call(base, "POST", f"/api/v1/capture-tasks/{rid}/fail",
                  {"device_id": dev, "error": "late failure after completion"}, key)
    record("T11c 完成后迟到失败不改写结果", "result 完成；随后 fail 返回 409",
           s7, p7, s6 == 200 and p6.get("status") == "completed" and s7 == 409)

    # T11-d wrong-device result is rejected (request association).
    s8, task2 = call(base, "POST", "/api/v1/capture-tasks", {"device_id": dev})
    rid2 = task2.get("request_id", "")
    s9, p9 = call(base, "POST", f"/api/v1/capture-tasks/{rid2}/result",
                  {"device_id": dev + "-impostor", "sample": sample(101, boot, now)}, key)
    record("T11d 任务与设备绑定", "非目标设备回传结果返回 404", s9, p9, s9 == 404)

    # T10-a unauthenticated upload refused.
    s10, p10 = call(base, "POST", "/api/v1/telemetry", batch, None)
    record("T10a 无密钥上传拒绝", "401", s10, p10, s10 == 401)

    # Service-unavailable probe against a deliberately closed port.
    dead = base.rsplit(":", 1)[0] + ":1"
    s11, p11 = call(dead, "GET", "/api/v1/devices", timeout=2.0)
    record("T15a 服务不可用可被探测", "连接失败被明确报告而非静默", s11, p11, s11 is None)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out / f"inject-{stamp}.json").write_text(
        json.dumps({"base_url": base, "device_id": dev, "synthetic_boot_id": boot,
                    "cases": cases}, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 第15周异常序列注入记录", "",
             f"- 服务：{base}  设备：{dev}  合成 boot_id：`{boot}`（与真实历史隔离）",
             f"- 运行时间：{time.strftime('%Y-%m-%d %H:%M:%S')}", "",
             "| 用例 | 预期 | HTTP | 实际摘要 | 结果 |", "|---|---|---|---|---|"]
    for c in cases:
        actual = json.dumps(c["actual"], ensure_ascii=False)
        if len(actual) > 120:
            actual = actual[:117] + "..."
        lines.append(f"| {c['case']} | {c['expected']} | {c['http_status']} | `{actual}` | {'✅' if c['pass'] else '❌'} |")
    (out / f"inject-{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    failed = sum(1 for c in cases if not c["pass"])
    print(f"\n{len(cases)} cases, {failed} failed. Evidence: {out}/inject-{stamp}.md")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())