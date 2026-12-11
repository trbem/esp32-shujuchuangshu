"""Week 11: three-layer interaction context from multi-source evidence.

Layer 1 observations  - raw rows referenced by id/time/source (never rewritten)
Layer 2 derived state - per-source four-state + age from Store.device_state
Layer 3 decisions     - finite rules (rules.json, versioned) producing
                        "known facts + to-confirm items + optional question"

No feature-level fusion, no location fusion, no emotion inference.  Missing
or conflicting evidence stays explicitly unconfirmed; nothing is invented.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parent / "rules.json"


class ContextService:
    def __init__(self, store, rules_path: Path | None = None):
        self.store = store
        self.rules_path = rules_path or RULES_PATH
        self._rules_cache = None
        self._rules_mtime = 0.0

    def rules(self) -> dict:
        mtime = self.rules_path.stat().st_mtime
        if self._rules_cache is None or mtime != self._rules_mtime:
            self._rules_cache = json.loads(self.rules_path.read_text(encoding="utf-8"))
            self._rules_mtime = mtime
        return self._rules_cache

    def build(self, device_id: str) -> dict:
        rules_doc = self.rules()
        state = self.store.device_state(device_id)
        sources = state["sources"]

        # Layer 1: reference the newest raw observation without copying values
        # into "facts" that could drift from the record.
        rows = self.store.query(None, None, device_id, 100000)
        newest = rows[-1] if rows else None
        observations = []
        if newest:
            observations.append({
                "record_id": newest["id"], "device_id": device_id,
                "source": newest["source"], "request_id": newest["request_id"],
                "captured_at_ms": newest["captured_at_ms"],
                "received_at_ms": newest["received_at_ms"],
                "time_quality": newest.get("time_quality", "relative"),
                "units": {"temp_c": "°C", "accel_*_g": "g", "rssi": "dBm"},
            })

        # Layer 3: evaluate finite rules against derived states.
        matched, known, to_confirm, questions = [], [], [], []
        for rule in rules_doc["rules"]:
            when = rule["when"]
            ok = True
            if "any" in when:
                ok = any(s["state"] in when["any"] for s in sources.values())
            else:
                for src, states in when.items():
                    if src not in sources or sources[src]["state"] not in states:
                        ok = False
                        break
            if not ok:
                continue
            matched.append(rule["id"])
            if rule.get("known"):
                known.append({"rule": rule["id"], "fact": rule["known"]})
            if rule.get("unknown"):
                to_confirm.append({"rule": rule["id"], "item": rule["unknown"]})
            if rule.get("ask"):
                questions.append({"rule": rule["id"], "question": rule["ask"]})

        # Conflict detection: network fresh but sensor stale is a divergence
        # worth surfacing even when no dedicated rule matched.
        conflicts = []
        if sources["network"]["state"] == "ok" and sources["imu"]["state"] == "stale":
            conflicts.append({"sources": ["network", "imu"],
                              "detail": "网络接触新鲜但传感观测陈旧：在线不代表数据已更新"})
        if newest and newest.get("time_quality") == "relative":
            to_confirm.append({"rule": "time-quality",
                               "item": "设备墙钟未同步，观测时间只有相对顺序可信，不能做精确跨设备差值"})
        # A source that was never attempted stays an explicit unknown, not a fact.
        for name, src in sources.items():
            if src["state"] == "not_attempted" and src.get("detail"):
                to_confirm.append({"rule": f"source-{name}", "item": src["detail"]})

        return {
            "device_id": device_id,
            "generated_at_ms": int(time.time() * 1000),
            "rules_version": rules_doc["rules_version"],
            "freshness_window_ms": rules_doc["freshness_window_ms"],
            "layer1_observations": observations,
            "layer2_derived_state": sources,
            "layer3_decision": {
                "matched_rules": matched,
                "known_facts": known,
                "to_confirm": to_confirm,
                "questions": questions,
                "conflicts": conflicts,
            },
        }