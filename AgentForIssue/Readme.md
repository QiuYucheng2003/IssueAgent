# Agentic Workflow

给定一个缺陷主题（如 *ThreadLocal misuse in Java thread pools*），从 GitHub 历史 Issue/PR 中打捞相关案例，提炼可复用的误用规则，再据此搜索并验证潜在零日误用。换课题只需改 `config.yaml` 的 `defaults.topic` / `defaults.language`。

入口：`python -m Agentic_workflow.main`  
配置：`Agentic_workflow/config.yaml`  
依赖：`DEEPSEEK_API_KEY`、`GITHUB_TOKEN`

---

## 能做什么

```
课题 → 关键词 → 历史案例 → 提交/事实 → 误用规则 → 代码搜索 → 源码验证
```

1. **打捞历史案例**：按课题搜 GitHub Issue/PR，LLM 过滤后入库  
2. **提炼误用规则**：从案例与提交中抽取 case facts，合成可搜索的缺陷模式  
3. **发现潜在误用**：按规则做 Code Search，下载候选源码，LLM 审计确认/排除  

---

## 节点一览

| 节点 | 功能 | 产出 |
|------|------|------|
| 0 | 课题泛化为 GitHub 搜索词 | `node_0_keywords.txt` |
| 1 | 生成过滤画像（后果/信号/假阳性） | `node_1_topic_profile.json` |
| 2 | 搜 Issue/PR，LLM 过滤入库 | `node_2_result.json` |
| 3 | 按案例下载源码 | `node_3_source_code/` |
| 4 | 从 Issue/PR 反查提交 | `node_4_commits.jsonl` |
| 5 | 抽取 case facts | `node_5_case_facts.jsonl` |
| 6 | 合成误用规则 | `node_6_rules.json` |
| 7 | 按规则做零日代码搜索 | `node_7_mode{N}_candidates.jsonl` |
| 8 | 下载候选源码 | `node_8_source_code/` |
| 9 | LLM 代码审计，确认误用 | `node_9_verified.jsonl` |
| 10 | 根据规则生成 SootUp 检测器（单独跑） | `tool/src/main/java/tool/checkers/` |

支持完整流程（0→9）或单独重跑某一节点。
