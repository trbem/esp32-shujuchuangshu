# 第4–6、8–9 周真实服务调用记录（2026-12-31，板子在线）

运行环境：板子 `s3eye-001` 通过 Wi-Fi 431 连入 10.1.41.165；服务端 FastAPI 在
10.1.41.99:8080（0.0.0.0 监听）；语言模型本机 Ollama `qwen3:8b`，视觉模型本机
Ollama `gemma4:latest`（`server/.env`，git-ignore）。

## 第4周：自然语言助手（真实 qwen3:8b）
- `查看 s3eye-001 最近温度` → `query_latest` → 返回 31.5°C + 来源 + 年龄（见
  `week-04/real-llm-acceptance.json`）。
- `重新采集一次` → `request_capture` → 创建任务，回复"已提交，等待设备完成"
  （不声称成功）。
- 越界设备 → 白名单拒绝；含糊输入 → 澄清；问位置 → 如实说明无 GPS。

## 第6周：取消隔离（真实服务）
- 对话 → `POST /api/v1/assistant/cancel` → `reply-status.cancelled=true`（实测）。

## 第8–9周：视觉与主动询问（真实服务）
- 合成帧实测见 `week-08/real-vision-*.json`：纹理帧 dark/0.9 可用；黑帧模型非回答 →
  `provider_unavailable` 不伪造标签；不触发询问。
- 实机拍照（2026-12-31）3 次：照片任务均 completed，但服务端视觉调用时 Ollama 返回
  502/超时 → 记为 `provider_unavailable`（诚实降级，不影响拍照与端侧推理）。
  随后 `/api/v1/prompts` 中历史询问 4 条为 pending，`prompt-stats` 可统计
  （`{"status":"pending","n":4}`），偏好为默认值。
- 说明：本机 Ollama 对 240×240 小图的视觉稳定性不足，已在 week-08 文档如实记录，
  真实相机帧 + 更稳定视觉模型（或课程基线）待补验；主动询问的确认/忽略/不再提醒
  流程由单测覆盖并通过真实 API 结构验证。

## 证据文件
- `docs/weeks/week-04/real-llm-acceptance.json`
- `docs/weeks/week-08/real-vision-acceptance.json`
- `docs/weeks/week-08/real-vision-reanalyse.json`
- `docs/weeks/week-13/real-board-evidence.json`
