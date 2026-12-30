# J.A.R.V.I.S. — 个人桌面 AI 助手

一个运行在 Windows 上的私人 AI 管家，支持语音唤醒、桌面宠物和沉浸式对话两种模式。

## 功能

- **本地知识库**：查找 Markdown 和 TXT 原文，按需让 DeepSeek 根据匹配片段归纳，答案附文件名和行号。
- **双模式**：桌面宠物（280×220 置顶悬浮）+ 沉浸式全屏中控台
- **本地语音唤醒与识别**：Sherpa-ONNX 在本机完成中英唤醒词、VAD 和流式中文识别；模型不可用时自动回退 Web Speech
- **低延迟流式对话**：普通聊天单次主模型请求，SSE 流式传输，可取消且支持请求幂等
- **7个内置工具**：打开应用、搜索网页、屏幕截图、剪贴板读写、定时提醒、系统信息
- **持久记忆**：会话、提醒、用户画像均由 SQLite 保存，支持相关旧对话检索与 token 预算
- **流式语音合成**：默认优先使用本地 Sherpa-ONNX，失败时回退到 Edge TTS。先播首个短句，再顺序预取和播放
- **运行诊断**：滚动日志、延迟指标、依赖/数据库/语音环境自检
- **自适应渲染**：根据性能自动调整 3D 核心、粒子和帧率，也可在 CONFIG 中手动选择
- **通知队列**：最多5条并行显示，4种类型，滑入动画
- **打字机动画**：35ms/字渐显，TTS 播放时加速
- **双击宠物**：直接语音对话（跳过唤醒词）

## 快速开始

### 环境要求

- Windows 10/11
- Python 3.11+
- WebView2（Windows 10/11 通常已内置；仅在本地语音不可用时使用其 Web Speech 能力）

### 安装

```bash
pip install -r requirements.txt
python scripts/setup_local_speech.py
```

`setup_local_speech.py` 会下载约定版本的唤醒、中文流式识别和 VAD 模型到
`models/speech/`。如果尚未安装 Python 包，可改用：

```bash
python scripts/setup_local_speech.py --install-package
```

请务必使用与 `python -m jarvis` 相同的 Python 解释器执行安装命令。本地模型
加载失败时界面仍可使用 Web Speech，不会阻塞文字对话。
Python 3.10 会安装最后一代兼容版本的 Sherpa-ONNX 1.12.x；Python 3.11+
使用 1.13.x。

### 配置

创建 `.env` 文件（已自动忽略）：

```env
DEEPSEEK_API_KEY=你的DeepSeek_API密钥
JARVIS_USER_NAME=主人
JARVIS_TTS_VOICE=zh-CN-XiaoxiaoNeural
JARVIS_TTS_RATE=+3%
```

### 运行

```bash
# 方式1
python -m jarvis

# 方式2
双击 run.bat
```

启动后桌面右下角会出现 Jarvis 宠物，喊 "Jarvis" 唤醒，或点击宠物展开沉浸模式。

服务只监听本机的 8800 端口。端口被占用时会提示并退出，原有进程会保持运行。
桌面宠物和沉浸界面共享 `desktop` 对话，`--web` 使用 `default` 对话。清空只影响当前会话，保留用户画像和定时提醒。
SQLite 支持 FTS5 时会在首次启动时为旧对话建立检索索引，之后随对话同步更新。不支持 FTS5 时自动使用普通查询。

## 使用说明

| 操作 | 方式 |
|------|------|
| 唤醒 | 喊 "Jarvis" / "贾维斯" |
| 语音输入 | 唤醒后自动聆听，或沉浸模式按 Ctrl+M |
| 文字输入 | 任意键开始输入，Enter 发送，Esc 取消 |
| 展开沉浸模式 | 单击宠物 |
| 宠物内直接对话 | 双击宠物 |
| 缩回宠物 | 沉浸模式按 Esc |

### v1.2 知识库

先试试随项目附带的 [Jarvis 使用指南](knowledge/Jarvis使用指南.md)。在网页版点“📚 知识库”，或在桌宠、沉浸模式、网页、命令行中输入以下命令。命令行可用 `python -m jarvis.main` 启动。

| 目标 | 输入 | 数据处理 |
|------|------|----------|
| 查看可用文档和用法 | `/kb` | 本地读取，无需密钥 |
| 查原文 | `/kb 语音唤醒` 或“查知识库，语音唤醒” | 本地返回匹配片段、文件名和起始行 |
| 归纳答案 | `/kb ask 如何唤醒桌宠？` 或“问知识库，如何唤醒桌宠？” | 将问题和最多 3 段相关原文发给 DeepSeek，按编号显示参考来源 |

**添加文档**　把 UTF-8 的 `.md` 或 `.txt` 文件直接放到项目根目录下的 `knowledge/`。下一次新查询会读取文件的最新内容。除内置指南外，该目录已加入 Git 忽略规则。请保留指南原文件名，并将个人资料另存为新文件。

- 只读顶层普通文件，跳过以点开头的文件、链接、空文件和无效编码。按文件名排序，最多检查 128 个候选文件，单个文件最多 512 KiB，读取的有效内容合计最多 8 MiB。扫描和检索默认限时 5 秒。
- 支持中文相邻双字和英文单词匹配。每次提问应带上具体主题，问题最长 512 个字符。没有命中时会提示换关键词。缺少密钥或模型在回答前不可用时会返回本地原文。
- 普通聊天不扫描知识库。模型归纳不使用桌面工具、历史对话或用户画像。文件名和行号由本机附加。请结合原文核对模型结论。
- 桌面和网页的知识库问答只显示文字，不自动朗读。结果保留在本机当前会话中，清空会话可删除记录。删除源文件不会清除已有记录。知识库问答不会参与画像提取，也不会自动进入后续普通聊天的上下文。命令行不保存知识库问答。
- 升级时 SQLite 自动为已有对话增加 `include_in_context` 标记，保留原有历史。重试相同请求 ID 会复用已完成的结果。

### v1.1.1 语音和记忆

- 桌宠、沉浸模式和网页版只会自动发送非空的最终识别结果。断线、超时或识别未完成时，已有临时文字会留在输入框。确认后按 Enter 发送，按 Esc 丢弃。已有手写草稿会优先保留。
- 网页版可在侧栏勾选“语音提问后，播报完自动续听”，默认关闭。只有用麦克风提问、开启朗读并播报结束后才会自动续听。打字、静音、离开页面或清空对话会取消续听。桌宠仍支持前台唤醒词。
- 网页版的“遗忘”使用画像记录 ID。同名记录不再互相影响。命令行 `/forget 名称` 遇到重名会列出可选记录和对应的 `/forget --id ID` 命令。
- `DELETE /api/profile/by-id/{profile_id}` 按记录删除，记录不存在时返回 HTTP 404。原有 `DELETE /api/profile/{key}` 在名称唯一时仍可用，重名时返回 HTTP 409。
- 首次启动会在 SQLite 中新增 `profile_clock` 和 `profile_versions` 表。各窗口共用更新顺序，较早的分析不会覆盖较新的同一字段或恢复已删除的记录。删除后保留字段指纹和版本号，后续对话可重新记住该偏好。遗忘画像和清空对话历史是独立操作。

## 项目结构

```
├── jarvis/
│   ├── server.py          # FastAPI + SSE 聊天 API
│   ├── orchestrator.py   # 显式意图路由、检索与回答合成
│   ├── knowledge.py      # 本地文档读取、切分、排序与来源
│   ├── llm.py             # DeepSeek LLM 客户端 (工具调用 + 图像)
│   ├── tools.py           # 7个工具 (打开应用/搜索/截图/剪贴板/提醒)
│   ├── persona.py         # 人格系统 (情绪检测 + 记忆提取)
│   ├── desktop.py         # pywebview 双窗口管理 + 系统托盘
│   ├── config.py          # 配置管理 + 运行时配置
│   ├── tts.py             # 本地与 Edge 语音合成、降级与缓存
│   ├── diagnostics.py     # 日志、指标与运行环境自检
│   ├── memory/
│   │   ├── short_term.py  # 兼容层
│   │   ├── long_term.py   # 会话/提醒/画像/幂等记录 (SQLite)
│   │   └── decay.py       # 衰减权重计算
│   └── web/
│       ├── chat-client.js # 共享流式响应解析、确认与语音分段
│       ├── pet.html       # 桌面宠物 (Canvas 粒子 + 唤醒词 + 通知)
│       └── immersive.html # 沉浸模式 (聊天气泡 + 打字机 + 粒子)
├── knowledge/            # 本地知识库和内置指南
├── run.bat                # 一键启动
├── DESIGN.md              # 设计文档
├── tests/                 # 单元测试与前端语法检查
└── requirements.txt
```

## 技术栈

| 组件 | 选型 |
|------|------|
| LLM | DeepSeek (OpenAI 兼容 API) |
| 后端 | FastAPI + SSE |
| 桌面框架 | pywebview 6.x |
| 语音识别 | Sherpa-ONNX 本地 KWS + Silero VAD + 流式 Zipformer CTC；Web Speech 降级 |
| 语音合成 | Sherpa-ONNX MeloTTS + Edge TTS（JARVIS_TTS_BACKEND 可选 auto、local、edge） |
| 前端渲染 | Canvas 伪 3D 投影 + 自适应质量 |
| 截图 | PIL ImageGrab |
| 记忆存储 | SQLite |

## 验证

推荐安装项目依赖后使用 Python 和 Node.js 18+ 运行隔离测试。脚本在临时目录内复制源码和测试，使用虚拟环境及独立数据库。测试中的模型请求与桌面操作使用模拟实现，无需打开窗口或接入麦克风。

```bash
python scripts/check_isolated.py
# 已安装本地语音模型时，可额外检查离线语音服务
python scripts/check_isolated.py --speech
```

运行日志写入项目根目录的 `jarvis.log`（自动轮转）。沉浸界面右上角 `CONFIG` 可查看自检结果。

## 许可证

MIT
