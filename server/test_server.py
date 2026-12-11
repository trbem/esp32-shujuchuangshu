import json
import sqlite3
import struct
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from server.app import PHOTO_BYTE_SIZE, PHOTO_HEADER_SIZE, PHOTO_HEIGHT, PHOTO_WIDTH, SCHEMA, create_app


class ServerTests(unittest.TestCase):
    def setUp(self):
        # ignore_cleanup_errors: SQLite on Windows keeps the .sqlite3 file (and
        # its -wal/-shm siblings) locked for a moment after close, which would
        # otherwise turn a passing test into a teardown error.
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Path(self.tmp.name) / "test.sqlite3"
        # Force deterministic offline providers: a developer's real .env
        # (ASSISTANT_PROVIDER=openai) must never leak into unit tests.
        import os
        from unittest import mock
        self._env_patch = mock.patch.dict(os.environ, {"ASSISTANT_PROVIDER": "mock"}, clear=False)
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)
        self.client = TestClient(create_app(self.db, "test-key"))
        self.payload = {"device_id": "s3eye-001", "samples": [{
            "boot_id": "0000000000000001", "sequence": 1, "captured_at_ms": 1700000000000,
            "temp_c": 25.5, "heap_int": 1, "heap_psram": 2, "fps": 3, "jpeg": 4,
            "accel_ok": True, "accel_x_g": 0, "accel_y_g": 0, "accel_z_g": 1,
            "accel_mag_g": 1, "accel_range_g": 4, "accel_id": "0x90",
            "uptime_s": 5, "cpu_mhz": 240, "rssi": -40, "ip": "192.168.1.2"}]}

    def tearDown(self): self.tmp.cleanup()

    def query(self, sql: str) -> list[tuple]:
        """Open, read, close - `with sqlite3.connect(...)` commits but does NOT
        close, and a leaked handle blocks the temp directory cleanup."""
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    @staticmethod
    def photo_bmp() -> bytes:
        """The exact 240x240 top-down BMP the ESP32 uploads."""
        bmp = bytearray(PHOTO_BYTE_SIZE)
        bmp[:2] = b"BM"
        struct.pack_into("<I", bmp, 2, PHOTO_BYTE_SIZE)
        struct.pack_into("<I", bmp, 10, PHOTO_HEADER_SIZE)
        struct.pack_into("<I", bmp, 14, 40)
        struct.pack_into("<i", bmp, 18, PHOTO_WIDTH)
        struct.pack_into("<i", bmp, 22, -PHOTO_HEIGHT)
        struct.pack_into("<H", bmp, 26, 1)
        struct.pack_into("<H", bmp, 28, 24)
        struct.pack_into("<I", bmp, 34, PHOTO_WIDTH * PHOTO_HEIGHT * 3)
        return bytes(bmp)

    def test_auth_insert_and_idempotency(self):
        self.assertEqual(self.client.post('/api/v1/telemetry', json=self.payload).status_code, 401)
        headers = {"X-Api-Key": "test-key"}
        self.assertEqual(self.client.post('/api/v1/telemetry', json=self.payload, headers=headers).json()["inserted"], 1)
        self.assertEqual(self.client.post('/api/v1/telemetry', json=self.payload, headers=headers).json()["inserted"], 0)
        self.assertEqual(len(self.client.get('/api/v1/telemetry').json()["samples"]), 1)
        self.assertIn('temp_c', self.client.get('/api/v1/export.csv').text)
        self.assertIn('<title>ESP32', self.client.get('/').text)

    def test_live_telemetry_is_authenticated_current_and_not_historical(self):
        headers = {"X-Api-Key": "test-key"}
        self.assertEqual(self.client.post("/api/v1/live-telemetry", json=self.payload).status_code, 401)
        received = self.client.post("/api/v1/live-telemetry", json=self.payload, headers=headers)
        self.assertEqual(received.status_code, 200)
        live = self.client.get("/api/v1/live-telemetry?device_id=s3eye-001").json()["sample"]
        self.assertEqual((live["device_id"], live["temp_c"], live["source"]), ("s3eye-001", 25.5, "live"))
        self.assertIn("received_at_ms", live)
        self.assertEqual(len(self.client.get('/api/v1/telemetry').json()["samples"]), 0)

        newer = json.loads(json.dumps(self.payload))
        newer["samples"][0].update(sequence=2, temp_c=26.5)
        self.client.post("/api/v1/live-telemetry", json=newer, headers=headers)
        self.assertEqual(self.client.get("/api/v1/live-telemetry?device_id=s3eye-001").json()["sample"]["temp_c"], 26.5)

    def test_remote_ingest_host_only_exposes_authenticated_device_endpoints(self):
        client = TestClient(create_app(self.db, "test-key", dashboard_host="dashboard.example.test",
                                       ingest_host="ingest.example.test"))
        device_headers = {"Host": "ingest.example.test", "X-Api-Key": "test-key"}
        self.assertEqual(client.post("/api/v1/telemetry", json=self.payload, headers=device_headers).status_code, 200)
        self.assertEqual(client.get("/api/v1/telemetry", headers={"Host": "ingest.example.test"}).status_code, 404)
        self.assertEqual(client.post("/api/v1/capture-tasks", json={"device_id": "s3eye-001"},
                                     headers={"Host": "ingest.example.test"}).status_code, 404)
        photo_request = "/api/v1/devices/s3eye-001/capture-photo"
        self.assertEqual(client.post(photo_request, headers={"Host": "ingest.example.test"}).status_code, 401)
        created = client.post(photo_request, headers=device_headers)
        self.assertEqual((created.status_code, created.json()["task_type"]), (201, "capture_photo"))
        self.assertEqual(client.get("/", headers={"Host": "dashboard.example.test"}).status_code, 200)
        self.assertEqual(client.get("/", headers={"Host": "unknown.example.test"}).status_code, 421)

    def test_lcd_counters_are_optional_and_persisted(self):
        """Older firmware omits lcd_frames/lcd_fps; newer firmware sends them.
        Both must be accepted, and the values must survive into SQLite."""
        headers = {"X-Api-Key": "test-key"}

        # 1. a sample without the fields (older firmware) still inserts
        self.assertEqual(
            self.client.post('/api/v1/telemetry', json=self.payload, headers=headers).json()["inserted"], 1)

        # 2. a sample carrying them stores the real numbers
        payload = json.loads(json.dumps(self.payload))
        payload["samples"][0].update(sequence=2, lcd_frames=2187, lcd_fps=24.0, lcd_err=0)
        self.assertEqual(
            self.client.post('/api/v1/telemetry', json=payload, headers=headers).json()["inserted"], 1)

        # 3. and a failing viewfinder is recorded as such, not silently dropped
        payload["samples"][0].update(sequence=3, lcd_frames=2187, lcd_fps=0.0, lcd_err=41)
        self.assertEqual(
            self.client.post('/api/v1/telemetry', json=payload, headers=headers).json()["inserted"], 1)

        rows = {seq: (frames, err) for seq, frames, err in self.query(
            "SELECT sequence, lcd_frames, lcd_err FROM telemetry")}
        self.assertEqual(rows[1], (0, 0))       # omitted -> column defaults
        self.assertEqual(rows[2], (2187, 0))    # sent -> persisted
        self.assertEqual(rows[3], (2187, 41))   # failures survive into history

    def test_columns_added_to_a_pre_existing_table(self):
        """A database created before lcd_frames existed must be migrated on open.

        The legacy schema is derived from the current SCHEMA with the two new
        columns stripped out, so the test keeps matching reality if the table
        grows more columns later.
        """
        legacy = Path(self.tmp.name) / "legacy.sqlite3"
        legacy_schema = "\n".join(
            line for line in SCHEMA.splitlines()
            if "lcd_frames" not in line)
        legacy_schema = legacy_schema.replace(
            "error TEXT, telemetry_id INTEGER, photo_id INTEGER,\n"
            "  FOREIGN KEY(telemetry_id) REFERENCES telemetry(id),\n"
            "  FOREIGN KEY(photo_id) REFERENCES photos(id)",
            "error TEXT, telemetry_id INTEGER,\n"
            "  FOREIGN KEY(telemetry_id) REFERENCES telemetry(id)",
        )
        conn = sqlite3.connect(legacy)
        try:
            conn.executescript(legacy_schema)
            conn.commit()
        finally:
            conn.close()

        create_app(legacy, "test-key")      # opening it must run the migration

        conn = sqlite3.connect(legacy)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(telemetry)")}
            task_cols = {r[1] for r in conn.execute("PRAGMA table_info(capture_tasks)")}
        finally:
            conn.close()
        self.assertIn("lcd_frames", cols)
        self.assertIn("lcd_fps", cols)
        self.assertIn("lcd_err", cols)
        self.assertIn("photo_id", task_cols)

    def test_on_demand_task_ack_result_and_periodic_pause(self):
        headers = {"X-Api-Key": "test-key"}
        # Repeated clicks intentionally create distinct tasks.
        first = self.client.post("/api/v1/capture-tasks", json={"device_id": "s3eye-001"}).json()
        second = self.client.post("/api/v1/capture-tasks", json={"device_id": "s3eye-001"}).json()
        self.assertNotEqual(first["request_id"], second["request_id"])
        next_task = self.client.get("/api/v1/devices/s3eye-001/tasks/next", headers=headers).json()["task"]
        self.assertEqual(next_task["request_id"], first["request_id"])
        self.assertEqual(self.client.post(f"/api/v1/capture-tasks/{first['request_id']}/ack",
                                          headers=headers, json={"device_id": "s3eye-001"}).json()["status"], "received")
        result = {"device_id": "s3eye-001", "sample": dict(self.payload["samples"][0])}
        result["sample"]["sequence"] = 99
        finished = self.client.post(f"/api/v1/capture-tasks/{first['request_id']}/result",
                                    headers=headers, json=result).json()
        self.assertEqual(finished["status"], "completed")
        self.assertIsNotNone(finished["telemetry_id"])
        self.assertEqual(self.query("SELECT source, request_id FROM telemetry WHERE id=%d" % finished["telemetry_id"])[0],
                         ("on_demand", first["request_id"]))
        self.assertEqual(self.client.put("/api/v1/control/periodic-ingestion", json={"paused": True}).json(), {"paused": True})
        self.assertEqual(self.client.post('/api/v1/telemetry', json=self.payload, headers=headers).json()["inserted"], 0)

    def test_unreceived_task_times_out(self):
        task = self.client.post("/api/v1/capture-tasks", json={"device_id": "offline-device"}).json()
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("UPDATE capture_tasks SET expires_at_ms=0 WHERE request_id=?", (task["request_id"],))
            conn.commit()
        finally:
            conn.close()
        tasks = self.client.get("/api/v1/capture-tasks").json()["tasks"]
        expired = next(t for t in tasks if t["request_id"] == task["request_id"])
        self.assertEqual(expired["status"], "timeout")

    def test_photo_task_upload_is_authenticated_idempotent_and_retained(self):
        device_headers = {"X-Api-Key": "test-key"}
        headers = {**device_headers, "X-Device-Id": "s3eye-001", "X-Captured-At-Ms": "1700000000123",
                   "Content-Type": "image/bmp"}
        task = self.client.post("/api/v1/capture-tasks", json={
            "device_id": "s3eye-001", "task_type": "capture_photo"}).json()
        self.assertEqual(task["task_type"], "capture_photo")
        self.assertEqual(self.client.get("/api/v1/devices/s3eye-001/tasks/next", headers=device_headers).json()["task"]["request_id"],
                         task["request_id"])
        self.assertEqual(self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/ack", headers=device_headers,
                                          json={"device_id": "s3eye-001"}).json()["status"], "received")

        # No device key -> no photo may be stored.
        self.assertEqual(self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/photo", content=self.photo_bmp(),
                                          headers={"X-Device-Id": "s3eye-001", "X-Captured-At-Ms": "1700000000123",
                                                   "Content-Type": "image/bmp"}).status_code, 401)
        # A bad body is rejected even with an authenticated device.
        self.assertEqual(self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/photo", content=b"bad",
                                          headers=headers).status_code, 409)

        finished = self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/photo", content=self.photo_bmp(),
                                    headers=headers).json()
        self.assertEqual(finished["status"], "completed")
        self.assertIsNotNone(finished["photo_id"])
        self.assertEqual(self.query("SELECT count(*) FROM photos")[0][0], 1)
        image = self.client.get(f"/api/v1/photos/{finished['photo_id']}/image")
        self.assertEqual((image.status_code, image.headers["content-type"], len(image.content)),
                         (200, "image/bmp", PHOTO_BYTE_SIZE))

        # Retrying the same completed task confirms the existing photo rather than writing another file/row.
        retried = self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/photo", content=self.photo_bmp(),
                                   headers=headers).json()
        self.assertEqual((retried["status"], retried["photo_id"]), ("completed", finished["photo_id"]))
        self.assertEqual(self.query("SELECT count(*) FROM photos")[0][0], 1)

        conn = sqlite3.connect(self.db)
        try:
            conn.execute("UPDATE photos SET received_at_ms=0 WHERE id=?", (finished["photo_id"],))
            conn.commit()
        finally:
            conn.close()
        self.client.app.state.store.cleanup(force=True)
        self.assertEqual(self.query("SELECT count(*) FROM photos")[0][0], 0)
        self.assertEqual(self.query("SELECT photo_id FROM capture_tasks WHERE request_id='%s'" % task["request_id"])[0][0], None)

    def test_device_events_are_authenticated_idempotent_and_trace_viewer_feedback(self):
        headers = {"X-Api-Key": "test-key"}
        event = {
            "device_id": "s3eye-001", "event_id": "9e2c1fa0-6648-4b5a-93df-0d343de0c19c",
            "event_type": "help_request", "occurred_at_ms": 1700000000999,
        }
        self.assertEqual(self.client.post("/api/v1/device-events", json=event).status_code, 401)
        created = self.client.post("/api/v1/device-events", json=event, headers=headers)
        self.assertEqual((created.status_code, created.json()["status"]), (201, "received"))
        replayed = self.client.post("/api/v1/device-events", json=event, headers=headers)
        self.assertEqual(replayed.json()["id"], created.json()["id"])
        self.assertEqual(self.query("SELECT count(*) FROM device_events")[0][0], 1)

        event_id = event["event_id"]
        device = self.client.get(f"/api/v1/device-events/{event_id}/device?device_id=s3eye-001", headers=headers)
        self.assertEqual(device.json()["status"], "received")
        replied = self.client.put(f"/api/v1/device-events/{event_id}/respond", json={"message": "已收到，请继续"})
        self.assertEqual((replied.status_code, replied.json()["status"], replied.json()["viewer_message"]),
                         (200, "responded", "已收到，请继续"))
        delivered = self.client.post(f"/api/v1/device-events/{event_id}/delivery-ack",
                                     headers=headers, json={"device_id": "s3eye-001"})
        self.assertIsNotNone(delivered.json()["device_acknowledged_at_ms"])
        self.assertEqual(self.client.post(f"/api/v1/device-events/{event_id}/cancel", headers=headers,
                                          json={"device_id": "s3eye-001"}).status_code, 409)

        cancelled = dict(event, event_id="7f19842b-d743-4bfe-b5e9-b4a755be4687", event_type="test_message")
        self.client.post("/api/v1/device-events", json=cancelled, headers=headers)
        remote_cancel = self.client.put(f"/api/v1/device-events/{cancelled['event_id']}/cancel")
        self.assertEqual((remote_cancel.status_code, remote_cancel.json()["status"], remote_cancel.json()["cancelled_by"]),
                         (200, "cancelled", "viewer"))
        self.assertIsNotNone(self.client.post(f"/api/v1/device-events/{cancelled['event_id']}/delivery-ack",
                                               headers=headers, json={"device_id": "s3eye-001"}).json()["device_acknowledged_at_ms"])

        conn = sqlite3.connect(self.db)
        try:
            conn.execute("UPDATE device_events SET occurred_at_ms=0, received_at_ms=0")
            conn.commit()
        finally:
            conn.close()
        self.client.app.state.store.cleanup(force=True)
        self.assertEqual(self.query("SELECT count(*) FROM device_events")[0][0], 0)


    def test_time_quality_defaults_and_persists(self):
        """Week 10: pre-SNTP samples are 'relative'; synced ones are 'sntp'.
        Older firmware omits the field entirely - infer from captured_at_ms."""
        headers = {"X-Api-Key": "test-key"}
        # legacy sample without time_quality, wall clock present -> sntp
        self.client.post('/api/v1/telemetry', json=self.payload, headers=headers)
        # pre-SNTP sample: captured_at_ms = 0, no field -> relative
        pre = json.loads(json.dumps(self.payload))
        pre["samples"][0].update(sequence=2, captured_at_ms=0)
        self.client.post('/api/v1/telemetry', json=pre, headers=headers)
        # explicit relative even with a nonzero timestamp is honoured
        explicit = json.loads(json.dumps(self.payload))
        explicit["samples"][0].update(sequence=3, time_quality="relative")
        self.client.post('/api/v1/telemetry', json=explicit, headers=headers)
        rows = dict(self.query("SELECT sequence, time_quality FROM telemetry"))
        self.assertEqual(rows, {1: "sntp", 2: "relative", 3: "relative"})

    def test_device_state_four_states_and_age(self):
        """Week 10: ok / stale / failed / not_attempted per source, with age."""
        headers = {"X-Api-Key": "test-key"}
        # No data at all: everything not_attempted, location never attempted.
        state = self.client.get("/api/v1/device-state?device_id=s3eye-001").json()
        self.assertFalse(state["known_device"])
        for name, src in state["sources"].items():
            self.assertEqual(src["state"], "not_attempted", name)
        self.assertIn("GNSS", state["sources"]["location"]["detail"])

        # Fresh sample -> imu/temperature/network ok with small age.
        fresh = json.loads(json.dumps(self.payload))
        fresh["samples"][0]["captured_at_ms"] = int(time.time() * 1000)
        self.client.post('/api/v1/telemetry', json=fresh, headers=headers)
        state = self.client.get("/api/v1/device-state?device_id=s3eye-001").json()
        self.assertEqual(state["sources"]["imu"]["state"], "ok")
        self.assertLess(state["sources"]["imu"]["age_ms"], 5000)
        self.assertEqual(state["sources"]["photo"]["state"], "not_attempted")

        # Old sample -> stale, never "failed": staleness is not a fault.
        old = json.loads(json.dumps(self.payload))
        old["samples"][0].update(sequence=2, captured_at_ms=1700000000000)
        self.client.post('/api/v1/telemetry', json=old, headers=headers)
        # newest by captured_at is still the fresh one; force staleness by
        # querying a device whose only record is old
        old_only = json.loads(json.dumps(self.payload))
        old_only["device_id"] = "old-device"
        old_only["samples"][0]["sequence"] = 1
        self.client.post('/api/v1/telemetry', json=old_only, headers=headers)
        state = self.client.get("/api/v1/device-state?device_id=old-device").json()
        self.assertEqual(state["sources"]["imu"]["state"], "stale")
        self.assertEqual(state["sources"]["temperature"]["state"], "stale")

        # accel_ok=false -> imu failed while temperature stays ok/stale.
        bad = json.loads(json.dumps(fresh))
        bad["device_id"] = "bad-imu"
        bad["samples"][0]["accel_ok"] = False
        self.client.post('/api/v1/telemetry', json=bad, headers=headers)
        state = self.client.get("/api/v1/device-state?device_id=bad-imu").json()
        self.assertEqual(state["sources"]["imu"]["state"], "failed")
        self.assertNotEqual(state["sources"]["temperature"]["state"], "failed")

    def test_expired_task_rejects_late_result_and_fail(self):
        """Week 15: after timeout, neither a late result nor fail revives it."""
        headers = {"X-Api-Key": "test-key"}
        task = self.client.post("/api/v1/capture-tasks", json={"device_id": "s3eye-001"}).json()
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("UPDATE capture_tasks SET expires_at_ms=0 WHERE request_id=?", (task["request_id"],))
            conn.commit()
        finally:
            conn.close()
        result = {"device_id": "s3eye-001", "sample": dict(self.payload["samples"][0])}
        late = self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/result",
                                headers=headers, json=result)
        self.assertEqual(late.status_code, 409)
        ack = self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/ack",
                               headers=headers, json={"device_id": "s3eye-001"})
        self.assertEqual(ack.status_code, 409)
        status = self.client.get(f"/api/v1/capture-tasks/{task['request_id']}").json()["status"]
        self.assertEqual(status, "timeout")

    def test_completed_task_ignores_late_failure(self):
        """Week 15: a failure arriving after completion must not overwrite it."""
        headers = {"X-Api-Key": "test-key"}
        task = self.client.post("/api/v1/capture-tasks", json={"device_id": "s3eye-001"}).json()
        result = {"device_id": "s3eye-001", "sample": dict(self.payload["samples"][0])}
        result["sample"]["sequence"] = 50
        done = self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/result",
                                headers=headers, json=result).json()
        self.assertEqual(done["status"], "completed")
        late_fail = self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/fail",
                                     headers=headers, json={"device_id": "s3eye-001", "error": "late"})
        self.assertEqual(late_fail.status_code, 409)
        self.assertEqual(self.client.get(f"/api/v1/capture-tasks/{task['request_id']}").json()["status"],
                         "completed")

    def test_wrong_device_cannot_complete_task(self):
        headers = {"X-Api-Key": "test-key"}
        task = self.client.post("/api/v1/capture-tasks", json={"device_id": "s3eye-001"}).json()
        result = {"device_id": "impostor", "sample": dict(self.payload["samples"][0])}
        resp = self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/result",
                                headers=headers, json=result)
        self.assertEqual(resp.status_code, 404)


    # ---------------- Week 4-6 assistant tests (mock provider) -------------
    def _seed_device(self):
        headers = {"X-Api-Key": "test-key"}
        self.client.post('/api/v1/telemetry', json=self.payload, headers=headers)

    def test_assistant_query_reads_history_without_new_task(self):
        self._seed_device()
        d = self.client.post("/api/v1/assistant/chat",
                             json={"text": "查看 s3eye-001 最近温度"}).json()
        self.assertEqual(d["status"], "ok")
        self.assertEqual(d["provider"], "mock")
        self.assertTrue(d["mock_notice"])
        self.assertEqual(d["tool_trace"][0]["tool"], "query_latest")
        self.assertEqual(self.client.get("/api/v1/capture-tasks").json()["tasks"], [])

    def test_assistant_capture_creates_real_task_and_reports_waiting(self):
        self._seed_device()
        import server.assistant as assistant_mod
        old_wait = assistant_mod.TASK_WAIT_S
        assistant_mod.TASK_WAIT_S = 0.6   # no device attached: must NOT claim success
        try:
            d = self.client.post("/api/v1/assistant/chat",
                                 json={"text": "重新采集一次"}).json()
        finally:
            assistant_mod.TASK_WAIT_S = old_wait
        self.assertEqual(d["tool_trace"][0]["tool"], "request_capture")
        tasks = self.client.get("/api/v1/capture-tasks").json()["tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertIn(tasks[0]["status"], ("submitted", "timeout"))
        self.assertNotIn("已采集成功", d["reply"])

    def test_assistant_ambiguous_input_asks_clarification(self):
        self._seed_device()
        d = self.client.post("/api/v1/assistant/chat", json={"text": "嗯？"}).json()
        self.assertEqual(d["tool_trace"], [])
        self.assertTrue(d["reply"])
        self.assertEqual(self.client.get("/api/v1/capture-tasks").json()["tasks"], [])

    def test_assistant_out_of_whitelist_device_is_refused(self):
        self._seed_device()
        d = self.client.post("/api/v1/assistant/chat", json={"text": "越界设备"}).json()
        self.assertEqual(d["tool_trace"][0]["result_summary"].get("error"), "device_not_allowed")
        self.assertEqual(self.client.get("/api/v1/capture-tasks").json()["tasks"], [])

    def test_assistant_session_context_and_cancel_isolation(self):
        self._seed_device()
        d1 = self.client.post("/api/v1/assistant/chat", json={"text": "查看最近数据"}).json()
        sid = d1["session_id"]
        d2 = self.client.post("/api/v1/assistant/chat",
                              json={"session_id": sid, "text": "查看最近数据"}).json()
        self.assertEqual(d2["session_id"], sid)
        cancel = self.client.post("/api/v1/assistant/cancel",
                                  json={"session_id": sid, "reply_id": d2["reply_id"]}).json()
        self.assertTrue(cancel["cancelled"])
        status = self.client.get(f"/api/v1/assistant/reply-status?session_id={sid}&reply_id={d2['reply_id']}").json()
        self.assertTrue(status["cancelled"])

    def test_assistant_rejects_empty_input(self):
        resp = self.client.post("/api/v1/assistant/chat", json={"text": ""})
        self.assertEqual(resp.status_code, 422)


    # ---------------- Week 8-9-12 vision / prompts / preferences -----------
    def _upload_photo(self) -> dict:
        headers = {"X-Api-Key": "test-key"}
        task = self.client.post("/api/v1/capture-tasks", json={
            "device_id": "s3eye-001", "task_type": "capture_photo"}).json()
        self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/ack",
                         headers=headers, json={"device_id": "s3eye-001"})
        photo_headers = {**headers, "X-Device-Id": "s3eye-001",
                         "X-Captured-At-Ms": str(int(time.time() * 1000)),
                         "Content-Type": "image/bmp"}
        return self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/photo",
                                content=self.photo_bmp(), headers=photo_headers).json()

    @staticmethod
    def textured_bmp() -> bytes:
        """A BMP with real texture so the heuristic provider says usable."""
        bmp = bytearray(ServerTests.photo_bmp())
        for i in range(54, len(bmp), 7):
            bmp[i] = (i * 37) % 256
        return bytes(bmp)

    def test_photo_upload_triggers_vision_and_black_frame_prompts(self):
        done = self._upload_photo()   # all-zero pixels = black frame
        results = self.client.get("/api/v1/vision-results").json()["results"]
        self.assertEqual(len(results), 1)
        v = results[0]
        self.assertEqual(v["photo_id"], done["photo_id"])
        self.assertEqual(v["provider"], "mock-heuristic")
        self.assertEqual(v["label"], "dark")
        self.assertFalse(v["usable"])
        self.assertEqual(v["score_type"], "model_raw")
        prompts = self.client.get("/api/v1/prompts?device_id=s3eye-001").json()["prompts"]
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0]["status"], "pending")
        self.assertIn("重", prompts[0]["message"])

    def test_usable_frame_no_prompt_and_correction_recorded(self):
        headers = {"X-Api-Key": "test-key"}
        task = self.client.post("/api/v1/capture-tasks", json={
            "device_id": "s3eye-001", "task_type": "capture_photo"}).json()
        photo_headers = {**headers, "X-Device-Id": "s3eye-001",
                         "X-Captured-At-Ms": str(int(time.time() * 1000)),
                         "Content-Type": "image/bmp"}
        self.client.post(f"/api/v1/capture-tasks/{task['request_id']}/photo",
                         content=self.textured_bmp(), headers=photo_headers)
        v = self.client.get("/api/v1/vision-results").json()["results"][0]
        self.assertTrue(v["usable"])
        self.assertEqual(self.client.get("/api/v1/prompts").json()["prompts"], [])
        corr = self.client.post(f"/api/v1/vision-results/{v['id']}/correct",
                                json={"label": "occluded", "usable": False, "note": "实际被手挡住"})
        self.assertEqual(corr.status_code, 200)
        v2 = self.client.get("/api/v1/vision-results").json()["results"][0]
        self.assertEqual(v2["correction"]["corrected_label"], "occluded")

    def test_prompt_cooldown_dedup_and_confirm_retake_creates_task(self):
        self._upload_photo()
        first = self.client.get("/api/v1/prompts").json()["prompts"][0]
        # second black photo within cooldown -> no new prompt
        self._upload_photo()
        prompts = self.client.get("/api/v1/prompts").json()["prompts"]
        self.assertEqual(len(prompts), 1)
        acted = self.client.post(f"/api/v1/prompts/{first['prompt_id']}/act",
                                 json={"action": "confirm_retake"}).json()
        self.assertEqual(acted["status"], "confirmed")
        self.assertIn("retake_request_id", acted)
        tasks = self.client.get("/api/v1/capture-tasks").json()["tasks"]
        self.assertTrue(any(t["request_id"] == acted["retake_request_id"] for t in tasks))
        # duplicate action is idempotent, no second task
        again = self.client.post(f"/api/v1/prompts/{first['prompt_id']}/act",
                                 json={"action": "confirm_retake"}).json()
        self.assertNotIn("retake_request_id", again)

    def test_disable_prompts_preference_and_reset(self):
        disable = self.client.put("/api/v1/preferences", json={
            "device_id": "s3eye-001", "key": "proactive_prompts_enabled", "value": "0"})
        self.assertEqual(disable.json()["version"], 1)
        self._upload_photo()
        self.assertEqual(self.client.get("/api/v1/prompts").json()["prompts"], [])
        reset = self.client.post("/api/v1/preferences/reset", json={"device_id": "s3eye-001"})
        self.assertEqual(reset.json()["defaults"]["proactive_prompts_enabled"], "1")
        prefs = self.client.get("/api/v1/preferences?device_id=s3eye-001").json()
        self.assertEqual(prefs["preferences"]["proactive_prompts_enabled"], "1")
        self.assertGreaterEqual(len(prefs["history"]), 2)   # versioned trail kept
        self._upload_photo()
        self.assertEqual(len(self.client.get("/api/v1/prompts").json()["prompts"]), 1)

    def test_preference_whitelist_rejects_unknown_key(self):
        resp = self.client.put("/api/v1/preferences", json={
            "device_id": "s3eye-001", "key": "auto_learn_everything", "value": "1"})
        self.assertEqual(resp.status_code, 400)


    # ---------------- Week 11 context tests ---------------------------------
    def test_context_three_layers_and_rules_version(self):
        self._seed_device()
        c = self.client.get("/api/v1/context?device_id=s3eye-001").json()
        self.assertIn("rules_version", c)
        self.assertEqual(len(c["layer1_observations"]), 1)
        self.assertIn("imu", c["layer2_derived_state"])
        d = c["layer3_decision"]
        # old fixture timestamp -> stale rule R2 must match and ask to recapture
        self.assertIn("R2-stale-data", d["matched_rules"])
        self.assertTrue(d["questions"])
        # location never attempted must surface as to-confirm, not a fact
        self.assertTrue(any("GNSS" in t["item"] or "位置" in t["item"] for t in d["to_confirm"]))

    def test_context_conflict_network_fresh_data_stale(self):
        headers = {"X-Api-Key": "test-key"}
        # live contact now (network ok) but only old telemetry (imu stale)
        live = json.loads(json.dumps(self.payload))
        live["samples"][0]["captured_at_ms"] = int(time.time() * 1000)
        self.client.post("/api/v1/live-telemetry", json=live, headers=headers)
        old = json.loads(json.dumps(self.payload))
        old["samples"][0]["sequence"] = 9
        self.client.post("/api/v1/telemetry", json=old, headers=headers)
        c = self.client.get("/api/v1/context?device_id=s3eye-001").json()
        d = c["layer3_decision"]
        self.assertIn("R4-network-online-data-stale", d["matched_rules"])
        self.assertTrue(d["conflicts"])


    # ---------------- Week 13 device-inference reports ------------------------
    def test_device_inference_report_linked_to_photo_task(self):
        headers = {"X-Api-Key": "test-key"}
        done = self._upload_photo()
        rid = next(t["request_id"] for t in self.client.get("/api/v1/capture-tasks").json()["tasks"]
                   if t.get("photo_id") == done["photo_id"])
        report = {"device_id": "s3eye-001", "label": "cat", "score": 0.87,
                  "infer_us": 123456, "model_version": "catdog_mobilenet_v2.espdl",
                  "run_location": "device"}
        self.assertEqual(self.client.post(f"/api/v1/capture-tasks/{rid}/device-inference",
                                          json=report).status_code, 401)
        created = self.client.post(f"/api/v1/capture-tasks/{rid}/device-inference",
                                   json=report, headers=headers)
        self.assertEqual(created.status_code, 201)
        # idempotent retry keeps one row
        self.client.post(f"/api/v1/capture-tasks/{rid}/device-inference", json=report, headers=headers)
        rows = self.client.get("/api/v1/device-inferences").json()["inferences"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["run_location"], "device")
        self.assertEqual(rows[0]["infer_us"], 123456)
        # run_location cannot be spoofed as anything else
        bad = dict(report, run_location="laptop")
        self.assertEqual(self.client.post(f"/api/v1/capture-tasks/{rid}/device-inference",
                                          json=bad, headers=headers).status_code, 422)
        # snapshot tasks reject device-inference reports
        snap = self.client.post("/api/v1/capture-tasks", json={"device_id": "s3eye-001"}).json()
        self.assertEqual(self.client.post(f"/api/v1/capture-tasks/{snap['request_id']}/device-inference",
                                          json=report, headers=headers).status_code, 409)

    def test_run_locations_lists_capabilities(self):
        locs = self.client.get("/api/v1/run-locations").json()["capabilities"]
        names = [c["capability"] for c in locs]
        self.assertTrue(any("目标端" in n for n in names))
        device_caps = [c for c in locs if c["run_location"].startswith("device")]
        self.assertTrue(all(not c["network_required"] for c in device_caps))


if __name__ == '__main__': unittest.main()
