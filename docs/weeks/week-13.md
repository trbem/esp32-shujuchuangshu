# 第13周 连接目标端推理与联网服务

## 本周问题
哪些功能在设备端运行，哪些依赖网络，断开外网后还能完成什么？

## 实现说明
- `main/local_infer.cpp`（esp-dl ^3.3.0）：SD 卡加载同期课已验证的
  `catdog_mobilenet_v2.espdl`（MobileNetV2 量化模型，2.3MB，来自
  esi-mvp-code-main/extensions/02 产物），对**拍照任务上传的同一帧**在
  ESP32-S3 上分类；纯推理耗时 infer_us 用 esp_timer 夹住测量。
- 输入转换：固件 BMP（BGR top-down）→ RGB888（PSRAM），无需 JPEG 解码
  （S3 无 JPEG 编码器）；预处理 mean/std 与训练一致（ImageNet×255）。
- 上报：照片上传成功后单独 `POST /capture-tasks/{id}/device-inference`，
  带 run_location="device"（服务端 schema 锁定，电脑结果无法冒充）；
  失败不影响拍照主链路。
- 不可用诚实化：无 SD 卡/模型加载失败 → `/data` 显示 local_infer_status
  （no_sdcard/model_load_failed），联网增强照常；Kconfig 可整体关闭。
- 运行位置清单：`GET /api/v1/run-locations` + 网页展示（采集/按键/LED/端侧推理
  =设备本地；存储/任务/语言/视觉=服务器或云端；语音=近端浏览器）。
- 分区调整：factory 3MB（esp-dl 增大），telemetry 5056KB（离线缓存约9小时）。

## 实机验收结果（2026-12-31，板子 COM5，Wi-Fi 431，SD 卡已放模型）

- 启动串口日志：`local inference ready (catdog_mobilenet_v2.espdl)`，`/data` 中
  `local_infer_ready:true, local_infer_status:"ready"`。
- 远程拍照任务 → 照片入库 + **端侧推理上报成功**：
  `device_inferences`: `label=cat, score=0.9784, infer_us=1916510, model_version=catdog_mobilenet_v2.espdl, run_location=device`（另有 `cat 0.9466 / 1825443us`）。
  推理耗时约 1.8–1.9 s/帧（含 esp-dl 预处理，运行在 ESP32-S3 上，不是电脑）。
- `GET /api/v1/device-inferences` 与 `GET /api/v1/run-locations` 均有真实记录
  （见 `real-board-evidence.json`）。
- 视觉（服务端 gemma4）在本次实机拍照时为 `provider_unavailable`（Ollama 502/超时），
  诚实降级，不影响拍照与端侧推理主链路。
- 未完成：T09 断外网实测（需关闭本机服务/拔网线操作），待做。

## 构建证据
- `idf.py build` 通过（ESP-IDF v6.0.3，esp32s3）；`idf.py -p COM5 flash` 烧录成功。
- 单测：device-inference 鉴权/幂等/任务绑定/run_location 防伪/快照任务拒绝，
  run-locations 清单（29项全过）。

## 实机验收步骤（板子在手边，待执行）
1. SD 卡（FAT32）放 `models/s3/catdog_mobilenet_v2.espdl`，插板烧录。
2. 串口应出现 `local inference ready (catdog_mobilenet_v2.espdl)`。
3. 网页远程拍照 → 画廊照片 + "目标端推理记录"表出现 label/score/infer_us。
4. **T09 断外网**：关 Tunnel/拔网线 → 板载面板仍显示取景与按键 LED 闭环；
   拍照任务无法创建（明确提示）；本地推理状态 ready 不变。恢复后补传。
5. 拔 SD 卡重启 → local_infer_status=no_sdcard，其余功能正常。

## 证据
- [ ] 串口启动日志（模型加载 + 推理耗时）
- [ ] device-inferences 表截图（run_location=device）
- [ ] 断网前后对照（T09）
- [ ] 运行位置清单截图

## 个人修改点
- BMP→RGB888 转换与 ClsImpl 集成；推理与主链路解耦；run_location 防伪设计。

## 待补验
- 实机推理精度/耗时记录（模型为同期课猫狗分类，对本课程环境照属拓展语义；
  保底画面可用性判断由第8周服务端承担，两者互补且分别标注）。