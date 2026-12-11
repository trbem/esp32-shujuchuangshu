# 第10周 区分传感器观测与当前状态

## 本周问题
定位、运动和网络信息不是同时到达，怎样避免把旧数据当成当前状态？

## 实现说明
- `GET /api/v1/device-state?device_id=`：每个来源独立四态
  `ok / stale / failed / not_attempted` + 数据年龄（now−观测时间）+
  观测/接收时间 + time_quality。
- 来源：imu、temperature（随遥测）、network（由服务器最近接触推得，注明非独立
  传感器）、camera（lcd_err 判定取景失败）、photo（最近远程照片，历史不冒充当前）、
  location（**本板无 GNSS，恒 not_attempted，不提供坐标**）。
- 陈旧阈值：imu/温度/网络 30s，camera 120s，photo 7天；stale 仅表示未更新，
  文案明确"不代表故障"。
- time_quality：板端 SNTP 未同步时 captured_at_ms=0、quality=relative；
  同步后 sntp。Flash 记录用 reserved 字节承载，旧记录读回 relative（正确描述）。
- 网页"设备状态"卡片区：状态 pill + 年龄 + 时间质量 + 来源说明。
- 对照案例："有旧位置但本次 no_fix"→本项目 location 恒未尝试；
  "网络在线但位置未更新"→ network ok + imu stale 组合（第11周冲突规则 R4）。

## 单测证据（已通过）
- `test_time_quality_defaults_and_persists`：旧固件缺字段按 captured_at 推断；
  显式 relative 尊重。
- `test_device_state_four_states_and_age`：无数据全 not_attempted；新鲜 ok+年龄；
  旧数据 stale 非 failed；accel_ok=false → imu failed 而温度不受牵连。

## 当堂验证步骤（待实机执行）
1. 正常上报：各源 ok，年龄秒级。
2. 断网 60s 再恢复：补传记录按原观测时间解释；状态区先 stale 后 ok。
3. 暂停周期入库：network 仍 ok（任务轮询接触）但 imu/temperature 变 stale——
   直观展示"在线≠数据新鲜"。
4. SNTP 前开机（断外网启动）：time_quality=relative 显示。

## 证据
- [ ] 四态截图（ok/stale/failed/not_attempted 各一）
- [ ] 断网补传前后状态对照
- [ ] 时间处理测试记录

## 个人修改点
- 四态判定与年龄计算；location 诚实标注；time_quality 贯通三端。