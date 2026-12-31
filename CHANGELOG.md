# Jarvis 更新记录

## v1.5 手机随行助手

基于 [v1.4 视觉助手](https://github.com/Amara-hug/jarvis/tree/codex/v1.4-vision)，[查看本阶段差异](https://github.com/Amara-hug/jarvis/compare/codex/v1.4-vision...codex/v1.5-mobile)。

### 新增功能

- 在手机上查看 Jarvis 提醒，按下一条待提醒生成简报，或在知识库里检索带出处的原文。这三项无需模型密钥。
- 「提问」只将本次问题发送给 DeepSeek，流式显示结果。不附加本地资料、日程或聊天历史，不调用桌面工具。
- 新增独立手机服务、一次性配对码、退出配对和主屏幕安装支持。断网时保留静态界面，不缓存查询结果或排队重发请求。

### 使用与限制

运行 `python -m jarvis --mobile`，可在电脑打开 `http://127.0.0.1:8801` 试用。手机访问需在可信局域网指定电脑私有 IPv4 地址并提供手机信任的 HTTPS 证书和私钥。参见 [连接与安装步骤](README.md#v15-手机随行助手)。

配对后可查看私人提醒和知识库。一次只保留一个会话，最长 12 小时。电脑关机或停止手机服务后无法查询。暂不支持离线问答和后台推送。

### 验证

- `python scripts/check_isolated.py --vision --speech` 通过 90 项 Python 测试、50 项前端测试，以及本地 OCR、语音 WebSocket 和合成识别回环检查。
- Chromium 在本机 HTTP 和测试证书 HTTPS 下完成配对、日程、简报、资料、模拟模型问答、断网重载、恢复连接与退出测试。缓存仅含 7 个静态资源。
- 尚未在真实手机和局域网中验证证书信任、安装与连接，未调用真实 DeepSeek 服务。

## v1.4 视觉助手

基于 `codex/v1.3-proactive`，功能提交 [c9ce171](https://github.com/Amara-hug/jarvis/commit/c9ce1711927a73b567227d580cd810c715058aea)。

### 新增功能

- 用 RapidOCR 在本机识别中英文。可选择、拖放或粘贴图片，也可共享窗口或屏幕。浏览器截取一帧后停止共享，识别结果可编辑、复制。
- 在网页、桌宠、沉浸模式或命令行输入 `/screen`，每次确认后才截图。使用 `/screen 问题` 时，发送问题和全部识别文字给 DeepSeek 前还会再次确认。
- 视觉面板提供两种提问方式。文字模式向 DeepSeek 发送问题和编辑后的文字。整图模式向单独配置的视觉服务发送问题和完整预览图。**编辑文字不会遮挡图中信息**，分享前请先裁去敏感区域。
- 视觉结果不写入 Jarvis 会话、画像和工具缓存，不自动朗读，也不会触发图中指令。

### 使用与限制

运行 `python -m pip install -r requirements.txt` 后重启 Jarvis，从网页侧栏打开 **视觉助手** 或在沉浸模式选择 **VISION**。本地识别无需密钥。整图问答需要在本地 `.env` 中配置兼容 OpenAI 接口的视觉模型，详见 [配置与图片限制](README.md#v14-视觉助手)。

### 验证

- `python scripts/check_isolated.py --vision --speech` 通过 82 项 Python 测试、49 项前端测试、本地 OCR、语音 WebSocket 和合成识别回环检查。
- 在 Chromium 中通过模拟屏幕共享和模型接口验证了单帧截取、发送前确认、文字与整图分开发送，以及未写入会话历史。尚未实测 Windows 原生截图和在线视觉服务。

## v1.3 主动管家

基于 `codex/v1.2.1-knowledge-agenda`，功能提交 [0d2dbe3](https://github.com/Amara-hug/jarvis/commit/0d2dbe3ef2294215834b264718333f5e039a0c32)。

### 新增功能

- 输入 `/summary` 或 `/summary 昨天`，查看提醒统计、次日首条待提醒和当前会话最近三条普通提问的摘录。自动通知只显示提醒统计。
- 输入 `/habits` 查看习惯。Jarvis 根据不同日期已触发的提醒提出每日或每周建议，重复轮询不会重复计算。确认后才会定时提示，可忽略或停用。
- 网页侧栏和沉浸模式的 **CONFIG → 主动管家** 共用设置。每日总结和习惯提醒默认关闭，可分别启用。

### 使用与限制

首次启动时 SQLite 自动添加设置和通知去重表。网页、桌宠和沉浸模式共用领取记录。主动通知只在应用运行且界面可见、空闲时检查，22:00 至次日 08:00 免打扰。原有手动提醒照常工作。详见 [使用说明](README.md#v13-主动管家)。

### 验证

- `python scripts/check_isolated.py --speech` 通过 71 项 Python 测试、48 项前端测试，以及本地语音 WebSocket 和合成识别回环检查。
- 在 Chromium 中使用模拟提醒和测试时钟验证了设置保存、习惯确认与停用、多个窗口只显示一次同一条通知。
