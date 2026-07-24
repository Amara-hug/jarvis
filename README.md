# J.A.R.V.I.S. — 个人桌面 AI 助手

一个运行在 Windows 上的私人 AI 管家，支持语音唤醒、桌面宠物和沉浸式对话两种模式。

## 功能

- **双模式**：桌面宠物（220×200 置顶悬浮）+ 沉浸式全屏
- **语音唤醒**：喊 "Jarvis" 或 "贾维斯" 唤醒，Web Speech API 持续监听
- **流式对话**：SSE 流式传输，DeepSeek LLM + Function Calling
- **7个内置工具**：打开应用、搜索网页、屏幕截图、剪贴板读写、定时提醒、系统信息
- **记忆系统**：短期记忆（40轮上下文）+ 长期画像（SQLite，带衰减遗忘）
- **语音合成**：edge-tts 中文神经语音，逐字同步朗读
- **通知队列**：最多5条并行显示，4种类型，滑入动画
- **打字机动画**：35ms/字渐显，TTS 播放时加速
- **双击宠物**：直接语音对话（跳过唤醒词）

## 快速开始

### 环境要求

- Windows 10/11
- Python 3.11+
- 浏览器（用于语音识别）

### 安装

```bash
pip install -r requirements.txt
```

### 配置

创建 `.env` 文件（已自动忽略）：

```env
DEEPSEEK_API_KEY=你的DeepSeek_API密钥
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat
JARVIS_PORT=8004
JARVIS_HOST=127.0.0.1
```

### 运行

```bash
# 方式1
python -m jarvis

# 方式2
双击 run.bat
```

启动后桌面右下角会出现 Jarvis 宠物，喊 "Jarvis" 唤醒，或点击宠物展开沉浸模式。

## 使用说明

| 操作 | 方式 |
|------|------|
| 唤醒 | 喊 "Jarvis" / "贾维斯" |
| 语音输入 | 唤醒后自动聆听，或沉浸模式按 Ctrl+M |
| 文字输入 | 任意键开始输入，Enter 发送，Esc 取消 |
| 展开沉浸模式 | 单击宠物 |
| 宠物内直接对话 | 双击宠物 |
| 缩回宠物 | 沉浸模式按 Esc |

## 项目结构

```
├── jarvis/
│   ├── server.py          # FastAPI + SSE 聊天 API
│   ├── llm.py             # DeepSeek LLM 客户端 (工具调用 + 图像)
│   ├── tools.py           # 7个工具 (打开应用/搜索/截图/剪贴板/提醒)
│   ├── persona.py         # 人格系统 (情绪检测 + 记忆提取)
│   ├── desktop.py         # pywebview 双窗口管理 + 系统托盘
│   ├── config.py          # 配置管理 + 运行时配置
│   ├── tts.py             # edge-tts 语音合成
│   ├── memory/
│   │   ├── short_term.py  # 短期记忆 (内存队列)
│   │   ├── long_term.py   # 长期记忆 (SQLite + 衰减)
│   │   └── decay.py       # 衰减权重计算
│   └── web/
│       ├── pet.html       # 桌面宠物 (Canvas 粒子 + 唤醒词 + 通知)
│       └── immersive.html # 沉浸模式 (聊天气泡 + 打字机 + 粒子)
├── run.bat                # 一键启动
├── DESIGN.md              # 设计文档
└── requirements.txt
```

## 技术栈

| 组件 | 选型 |
|------|------|
| LLM | DeepSeek (OpenAI 兼容 API) |
| 后端 | FastAPI + SSE |
| 桌面框架 | pywebview 6.x |
| 语音识别 | Web Speech API |
| 语音合成 | edge-tts (zh-CN-YunxiNeural) |
| 前端渲染 | Canvas 2D API |
| 截图 | PIL ImageGrab |
| 记忆存储 | SQLite |

## 许可证

MIT
