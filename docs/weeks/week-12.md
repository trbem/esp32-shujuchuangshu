# 第12周 让用户纠错影响后续提醒

## 本周问题
用户说"这次不用提醒"，系统怎样记住当前选择，又能恢复默认？

## 实现说明
- 显式偏好（`preferences` 表，版本化）：
  - `proactive_prompts_enabled`（0/1）：关闭后 maybe_prompt 直接抑制；
  - `prompt_cooldown_ms`（0–3600000）：冷却窗口可调。
- 每次修改 version+1，历史保留；"恢复默认偏好"写入新版本回到默认值——
  **可回退**，不是删除历史。
- 用户动作五选一：确认重拍 / 纠正（第8周视觉纠正）/ 忽略 / 稍后 / 不再提醒；
  "恢复默认"在偏好区。全部入库可查。
- 前后对照：`GET /api/v1/prompt-stats?device_id=` 按真实记录统计各状态次数；
  同一事件重放（冷却内重复黑帧）不重复触发。
- 明确边界：保存反馈≠在线学习；本项目只做显式规则/偏好调整。

## 单测证据（已通过）
- `test_disable_prompts_preference_and_reset`：关闭→零询问→恢复→重新询问，
  版本轨迹≥2。
- `test_preference_whitelist_rejects_unknown_key`：越界偏好键 400。
- `test_prompt_cooldown_dedup_and_confirm_retake_creates_task`：重放去重。

## 当堂验证步骤（待实机执行）
1. 黑帧触发询问 → 点"不再提醒" → 再拍黑帧 ×3 → 零询问。
2. 查看偏好历史（版本号递增）→ 点"恢复默认偏好" → 黑帧再次询问。
3. 导出 prompt-stats：修改前后重复提醒次数对照（真实计数）。
4. 网页勾选框直接开关偏好，与按钮动作等效。

## 证据
- [ ] 偏好变化与回退记录（/api/v1/preferences history JSON）
- [ ] 前后对照表（prompt-stats 截图 + 事件序列说明）
- [ ] 课堂展示：多源交互增量演示记录

## 个人项目迁移
"用户可见、可撤回的偏好设置"模块已选定（见 week-09），本週完成其验证任务。