# 第15周 处理重复、迟到与过期任务（系统联调）

## 本周问题
网络恢复后旧命令到达，系统会不会再次提醒或执行已经取消的任务？

## 实现说明
- **板端过期校验（本轮新增，修补检查报告缺口）**：任务下发解析 expires_at_ms，
  ACK 前与执行前双重检查；过期 → `fail("task expired on device")`，不执行、不复活。
  无 SNTP 墙钟时跳过并日志注明（不冒充已验证）。
- 服务端：`_expire_tasks` 30s 窗口；timeout 后迟到 result/fail/ack 均 409；
  completed 后迟到 fail 409（结果不被改写）。
- 去重：遥测 (device,boot,seq)、照片 request_id、事件 (device,event_id) 三路幂等。
- 取消优先级：事件 responded 后不可取消（409）；cancel 与 respond 竞态回退轮询。
- 主动提醒去重+冷却（第9/12周）：同事件重放不重复打扰。
- 注入工具 `tools/inject_anomalies.py`：对真实服务运行确定性序列
  （重复批次/乱序/完成后迟到失败/跨设备伪造/无密钥/服务不可用），
  输出预期vs实际对照 JSON+Markdown 存档。

## 单测证据（已通过）
- test_expired_task_rejects_late_result_and_fail
- test_completed_task_ignores_late_failure
- test_wrong_device_cannot_complete_task
- test_auth_insert_and_idempotency / photo / events 幂等

## 联调步骤（待执行）
1. 启动服务，运行：
   `python tools/inject_anomalies.py http://127.0.0.1:8080 --api-key <KEY> --device-id s3eye-001 --out docs/weeks/week-15`
   全部 PASS 后归档输出。
2. 真板过期测试：创建任务后立即断网 35s 再恢复 → 板端收到过期任务 →
   串口 "arrived expired; refusing to execute" + 任务 failed（非 completed）。
3. 冻结版本：记录固件 commit、服务端 commit、模型版本于本文件末尾。
4. 三课共同用例回归：模型（视觉）、端侧（推理/反馈）、交互（状态/提醒）。

## 证据
- [ ] inject-*.md / inject-*.json（脚本真实输出）
- [ ] 过期任务串口日志 + 任务表截图
- [ ] 剩余问题与补验安排清单

## 版本冻结（联调时填写）
- 固件 commit：____
- 服务端 commit：____
- 视觉模型：____ / 端侧模型：catdog_mobilenet_v2.espdl

## 个人修改点
- 板端 expires_at 双重校验；迟到结果隔离的服务端 409 语义。