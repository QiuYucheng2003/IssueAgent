# Agentic Workflow — 科研漏洞挖掘智能体

给定一个缺陷主题（如 *ThreadLocal misuse in Java thread pools*），本智能体从 GitHub 历史案例中提炼可复用的误用模式，再据此搜索并验证潜在零日误用。换课题只需改 `config.yaml` 里的 `defaults.topic` / `defaults.language`。

技术栈：LangGraph + LLM + GitHub API。

---

## 流水线

```
Node 0  关键词泛化
   ↓
Node 1  课题过滤画像（Topic Profile）
   ↓
Node 2  GitHub Issue/PR 打捞 + LLM 过滤入库
   ↓
Node 3  按 Issue 下载源码
   ↓
Node 4  从 Issue/PR 反查提交入库
   ↓
Node 5  生成 case facts
   ↓
Node 6  合成误用规则
   ↓
Node 7  按规则做 Code Search
   ↓
Node 8  下载候选源码
   ↓
Node 9  LLM 代码审计，确认/排除误用

Node 10（单独）  Node 6 规则 → 生成 tool/checkers（SootUp）
Node 11（单独）  对单个 .java 或 Java 工程跑已生成的检测器
```

| 节点 | 做什么 | 产出 |
|------|--------|------|
| 0 | 把课题泛化成 GitHub 搜索词 | `node_0_keywords.txt` |
| 1 | 生成 Node2 过滤用的结构化画像 | `node_1_topic_profile.json` |
| 2 | 搜 Issue/PR，LLM 判 YES 后入库 | `node_2_result.json` |
| 3 | 按 Issue 下载源码 | `node_3_source_code/{行号}/` |
| 4 | 从 Issue/PR 反查提交 | `node_4_commits.jsonl` |
| 5 | 生成 case facts | `node_5_case_facts.jsonl` |
| 6 | 合成误用规则 | `node_6_rules.json` |
| 7 | 按模式搜 GitHub 代码 | `node_7_mode{N}_candidates.jsonl` |
| 8 | 下载候选源码 | `node_8_source_code/` |
| 9 | 对候选做代码级确认 | `node_9_verified.jsonl` |
| 10 | 按规则生成 SootUp 检测器（单独跑） | `tool/src/main/java/tool/checkers/` |
| 11 | 对单个 `.java` 或 Java 工程跑检测器（单独跑） | `tool/findings.json` |

---

## 快速开始

```bash
# 依赖
pip install langgraph langchain langchain-openai PyYAML openai PyGithub

# 配置 API（或写入 config.yaml 的 llm / github 段）
export DEEPSEEK_API_KEY=sk-xxx
export GITHUB_TOKEN=ghp-xxx

# 启动（topic / language 默认读 config.yaml）
python -m Agentic_workflow.main
# 选 1：完整流程 0→9；或选 2 单独重跑某一节点
```

核心配置：

```yaml
defaults:
  language: "Java"
  topic: "ThreadLocal misuse in Java thread pools"
```

换课题示例：

```bash
python -m Agentic_workflow.main \
  --topic "Goroutine leak in Go context cancel" \
  --language "Go"
```

---

## 端到端示例：ThreadLocal misuse in Java thread pools

下面用默认课题走一遍完整逻辑，说明各节点如何前后衔接。

### 1. 关键词与过滤画像

Node 0 把抽象课题落成可搜的 Issue 表述，例如：

- `ThreadLocal memory leak thread pool`
- `ThreadLocal not cleaned up in thread pool`
- `InheritableThreadLocal wrong value`
- …

Node 1 再为该课题生成过滤画像（后果类型、误用信号、常见假阳性），供 Node 2 做 YES/NO 判定，避免把无关 Issue 灌进案例库。

### 2. 打捞历史案例

Node 2 按关键词检索已关闭的 Java Issue/PR，LLM 只保留真正相关的条目。例如会入库类似：

- reactor-netty：后台驱逐任务长期持有请求级 ThreadLocal，导致堆泄漏
- StarRocks：线程池 worker 上 `ConnectContext` 未正确 restore
- ArcadeDB：定时任务 `set` 后缺少 `finally` 里的 `remove`

结果追加写入 `node_2_result.json`，可多轮重跑继续攒库。

### 3. 提炼可搜索的缺陷模式

Node 6 对案例做归纳，写成若干条规则（写入 `node_6_rules.json`）。对本课题，典型模式包括：

| 模式 | 含义 |
|------|------|
| `ThreadLocalLeakDueToMissingFinallyCleanup` | 线程池任务里 `set` 后未在所有退出路径 `remove` |
| `InheritableThreadLocalMisuseInThreadPools` | 线程复用场景误用 `InheritableThreadLocal`，上下文丢失或串味 |
| `ThreadLocalCacheLeak` | 静态 `withInitial` 缓存重量级对象且无清理，易钉死 ClassLoader / DirectBuffer |
| `ContextPropagationToBackgroundTasks` | 全局上下文传播把请求态泄漏到库内部维护任务 |

每条规则都带 `search_query_seeds` 与 `detection_strategy`，直接驱动后续搜索与 LLM 验证。

### 4. 零日搜索与代码验证

Node 7 按每条模式的 query seed 做 GitHub Code Search，候选写入 `node_7_mode{N}_candidates.jsonl`。

Node 8 下载候选源码后，Node 9 做代码审计，区分「确认误用 / 误报 / 可疑」。例如可能确认：

- 某处 `finalize` 路径里只对 ThreadLocal `set(false)` 而未 `remove`
- 某处静态 `ThreadLocal.withInitial(SomeClass::new)` 在长生命周期线程池上存在 ClassLoader 钉死风险

最终清单在 `node_9_verified.jsonl`，并附带 `node_9_verification_report.md`。

### 一句话串起来

**课题 → 关键词 → 历史案例 → 模式规则 → 代码搜索候选 → LLM 验证**，把「已知怎么坏」迁移成「还能在哪里坏」。

---

## 主要输出文件

| 文件 | 用途 |
|------|------|
| `node_0_keywords.txt` | 搜索词（可复用，省 Token） |
| `node_1_topic_profile.json` | Node2 过滤画像缓存 |
| `node_2_result.json` | 历史案例库（JSONL 追加） |
| `node_3_source_code/{行号}/` | Issue 对应源码 |
| `node_4_commits.jsonl` | 从 Issue/PR 反查的提交库 |
| `node_5_case_facts.jsonl` | Issue + 提交抽取的 case facts |
| `node_6_rules.json` | 缺陷模式规则 |
| `node_7_mode{N}_candidates.jsonl` | 按模式划分的零日候选 |
| `node_8_source_code/` | 候选源码 |
| `node_9_verified.jsonl` | 确认误用结果 |

---

## 目录结构

```
Agentic_workflow/
├── main.py                 # 入口：完整流程 / 单节点
├── workflow.py             # LangGraph 编排
├── nodes.py                # 各节点实现
├── config.yaml             # 全局参数（优先改这里）
├── config_loader.py
└── prompts/                # 各节点独立 prompt
```

---

## 常见问题

| 情况 | 建议 |
|------|------|
| GitHub 限流 | 使用有额度的 Token，适当增大 `workflow.node_2.sleep` |
| Node 6 模式偏少 | 先多跑几轮节点 2，把案例库攒厚再提炼 |
| 只想补源码 | 主菜单选「单独运行」→ 节点 3 |
| 只想对单个 Java 文件跑检测器 | 先跑节点 10 生成 checkers；`node_11.target` 填 `.java`，菜单选 11 |
| 扫描整个 Maven 工程/模块 | `node_11.target` 填工程根目录或 `.jar`（`mode: auto` 即可），菜单选 11。当前仍是过程内 checker，对工程内每个方法各跑一遍 |
