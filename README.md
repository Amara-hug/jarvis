# J.A.R.V.I.S. — 个人桌面 AI 助手

一个运行在 Windows 上的私人 AI 管家，支持语音唤醒、桌面宠物和沉浸式对话两种模式。

## 功能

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

`setup_local_speech.py` 会把唤醒、中文流式识别、语音合成和 VAD 模型安装到
`models/speech/`。如果尚未安装 Python 包，可以同时安装依赖。

```bash
python scripts/setup_local_speech.py --install-package
```

请务必使用与 `python -m jarvis` 相同的 Python 解释器执行安装命令。本地模型
加载失败时界面仍可使用 Web Speech，不会阻塞文字对话。
Python 3.10 会安装最后一代兼容版本的 Sherpa-ONNX 1.12.x；Python 3.11+
使用 1.13.x。

安装脚本默认从 GitHub 官方发布页下载。下载中断后重新运行同一条命令即可续传。
脚本只会在文件大小和 SHA-256 均符合预期时使用下载包。已经安装且文件齐全的模型目录会保留。
如果现有的 VAD 文件与指定版本不同，脚本会提示你先将其移到别处，避免覆盖自定义模型。

需要通过镜像下载时，可在运行安装脚本前设置环境变量 `JARVIS_GITHUB_MIRROR`。
它应为你信任的 HTTPS 镜像前缀，脚本会在其后拼接完整的 GitHub 下载地址。
镜像文件同样需要通过校验。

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

### v1.2.0 界面与性能

- 桌宠和沉浸界面支持高分屏。核心光环、星云、轨道和粒子随对话状态变化，切换状态时延续当前转角。
- 在沉浸界面右上角打开 `CONFIG`，可选择自动、高、均衡或低画质。自动模式根据绘制用时和帧间隔调节画质，高、均衡、低三档的目标上限分别为 60、45、30 帧/秒。低画质会减少粒子并省略部分背景和轨道特效。
- 关闭“界面动态效果”后，画布在状态、窗口尺寸或设置变化时重绘。聆听和播报状态仍然可见，文字随响应直接显示。窗口隐藏时暂停绘制，恢复后从原来的角度继续。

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
│       ├── render-engine.js # 桌宠与沉浸界面共用的动画调度、画质和粒子计算
│       ├── pet.html       # 桌面宠物 (Canvas 粒子 + 唤醒词 + 通知)
│       └── immersive.html # 沉浸模式 (聊天气泡 + 打字机 + 粒子)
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

推荐安装项目依赖后使用 Python 和 Node.js 18+ 运行隔离测试。脚本在临时目录内复制源码和测试，使用虚拟环境及独立数据库。测试中的模型请求、文件下载与桌面操作使用模拟实现。前端通过模拟动画帧检查转角、帧率、画质和静止状态，无需打开窗口或接入麦克风。

```bash
python scripts/check_isolated.py
# 已安装本地语音模型时，可额外检查离线语音服务
python scripts/check_isolated.py --speech
```

运行日志写入项目根目录的 `jarvis.log`（自动轮转）。沉浸界面右上角 `CONFIG` 可查看自检结果。

## 许可证

MIT
