# 共同测试用例 T01–T12（对照授课计划附表）

按各周已完成能力逐步验收；必要安全状态通过后再试用。每条用例的证据存放在
`docs/weeks/week-XX/` 或 `docs/user-test/`，本表只登记口径与证据路径。

| 编号 | 测试情境 | 合格表现 | 对应周次 | 实现位置 | 证据路径 | 状态 |
|---|---|---|---|---|---|---|
| T01a | 真实采集上行 | 操作设备，采集值/VPS原始记录/页面对应 | 1 | 固件 metrics 循环 + `/api/v1/telemetry` | docs/weeks/week-01/ | 待实机留证 |
| T01b | 远程重新采集 | 暂停周期上报后点击采集，request_id 关联新观测 | 2 | capture-tasks 全链路 + 暂停开关 | docs/weeks/week-02/ | 单测通过；实机待留证 |
| T01c | 断电/超时 | 关闭设备后等待/超时，旧值不标为本次完成 | 2 | `_expire_tasks` 30s 窗口 | server/test_server.py::test_unreceived_task_times_out | ✅ 单测 |
| T02 | 真实语言与语音 | 真实语音经服务转换为已有查询/采集任务，返回真实状态；保留文字入口 | 4–6 | assistant.py + Web Speech API | docs/weeks/week-05/ | 代码就绪；真实调用待凭据+实机 |
| T03 | 视觉结果与用户纠错 | 真实图像经真实视觉模型输出；错误/未知允许重采或纠正 | 7–9 | vision.py + 画廊纠正面板 | docs/weeks/week-08/ | mock 单测通过；真实模型待凭据 |
| T04 | 低置信度/异常结构输出 | 拒识、澄清或受限降级；不执行越界工具、不伪造事实 | 4、8 | CONFIDENCE_FLOOR + 白名单校验 | test_assistant_out_of_whitelist_device_is_refused 等 | ✅ 单测 |
| T05 | 取消与迟到结果 | 取消后迟到响应不重新播报、不恢复已取消任务 | 6、15 | assistant.cancel + reply_id 隔离；任务 timeout 拒绝迟到 result | test_expired_task_rejects_late_result_and_fail | ✅ 单测；语音实测待做 |
| T06 | 来源缺失/观测陈旧 | 区分未尝试、失败、成功和陈旧；上次数据不标为当前成功 | 1、7、10 | /api/v1/device-state 四态 | test_device_state_four_states_and_age | ✅ 单测 |
| T07 | GNSS无解或多源冲突 | 保留最后有效信息及时间并说明不足；不判定设备故障或用户危险 | 10、11 | location 恒 not_attempted；context 冲突检测 | test_context_conflict_network_fresh_data_stale | ✅ 单测 |
| T08 | 主动提醒与显式偏好 | 用户能忽略、纠正和恢复默认；重复事件不持续打扰 | 9、12 | prompts 冷却 + preferences 版本回退 | test_prompt_cooldown_dedup_and_confirm_retake_creates_task | ✅ 单测 |
| T09 | 关闭外网 | 指定目标端本地推理与实体反馈运行；联网能力明确不可用 | 13、15 | local_infer.cpp + LED 闭环 | docs/weeks/week-13/ | 代码就绪；断网实测待做 |
| T10 | 恢复补传/队列满 | 本地保存与远端接收分开；保留原时间并报告缺失，避免重复提醒 | 14、15 | Flash 队列 + (device,boot,seq) 去重 + telemetry_dropped | docs/weeks/week-14/ | 机制在仓；实测待做 |
| T11 | 重复/乱序/过期命令 | 重复去重；旧任务不覆盖新状态；过期/取消命令不再执行 | 15 | 板端 expires_at 校验 + 服务端幂等 | tools/inject_anomalies.py 输出 | 注入脚本就绪；运行待做 |
| T12 | 用户理解与任务恢复 | 参加者能解释关键状态，完成任务并从失败情境恢复；保留原始记录 | 9、16 | 两轮同伴测试 | docs/user-test/round-1,2/ | 模板就绪；待真实参与者 |

## 测量口径

- 任务完成率 = 完成次数 / 实际尝试次数（保留失败与任务类型）。
- 响应时间：输入结束→首次反馈、输入结束→完成、取消→反馈停止；语音链路用同一浏览器
  `performance.now()`（网页"导出交互计时日志"按钮）；跨设备计时注明同步条件（SNTP）。
- 误触发/重复提醒：`/api/v1/prompt-stats` 按真实记录统计，注明事件序列与运行时长。
- 前后比较：第9周与第16周同类任务，记录版本与条件差异；小样本仅用于形成性改进。