# 第6周 让语音任务可以澄清与停止

## 本周问题
系统听错了、用户改变主意或回答迟到时，如何保持交互连续？

## 实现说明
- 澄清：助手意图不明时返回澄清问题（不调用工具）；会话短期上下文
  （12轮/30分钟）支持追问后继续。
- 停止/取消：网页"⏹ 停止/取消"立即 `speechSynthesis.cancel()`，并调用
  `POST /api/v1/assistant/cancel` 标记 reply_id；在途请求返回后按
  status=cancelled / activeReply 失配丢弃，**不播报、不触发动作**。
- 迟到隔离：服务端 `reply-status` 可查询某 reply 是否已取消；新任务的
  activeReply 覆盖旧值，旧回复到达时不会覆盖新状态。
- 计时：同一浏览器时钟记录 输入结束→首次反馈、→完成、取消→停止播报，
  可导出 JSON（第16周指标计算原料）。

## 单测证据（已通过）
- `test_assistant_session_context_and_cancel_isolation`：取消后 reply-status=true。
- `test_assistant_ambiguous_input_asks_clarification`：澄清零任务。

## 当堂验证步骤（待实机执行）
1. 说含糊话（"那个…弄一下"）→ 助手澄清 → 补充"重新采集一次"→ 正常执行。
2. 发起慢任务（设备关机）后立即点停止：播报不发声；稍后任务超时结果到达，
   页面不重新播报、不显示为本次成功。
3. 连续两次查询：第二次回答不被第一次迟到结果覆盖。
4. 导出计时日志，计算三个时间差。

## 证据
- [ ] 取消时序记录（timing JSON + 截图）
- [ ] 连续查询对照
- [ ] 慢响应/迟到注入记录（可关设备或用 .env 错误 key 模拟慢失败）

## 个人修改点
- reply_id 全链路（前端 activeReply ↔ 服务端 cancelled_reply_ids）。
- 语言交互版本：commit 见 git log（week4-6 系列）。