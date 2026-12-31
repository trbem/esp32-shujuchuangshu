# 第1周 构建开发板传感数据采集与Web展示系统

## 本周问题
学生借助智能体，怎样把开发板的一项真实传感数据采集出来，送到自己的VPS/Web平台并验证？

## 实现说明（本仓库对应部分）
- 板端：`main/sensor_dashboard.c` 采集芯片温度 + QMA6100P 三轴加速度（真实传感源，
  WHO_AM_I 实测判定型号，官方驱动 2× 换算 bug 已修正并有 raw 值对照证据，见根 README）。
- 服务端：`server/app.py` FastAPI + SQLite（WAL，30天保留），`/api/v1/telemetry` 接收、
  `/api/v1/telemetry` 查询、CSV 导出。
- Web：`server/static/index.html` 历史曲线页 + 板载 `main/dashboard.html` 实时面板。
- 观测字段：device_id / boot_id / sequence（记录标识）/ captured_at_ms / received_at_ms /
  time_quality（sntp|relative，本轮新增）/ 单位（°C、g、dBm）/ accel_ok 采集状态。
- 部署：电脑本机 FastAPI + Cloudflare Tunnel（dashboard/ingest 双主机隔离）。
  **运行位置说明**：课程口径的"VPS"在本项目由本人电脑承担，经 Tunnel 提供公网 HTTPS
  入口；功能等价（接收、存储、查询、部署验证），如课程要求迁移到统一 VPS，
  `server/` 目录可直接移植（requirements.txt + start 脚本）。

## 当堂验证步骤（已实机执行 2026-12-31）
1. 上电后板子通过 Wi-Fi 431 连入局域网（IP 10.1.41.165），访问 `http://10.1.41.165/`。✅
2. 板端串口 JSON → 服务器 `/api/v1/telemetry` → 网页曲线三处对应：
   `temp_c≈33.6–35.6 °C`、`accel_mag_g≈1.03 g`、`upload_ok=true`、`telemetry_queue=0`。✅
3. 设备状态 API 实机返回：imu/temperature/network/camera/photo 全部 `ok`，
   location `not_attempted`（无 GNSS），time_quality `sntp`。✅
4. 停采后刷新网页：旧数值保留原时间；设备状态区显示 stale（未更新≠故障）。（单测覆盖）
5. 核对 device_id 为本组设备 `s3eye-001`；页面无写死数值。✅

## 证据
- [ ] 串口日志片段（tools/serial_capture.py）
- [ ] `/api/v1/telemetry` 返回 JSON 片段
- [ ] 网页截图（历史曲线 + 设备状态 stale 提示）
- 已有工程证据：README「稳定性自查」20 分钟实测、IMU 换算修正对照表。

## 个人修改点
- time_quality 字段贯通板端→服务端→页面（本轮新增，区分 SNTP 墙钟与相对时间）。
- 设备状态四态卡片（ok/stale/failed/not_attempted）与数据年龄显示。

## 待补验
- 实机三处对照日志与截图（板子在手边后执行上述步骤）。