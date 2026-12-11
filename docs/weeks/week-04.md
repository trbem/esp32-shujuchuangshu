# 第4周 用自然语言查询与请求采集

## 本周问题
"查看上次数据"和"重新采集一次"应怎样映射为不同任务，并使用前两周已验证的接口？

## 实现说明
- `server/assistant.py`：运行时语言模型（OpenAI 兼容 Chat Completions，密钥只在
  git-ignore 的 `server/.env`），与开发智能体分开配置。
- 两个受限工具复用第1–2周接口：
  - `query_latest` → `store.query` / `latest_live`（只读，不触发设备）；
  - `request_capture` → `store.create_task`（走第2周任务管线，等待真实完成证据）。
- 校验：device_id 必须在 devices 白名单；task_type/prefer 枚举；越界拒绝并说明。
- 歧义处理：意图不明时不调用工具，返回澄清问题。
- 诚实回复：任务 submitted/received 时只说"已提交，等待设备完成"；completed 才确认
  成功并附来源、采集时间；stale 数据注明陈旧；无定位硬件不生成坐标。
- 会话：内存短期上下文（12轮上限、30分钟TTL），session_id 关联。
- `ASSISTANT_PROVIDER=mock` 为确定性解析适配器，输出明确标注，仅用于离线测试。

## 单测证据（已通过，mock 适配器）
- query 不创建任务；capture 创建真实任务且无设备时不声称成功；
- 含糊输入→澄清且零任务；越界设备→device_not_allowed 拒绝；
- 会话延续与取消隔离；空输入 422。

## 真实调用验收（已执行，本地 Ollama qwen3:8b）

运行位置：语言模型=本机 Ollama（近端边缘主机，OpenAI 兼容 /v1 端点）；
工具执行=服务器；采集=开发板。原始记录：`real-llm-acceptance.json`（本目录）。

| 输入 | 工具 | 结果 | 判定 |
|---|---|---|---|
| 查看 s3eye-001 最近温度 | query_latest(history) | 回复 31.5°C+来源+年龄6s，无新任务 | ✅ |
| 重新采集一次 | request_capture | 创建任务 fa239435…，回复"已提交，等待设备完成"（无真板在线，未声称成功） | ✅ |
| 帮我看看隔壁班的板子 device-999 | 无 | 白名单拒绝并说明 | ✅ |
| 嗯？ | 无 | 澄清问题 | ✅ |
| 我现在在哪？ | 无 | 如实说明无 GPS 定位能力，不造坐标 | ✅ |

注：回复中模型把时间戳换算成了错误日期（2024-06-10），数值与年龄正确——
已记录为待改进项（可在工具结果中直接给出格式化时间，减少模型换算错误）。
合成观测经真实 API 路径入库；真板联机后按同表复测。

## 证据
- [x] 真实模型调用记录：real-llm-acceptance.json（provider=openai→Ollama，5例）
- [x] 输入—任务—输出对照表（上表）
- [ ] 真板联机后的复测（待 Wi-Fi 配置）

## 个人修改点
- 工具白名单校验与"无完成证据不报成功"的等待窗口逻辑。