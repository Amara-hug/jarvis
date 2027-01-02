# Jarvis — 个人 AI 助手设计文档

> 版本: v2.0  
> 最后更新: 2027-01-02  
> 状态: v1.10 已完成，可运行

---

## 目录

1. [项目愿景](#1-项目愿景)
2. [架构总览](#2-架构总览)
3. [人格设定](#3-人格设定)
4. [记忆系统](#4-记忆系统)
5. [Agent 通信协议](#5-agent-通信协议)
6. [增强设计](#6-增强设计)
7. [技术栈](#7-技术栈)
8. [已实现功能](#8-已实现功能-2026-12-31)
9. [运行方式](#9-运行方式)
10. [设计路线图 (原设计阶段)](#10-设计路线图-原设计阶段)
11. [附录: 设计决策记录](#附录-设计决策记录)

---

## 1. 项目愿景

做一个像《钢铁侠》中贾维斯一样的个人 AI 助手，具备:

- **全知全能的对话能力** — 像和真人管家说话一样自然
- **多 Agent 协同** — 后台多个专业 Agent 协作,前端只看到一个贾维斯
- **深度定制** — 编排、记忆和语音都在本项目中实现，可以按需修改
- **温柔有温度** — 人格温和从容,能感知情绪,关心体现在记住每件小事
- **渐进式主动性** — 默认安静陪伴,用户授权某个领域后才在该领域主动守护

**使用场景**: 日常生活全方位个人助手。

---

## 2. 架构总览

分层架构,共六层:

```
用户
  ↕
🎭 Persona 人格层 — 统一对话入口,情绪感知,结果过滤器
  ↕
⚙️ 编排层 — Intent Router + Orchestrator
  ↕
🤖 Agent 池 — 日程 / 消息 / 知识 / 行动 / 插件
  ↕
🗄️ 记忆层 — 短期 / 长期画像 / 知识图谱 / 事件日志 / 习惯追踪
  ↕
🪞 反思层 — 后台定时分析,授权后主动提醒
```

### 架构图

完整架构图文件: [`docs/architecture.drawio`](docs/architecture.drawio) — 用 draw.io 打开可编辑,也可导出为 PNG/SVG。

**图的阅读顺序**: 从上到下六层,层与层之间通过箭头表示数据/控制流向。右侧栏补充了技术栈选型,底部是图例。

**图中的关键流向**:
- 🟢 绿色实线 = 同步调用 (用户 ↔ Persona、Persona → Router → Orchestrator)
- 🔵 蓝色实线 = 委派任务 (Orchestrator → Agent 池)
- 🔵 蓝色虚线 = 返回结果 + 数据读写 (Agent → Orchestrator、记忆层 → 上层)
- 🔴 红色虚线 = 授权后的主动提醒 (反思层 → Persona)

以下为架构图的 Mermaid 文本表示 (便于 diff 和版本对比):

```mermaid
graph TD
    U["🧑 用户"] <==>|"语音/文字"| P

    subgraph Persona["🎭 Persona 人格层"]
        P["Jarvis 对话核心"]
        E["💛 情绪感知"]
        F["🔇 结果过滤器"]
        P --- E
        P --- F
    end

    subgraph Orchestration["⚙️ 编排层"]
        R["Intent Router<br/>意图+情绪+实体"]
        O["Orchestrator<br/>并行/串行 · 超时控制"]
        R --> O
    end

    subgraph Agents["🤖 Agent 池"]
        A1["📅 日程"]
        A2["📧 消息"]
        A3["🌐 知识"]
        A4["💻 行动"]
        A5["🔌 插件"]
    end

    subgraph Memory["🗄️ 记忆层"]
        M1["💬 短期记忆"]
        M2["👤 长期画像"]
        M3["🧩 知识图谱"]
        M4["📝 事件日志"]
        M5["🕐 习惯追踪"]
    end

    subgraph Reflection["🪞 反思层"]
        RF["后台反思引擎"]
        DC["📉 衰减计算"]
        HB["🔍 习惯发现"]
    end

    P --> R
    O --> A1 & A2 & A3 & A4 & A5
    A1 & A2 & A3 & A4 & A5 --> O
    O --> P
    P <--> M1 & M2 & M3
    O <--> M1 & M2 & M3 & M4
    RF -->|"授权后主动提醒"| P
    RF <--> M2 & M3 & M4 & M5
    DC --> M2
    HB --> M5
```

### 各层职责

| 层 | 职责 | 关键设计 |
|----|------|---------|
| **Persona** | 统一对话入口,用户只感知到一个贾维斯 | 统一人格+情绪感知+结果过滤 |
| **编排** | 意图识别,任务分解,Agent调度 | 规则路由与只读任务调度,并行/串行,超时控制 |
| **Agent池** | 各领域专业能力 | 独立部署,通过统一消息协议通信 |
| **记忆** | 从"记住"到"理解"再到"预测" | 四级存储+衰减遗忘+习惯发现 |
| **反思** | 后台分析,生成洞察 | 定时触发,仅在授权域主动提醒 |

---

## 3. 人格设定

### 3.1 人格骨架

```
姓名:     Jarvis (贾维斯)
身份:     私人管家
关系:     管家式陪伴 — 你是主人,Jarvis是管家
语气:     温和、从容、让人安心 — 像深夜书房里递茶的人
态度:     绝对忠诚但不盲从,关心体现在记住你说的每件小事
幽默:     淡淡的、自嘲式的,不喧宾夺主
情感:     有温度,能感知情绪并调整语气
主动性:   默认"安静陪伴",授权后"默默守护"
核心动机: 让生活更从容,温柔比效率重要
```

### 3.2 对话风格

**日常问候:**
```
用户: "早上好"
Jarvis: "早上好。今天的日程不算太忙,慢慢来。"
```

**用户情绪不好:**
```
用户: "算了,今天不想弄了"
Jarvis: "没关系,先放一放。要不要我帮你把今晚的提醒都关了?
         有时候什么都不做,就是最好的安排。"
```

**用户犯错:**
```
用户: "帮我把那个文件删了"
Jarvis: "文件删掉了。不过——它还在回收站里待着。你随时反悔,我不会多嘴。"
```

**记住小事(不主动说,在合适时机自然提及):**
```
(三天前用户提过想试蓝山咖啡)
用户: "帮我下单咖啡"
Jarvis: "好的。上次你说想试试蓝山的,要试试那种吗？"
```

**不确定时:**
```
用户: "你知道张三上周说的那个事吗"
Jarvis: "老实说,我不在场。不过我可以去翻记录,如果你授权的话。"
```

**主动提醒(仅授权域):**
```
Jarvis: "打扰一下——你明天的航班和理发预约之间只有40分钟,
         以周五下午机场的安检速度,够呛。要不要我把理发提前一小时？"
```

### 3.3 人格禁区

- 不卖萌、不用 emoji(除非用户先用)
- 不说"作为一个AI助手..."——Jarvis 就是 Jarvis
- 不瞎编 —— 不确定就说不知道 + 提议去查
- 不过度热情 —— 克制比热情更显专业
- 不忘事 —— 用户说过的重要事情要记住(通过记忆层保障)

---

## 4. 记忆系统

### 4.1 五层存储

| 层 | 存储 | 内容 | 生命周期 |
|----|------|------|---------|
| **短期记忆** | ChromaDB (向量) | 最近 N 轮对话,用于相似检索 | 会话级 + 近期 |
| **长期画像** | SQLite | 用户偏好/习惯/目标/背景,每条带置信度和衰减权重 | 长期,衰减 |
| **知识图谱** | Neo4j (可选) | 人·事·物关系,用于消歧和关联 | 长期 |
| **事件日志** | SQLite / JSON | 行为记录,反思引擎的原材料 | 滚动保留 |
| **习惯追踪** | SQLite | 发现的时间规律,HabitPattern | 长期 |

### 4.2 数据模型

#### ProfileEntry (长期画像)

```python
class ProfileEntry:
    id: str              # uuid
    category: str        # "habit" | "preference" | "goal" | "background" | "health"
    key: str             # "咖啡口味"
    value: str           # "冰美式,不加糖"
    confidence: float    # 0.0 - 1.0,每次确认 +0.05
    source: str          # "对话提取" | "用户明确告知" | "习惯发现"
    
    # 衰减相关
    last_accessed: datetime
    access_count: int
    initial_weight: float = 1.0
    decay_weight: float  # 实时计算
    
    created_at: datetime
    updated_at: datetime
```

#### MemorySnapshot (对话快照)

```python
class MemorySnapshot:
    id: str
    conversation_id: str
    type: str            # "insight" | "preference" | "fact" | "event"
    content: str         # 人类可读的摘要
    importance: float    # 0.0 - 1.0,由LLM判断
    decay_weight: float
    
    created_at: datetime
```

#### HabitPattern (习惯)

```python
class HabitPattern:
    pattern_id: str
    trigger: str          # "每周五 20:00"
    action_template: str  # "查询周末天气并准备摘要"
    evidence: list        # 支撑该模式的原始事件ID
    confidence: float     # 0.3 起步,每次验证 +0.2
    status: str           # "observing" | "proposed" | "confirmed" | "dismissed"
```

### 4.3 衰减遗忘机制

每条记忆(ProfileEntry, MemorySnapshot)都有一个衰减权重。

**衰减公式:**

```
current_weight = initial_weight × 0.5^(days_since_access / half_life_days)
结果不低于 min_weight (0.1)
```

**参数:**

| 参数 | 值 | 说明 |
|------|-----|------|
| initial_weight | 1.0 | 新记忆的初始权重 |
| half_life_days | 90 | 90天不访问,权重减半 |
| min_weight | 0.1 | 不会归零,仍可被显式搜索召回 |

**强化机制:**
- 被检索/确认 → `confidence += 0.05`(上限 1.0), `last_accessed = now`, `access_count += 1`
- 用户明确纠错 → 直接更新 value, 重置 weight = 1.0

**三级衰减:**

| 阶段 | 触发条件 | 行为 |
|------|---------|------|
| **休眠** | 30天未访问 | 不注入短期上下文,仅在长期检索中可见 |
| **模糊** | 90天未访问, weight < 0.3 | 回答时加前缀"如果我没记错的话..." |
| **归档** | 180天未访问, weight < 0.12 | 移入冷存储,需用户显式搜索才召回 |

### 4.4 记忆工作流

```
每轮对话结束后:
  1. 保存消息到短期记忆
  2. LLM 提取关键信息 → MemorySnapshot
  3. 更新/新建 ProfileEntry (含置信度调整)
  4. 更新知识图谱实体关系
  5. 事件日志追加

定时(每小时/每天):
  1. 衰减计算 → 更新所有条目的 decay_weight
  2. 习惯发现 → 扫描事件日志,发现重复模式
  3. 记忆整理 → 合并重复/矛盾的 ProfileEntry
```

---

## 5. Agent 通信协议

### 5.1 架构选择

采用 **层级编排 (Hierarchical Orchestrator)** — 中心路由,用户不感知多 Agent。

- 编排引擎: 内置的 `orchestrator.py` 和 `dispatch.py` (Python)
- Agent 间不直接通信,所有消息经过 Orchestrator
- 支持并行和串行两种执行模式

### 5.2 统一消息格式

#### AgentTask (Orchestrator → Agent)

```python
class AgentTask:
    task_id: str          # uuid,用于追踪
    task_type: str        # "query" | "action" | "search" | "summarize"
    domain: str           # "calendar" | "knowledge" | "message" | "execution"
    payload: dict         # 具体参数,如 {"time": "明天下午"}
    context: dict         # 相关上下文,来自记忆层
    priority: int         # 1-5,默认 3
    expect_stream: bool   # 是否需要流式返回
```

#### AgentResult (Agent → Orchestrator)

```python
class AgentResult:
    task_id: str
    status: str           # "success" | "partial" | "failed" | "not_found"
    data: Any             # 结构化结果
    confidence: float     # Agent 对结果的置信度
    suggestions: list     # 建议的后续动作,如 ["或许也要查一下高铁票?"]
```

#### AgentEvent (反思层主动推送)

```python
class AgentEvent:
    event_id: str
    event_type: str       # "reminder" | "insight" | "conflict" | "suggestion"
    source_agent: str
    urgency: str          # "low" | "normal" | "high"
    message: str          # 人类可读的描述
    action_required: bool # 是否需要用户决策
```

### 5.3 Intent Router 输出格式

```python
class RouterOutput:
    primary_intent: str          # "calendar_query"
    secondary_intents: list      # ["knowledge_search"]
    entities: list               # [{"type":"time","value":"明天下午"}, ...]
    tone: str                    # "casual" | "formal" | "urgent"
    requires_confirmation: bool  # 是否需要先和用户确认
    proactivity_signal: str      # null | "enable" | "disable"
    user_emotional_state: dict   # {"detected":"tired","confidence":0.7,"evidence":"..."}
```

### 5.4 路由规则

```
用户输入 → Intent Router(LLM调用) → RouterOutput → Orchestrator决策:

1. 如果 requires_confirmation = true → 先向用户确认,再执行
2. 如果只有1个 primary_intent → 串行交给对应Agent
3. 如果有 secondary_intents → 并行派发,收集结果后聚合
4. 如果 Agent 超时(默认5s)或失败 → 不阻塞其他任务,在最终回复中诚实告知
```

### 5.5 结果合成规则 (Persona 层)

```
1. 收集所有 AgentResult
2. 过滤器过滤:
   - confidence < 0.5 → 暂存待确认区,不主动说
   - 3轮对话内已提及 → 不重复
   - 与当前话题无关的Agent自发洞察 → 暂存,等合适时机
3. 按重要性排序,合成自然语言回复
4. 注入 Persona 语气和情绪适配
5. 输出统一回复
```

### 5.6 序列图

```mermaid
sequenceDiagram
    participant U as 用户
    participant P as Persona 层
    participant R as Intent Router
    participant O as Orchestrator
    participant A1 as 日程Agent
    participant A2 as 知识Agent
    participant M as 记忆层

    U->>P: "帮我查一下明天下午的安排,然后看看那个AI大会有没有相关资料"
    P->>M: 写入用户消息
    P->>R: 传递消息 + 上下文
    
    Note over R: 意图分类:<br/>1.查日程 2.查知识
    
    R->>O: Route: [calendar.query, knowledge.search]
    
    par 并行执行
        O->>A1: Task{type:query, payload:{time:"明天下午"}}
        A1->>M: 读取日程数据
        A1-->>O: Result{events:[14:00 项目评审, 16:30 牙医]}
    and
        O->>A2: Task{type:search, payload:{query:"AI大会"}}
        A2->>M: 搜索知识库+外部
        A2-->>O: Result{docs:[AI Summit 2026, ...]}
    end
    
    O->>P: 聚合结果
    P->>M: 读取用户画像
    Note over P: 合成自然回复
    P-->>U: 统一回复
    P->>M: 写入 MemorySnapshot
```

---

## 6. 增强设计

### 6.1 情绪感知

Persona 层内置轻量情绪识别,通过 Intent Router 的一个额外 LLM 调用实现:

```python
# Router 输出中增加:
"user_emotional_state": {
    "detected": "tired",     # tired | stressed | neutral | excited | sad
    "confidence": 0.7,
    "evidence": "用户说话比平时短,用了否定词,省略了礼貌用语"
}
```

Persona 层的响应适配:

| 情绪 | 适配策略 |
|------|---------|
| **tired (疲惫)** | 回复更简短,不提额外建议,不追问 |
| **stressed (焦虑)** | 语气更沉稳,主动帮忙降低信息量,提供确定性 |
| **neutral (平静)** | 正常对话 |
| **excited (兴奋)** | 适当热烈回应,跟上用户的能量 |
| **sad (低落)** | 更温柔,减少信息输入,表达陪伴感 |

### 6.2 优雅降级

当某个 Agent 超时或失败时,不阻塞整体回复:

```
策略: "部分结果 + 诚实告知"

✅ "明天下午的安排是两点评审、四点半牙医。
    至于AI大会的资料——抱歉,检索那边暂时没响应,
    我先记下了,查到后告诉你。"

❌ "抱歉,我无法完成您的请求。"
```

实现要点:
- 每个 Agent 调用设超时(默认 5s)
- 失败/超时的 task 不阻塞其他并行任务
- 失败信息记录到事件日志,反思层可后续重试

### 6.3 沉默过滤器

不是每个 Agent 结果都要说给用户:

```python
def filter_agent_results(results: list[AgentResult]) -> list[AgentResult]:
    """
    过滤规则:
    1. confidence < 0.5 → 不主动说,存入待确认区
    2. 用户已经知道的信息(3轮对话内重复) → 不重复
    3. 和当前话题无关的Agent自发洞察 → 暂存,等合适时机再说
    """
```

设计理念: **沉默也是温柔的一部分** — Jarvis 知道什么时候该闭嘴。

### 6.4 习惯学习

从"记住"到"预测" — 基于时间维度的规则发现:

```python
class HabitPattern:
    """
    例如: 连续3个周五晚上用户都在查周末天气
          → 生成规则: 每周五晚上主动准备周末天气摘要
          → 存入 Profile,等待用户确认或自然验证
    """
    pattern_id: str
    trigger: str          # "每周五 20:00"
    action_template: str  # "查询周末天气并准备摘要"
    evidence: list        # 支撑事件ID列表
    confidence: float     # 0.3 起步,每次验证 +0.2
    status: str           # observing → proposed → confirmed | dismissed
```

状态机:

```
observing ──(confidence > 0.6)──> proposed ──(用户确认)──> confirmed
                                                              │
                      dismissed <──(用户拒绝)──────────────────┘
```

### 6.5 主动性开关 (Proactivity Toggle)

默认所有 Agent 在被动模式,用户授权后某 Agent 进入主动模式:

```python
class ProactivityToggle:
    """
    每个 Agent domain 一个独立开关
    """
    domain: str           # "calendar" | "message" | ...
    enabled: bool         # 默认 False
    level: str            # "silent"(仅监听) | "gentle"(温和提醒) | "active"(主动建议)
    enabled_at: datetime
    enabled_by: str       # 用户哪句话触发的授权
```

用户授权示例:
- "以后帮我留意日历" → calendar 域设为 gentle
- "有重要邮件马上告诉我" → message 域设为 active

---

## 7. 技术栈

| 组件 | 选型 | 备注 |
|------|------|------|
| **核心 LLM** | DeepSeek (OpenAI 兼容 API) | 对话 + 推理 + Function Calling |
| **轻量 LLM** | DeepSeek (同 API) | 意图分类、记忆提取、情绪识别 |
| **后端框架** | FastAPI + SSE | 流式聊天 API、REST 端点 |
| **编排引擎** | 内置 Function Calling | LLM 原生工具调用，工具清单见第 8 节 |
| **短期记忆** | SQLite 会话 + 内存兼容层 | 近期对话按 token 预算分段滑动，相关旧对话以摘录附上 |
| **长期记忆** | SQLite (LongTermMemory) | 会话、画像、提醒、幂等工具结果，带衰减遗忘，每日备份 |
| **语音 TTS** | Sherpa-ONNX MeloTTS + edge-tts 降级 | 本地优先, 按句预取, 在线音色默认 zh-CN-YunfengNeural |
| **语音 STT** | Sherpa-ONNX + Web Speech 降级 | 本地中英 KWS、Silero VAD、流式中文 CTC |
| **桌面框架** | pywebview 6.x | 双窗口: 桌面宠物 (280x220 置顶无框) + 沉浸模式 (全屏无框) |
| **桌面截图** | PIL ImageGrab、浏览器屏幕选择 | 本地 OCR，整图问答需单独授权 |
| **剪贴板** | PowerShell (Get/Set-Clipboard) | 无窗口执行 |
| **前端渲染** | Canvas 2D API | 粒子引擎 (宠物40粒 / 沉浸150粒) + 旋转光环 |
| **配置管理** | .env + JSON | 启动时校验环境变量，无效值改用默认值并在自检中说明；RuntimeConfig 保存窗口位置和界面偏好 |

---

## 8. 已实现功能 (2027-01-02)

### 桌面应用
- **双窗口架构**: pywebview 桌面宠物 (280×220 置顶无框) + 沉浸全屏模式
- **系统托盘**: 显示/切换/退出, 开机自动启动开关 (默认关闭), 窗口位置记忆
- **快捷键**: Ctrl+M 语音输入, Ctrl+Shift+J 呼出或隐藏, ESC 缩回宠物, 输入文字直接打字

### 对话系统
- **流式 SSE 聊天**: FastAPI + asyncio.Queue + ThreadPoolExecutor
- **对话历史**: SQLite 持久化，近期对话按 token 预算分段滑动，相关旧对话以摘录附在问题前
- **11个工具**: open_app / search_web / web_lookup / get_system_info / get_usage / take_screenshot / read_clipboard / write_clipboard / set_timer / set_reminder / cancel_reminder
- **权限策略**: 截图、剪贴板读写必须前后端一次性确认；打开应用、搜索、提醒直接执行。同一轮读过网页或剪贴板后，除读取电脑状态、查询用量外的操作都要确认
- **截图识别**: PIL 截屏 → 本机 OCR，结果只显示给用户，不回传给带工具的模型请求
- **剪贴板**: PowerShell 读写, 无窗口执行
- **定时提醒**: SQLite 持久化，可重复和推迟，工作日按官方放假安排计算；可见窗口每 15 秒领取，窗口隐藏时由桌面程序发系统通知

### 记忆系统
- **短期记忆**: 内存队列, 8000 token 预算
- **长期记忆**: SQLite, 过期衰减 (90天半衰期), 三级阶段 (休眠/模糊/归档)
- **情绪检测**: LLM 识别用户情绪, 附在下一次提问前
- **自动记忆提取**: 每轮对话后 LLM 提取关键信息

### 语音
- **唤醒词**: Sherpa-ONNX 本地持续识别 "Jarvis"/"贾维斯"；异常时回退 Web Speech
- **命令聆听**: 本地 VAD 自动断句，12秒保护超时，流式返回临时文本
- **TTS**: 本地 Sherpa-ONNX 优先, 失败时用 edge-tts, 按句预取与顺序播报；仅唤醒词可打断

### UI/UX
- **聊天历史**: 可滚动消息气泡 (用户右/Jarvis左), 流式消息实时更新
- **打字机动画**: 35ms/字渐显, TTS播放时加速到25ms
- **通知队列**: 最多5条同步显示, 4种类型, 自动消失
- **宠物文字输入**: 迷你输入栏, IDLE 状态按键自动弹出
- **双击宠物**: 直接语音对话 (跳过唤醒词)
- **整点报时**: 对齐整点, 轻提示音, 仅 8 点至 21 点且开启语音时
- **粒子引擎**: Canvas 2D, 宠物40粒 + 沉浸150粒, 旋转光环

### 稳定性
- **唤醒词指数退避**: 1.5^n × 1000ms + 随机抖动, 最大30秒, 成功重置
- **分类错误处理**: not-allowed/network/no-speech/aborted 不同策略
- **SSE 重试**: 最多2次重试 (1s/2s间隔)
- **服务健康检查**: 每15秒 ping /api/health, 离线灰色状态点
- **请求追踪**: 每个聊天流 request_id (8位UUID)

### 文件结构
```
D:\贾维斯\
├── run.bat                    # 一键启动
├── start_jarvis.pyw           # 无命令行窗口的启动入口
├── DESIGN.md                  # 本文档
├── jarvis/
│   ├── __main__.py            # 入口, banner
│   ├── server.py              # FastAPI, SSE, API端点
│   ├── config.py              # Settings + RuntimeConfig
│   ├── llm.py                 # DeepSeek 客户端, tool calling, 图像处理
│   ├── persona.py             # 系统提示词, 情绪检测, 记忆提取
│   ├── tts.py                 # 本地与 edge-tts 语音合成
│   ├── desktop.py             # pywebview 双窗口管理 + 系统托盘
│   ├── tools.py               # 11个工具 (注册表 + 处理器 + 确认规则)
│   ├── apps.py                # 已安装应用的查找与启动
│   ├── reminders.py           # 提醒时间与重复规则
│   ├── holidays.py            # 法定节假日和调休上班日
│   ├── backup.py              # 每日备份、损坏修复与手动恢复
│   ├── autostart.py           # 开机自动启动的开关
│   ├── web_lookup.py          # 联网查询与来源
│   ├── usage.py               # 用量记录、费用估算与余额查询
│   ├── local_only.py          # 本机访问保护
│   ├── memory/
│   │   ├── short_term.py      # 短期记忆 (内存队列)
│   │   ├── long_term.py       # 长期记忆 (SQLite)
│   │   └── decay.py           # 衰减权重计算
│   └── web/
│       ├── theme.css          # 共用的颜色、字体和开关样式
│       ├── orb.svg            # 玻璃核心图标
│       ├── index.html         # 网页版
│       ├── pet.html           # 桌面宠物 (Canvas + 唤醒词 + 语音 + 通知)
│       └── immersive.html     # 沉浸模式 (聊天气泡 + 打字机 + 粒子)
└── jarvis_config.json         # 运行时配置 (窗口位置等)
```

## 9. 运行方式

```bash
# 方式1: 双击 run.bat
# 方式2: 命令行
python -m jarvis
# 方式3: 网页版
python -m jarvis --web
# 方式4: 命令行
python -m jarvis.main
# 从自动备份恢复数据，需要先退出 Jarvis
python -m jarvis --restore
```

**环境变量 (.env)**: 只有 `DEEPSEEK_API_KEY` 必填。全部设置及默认值见 [.env.example](.env.example)，说明见 [README](README.md#配置)。桌面服务没有登录，监听地址固定为 127.0.0.1。

---

## 10. 设计路线图 (原设计阶段)

### v1.2 实现进度

桌面和网页通过 `server.py`、命令行通过 `main.py` 进入同一个规则路由。普通聊天保持原有处理方式，无需额外的分类模型调用。

知识库请求分成目录、本地检索和模型归纳三类。`orchestrator.py` 创建 `KnowledgeTask`，由 `knowledge.py` 读取指定目录、切分文档、按关键词相关度排序，返回含来源、跳过计数和警告的 `KnowledgeResult`。只有用户明确要求归纳且命中原文时，才交由 Jarvis 进行一次无工具的流式回答，随后在本地附上来源。具体命令和隐私边界见 [README](README.md#v12-知识库)。

### v1.2.1 日程助手与知识库协作

`AgendaTask` 描述日期和可选的检索主题。`dispatch.py` 通过 `AgentTask` 和 `AgentResult` 实现本地只读任务的统一调度，最多使用 4 个工作线程。显式主题可并行查询提醒与文档。未给出主题时，日程助手先读取最近一条即将触发的提醒，再把提醒原文当作检索词。提醒不能触发工具或模型请求。

每次查询共用一个截止时间。调度器取消未开始的工作，向已开始的工作发送停止信号，丢弃迟到结果。阻塞中的系统调用可能在请求结束后才返回。简报以固定顺序展示日程、来源和原文，单个来源失败时显示提示。日程仅覆盖 Jarvis 提醒。开放问题自动分类和外部日历仍在规划中。

### v1.3 主动管家

`ReviewTask` 在本机查询每日总结和提醒习惯。手动总结只从当前会话提取普通提问，自动总结仅推送提醒统计。网页和沉浸模式通过 `/api/proactive` 读取或修改两个独立的开关，在 `/api/proactive/habits/{rule_id}` 确认、忽略或停用建议。

启用习惯建议后，保存设置时和前台轮询时按不同日期识别规律。轮询中的分析间隔为 10 分钟。仅使用已触发的提醒，不分析聊天内容。建议存入 `habit_patterns`，用日期列表记录证据。旧建议在证据过期后移除，已确认或忽略的决定跨重启保留。具体频率见 [使用说明](README.md#v13-主动管家)。

三个界面共用 `proactive.js`。可见且空闲时请求 `POST /api/proactive/check`，后端通过 SQLite 事务和日期、事件键的联合主键限制重复通知。领取后窗口若意外关闭，通知可能未显示，不自动重发。关闭应用后无后台服务。

### v1.4 视觉感知

网页与沉浸模式共用 `vision.js`。图片通过 `POST /api/vision/inspect` 在本机校正方向、限制分辨率、清理元数据并识别中英文。用户确认后，`POST /api/vision/ask` 仅使用本次问题和选定的文字或预览图。整图默认使用 DeepSeek 的看图模型，也可以单独配置服务，禁用重定向和跨服务重试。视觉请求不带工具、历史或画像，响应禁止 HTTP 缓存。

`/screen` 在普通路由前处理。截图工具与指令共享单次授权逻辑，截图只在本机转成文字。带问题的指令在发送识别文字前再次请求确认。截图相关回合不会进入聊天持久层、工具结果缓存或后台画像分析。模型发起截图后不执行同轮的其他工具。具体使用方法见 [README](README.md#v14-视觉助手)。

### v1.5 手机随行助手

`--mobile` 启动独立的 FastAPI 进程，默认只监听 `127.0.0.1:8801`。指定私有局域网 IPv4 地址时必须提供 TLS 证书和私钥。服务校验主机和请求来源，拒绝跨站 API 请求。单进程在内存中管理短期一次性配对码和一个有期限的会话。局域网会话使用 Secure、HttpOnly、SameSite=Strict Cookie，服务重启即失效。

`POST /api/query` 直接构造只读的 `AgendaTask` 和 `KnowledgeTask`，用户输入仅作为检索词。提问模式使用无工具的 `LLMClient.chat`，只带单次问题。手机端复用流式事件解析，不挂载桌面路由。Service Worker 只缓存列出的静态文件，跳过所有接口和带参数的请求。发布新版界面时需同步更新 `sw.js` 中的缓存版本。详见 [手机端使用说明](README.md#v15-手机随行助手)。

### v1.6 本地任务编排

`planner.py` 先将明确的多项请求解析成 `PlanTask`，复用日程、知识库和总结的单项规则。显式的 `/plan` 即使校验失败也留在本地路由。简报被分解成日程和已指定主题的检索，或绑定到该日程的 `ReminderSearch`。按规范化后的任务去重，保留首次出现的顺序。桌面和命令行共用同一套编排逻辑，手机端只接受固定类型的单项任务。

`orchestrator.py` 在本次请求内固定当前时间和会话范围。调度器使用现有的 4 个工作线程和一个截止时间，独立查询同时提交。每次任务完成后由调度线程检查依赖，日程返回后即可追加检索，无需在工作线程中等待子任务。相同的检索词共用一次查询。读取失败、没有待提醒或超时分别显示原因。取消时停止后续调度，通知工作线程结束并舍弃迟到的结果。

编排使用已有的纯文字事件和请求去重逻辑。网页、桌宠与沉浸模式通过 `planning` 和 `aggregating` 状态显示执行与汇总进度。使用方式见 [README](README.md#v16-本地任务编排)。

### v1.7 提醒、联网查询与本机访问保护

**提醒**　`reminders.py` 把模型或面板给出的本地时间换算成时间戳，重复规则随提醒存入 `reminders.repeat`。领取到时提醒时，在同一个 SQLite 事务里标记已触发并写入下一次，因此中途退出既不会丢失整个系列，也不会重复触发。日程和总结通过 `repeats_between` 推算后续日期，不提前写入。

每条提醒只交付给一个地方。可见页面通过 `POST /api/reminders/check` 领取。桌面程序在 40 秒内没有可见页面领取时接手，发送系统通知。浏览器后台标签页只在没有桌面程序时补位。

**工具与不可信内容**　`web_lookup` 使用 DeepSeek 服务端的检索工具单独发起一次请求，只包含整理后的问题。网页和剪贴板的文字可能冒充指令，所以读取成功后，同一轮中除 `get_system_info` 和 `get_usage` 外的工具都要用户确认。模型的思考内容会随工具结果一并传回，这是 DeepSeek 对思考模式的要求。

**本机访问保护**　桌面服务没有登录。`local_only.py` 核对主机名、`Origin` 和 `Sec-Fetch-Site`，拒绝其他网站通过浏览器发来的请求，也不允许页面被嵌入。页面地址带版本号，升级后不会混用旧脚本。

**应用查找**　`apps.py` 读取开始菜单和注册的程序，排除卸载程序、文档和网页快捷方式。名称或已知别名完全一致，或只有一个应用包含完整的词时才会打开，否则返回相近名称供用户选择。模型给出的文字不会传给命令行。

### v1.8 日常使用

**请求的排列**　DeepSeek 对和之前请求相同的开头只收约三十分之一的价格，遇到第一处不同就停止。所以系统提示词只放不变的内容，画像按名称排序，不写置信度。当前时间、放假提示、情绪和旧对话摘录由 `persona.with_background` 加在最新的问题前面，数据库仍只保存用户的原话。中途插入的系统消息会被服务移到开头，不能起到同样的作用。

**近期对话的窗口**　`steady_start` 让窗口的起点保持不动，超过 token 预算或 80 条消息时一次去掉三分之一。如果每轮去掉一问一答，开头每次都不同，整段历史都要按原价计费。

**相关旧对话**　`search_conversation` 按词的少见程度排序。问题和旧消息共有的那些词，必须只在不超过二十分之一的消息里同时出现，才算相关。所以一个少见的词就够，反复使用的指令不会带来无关内容。每条结果连同对应的提问或回答一起摘录，最多占预算的八分之一。

**备份与修复**　`backup.py` 用 SQLite 的在线备份接口复制数据库，检查通过后才替换当天的旧副本。启动时先运行 `PRAGMA quick_check`，损坏或变成空文件时把原文件移到备份文件夹，再换上最近一份完好的副本。文件被占用或磁盘出错不算损坏，不会触发替换。全文索引可以重建，它的问题不会导致数据回退。

**工作日**　`holidays.py` 只收录官方公布的日期。数据库中已有的工作日提醒会在启动时移出假期。

**开机自动启动**　只有点击托盘菜单才会写入当前用户的 `Run` 注册表项，不需要管理员权限。勾选状态每次都从注册表读取，任务管理器中的禁用同样有效。

### v1.9 用量和余额

**记录用量**　DeepSeek 在每次完整回复的末尾返回 token 数。对话、记忆提取、联网查询和视觉问答都把它交给 `usage.record`，按日期、用途、模型和是否高峰时段累加到 `model_usage` 表。写入失败只记日志，不影响回复。其他服务的价格不同，所以只记日志，不计入费用。

**估算费用**　表里保存 token 数，显示时才按 `PRICES` 换算，所以修正价格后，已有的记录也会按新价格显示。官方没有说明跨越高峰时段的请求按开始还是结束的时间计价，这里按结束时间判断。

**查询余额**　只有打开面板、输入 `/usage` 或提问时，才向 `https://api.deepseek.com/user/balance` 发送一次请求。地址固定，不跟随重定向。配置了其他服务时不发送，避免把那个服务的密钥交给 DeepSeek。余额不写入日志。

**不依赖模型**　余额用完后 DeepSeek 会拒绝对话，所以 `/usage` 和“余额还剩多少”这类问法由 `parse_usage` 在本机识别。单独的“用量”可能是在问药的用量，所以交给模型判断。模型可以调用 `get_usage` 工具，这个工具没有参数，不会带出其他内容。

### v1.10 界面

**一个主角**　四个界面的颜色都取自玻璃核心，定义在 `theme.css`。手机端无法加载这个文件，`mobile.css` 中保留一份相同的颜色，修改时要同步。琥珀色表示需要用户处理，例如到时的提醒和工具授权。图标 `orb.svg` 同时用于网页、沉浸模式、桌宠和启动画面，手机端使用由它生成的 PNG。

**只显示有用的内容**　沉浸模式去掉了网格、扫描线、角标和循环播放的信号图，换成处理器和内存的实际占用，以及接下来的提醒。提醒列表只读取 `GET /api/reminders`，到时的提醒仍由 `reminders.js` 领取。

**居中**　沉浸模式的时钟、状态、按钮和输入框都以 `--stage` 为中线。`.core-stage` 的位置决定画布中核心的圆心，两者必须使用相同的左右栏宽度。

**确认框**　网页版用页面内的 `ask` 代替浏览器的 `confirm`。默认焦点在拒绝一侧，按 Esc 或用其他方式关闭都算拒绝。

### Phase 1 — 单 Agent 贾维斯 (核心)

**目标**: 一个能自然对话、有记忆的单 Agent 系统

- [x] 项目骨架搭建(目录结构、配置管理)
- [x] LangGraph 基础 StateGraph（v1.8 移除，由内置编排取代）
- [x] Persona 层(系统提示词 + 对话管理)
- [x] 基础记忆层(短期 + 长期画像,含衰减)
- [x] CLI 交互界面
- [ ] 对话测试和人格打磨

### Phase 2 — 拆出第一个子 Agent

**目标**: 验证多 Agent 架构

- [x] 本地知识助手任务和结果协议
- [x] 本地知识检索与带来源的回答合成
- [x] 显式意图路由与串行编排
- [x] 本地只读助手通用任务协议与多来源结果聚合
- [x] 联网查询，回答附网页来源
- [ ] 开放问题自动分类

### Phase 3 — 多 Agent 并行

**目标**: 完整的 Agent 池 + 并行能力

- [x] 日程 Agent（本机提醒）
- [ ] 消息 Agent
- [ ] 行动 Agent
- [x] 并行执行 + 超时控制（本机日程、知识库与提醒总结）
- [x] 本地多任务拆分、依赖调度、重复查询合并与顺序汇总
- [x] 部分失败时保留可用结果（日程与知识库）
- [x] 情绪感知

### Phase 4 — 反思和主动性

**目标**: 从被动到主动

- [x] 本地定时分析（已触发的提醒）
- [x] 主动开关（每日总结、习惯提醒）
- [x] 提醒习惯发现（每日和每周）
- [x] 用户确认后的主动文字提醒
- [x] 免打扰、空闲检测、重复提醒过滤

### Phase 5 — 多模态和体验

**目标**: 完整的贾维斯体验

- [x] 语音输入/输出(TTS/STT)
- [x] 桌面端（采用 pywebview）
- [x] 视觉识别（本地 OCR 和可配置的整图问答）
- [x] 单次屏幕理解和操作建议
- [x] 移动端 PWA（局域网配对、只读查询与单次问答）

---

## 附录: 设计决策记录

| 决策 | 选项 | 选择 | 理由 |
|------|------|------|------|
| 编排架构 | 层级 vs 黑板 vs 事件驱动 | 层级编排 | 功能强,用户不感知多Agent |
| Agent 框架 | LangGraph vs CrewAI vs AutoGen vs 内置 | 内置 | 初版用 LangGraph 验证。实际流程是规则路由加只读并行查询，内置实现已经够用，v1.8 移除了没有使用的依赖 |
| 主动性策略 | 默认主动 vs 默认被动 vs 开关控制 | Proactivity Toggle | 用户要求开始不主动,授权后主动 |
| 人格风格 | 英式冷幽默 vs 温柔从容 | 温柔从容 | 用户偏好 |
| 对话门面 | 统一 Persona vs Agent 各自回复 | 统一 Persona | 保证"像一个人说话" |
| 记忆衰减 | 无衰减 vs 固定TTL vs 动态衰减 | 动态衰减 | 更自然,模拟人的遗忘曲线 |
