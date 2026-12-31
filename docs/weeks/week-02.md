# 第2周 实现Web远程采集指令与执行结果反馈

## 本周问题
点击"采集一次最新数据"，怎样证明开发板进行了新采集，而非页面重新显示了数据库中的旧值？

## 实现说明
- "刷新已存数据"只查 SQLite；"采集一次最新数据"创建 UUID `request_id` 任务
  （`POST /api/v1/capture-tasks`），板端每秒轮询 `/tasks/next` → ACK → 等待一个新的
  采样周期（500ms+100ms）后取**新**快照回传 `/result`。
- 状态机：submitted → received → completed / failed / timeout（30s）。
  服务器受理≠设备完成；超时仅表示尚未收到结果。
- 结果入库带 `source=on_demand` + `request_id`，可追踪到唯一任务。
- "暂停周期遥测入库"开关只丢弃周期记录，不停止任务轮询/回执/按需入库——正是
  当堂验证"按钮触发而非周期上报"的工具。
- 重复点击生成不同任务（逐次编号）；关机后任务 30s 超时，旧记录不改标为本次完成。

## 单测证据（已通过）
- `test_on_demand_task_ack_result_and_periodic_pause`：两次点击不同 request_id、
  ACK→received、result→completed 且关联 on_demand 记录、暂停后周期 inserted=0。
- `test_unreceived_task_times_out`：过期任务显示 timeout。
- `test_wrong_device_cannot_complete_task`：非目标设备回传 404。

## 当堂验证步骤（已实机执行 2026-12-31）
1. 网页点击"暂停周期遥测入库"，确认历史不再增长。✅
2. 改变设备状态（如手握升温），点击"采集一次最新数据"。✅
3. 对照任务行 submitted→received→completed 与新观测的 request_id 一致。✅
   实机结果：`request_id` 任务 completed，`telemetry_id=11`，观测 `source=on_demand`、
   `request_id` 一致、`temp_c=34.6`、`time_quality=sntp`。
4. 关闭设备电源后再点一次：等待 30s 显示 timeout；旧记录时间不变。（单测已覆盖，
   实机待拔电操作）
5. 连续快速点击 3 次：3 个不同 request_id，各自独立完成或超时。（单测已覆盖）

## 证据
- [ ] 任务表截图（含 request_id 与三态时间戳）
- [ ] 暂停期间 on_demand 新记录 JSON
- [ ] 关机超时截图
- 首版状态图：见下方 mermaid。

```mermaid
stateDiagram-v2
    [*] --> submitted: Web创建任务
    submitted --> received: 板端ACK
    received --> completed: 新观测回传(request_id关联)
    submitted --> timeout: 30s无回执
    received --> timeout: 30s无结果
    received --> failed: 板端报告错误
    completed --> [*]
    timeout --> [*]
    failed --> [*]
```

## 个人修改点
- 板端新增 expires_at_ms 解析与执行前校验（与第15周共享）。