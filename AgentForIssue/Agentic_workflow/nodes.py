import argparse
import base64
import json
import math
import os
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from dotenv import load_dotenv
from github import Auth, Github, GithubException
from openai import OpenAI

from config_loader import (
    get_config, get_llm_config, get_github_config, get_node_config,
    get_extension, get_base_dir, get_prompts_dir,
    get_node_llm_max_tokens, get_node_sleep, get_node_max_code_chars,
    get_github_timeout, get_http_timeout, get_runtime_validation_timeout,
    get_batch_thresholds, get_regression_threshold, is_rollback_enabled,
    is_dashboard_enabled, reload_config,
)

load_dotenv()

BASE_DIR = get_base_dir()
PROMPTS_DIR = get_prompts_dir()
_config = get_config()
_llm_cfg = get_llm_config()
_github_cfg = get_github_config()
def _load_prompt(filename: str) -> str:
    path = os.path.join(PROMPTS_DIR, filename)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    return ""

NODE_0_KEYWORDS_FILE = os.path.join(BASE_DIR, "node_0_keywords.txt")

NODE_1_KEYWORDS_FILE = os.path.join(BASE_DIR, "node_1_keywords.txt")
NODE_1_RESULT_FILE = os.path.join(BASE_DIR, "node_1_result.json")

NODE_2_INPUT_FILE = NODE_1_RESULT_FILE
NODE_2_OUTPUT_MD = os.path.join(BASE_DIR, "node_2_profile.md")
NODE_2_OUTPUT_JSON = os.path.join(BASE_DIR, "node_2_rules.json")

NODE_3_PATHS = {
    "rules": NODE_2_OUTPUT_JSON,
    "profile": NODE_2_OUTPUT_MD,
    "report": os.path.join(BASE_DIR, "node_3_0day_report.md"),
    "candidates": os.path.join(BASE_DIR, "node_3_candidates.jsonl"),
    "findings": os.path.join(BASE_DIR, "node_3_findings.jsonl"),
}

NODE_4_PATHS = {
    "candidates": NODE_3_PATHS["candidates"],
    "rules": NODE_2_OUTPUT_JSON,
    "verified": os.path.join(BASE_DIR, "node_4_verified.jsonl"),
    "report": os.path.join(BASE_DIR, "node_4_verification_report.md"),
}

NODE2_3_LABEL_FILE = os.path.join(BASE_DIR, "node_1_labeled_results.json")
VERIFICATION_DATASET_FILE = os.path.join(BASE_DIR, "verification_dataset.json")
SOURCE_CODE_DIR = os.path.join(BASE_DIR, "source_code")
NODE2_3_VERIFICATION_REPORT_FILE = os.path.join(BASE_DIR, "node2_3_verification_report.json")

NODE2_1_DETECTOR_FILE = os.path.join(BASE_DIR, "node2_2_detector.py")
NODE2_2_RESULTS_FILE = os.path.join(BASE_DIR, "node2_2_results.json")

@dataclass
class Node3Config:
    language: str
    max_queries: int
    max_per_query: int
    max_candidates_to_judge: int
    min_stars: int
    min_forks: int
    context_lines: int
    llm_snippet_chars: int
    sleep: float
    api_key: str
    github_token: str
    model: str
    base_url: str

    @classmethod
    def from_params(cls, **kwargs) -> "Node3Config":
        node3_cfg = get_node_config("node_3")
        return cls(
            language=kwargs.get("language", _config.get("defaults", {}).get("language", "Java")),
            max_queries=kwargs.get("max_queries", node3_cfg.get("max_queries", 20)),
            max_per_query=kwargs.get("max_per_query", node3_cfg.get("max_per_query", 20)),
            max_candidates_to_judge=kwargs.get("max_candidates_to_judge", node3_cfg.get("max_candidates_to_judge", 20)),
            min_stars=kwargs.get("min_stars", node3_cfg.get("min_stars", 100)),
            min_forks=kwargs.get("min_forks", node3_cfg.get("min_forks", 10)),
            context_lines=kwargs.get("context_lines", node3_cfg.get("context_lines", 45)),
            llm_snippet_chars=kwargs.get("llm_snippet_chars", node3_cfg.get("llm_snippet_chars", 9000)),
            sleep=kwargs.get("sleep", node3_cfg.get("sleep", 0.8)),
            api_key=os.environ.get(_llm_cfg.get("api_key_env", "DEEPSEEK_API_KEY"), "").strip(),
            github_token=os.environ.get(_github_cfg.get("token_env", "GITHUB_TOKEN"), "").strip(),
            model=kwargs.get("model", _llm_cfg.get("model", "deepseek-v4-pro")),
            base_url=_llm_cfg.get("base_url", "https://api.deepseek.com/v1"),
        )

    def validate(self) -> None:
        missing = []
        if not self.api_key:
            missing.append("DEEPSEEK_API_KEY")
        if not self.github_token:
            missing.append("GITHUB_TOKEN")
        if missing:
            raise RuntimeError(f"缺少环境变量: {', '.join(missing)}。请先配置后再运行节点 3。")


@dataclass
class Node4Config:
    max_candidates: int
    sleep: float
    github_token: str
    api_key: str
    model: str
    base_url: str
    max_code_chars: int

    @classmethod
    def from_params(cls, **kwargs) -> "Node4Config":
        node4_cfg = get_node_config("node_4")
        return cls(
            max_candidates=kwargs.get("max_candidates", node4_cfg.get("max_candidates", 5)),
            sleep=kwargs.get("sleep", node4_cfg.get("sleep", 2.0)),
            github_token=os.environ.get(_github_cfg.get("token_env", "GITHUB_TOKEN"), "").strip(),
            api_key=os.environ.get(_llm_cfg.get("api_key_env", "DEEPSEEK_API_KEY"), "").strip(),
            model=kwargs.get("model", _llm_cfg.get("model", "deepseek-v4-pro")),
            base_url=kwargs.get("base_url", _llm_cfg.get("base_url", "https://api.deepseek.com/v1")),
            max_code_chars=kwargs.get("max_code_chars", node4_cfg.get("max_code_chars", 8000)),
        )

    def validate(self) -> None:
        missing = []
        if not self.github_token:
            missing.append("GITHUB_TOKEN")
        if not self.api_key:
            missing.append("DEEPSEEK_API_KEY")
        if missing:
            raise RuntimeError(f"缺少环境变量: {', '.join(missing)}。请先配置后再运行节点 4。")


@dataclass
class RuleBook:
    raw: dict[str, Any]
    targets: list[str]
    methods: list[str]
    sinks: list[str]
    patterns: list[dict]

    @classmethod
    def from_file(cls, path: str) -> "RuleBook":
        rules = _load_json(path)
        
        if isinstance(rules, list):
            patterns = rules
            all_targets = []
            all_methods = []
            all_sinks = []
            for pattern in patterns:
                all_targets.extend(pattern.get("target_frameworks_or_classes", []))
                all_methods.extend(pattern.get("vulnerable_methods", []))
                all_sinks.extend(pattern.get("sink_functions", []))
            
            raw = {
                "misuse_pattern_name": f"MultiplePatterns({len(patterns)})",
                "target_frameworks_or_classes": all_targets,
                "vulnerable_methods": all_methods,
                "sink_functions": all_sinks,
                "_patterns": patterns,
            }
            return cls(
                raw=raw,
                targets=_clean_list(all_targets),
                methods=_clean_list(all_methods),
                sinks=_clean_list(all_sinks),
                patterns=patterns,
            )
        else:
            return cls(
                raw=rules,
                targets=_clean_list(rules.get("target_frameworks_or_classes")),
                methods=_clean_list(rules.get("vulnerable_methods")),
                sinks=_clean_list(rules.get("sink_functions")),
                patterns=[rules],
            )

    @property
    def name(self) -> str:
        return str(self.raw.get("misuse_pattern_name", "UnknownPattern"))

    def anchors(self) -> list[str]:
        anchors = []
        for item in self.targets + self.methods + self.sinks:
            anchors.extend([item, _short_name(item), _method_name(item)])
        return _unique([anchor for anchor in anchors if anchor])

    def issue_keywords(self) -> list[str]:
        keywords = [self.name] + [_short_name(target) for target in self.targets[:3]]
        return _unique([keyword for keyword in keywords if keyword])

    def fallback_queries(self, language: str, limit: int) -> list[str]:
        queries = []
        for target in self.targets:
            short = _short_name(target)
            if len(short) > 2:
                queries.append(f'"{short}" language:{language}')
        for method in self.methods:
            name = _method_name(method)
            queries.append(f'"{name}(" language:{language}')
        for target in self.targets:
            short = _short_name(target)
            if len(short) > 2:
                for method in self.methods:
                    name = _method_name(method)
                    queries.append(f'"{short}" "{name}(" language:{language}')
        for sink in self.sinks:
            name = _method_name(sink)
            if name:
                for target in self.targets:
                    short = _short_name(target)
                    if len(short) > 2:
                        queries.append(f'"{short}" NOT "{name}(" language:{language}')
                queries.append(f'"{name}(" language:{language}')
        return _unique([query for query in queries if query])[:limit]


@dataclass
class CodeCandidate:
    repository: str
    repository_stars: int
    repository_forks: int
    repository_updated_at: str
    file_path: str
    file_url: str
    query: str
    code_snippet: str
    known_issue_hits: list[dict[str, str]]


@dataclass
class Finding:
    repository: str
    file_path: str
    file_url: str
    misuse_type: str
    confidence: str
    root_cause_zh: str
    root_cause_en: str
    evidence_lines: list[str]
    query: str
    repository_stars: int
    repository_forks: int
    repository_updated_at: str


@dataclass
class VerifiedFinding:
    repository: str
    repository_stars: int
    repository_forks: int
    file_path: str
    file_url: str
    is_misuse: bool
    misuse_type: str
    confidence: float
    root_cause: str
    evidence: list[str]
    suggestion: str


def _load_json(path: str) -> dict[str, Any]:
    if not os.path.exists(path):
        raise FileNotFoundError(f"未找到输入文件: {path}")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_text(path: str) -> str:
    if not os.path.exists(path):
        return ""
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _load_jsonl(path: str) -> list[dict]:
    if not os.path.exists(path):
        raise FileNotFoundError(f"未找到输入文件: {path}")
    results = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                results.append(json.loads(line))
    return results


def _save_jsonl(path: str, items: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")


def _append_jsonl(path: str, item: dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")


def _clean_list(value: Any) -> list[str]:
    return _unique([str(item).strip() for item in value]) if isinstance(value, list) else []


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _short_name(value: str) -> str:
    return value.rsplit(".", 1)[-1].strip()


def _method_name(value: str) -> str:
    return _short_name(value).replace("()", "")


def _parse_json_from_llm(content: str, expected_type: type) -> Any:
    content = _strip_fence(content)
    try:
        parsed = json.loads(content)
        if isinstance(parsed, expected_type):
            return parsed
    except json.JSONDecodeError:
        pass

    pattern = r"\[[\s\S]*\]" if expected_type is list else r"\{[\s\S]*\}"
    match = re.search(pattern, content)
    if not match:
        return expected_type()
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, expected_type) else expected_type()
    except json.JSONDecodeError:
        return expected_type()


def _strip_fence(content: str) -> str:
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    return content.strip()


def _seen_urls(*paths: str) -> set[str]:
    seen = set()
    for path in paths:
        if not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    item = json.loads(line)
                    url = item.get("file_url") or item.get("url")
                    if url:
                        seen.add(url)
                except json.JSONDecodeError:
                    continue
    return seen


def _get_llm_client() -> OpenAI:
    api_key = os.environ.get(_llm_cfg.get("api_key_env", "DEEPSEEK_API_KEY"), "").strip()
    base_url = _llm_cfg.get("base_url", "https://api.deepseek.com/v1")
    return OpenAI(api_key=api_key, base_url=base_url)


def _get_github_client() -> Github:
    token = os.environ.get(_github_cfg.get("token_env", "GITHUB_TOKEN"), "").strip()
    return Github(auth=Auth.Token(token), per_page=30)

# 搜索8个关键词
def run_node_0(topic: str, num_queries: int = 10) -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 启动节点 0 | 关键词泛化")
    print(f"{'='*60}")

    existing_queries = []
    if os.path.exists(NODE_0_KEYWORDS_FILE):
        with open(NODE_0_KEYWORDS_FILE, "r", encoding="utf-8") as f:
            existing_queries = [line.strip() for line in f if line.strip()]
        print(f"📄 已读取已有关键词: {len(existing_queries)} 个")

    if len(existing_queries) >= num_queries:
        print(f"✅ 关键词已足够（{len(existing_queries)} >= {num_queries}），跳过 LLM 生成")
        print(f"📋 使用已有关键词:")
        for i, query in enumerate(existing_queries, 1):
            print(f"   {i}. {query}")
        print(f"\n✨ 节点 0 执行完毕！")
        return {"queries": existing_queries, "topic": topic, "keywords_file": NODE_0_KEYWORDS_FILE, "generated": False}

    llm_client = _get_llm_client()
    needed = num_queries - len(existing_queries)

    used_clause = f"\n\n以下关键词已用过，请避免重复：\n{chr(10).join(existing_queries)}" if existing_queries else ""
    base_prompt = _load_prompt("node_0_keyword_prompt.txt")
    if not base_prompt:
        base_prompt = f"你是一个程序分析与软件测试领域的专家。正在研究课题: '{topic}'。请帮我生成 {needed} 个最可能出现在 GitHub Issue 标题或描述中的英文搜索关键词（Query）。请直接输出关键词列表，每行一个，不要包含任何多余的解释、序号或 Markdown 标记。{used_clause}"
    else:
        base_prompt = base_prompt.format(topic=topic, num_queries=needed) + used_clause
    prompt = base_prompt

    response = llm_client.chat.completions.create(
        model="deepseek-v4-pro",
        messages=[
            {"role": "system", "content": "You are a helpful assistant and a senior software engineering researcher."},
            {"role": "user", "content": prompt}
        ],
        temperature=0.2
    )
    new_queries = [line.strip() for line in response.choices[0].message.content.strip().split('\n') if line.strip()][:needed]

    queries = existing_queries + new_queries

    with open(NODE_0_KEYWORDS_FILE, "w", encoding="utf-8") as f:
        for q in queries:
            f.write(f"{q}\n")

    print(f"🤖 课题: {topic}")
    print(f"📋 关键词列表（已有 {len(existing_queries)} + 新生成 {len(new_queries)} = {len(queries)}）:")
    for i, query in enumerate(queries, 1):
        print(f"   {i}. {query}")

    print(f"\n✨ 节点 0 执行完毕！生成了 {len(new_queries)} 个新关键词。")
    return {"queries": queries, "topic": topic, "keywords_file": NODE_0_KEYWORDS_FILE, "generated": True}


def run_node_1(queries: List[str], topic: str, language: str = "Java", max_cases: int = 50, issues_per_query: int = 10) -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 启动节点 1 | 历史缺陷溯源")
    print(f"{'='*60}")

    llm_client = _get_llm_client()
    github_client = _get_github_client()

    total_added = 0
    seen_urls = set()

    print(f"⚙️ 参数配置:")
    print(f"   - 每个关键词最多检索: {issues_per_query} 个 issue")
    print(f"   - 最多保留案例数: {max_cases}")

    if os.path.exists(NODE_1_RESULT_FILE):
        try:
            with open(NODE_1_RESULT_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        historical_data = json.loads(line.strip())
                        if "url" in historical_data:
                            seen_urls.add(historical_data["url"])
            print(f"💾 成功加载本地历史数据，已自动锁定 {len(seen_urls)} 个已存在漏洞，本次将彻底跳过它们。")
        except Exception as e:
            print(f"⚠️ 读取历史数据失败: {e}")

    print(f"🔍 使用节点 0 生成的关键词进行搜索: {queries}\n")

    all_issues = []
    for query in queries:
        print(f"🔍 正在检索关键词: '{query}' ...")
        try:
            count = 0
            for issue in github_client.search_issues(query=f"{query} language:{language} state:closed"):
                if count >= issues_per_query:
                    break
                if not issue.body or len(issue.body) < 50 or issue.html_url in seen_urls:
                    continue
                seen_urls.add(issue.html_url)
                all_issues.append({
                    "title": issue.title,
                    "url": issue.html_url,
                    "repository": issue.repository.full_name,
                    "body": issue.body[:1500]
                })
                count += 1
        except Exception as e:
            print(f"⚠️ 检索 '{query}' 失败: {e}")

    print("\n🧹 正在使用大模型对结果进行课题相关性精炼...")
    final_issues = []
    for issue in all_issues:
        base_prompt = _load_prompt("node_1_filter_prompt.txt")
        if not base_prompt:
            base_prompt = f"评估该 GitHub Issue 是否属于【{topic}】相关的缺陷/缺陷讨论。只需回答 YES 或 NO：\n\n标题: {issue['title']}\n描述: {issue['body'][:500]}"
        else:
            base_prompt = base_prompt.format(topic=topic, title=issue['title'], body=issue['body'][:500])
        prompt = base_prompt
        try:
            res = llm_client.chat.completions.create(
                model="deepseek-v4-pro",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0
            ).choices[0].message.content.strip().upper()
            if "YES" in res:
                print(f"  [保留] -> {issue['repository']}: {issue['title']}")
                final_issues.append(issue)
            else:
                print(f"  [过滤] -> {issue['repository']}: {issue['title']}")
        except Exception:
            final_issues.append(issue)

    if max_cases > 0 and len(final_issues) > max_cases:
        print(f"\n📝 保留前 {max_cases} 个案例（共发现 {len(final_issues)} 个）")
        final_issues = final_issues[:max_cases]

    if final_issues:
        with open(NODE_1_RESULT_FILE, "a", encoding="utf-8") as f_res:
            for issue in final_issues:
                f_res.write(json.dumps(issue, ensure_ascii=False) + "\n")
        print(f"\n💾 高价值 Issue 结果已成功追加写入 -> {NODE_1_RESULT_FILE}")

        added_count = len(final_issues)
        total_added += added_count
        print(f"\n✨ 成功录入 {added_count} 个高价值学术素材。")
    else:
        print("\n⚠️ 未发现高度相关的案例，未执行文件写入。")

    print(f"\n{'='*50}")
    print(f"✨ 节点 1 执行完毕！本次成功录入 {total_added} 个高价值学术素材。")

    return {"added_count": total_added, "result_file": NODE_1_RESULT_FILE, "used_queries": queries}


def _decide_batch_count(n: int) -> int:
    """根据节点 1 数据量决定 Map-Reduce 分批数量。

    - ≤100：全量直接分析（1 批）
    - 100 < n ≤ 300：5 批
    - 300 < n ≤ 800：10 批
    - > 800：20 批
    """
    if n <= 100:
        return 1
    elif n <= 300:
        return 5
    elif n <= 800:
        return 10
    else:
        return 20


def _format_cases(cases: list) -> str:
    """将案例列表格式化为语料字符串（每批内独立编号）。"""
    formatted = ""
    for i, item in enumerate(cases, 1):
        body = item.get("body", "") or ""
        formatted += (
            f"--- Case #{i} ---\n"
            f"Repository: {item.get('repository', '')}\n"
            f"Title: {item.get('title', '')}\n"
            f"Description: {body}\n\n"
        )
    return formatted


def _extract_sections(response: str) -> Tuple[str, str]:
    """从 LLM 回复中拆分出 markdown 报告与 json 字符串。解析失败时降级返回原文/空数组。"""
    try:
        md_content = response.split("[START_MARKDOWN]")[1].split("[END_MARKDOWN]")[0].strip()
    except IndexError:
        md_content = response.strip()
    try:
        json_content = response.split("[START_JSON]")[1].split("[END_JSON]")[0].strip()
    except IndexError:
        json_content = "[]"
    return md_content, json_content


def _analyze_batch(
    llm_client: OpenAI,
    formatted_corpus: str,
    batch_idx: int,
    total_batches: int,
) -> Tuple[str, str]:
    """Map 阶段：分析单个批次的案例，返回 (md_content, json_content)。"""
    batch_note = ""
    if total_batches > 1:
        batch_note = (
            f"\n\n（注意：这是分批分析的第 {batch_idx}/{total_batches} 批案例，"
            f"请聚焦本批案例提炼误用模式，无需关心其他批次）\n"
        )

    system_prompt = (
        "你是一个顶级的静态程序分析专家与系统安全科学家。你需要横向对比输入的多个真实漏洞案例，"
        "提炼出它们底层共性的【代码误用/缺陷模式规则】。你需要同时输出人类可读的深度学术报告以及计算机可读的结构化检测配置。"
    )

    base_prompt = _load_prompt("node_2_analysis_prompt.txt")
    if not base_prompt:
        user_prompt = f"""请仔细审计以下来自真实开源项目的缺陷上下文语料：

{formatted_corpus}{batch_note}

请完成以下两项任务：

任务 1：生成人类学者可读的学术模式研究报告。
要求语言干练、技术切中要害，包含：核心成因（Root Cause）、共性触发路径（Data Flow Path）、以及在静态分析（如Soot/Infer）或代码审查时的特征信号。

任务 2：生成静态分析器可解析的结构化规则。
请识别所有不同的代码误用模式，每种模式使用一个对象表示。
必须严格遵循 JSON 数组格式，每个对象包含以下字段：
- `misuse_pattern_name`: 缺陷模式名称
- `description`: 该模式的详细描述
- `target_frameworks_or_classes`: 涉及的常见危险类/接口/框架特征
- `vulnerable_methods`: 共性的缺陷触发或未清理方法名列表
- `sink_functions`: 最终造成危害或泄漏的汇聚点函数
- `detection_strategy`: 给静态分析器（如Soot、AST检查、Infer）的检测逻辑建议

【输出格式格式要求】：
请在回复中严格使用以下标记分隔两部分内容（不要包含任何多余的开头解释）：
[START_MARKDOWN]
(这里填写任务 1 的 Markdown 报告内容)
[END_MARKDOWN]
[START_JSON]
(这里填写任务 2 的纯 JSON 数组字符串，确保可以直接被 json.loads 解析)
[END_JSON]
"""
    else:
        user_prompt = base_prompt.format(corpus=formatted_corpus) + batch_note

    response = llm_client.chat.completions.create(
        model="deepseek-chat",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        temperature=0.2
    ).choices[0].message.content.strip()

    return _extract_sections(response)


def _merge_batch_results(
    llm_client: OpenAI,
    batch_mds: List[str],
    batch_jsons: List[str],
) -> Tuple[str, str]:
    """Reduce 阶段：合并所有批次的结果，去重归纳，返回 (final_md, final_json_str)。

    单批时直接透传；多批时调用 LLM 做最终归纳合并。
    """
    if len(batch_mds) == 1:
        return batch_mds[0], batch_jsons[0]

    combined_md = "\n\n---\n\n".join(batch_mds)

    all_patterns = []
    for json_str in batch_jsons:
        try:
            patterns = json.loads(json_str)
            if isinstance(patterns, list):
                all_patterns.extend(patterns)
        except json.JSONDecodeError:
            continue
    combined_json_str = json.dumps(all_patterns, ensure_ascii=False, indent=2)

    merge_prompt = f"""你是顶级的静态程序分析专家。以下是分批分析得到的多个误用模式报告与结构化规则，请进行最终归纳合并。

## 各批次的学术报告汇总

{combined_md}

## 各批次提取的结构化规则汇总（可能存在重复或相似模式）

{combined_json_str}

请完成以下两项任务：

任务 1：生成最终的人类学者可读学术模式研究报告。
将各批次报告整合为一份连贯、完整的报告，去除重复内容，保留所有独特的见解与特征信号。

任务 2：生成最终的结构化检测规则。
将所有规则去重合并，相似的模式合并为一个，确保每个模式独立且不重复。
必须严格遵循 JSON 数组格式，每个对象包含以下字段：
- `misuse_pattern_name`、`description`、`target_frameworks_or_classes`、`vulnerable_methods`、`sink_functions`、`detection_strategy`

【输出格式要求】：
请在回复中严格使用以下标记分隔两部分内容（不要包含任何多余的开头解释）：
[START_MARKDOWN]
(这里填写任务 1 的 Markdown 报告内容)
[END_MARKDOWN]
[START_JSON]
(这里填写任务 2 的纯 JSON 数组字符串，确保可以直接被 json.loads 解析)
[END_JSON]
"""

    response = llm_client.chat.completions.create(
        model="deepseek-chat",
        messages=[
            {"role": "system", "content": "你是一个顶级的静态程序分析专家与系统安全科学家，擅长对多份分析报告进行归纳合并与去重。"},
            {"role": "user", "content": merge_prompt}
        ],
        temperature=0.2
    ).choices[0].message.content.strip()

    return _extract_sections(response)


def run_node_2() -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 启动节点 2 | 缺陷模式提炼")
    print(f"{'='*60}")

    llm_client = _get_llm_client()

    try:
        dataset = []
        if not os.path.exists(NODE_2_INPUT_FILE):
            raise FileNotFoundError(f"❌ 未找到节点 1 的数据集文件：{NODE_2_INPUT_FILE}，请先运行节点 1！")

        with open(NODE_2_INPUT_FILE, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    dataset.append(json.loads(line.strip()))
        print(f"📥 成功吃入节点 1 历史沉淀的 {len(dataset)} 个高质量真实漏洞案例。")

        print("🧠 正在启动 DeepSeek 导师模式进行跨案例学术级横向对比...")

        # 根据数据量决定分批策略（≤100 全量直接分析；>100 采用 Map-Reduce 分批总结）
        batch_count = _decide_batch_count(len(dataset))
        if batch_count == 1:
            print(f"📊 数据量 {len(dataset)} ≤ 100，采用全量直接分析模式")
        else:
            print(f"📊 数据量 {len(dataset)} > 100，采用 Map-Reduce 分批总结模式（共 {batch_count} 批）")

        batch_size = math.ceil(len(dataset) / batch_count) if batch_count > 1 else len(dataset)
        batches = [dataset[i:i + batch_size] for i in range(0, len(dataset), batch_size)]

        # Map 阶段：逐批分析
        batch_mds: List[str] = []
        batch_jsons: List[str] = []
        for batch_idx, batch in enumerate(batches, 1):
            if batch_count > 1:
                print(f"\n🔄 Map 阶段：分析第 {batch_idx}/{len(batches)} 批（{len(batch)} 个案例）...")
            formatted_corpus = _format_cases(batch)
            md_content, json_content = _analyze_batch(llm_client, formatted_corpus, batch_idx, len(batches))
            batch_mds.append(md_content)
            batch_jsons.append(json_content)

        # Reduce 阶段：合并去重
        if batch_count > 1:
            print(f"\n🔀 Reduce 阶段：合并 {len(batches)} 批分析结果，去重归纳...")
        final_md, final_json_str = _merge_batch_results(llm_client, batch_mds, batch_jsons)

        with open(NODE_2_OUTPUT_MD, "w", encoding="utf-8") as f_md:
            f_md.write(final_md)
        print(f"📝 学术级模式报告已更新 -> {NODE_2_OUTPUT_MD}")

        try:
            parsed_json = json.loads(final_json_str)
            with open(NODE_2_OUTPUT_JSON, "w", encoding="utf-8") as f_json:
                json.dump(parsed_json, f_json, ensure_ascii=False, indent=2)
            print(f"📊 结构化检测规则通缉令已落地 -> {NODE_2_OUTPUT_JSON}")
        except Exception as e:
            print(f"⚠️ 大模型吐出的 JSON 格式有误，降级保存原始文本。错误: {e}")
            with open(NODE_2_OUTPUT_JSON, "w", encoding="utf-8") as f_json:
                f_json.write(final_json_str)

        print("\n✨ 节点 2 执行完毕！成功为您武装好下一阶段所需的检测规则库。")
        return {"success": True, "rules_file": NODE_2_OUTPUT_JSON, "report_file": NODE_2_OUTPUT_MD}

    except Exception as e:
        print(f"\n❌ 节点 2 运行失败: {e}")
        return {"success": False, "error": str(e)}


def run_node_3(language: str = "Java", max_queries: int = 20, max_per_query: int = 20) -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 启动节点 3 | 零日漏洞搜索")
    print(f"{'='*60}")

    try:
        config = Node3Config.from_params(
            language=language,
            max_queries=max_queries,
            max_per_query=max_per_query,
        )
        config.validate()

        llm_client = OpenAI(api_key=config.api_key, base_url=config.base_url)
        github_client = Github(auth=Auth.Token(config.github_token), per_page=30)

        rules_raw = _load_json(NODE_3_PATHS["rules"])
        patterns = rules_raw if isinstance(rules_raw, list) else [rules_raw]
        profile = _load_text(NODE_3_PATHS["profile"])

        print(f"📥 已加载 {len(patterns)} 种缺陷模式")

        total_candidates = 0

        for pattern_index, pattern in enumerate(patterns, 1):
            print(f"\n{'='*60}")
            print(f"🎯 处理模式 {pattern_index}/{len(patterns)}: {pattern.get('misuse_pattern_name', 'Unknown')}")
            print(f"{'='*60}")

            pattern_rules = RuleBook(
                raw=pattern,
                targets=_clean_list(pattern.get("target_frameworks_or_classes")),
                methods=_clean_list(pattern.get("vulnerable_methods")),
                sinks=_clean_list(pattern.get("sink_functions")),
                patterns=[pattern],
            )

            mode_candidates_file = NODE_3_PATHS["candidates"].replace("node_3_candidates", f"node_3_mode{pattern_index}_candidates")

            fallback = pattern_rules.fallback_queries(config.language, config.max_queries)
            base_prompt = _load_prompt("node_3_query_prompt.txt")
            if not base_prompt:
                prompt = f"""你是程序分析与软件测试方向的 GitHub Code Search 专家。

节点 2 已总结出以下缺陷规则：
{json.dumps(pattern, ensure_ascii=False, indent=2)}

补充学术报告摘要：
{profile[:2500]}

请生成 {config.max_queries} 条 GitHub Code Search 查询语句，用于寻找尚未被申报 issue 的真实代码误用候选。
要求：
1. 每条 query 必须能直接传给 GitHub Code Search。
2. 每条 query 必须包含 language:{config.language} 限定符。
3. 不要使用 stars: 或 forks: 限定符，这些在 Code Search 中不支持。
4. 不要搜索 issue，只搜索代码。
5. 直接输出 JSON 数组字符串，不要 Markdown。
"""
            else:
                prompt = base_prompt.format(
                    max_queries=config.max_queries,
                    language=config.language,
                    pattern=json.dumps(pattern, ensure_ascii=False, indent=2),
                    profile=profile[:2500]
                )
            try:
                response = llm_client.chat.completions.create(
                    model=config.model,
                    messages=[
                        {"role": "system", "content": "You generate precise GitHub code search queries for software testing research."},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.2,
                )
                llm_queries = _parse_json_from_llm(response.choices[0].message.content or "", list)
                queries = [str(query).strip() for query in llm_queries if str(query).strip()]
                queries += [query for query in fallback if query not in queries]
                queries = queries[:config.max_queries]
            except Exception as exc:
                print(f"⚠️ LLM 生成 query 失败，降级使用本地规则生成 query: {exc}")
                queries = fallback

            if not queries:
                print(f"⚠️ 模式 {pattern_index} 未能生成任何 query，跳过")
                continue

            print(f"🤖 模式 {pattern_index} 生成 {len(queries)} 条搜索 query。")

            candidates: list[CodeCandidate] = []
            visited = _seen_urls(mode_candidates_file)

            for query in queries:
                print(f"🔍 Code Search: {query}")
                try:
                    kept = 0
                    result_count = 0
                    for result in github_client.search_code(query=query):
                        result_count += 1
                        if kept >= config.max_per_query:
                            break
                        repo = result.repository
                        if repo.stargazers_count < config.min_stars or repo.forks_count < config.min_forks:
                            print(f"  [{result_count}] 跳过: {repo.full_name} (stars={repo.stargazers_count}, forks={repo.forks_count})")
                            continue
                        if result.html_url in visited:
                            print(f"  [{result_count}] 跳过: {repo.full_name} (已访问)")
                            continue

                        path_lower = result.path.lower()
                        excluded_patterns = ["test/", "/test/", "tests/", "/tests/", "_test.java", ".test.java",
                                             "example/", "/example/", "tutorial/", "/tutorial/",
                                             "learning/", "/learning/", "demo/", "/demo/", "samples/"]
                        if any(pattern_str in path_lower for pattern_str in excluded_patterns):
                            print(f"  [{result_count}] 跳过: {repo.full_name} (路径包含测试/教程文件)")
                            continue

                        try:
                            raw = result.decoded_content
                        except Exception:
                            try:
                                raw = base64.b64decode(result.content)
                            except Exception:
                                continue

                        lines = raw.decode("utf-8", errors="replace").splitlines()
                        if len(lines) <= config.context_lines * 2:
                            snippet = "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines))
                        else:
                            hit_indexes = [i for i, line in enumerate(lines) if any(anchor in line for anchor in pattern_rules.anchors())]
                            if not hit_indexes:
                                snippet = "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines[: config.context_lines * 2]))
                            else:
                                selected = []
                                for start, end in _merge_windows(hit_indexes[:4], len(lines), config.context_lines):
                                    if selected:
                                        selected.append("...")
                                    selected.extend(f"{i + 1}: {lines[i]}" for i in range(start, end))
                                snippet = "\n".join(selected)

                        if not snippet.strip():
                            print(f"  [{result_count}] 跳过: {repo.full_name} (代码片段为空)")
                            continue

                        if pattern_rules.targets:
                            required_all = [_short_name(t) for t in pattern_rules.targets]
                            if not any(term in snippet for term in required_all):
                                print(f"  [{result_count}] 跳过: {repo.full_name} (静态过滤不通过)")
                                continue

                        candidate = CodeCandidate(
                            repository=repo.full_name,
                            repository_stars=repo.stargazers_count,
                            repository_forks=repo.forks_count,
                            repository_updated_at=repo.updated_at.isoformat() if repo.updated_at else "",
                            file_path=result.path,
                            file_url=result.html_url,
                            query=query,
                            code_snippet=snippet,
                            known_issue_hits=[],
                        )
                        candidates.append(candidate)
                        _append_jsonl(mode_candidates_file, asdict(candidate))
                        visited.add(result.html_url)
                        kept += 1
                        print(f"  [{result_count}] 保留: {repo.full_name}/{result.path} (stars={repo.stargazers_count})")
                        if config.sleep:
                            time.sleep(config.sleep)
                except GithubException as exc:
                    print(f"⚠️ GitHub 搜索失败: {query} | {exc.status} {exc.data}")
                except Exception as exc:
                    print(f"⚠️ GitHub 搜索失败: {query} | {exc}")

            print(f"📦 模式 {pattern_index} 获得 {len(candidates)} 个静态候选。")

            total_candidates += len(candidates)

        print(f"\n{'='*60}")
        print(f"✨ 节点 3 执行完毕！")
        print(f"   总候选数: {total_candidates}")
        print(f"   模式数: {len(patterns)}")
        return {"success": True, "candidates_count": total_candidates, "patterns_count": len(patterns)}

    except Exception as e:
        print(f"\n❌ 节点 3 运行失败: {e}")
        return {"success": False, "error": str(e)}


def run_node_4(max_candidates: int = 5, language: str = "Java") -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 启动节点 4 | 代码验证确认")
    print(f"{'='*60}")

    try:
        config = Node4Config.from_params(
            max_candidates=max_candidates,
        )
        config.validate()

        auth = Auth.Token(config.github_token)
        github_client = Github(auth=auth)

        llm_client = OpenAI(api_key=config.api_key, base_url=config.base_url)

        rules = _load_json(NODE_4_PATHS["rules"])

        print(f"📋 已加载规则: {NODE_4_PATHS['rules']}")
        print(f"🤖 LLM 模型: {config.model}")

        candidates_data = []
        import glob
        candidates_pattern = NODE_4_PATHS["candidates"].replace("node_3_candidates", "node_3_mode*_candidates")
        for candidates_file in glob.glob(candidates_pattern):
            print(f"📥 加载候选文件: {candidates_file}")
            candidates_data.extend(_load_jsonl(candidates_file))
        
        if not candidates_data:
            print(f"⚠️ 未找到任何候选文件，尝试加载默认文件: {NODE_4_PATHS['candidates']}")
            candidates_data = _load_jsonl(NODE_4_PATHS["candidates"])
        candidates = [
            CodeCandidate(
                repository=data.get("repository", ""),
                repository_stars=data.get("repository_stars", 0),
                repository_forks=data.get("repository_forks", 0),
                repository_updated_at=data.get("repository_updated_at", ""),
                file_path=data.get("file_path", ""),
                file_url=data.get("file_url", ""),
                query=data.get("query", ""),
                code_snippet=data.get("code_snippet", ""),
                known_issue_hits=data.get("known_issue_hits", []),
            )
            for data in candidates_data
        ]

        if max_candidates > 0:
            candidates = candidates[:max_candidates]

        print(f"🔍 待验证候选数: {len(candidates)}")

        verified_findings = []
        for i, candidate in enumerate(candidates, 1):
            print(f"\n{'='*60}")
            print(f"第 {i}/{len(candidates)} 个候选")
            print(f"🔍 验证: {candidate.repository}/{candidate.file_path}")

            try:
                repo = github_client.get_repo(candidate.repository)
                contents = repo.get_contents(candidate.file_path)
                if hasattr(contents, "decoded_content"):
                    full_content = contents.decoded_content.decode("utf-8", errors="replace")
                elif hasattr(contents, "content"):
                    full_content = base64.b64decode(contents.content).decode("utf-8", errors="replace")
                else:
                    full_content = ""
            except GithubException as exc:
                print(f"  ⚠️ 获取文件失败: {exc.status} {exc.data}")
                full_content = ""
            except Exception as exc:
                print(f"  ⚠️ 获取文件失败: {exc}")
                full_content = ""

            if not full_content:
                print("  ❌ 获取文件内容失败")
                finding = VerifiedFinding(
                    repository=candidate.repository,
                    repository_stars=candidate.repository_stars,
                    repository_forks=candidate.repository_forks,
                    file_path=candidate.file_path,
                    file_url=candidate.file_url,
                    is_misuse=False,
                    misuse_type="FETCH_FAILED",
                    confidence=0.0,
                    root_cause="无法获取完整文件内容",
                    evidence=[],
                    suggestion="跳过此候选",
                )
                verified_findings.append(finding)
                _append_jsonl(NODE_4_PATHS["verified"], asdict(finding))
                if i < len(candidates):
                    time.sleep(config.sleep)
                continue

            print(f"  📄 文件共 {len(full_content.splitlines())} 行")
            print(f"  🤖 正在调用 LLM 分析...")

            code_with_lines = "\n".join(f"{i + 1}: {line}" for i, line in enumerate(full_content.splitlines()))
            code_for_llm = code_with_lines[:config.max_code_chars]
            rules_summary = json.dumps(rules, ensure_ascii=False, indent=2)

            base_prompt = _load_prompt("node_4_verify_prompt.txt")
            if not base_prompt:
                prompt = f"""你是一位资深的代码安全审计专家，精通{language}语言。

## 分析任务

请分析以下 GitHub 代码文件，判断是否存在节点 2 规则中描述的代码误用/漏洞/bug。

## 缺陷规则

{rules_summary}

## 代码文件信息

- Repository: {candidate.repository}
- File: {candidate.file_path}
- URL: {candidate.file_url}
- 搜索 Query: {candidate.query}

## 代码内容

```
{code_for_llm}
```

## 判断标准

请严格依据上述【缺陷规则】中的每个误用模式进行判断：
1. 检查代码是否匹配某个误用模式的 `target_frameworks_or_classes`
2. 检查代码是否包含该模式的 `vulnerable_methods` 调用
3. 检查代码是否缺少该模式的 `sink_functions`（清理/修复方法）
4. 根据 `detection_strategy` 描述的检测逻辑进行分析

## 输出要求

请严格按照以下 JSON 格式输出分析结果：

```json
{{
    "is_misuse": true/false,
    "misuse_type": "匹配的误用模式名称或 NOT_MISUSE",
    "confidence": 0.0-1.0,
    "root_cause": "详细的中文根因分析",
    "evidence": ["第 X 行: 关键代码片段1", "第 Y 行: 关键代码片段2"],
    "suggestion": "中文修复建议"
}}
```

注意：
- is_misuse 必须是布尔值
- confidence 必须是 0 到 1 之间的浮点数
- evidence 必须是字符串数组，包含关键代码行号和内容
- misuse_type 应填写匹配到的具体误用模式名称，如果不匹配任何模式则填写 "NOT_MISUSE"
- 请基于代码内容和缺陷规则给出准确的判断，不要编造信息
- 如果文件内容不完整或无法判断，请明确说明
"""
            else:
                prompt = base_prompt.format(
                    rules=rules_summary,
                    repository=candidate.repository,
                    file_path=candidate.file_path,
                    file_url=candidate.file_url,
                    query=candidate.query,
                    code=code_for_llm,
                    language=language
                )

            try:
                response = llm_client.chat.completions.create(
                    model=config.model,
                    messages=[
                        {"role": "system", "content": f"你是一位资深的代码安全审计专家，精通{language}语言。"},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.1,
                )

                content = response.choices[0].message.content.strip()
                result = _parse_json_from_llm(content, dict)
                if not result:
                    result = {
                        "is_misuse": False,
                        "misuse_type": "PARSE_ERROR",
                        "confidence": 0.0,
                        "root_cause": "LLM 返回格式错误，无法解析结果",
                        "evidence": [],
                        "suggestion": "跳过此候选",
                    }

                finding = VerifiedFinding(
                    repository=candidate.repository,
                    repository_stars=candidate.repository_stars,
                    repository_forks=candidate.repository_forks,
                    file_path=candidate.file_path,
                    file_url=candidate.file_url,
                    is_misuse=result.get("is_misuse", False),
                    misuse_type=result.get("misuse_type", "UNKNOWN"),
                    confidence=result.get("confidence", 0.0),
                    root_cause=result.get("root_cause", ""),
                    evidence=result.get("evidence", []),
                    suggestion=result.get("suggestion", ""),
                )

            except Exception as exc:
                print(f"  ⚠️ LLM 分析失败: {exc}")
                finding = VerifiedFinding(
                    repository=candidate.repository,
                    repository_stars=candidate.repository_stars,
                    repository_forks=candidate.repository_forks,
                    file_path=candidate.file_path,
                    file_url=candidate.file_url,
                    is_misuse=False,
                    misuse_type="LLM_ERROR",
                    confidence=0.0,
                    root_cause=f"LLM 调用失败: {str(exc)}",
                    evidence=[],
                    suggestion="跳过此候选",
                )

            verified_findings.append(finding)
            _append_jsonl(NODE_4_PATHS["verified"], asdict(finding))

            if finding.is_misuse:
                print(f"  ✅ 确认存在误用！类型: {finding.misuse_type} | 置信度: {finding.confidence * 100:.1f}%")
            else:
                print(f"  ❌ 不是误用 ({finding.misuse_type})")

            if i < len(candidates):
                time.sleep(config.sleep)

        lines = [
            "# Node 4 验证报告",
            "",
            f"生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            "",
            "## 验证结果统计",
            "",
        ]

        total = len(verified_findings)
        misuse_count = sum(1 for f in verified_findings if f.is_misuse)
        non_misuse_count = total - misuse_count

        lines.append(f"- 验证候选总数: {total}")
        lines.append(f"- 确认误用: {misuse_count}")
        lines.append(f"- 排除误报: {non_misuse_count}")
        lines.append("")

        if misuse_count > 0:
            lines.append("## 确认的误用案例")
            lines.append("")
            for i, finding in enumerate([f for f in verified_findings if f.is_misuse], 1):
                lines.append(f"### {i}. {finding.repository}")
                lines.append("")
                lines.append(f"- **文件**: [{finding.file_path}]({finding.file_url})")
                lines.append(f"- **Stars**: {finding.repository_stars}")
                lines.append(f"- **Forks**: {finding.repository_forks}")
                lines.append(f"- **误用类型**: {finding.misuse_type}")
                lines.append(f"- **置信度**: {finding.confidence * 100:.1f}%")
                lines.append(f"- **根因分析**: {finding.root_cause}")
                lines.append("")
                lines.append("**证据**:")
                for ev in finding.evidence:
                    lines.append(f"- {ev}")
                lines.append("")
                lines.append(f"**修复建议**: {finding.suggestion}")
                lines.append("")

        if non_misuse_count > 0:
            lines.append("## 排除的误报")
            lines.append("")
            for finding in [f for f in verified_findings if not f.is_misuse]:
                lines.append(f"- **{finding.repository}/{finding.file_path}**: {finding.misuse_type} - {finding.root_cause}")
                lines.append("")

        with open(NODE_4_PATHS["report"], "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        print(f"\n📝 Node_4 报告已写入 -> {NODE_4_PATHS['report']}")

        print(f"\n✨ 节点 4 执行完毕！确认误用: {misuse_count} / {len(verified_findings)}")

        return {"success": True, "verified_count": len(verified_findings), "misuse_count": misuse_count}

    except Exception as e:
        print(f"\n❌ 节点 4 运行失败: {e}")
        return {"success": False, "error": str(e)}


def _merge_windows(indexes: list[int], total: int, context: int) -> list[Tuple[int, int]]:
    windows = sorted((max(0, i - context), min(total, i + context + 1)) for i in indexes)
    merged: list[Tuple[int, int]] = []
    for start, end in windows:
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
    return merged


def run_node2_1(language: str) -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 节点 2_1: 生成检测脚本")
    print(f"{'='*60}")

    try:
        if not os.path.exists(NODE_2_OUTPUT_JSON):
            print(f"❌ 未找到规则文件: {NODE_2_OUTPUT_JSON}")
            print(f"   请先运行节点 2")
            return {"success": False, "error": f"规则文件不存在: {NODE_2_OUTPUT_JSON}"}

        with open(NODE_2_OUTPUT_JSON, "r", encoding="utf-8") as f:
            rules = json.load(f)

        if not rules:
            print(f"❌ 规则文件为空")
            return {"success": False, "error": "规则文件为空"}

        print(f"📋 加载到 {len(rules)} 个漏洞规则")

        base_prompt = _load_prompt("node2_1_prompt.txt")
        if not base_prompt:
            print(f"⚠️ 未找到 prompt 文件，使用内置 prompt")
            base_prompt = """你是一位资深的代码安全检测工程师，精通多种编程语言的静态分析。

当前目标语言：{language}

请根据以下漏洞规则，编写一个完整的代码检测脚本：

## 漏洞规则
{rules_json}

## 检测脚本要求
1. 使用 tree-sitter 作为代码解析工具（pip install tree-sitter tree-sitter-languages）
2. 脚本应支持命令行运行：python detector.py <file_or_directory>
3. 为每个漏洞模式编写一个检测函数
4. 检测结果输出为 JSON 格式，包含：pattern_name、file_path、line、message、severity
5. 脚本应能够遍历目录中的所有源代码文件
6. 根据文件扩展名自动识别语言并使用相应的 tree-sitter grammar

## 输出格式
请输出完整的检测脚本代码，包含所有导入语句和主函数：
"""

        rules_json = json.dumps(rules, ensure_ascii=False, indent=2)

        # 使用字符串替换而不是format，避免大括号问题
        prompt = base_prompt.replace("{language}", language).replace("{rules_json}", rules_json)

        llm_client = _get_llm_client()

        model = _llm_cfg.get("model", "deepseek-v4-pro")
        print(f"🤖 正在调用 LLM 生成检测脚本...")
        print(f"   模型: {model}")
        print(f"   prompt长度: {len(prompt)} 字符")
        
        response = llm_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "你是一位代码安全检测工程师，只输出代码，不要解释。"},
                {"role": "user", "content": prompt}
            ],
            temperature=0.1,
            max_tokens=16000
        )

        raw_content = response.choices[0].message.content.strip()
        print(f"   LLM返回内容长度: {len(raw_content)} 字符")
        print(f"   LLM返回内容预览: {raw_content[:200]}...")
        
        import re
        # 清理代码：移除markdown代码块标记
        code = raw_content
        
        # 移除开头的 ```python 或 ``` 标记
        code = re.sub(r'^```(?:python)?\s*\n?', '', code)
        # 移除结尾的 ``` 标记
        code = re.sub(r'\n?```\s*$', '', code)
        # 移除中间可能存在的 ``` 标记
        code = re.sub(r'```python\s*\n?', '', code)
        code = re.sub(r'\n?```\s*', '', code)
        
        code = code.strip()
        
        # 检查代码完整性
        is_valid = False
        if code:
            try:
                # 尝试编译代码检查语法
                compile(code, '<string>', 'exec')
                is_valid = True
                print(f"   ✅ 代码语法检查通过")
            except SyntaxError as e:
                print(f"   ⚠️ 代码语法错误: {str(e)[:100]}")
                # 尝试修复：如果代码被截断，添加main函数
                if 'main()' not in code or 'if __name__' not in code:
                    print(f"   🔧 代码可能被截断，尝试添加main函数...")
                    code += '''

def main():
    if len(sys.argv) != 2:
        print("Usage: python detector.py <file_or_directory>")
        sys.exit(1)
    target = sys.argv[1]
    all_findings = []
    if os.path.isfile(target):
        all_findings.extend(detect_file(target))
    elif os.path.isdir(target):
        for root, dirs, files in os.walk(target):
            for file in files:
                ext = os.path.splitext(file)[1].lower()
                if ext in ('.java', '.py', '.js', '.ts', '.c', '.cpp', '.h', '.go', '.rs'):
                    file_path = os.path.join(root, file)
                    all_findings.extend(detect_file(file_path))
    print(json.dumps(all_findings, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
'''
                    try:
                        compile(code, '<string>', 'exec')
                        is_valid = True
                        print(f"   ✅ 修复后的代码语法检查通过")
                    except:
                        pass

        if not code or not is_valid:
            print(f"⚠️ LLM返回内容无效，使用默认模板")
            code = '''#!/usr/bin/env python3
import sys
import os
import json
import re
from pathlib import Path

LANG_EXTENSIONS = {
    '.java': 'java',
    '.py': 'python',
    '.js': 'javascript',
    '.ts': 'typescript',
    '.c': 'c',
    '.cpp': 'cpp',
    '.h': 'c',
    '.go': 'go',
    '.rs': 'rust',
}

def find_source_files(path):
    files = []
    if os.path.isfile(path):
        ext = Path(path).suffix.lower()
        if ext in LANG_EXTENSIONS:
            files.append(path)
    elif os.path.isdir(path):
        for root, dirs, filenames in os.walk(path):
            for f in filenames:
                ext = Path(f).suffix.lower()
                if ext in LANG_EXTENSIONS:
                    files.append(os.path.join(root, f))
    return files

def read_file(file_path):
    with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
        return f.read()

def detect_file(file_path):
    findings = []
    content = read_file(file_path)
    # TODO: 根据规则添加检测逻辑
    return findings

def main():
    if len(sys.argv) != 2:
        print("Usage: python detector.py <file_or_directory>")
        sys.exit(1)
    
    target = sys.argv[1]
    all_findings = []
    source_files = find_source_files(target)
    
    for file_path in source_files:
        findings = detect_file(file_path)
        all_findings.extend(findings)
    
    print(json.dumps(all_findings, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
'''

        with open(NODE2_1_DETECTOR_FILE, "w", encoding="utf-8") as f:
            f.write(code)

        print(f"✅ 检测脚本已生成 -> {NODE2_1_DETECTOR_FILE}")
        print(f"📝 脚本行数: {len(code.splitlines())}")
        print(f"📝 前200字符预览: {code[:200]}...")

        return {"success": True, "detector_file": NODE2_1_DETECTOR_FILE, "rules_count": len(rules)}

    except Exception as e:
        print(f"\n❌ 节点 2_1 运行失败: {e}")
        import traceback
        traceback.print_exc()
        return {"success": False, "error": str(e)}


def run_node2_2(language: str) -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 节点 2_2: 执行检测脚本")
    print(f"{'='*60}")

    try:
        if not os.path.exists(NODE2_1_DETECTOR_FILE):
            print(f"❌ 未找到检测脚本: {NODE2_1_DETECTOR_FILE}")
            print(f"   请先运行节点 2_1")
            return {"success": False, "error": f"检测脚本不存在: {NODE2_1_DETECTOR_FILE}"}

        import subprocess
        import tempfile
        import glob
        import shutil

        candidates_data = []
        candidates_pattern = NODE_3_PATHS["candidates"].replace("node_3_candidates", "node_3_mode*_candidates")
        for candidates_file in glob.glob(candidates_pattern):
            print(f"📥 加载候选文件: {candidates_file}")
            with open(candidates_file, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        candidates_data.append(json.loads(line))
        
        if not candidates_data:
            print(f"⚠️ 未找到模式候选文件，尝试加载默认文件: {NODE_3_PATHS['candidates']}")
            if os.path.exists(NODE_3_PATHS["candidates"]):
                with open(NODE_3_PATHS["candidates"], "r", encoding="utf-8") as f:
                    for line in f:
                        if line.strip():
                            candidates_data.append(json.loads(line))

        if not candidates_data:
            print(f"❌ 候选文件为空")
            return {"success": False, "error": "候选文件为空"}

        # 候选文件去重：同一 repository + file_path 只保留一个
        seen_files = set()
        unique_candidates = []
        for c in candidates_data:
            key = (c.get("repository", ""), c.get("file_path", ""))
            if key not in seen_files:
                seen_files.add(key)
                unique_candidates.append(c)
        
        if len(unique_candidates) < len(candidates_data):
            print(f"📋 候选文件去重: {len(candidates_data)} -> {len(unique_candidates)} 个")
        
        candidates_data = unique_candidates
        print(f"📋 加载到 {len(candidates_data)} 个候选代码")

        temp_dir = tempfile.mkdtemp(prefix="detector_test_")
        print(f"📁 创建临时目录: {temp_dir}")

        # 创建文件映射：临时文件名 -> GitHub原始信息
        file_mapping = {}

        # GitHub token
        github_token = os.environ.get("GITHUB_TOKEN", "")

        for i, candidate in enumerate(candidates_data):
            repo_name = candidate.get("repository", "unknown").replace("/", "_")
            original_file_path = candidate.get("file_path", f"file_{i}.java")
            file_name = os.path.basename(original_file_path)
            local_path = os.path.join(temp_dir, f"{repo_name}_{i}_{file_name}")
            local_file_name = f"{repo_name}_{i}_{file_name}"

            # 保存映射关系
            file_mapping[local_file_name] = {
                "repository": candidate.get("repository", "unknown"),
                "file_path": original_file_path,
                "file_url": candidate.get("file_url", ""),
            }

            # 优先尝试下载完整文件
            full_code = None
            try:
                repo = candidate.get("repository", "")
                file_path = candidate.get("file_path", "")
                if repo and file_path:
                    # 使用GitHub API获取完整文件
                    import requests
                    api_url = f"https://api.github.com/repos/{repo}/contents/{file_path}"
                    headers = {
                        "Accept": "application/vnd.github.v3.raw",
                    }
                    if github_token:
                        headers["Authorization"] = f"token {github_token}"
                    
                    response = requests.get(api_url, headers=headers, timeout=10)
                    if response.status_code == 200 and len(response.text) > len(candidate.get("code_snippet", "")):
                        full_code = response.text
                        print(f"  ✅ 下载完整文件成功: {repo}/{file_path} ({len(full_code)} 字符)")
                    else:
                        print(f"  ⚠️ 下载完整文件失败，使用代码片段 (状态码: {response.status_code})")
            except Exception as e:
                print(f"  ⚠️ 下载完整文件异常: {str(e)[:50]}")

            # 如果没有完整文件，使用代码片段
            if full_code is None:
                code_snippet = candidate.get("code_snippet", "")
                # 清理行号前缀 (如 "1: ", "2: " 等)
                cleaned_lines = []
                for line in code_snippet.split('\n'):
                    # 使用正则移除行号前缀
                    cleaned_line = re.sub(r'^\d+:\s*', '', line)
                    cleaned_lines.append(cleaned_line)
                full_code = '\n'.join(cleaned_lines)
            
            with open(local_path, "w", encoding="utf-8") as f:
                f.write(full_code)

        print(f"📁 已将候选代码保存到临时目录")

        result = subprocess.run(
            ["python", NODE2_1_DETECTOR_FILE, temp_dir],
            capture_output=True,
            text=True,
            timeout=300
        )

        shutil.rmtree(temp_dir)

        if result.returncode != 0:
            print(f"❌ 检测脚本执行失败")
            print(f"   错误输出: {result.stderr}")
            return {"success": False, "error": result.stderr}

        import re as re_module
        stdout = result.stdout.strip()
        
        # 尝试直接解析
        try:
            findings = json.loads(stdout)
        except json.JSONDecodeError:
            # 从输出中提取JSON数组或对象
            json_match = re_module.search(r'(\[.*?\]|\{.*?\})', stdout, re_module.DOTALL)
            if json_match:
                try:
                    findings = json.loads(json_match.group(1))
                except json.JSONDecodeError:
                    print(f"❌ 无法解析检测脚本输出")
                    print(f"   输出内容: {stdout[:500]}...")
                    return {"success": False, "error": "无法解析检测脚本输出"}
            else:
                print(f"❌ 检测脚本输出中未找到JSON")
                print(f"   输出内容: {stdout[:500]}...")
                return {"success": False, "error": "检测脚本输出中未找到JSON"}

        # 替换file_path为GitHub原始信息
        for finding in findings:
            temp_file_path = finding.get("file_path", "")
            temp_file_name = os.path.basename(temp_file_path)
            if temp_file_name in file_mapping:
                mapping = file_mapping[temp_file_name]
                finding["repository"] = mapping["repository"]
                finding["file_path"] = mapping["file_path"]
                finding["file_url"] = mapping["file_url"]

        # 全局结果去重：同一 repository + file_path + pattern_name + line 只保留一个
        seen_findings = set()
        unique_findings = []
        for f in findings:
            key = (f.get("repository", ""), f.get("file_path", ""), f.get("pattern_name", ""), f.get("line", 0))
            if key not in seen_findings:
                seen_findings.add(key)
                unique_findings.append(f)
        
        if len(unique_findings) < len(findings):
            print(f"📋 结果去重: {len(findings)} -> {len(unique_findings)} 个")
        
        findings = unique_findings

        with open(NODE2_2_RESULTS_FILE, "w", encoding="utf-8") as f:
            json.dump(findings, f, ensure_ascii=False, indent=2)

        print(f"✅ 检测完成！找到 {len(findings)} 个潜在漏洞")
        print(f"📝 检测结果已保存 -> {NODE2_2_RESULTS_FILE}")

        return {"success": True, "findings_count": len(findings), "results_file": NODE2_2_RESULTS_FILE}

    except Exception as e:
        print(f"\n❌ 节点 2_2 运行失败: {e}")
        import traceback
        traceback.print_exc()
        return {"success": False, "error": str(e)}


def label_issues_with_patterns(language: str) -> Dict[str, Any]:
    """
    为 node_1_result.json 中的每个 issue 打标签
    
    输入: node_1_result.json, node_2_rules.json
    处理: LLM 分析每个 issue，匹配对应的 misuse_pattern_name
    输出: node_1_labeled_results.json
    """
    print(f"\n{'='*60}")
    print(f"🚀 节点 2_3 (Step 0): 为 Issue 打标签")
    print(f"{'='*60}")

    try:
        if not os.path.exists(NODE_1_RESULT_FILE):
            print(f"❌ 未找到 issue 文件: {NODE_1_RESULT_FILE}")
            return {"success": False, "error": f"issue 文件不存在: {NODE_1_RESULT_FILE}"}

        if not os.path.exists(NODE_2_OUTPUT_JSON):
            print(f"❌ 未找到规则文件: {NODE_2_OUTPUT_JSON}")
            return {"success": False, "error": f"规则文件不存在: {NODE_2_OUTPUT_JSON}"}

        issues = []
        with open(NODE_1_RESULT_FILE, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    issues.append(json.loads(line))

        with open(NODE_2_OUTPUT_JSON, "r", encoding="utf-8") as f:
            rules = json.load(f)

        print(f"📋 加载到 {len(issues)} 个 issue")
        print(f"📋 加载到 {len(rules)} 个漏洞规则")

        base_prompt = _load_prompt("node2_3_label_prompt.txt")
        if not base_prompt:
            print(f"⚠️ 未找到 prompt 文件，使用内置 prompt")
            base_prompt = """你是一位代码安全分析专家。请根据以下漏洞规则，为每个 GitHub issue 打上最合适的 misuse_pattern_name 标签。

## 漏洞规则列表
{rules_json}

## Issue 列表
{issues_json}

## 任务要求
1. 分析每个 issue 的标题和描述，理解其涉及的漏洞类型
2. 选择最匹配的 misuse_pattern_name
3. 如果没有匹配的模式，标记为 "UNKNOWN"
4. 提供打标签的理由（evidence）
5. 提供置信度（0-1）

## 输出格式
必须输出纯 JSON 格式，不要包含任何其他文字：
[
  {{
    "url": "<issue_url>",
    "labeled_pattern": "<misuse_pattern_name or UNKNOWN>",
    "confidence": 0.95,
    "evidence": "<打标签的理由，简要说明为什么匹配这个模式>"
  }}
]

请仔细分析每个 issue，做出最准确的判断。"""

        rules_json = json.dumps(rules, ensure_ascii=False, indent=2)

        issues_summary = []
        for issue in issues:
            issues_summary.append({
                "url": issue.get("url", ""),
                "title": issue.get("title", ""),
                "body": issue.get("body", "")[:500] if issue.get("body") else ""
            })
        issues_json = json.dumps(issues_summary, ensure_ascii=False, indent=2)

        prompt = base_prompt.replace("{rules_json}", rules_json).replace("{issues_json}", issues_json)

        llm_client = _get_llm_client()
        model = _llm_cfg.get("model", "deepseek-v4-pro")

        print(f"🤖 正在调用 LLM 为 issue 打标签...")
        print(f"   模型: {model}")
        print(f"   prompt长度: {len(prompt)} 字符")

        response = llm_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "你是一位代码安全分析专家，只输出JSON格式结果，不要解释。"},
                {"role": "user", "content": prompt}
            ],
            temperature=0.3,
            max_tokens=16000
        )

        raw_content = response.choices[0].message.content.strip()
        print(f"   LLM返回内容长度: {len(raw_content)} 字符")

        import re
        content = raw_content.strip()
        
        try:
            content = re.sub(r'^```(?:json)?\s*\n?', '', content)
            content = re.sub(r'\n?```\s*$', '', content)
            labeled_data = json.loads(content)
        except json.JSONDecodeError:
            print(f"❌ 无法解析 LLM 返回的 JSON")
            print(f"   返回内容长度: {len(content)}")
            print(f"   返回内容前1000字符: {content[:1000]}...")
            return {"success": False, "error": "无法解析 LLM 返回的 JSON"}

        labeled_issues = []
        for issue in issues:
            url = issue.get("url", "")
            label_info = next((l for l in labeled_data if l.get("url") == url), None)
            
            if label_info:
                labeled_issue = issue.copy()
                labeled_issue["labeled_pattern"] = label_info.get("labeled_pattern", "UNKNOWN")
                labeled_issue["confidence"] = label_info.get("confidence", 0.0)
                labeled_issue["labeling_evidence"] = label_info.get("evidence", "")
                labeled_issues.append(labeled_issue)
            else:
                labeled_issue = issue.copy()
                labeled_issue["labeled_pattern"] = "UNKNOWN"
                labeled_issue["confidence"] = 0.0
                labeled_issue["labeling_evidence"] = "未找到匹配的标签"
                labeled_issues.append(labeled_issue)

        with open(NODE2_3_LABEL_FILE, "w", encoding="utf-8") as f:
            json.dump(labeled_issues, f, ensure_ascii=False, indent=2)

        pattern_counts = {}
        for li in labeled_issues:
            pattern = li.get("labeled_pattern", "UNKNOWN")
            pattern_counts[pattern] = pattern_counts.get(pattern, 0) + 1

        print(f"\n📊 标签统计:")
        for pattern, count in pattern_counts.items():
            print(f"   {pattern}: {count} 个")

        print(f"\n✅ Issue 打标签完成！")
        print(f"📝 结果已保存 -> {NODE2_3_LABEL_FILE}")

        return {
            "success": True,
            "total_issues": len(labeled_issues),
            "label_file": NODE2_3_LABEL_FILE,
            "pattern_counts": pattern_counts
        }

    except Exception as e:
        print(f"\n❌ Issue 打标签失败: {e}")
        import traceback
        traceback.print_exc()
        return {"success": False, "error": str(e)}


COMMON_WORDS = {"is", "of", "as", "in", "on", "for", "and", "the", "to", "with", "from", "by", "at", "or", "an", "be", "are", "was", "were", "been", "being", "have", "has", "had", "do", "does", "did", "will", "would", "could", "should", "may", "might", "must", "shall", "can", "need", "dare", "ought", "used", "to", "too", "also", "just", "only", "even", "ever", "never", "always", "often", "sometimes", "usually", "rarely", "seldom", "hardly", "scarcely", "barely", "merely", "simply", "mainly", "mostly", "largely", "partly", "wholly", "completely", "entirely", "totally", "fully", "absolutely", "quite", "rather", "somewhat", "very", "too", "enough", "extremely", "particularly", "especially", "generally", "particularly", "specifically", "actually", "really", "definitely", "certainly", "surely", "probably", "possibly", "likely", "unlikely", "maybe", "perhaps", "presumably", "supposedly", "allegedly", "reportedly", "apparently", "seemingly", "obviously", "clearly", "evidently", "undoubtedly", "undeniably", "indisputably", "irrefutably", "arguably", "controversially", "debatably", "potentially", "theoretically", "practically", "effectively", "essentially", "fundamentally", "basically", "basically", "roughly", "approximately", "about", "around", "nearly", "almost", "close to", "just over", "just under"}


def extract_file_paths_from_issue(issue_body: str) -> List[str]:
    """
    从 issue 描述中提取可能的文件路径
    
    Args:
        issue_body: issue 的描述内容
        
    Returns:
        文件路径列表
    """
    file_paths = []
    
    if not issue_body:
        return file_paths
    
    patterns = [
        r'([a-zA-Z0-9_/.-]+\.java)',
        r'`([a-zA-Z0-9_/.-]+\.java)`',
        r'File:\s*([a-zA-Z0-9_/.-]+\.java)',
        r'Path:\s*([a-zA-Z0-9_/.-]+\.java)',
        r'See:\s*([a-zA-Z0-9_/.-]+\.java)',
        r'Changed:\s*([a-zA-Z0-9_/.-]+\.java)',
        r'Fixed:\s*([a-zA-Z0-9_/.-]+\.java)',
        r'Modified:\s*([a-zA-Z0-9_/.-]+\.java)',
        r'file:\s*([a-zA-Z0-9_/.-]+\.java)',
        r'path:\s*([a-zA-Z0-9_/.-]+\.java)',
    ]
    
    for pattern in patterns:
        matches = re.findall(pattern, issue_body)
        for match in matches:
            cleaned = match.strip()
            if cleaned and cleaned not in file_paths and '...' not in cleaned:
                base_name = os.path.basename(cleaned).replace(".java", "")
                if len(base_name) >= 3 and base_name.lower() not in COMMON_WORDS:
                    file_paths.append(cleaned)
    
    class_patterns = [
        r'class\s+(\w+)',
        r'(\w+)\s*extends\s+',
        r'(\w+)\s*implements\s+',
    ]
    
    for pattern in class_patterns:
        matches = re.findall(pattern, issue_body)
        for match in matches:
            if len(match) >= 3 and match[0].isupper() and match.lower() not in COMMON_WORDS:
                file_path = match + ".java"
                if file_path not in file_paths:
                    file_paths.append(file_path)
    
    return file_paths


def extract_class_names_from_title(title: str) -> List[str]:
    """
    从标题中提取可能的类名
    
    Args:
        title: issue 标题
        
    Returns:
        类名列表
    """
    class_names = []
    
    if not title:
        return class_names
    
    words = re.split(r'[\s\-\_]+', title)
    for word in words:
        cleaned = re.sub(r'[^a-zA-Z]', '', word)
        if (len(cleaned) >= 4 and 
            cleaned[0].isupper() and 
            cleaned[1:].islower() and 
            cleaned.lower() not in COMMON_WORDS):
            class_names.append(cleaned)
    
    patterns = [
        r'([A-Z][a-zA-Z0-9]+)\.java',
        r'([A-Z][a-zA-Z0-9]+)\.',
    ]
    
    for pattern in patterns:
        matches = re.findall(pattern, title)
        for match in matches:
            if len(match) >= 4 and match.lower() not in COMMON_WORDS:
                class_names.append(match)
    
    return list(set(class_names))


def get_pr_changed_files(repository: str, pr_number: int) -> List[str]:
    """
    获取 PR 变更的文件列表
    
    Args:
        repository: GitHub 仓库名
        pr_number: PR 编号
        
    Returns:
        变更文件路径列表
    """
    import requests
    import time
    
    github_token = os.environ.get("GITHUB_TOKEN", "")
    
    api_url = f"https://api.github.com/repos/{repository}/pulls/{pr_number}/files"
    headers = {}
    if github_token:
        headers["Authorization"] = f"token {github_token}"
    
    try:
        response = requests.get(api_url, headers=headers, timeout=15)
        if response.status_code == 200:
            files = response.json()
            java_files = [f["filename"] for f in files if f["filename"].endswith(".java")]
            return java_files
        elif response.status_code == 403:
            print("    ⚠️ GitHub API 速率限制，等待重试...")
            time.sleep(5)
            response = requests.get(api_url, headers=headers, timeout=15)
            if response.status_code == 200:
                files = response.json()
                java_files = [f["filename"] for f in files if f["filename"].endswith(".java")]
                return java_files
        else:
            print(f"    ⚠️ 获取 PR 文件失败 (状态码: {response.status_code})")
    except Exception as e:
        print(f"    ⚠️ 获取 PR 文件异常: {str(e)[:50]}")
    
    return []


def llm_extract_files_from_issue(issue_body: str) -> List[Dict[str, Any]]:
    """
    使用 LLM 从 issue 描述中提取可能涉及的文件名
    
    Args:
        issue_body: issue 的描述内容
        
    Returns:
        文件列表，包含 filename, confidence, reason
    """
    base_prompt = _load_prompt("node2_3_extract_files_prompt.txt")
    if not base_prompt:
        print("    ⚠️ 未找到 extract_files prompt，跳过 LLM 提取")
        return []
    
    prompt = base_prompt.replace("{issue_body}", issue_body[:3000])
    
    llm_client = _get_llm_client()
    model = _llm_cfg.get("model", "deepseek-v4-pro")
    
    try:
        response = llm_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "你是一位代码安全分析专家，只输出JSON格式结果，不要解释。"},
                {"role": "user", "content": prompt}
            ],
            temperature=0.3,
            max_tokens=4000
        )
        
        raw_content = response.choices[0].message.content.strip()
        content = raw_content.replace("```json", "").replace("```", "").strip()
        
        try:
            extracted_files = json.loads(content)
            return extracted_files
        except json.JSONDecodeError:
            print(f"    ⚠️ LLM 返回的 JSON 解析失败: {content[:200]}...")
            return []
            
    except Exception as e:
        print(f"    ⚠️ LLM 提取文件名失败: {str(e)[:50]}")
        return []


def search_github_repo_for_file(repository: str, class_name: str) -> str:
    """
    在 GitHub 仓库中搜索文件
    
    Args:
        repository: GitHub 仓库名
        class_name: 类名或文件名
        
    Returns:
        完整的文件路径，如果搜索失败返回空字符串
    """
    import requests
    
    github_token = os.environ.get("GITHUB_TOKEN", "")
    
    search_url = f"https://api.github.com/search/code"
    params = {
        "q": f"repo:{repository} filename:{class_name}.java",
        "per_page": 1
    }
    
    headers = {}
    if github_token:
        headers["Authorization"] = f"token {github_token}"
    
    try:
        response = requests.get(search_url, params=params, headers=headers, timeout=15)
        if response.status_code == 200:
            data = response.json()
            if data.get("items"):
                return data["items"][0]["path"]
        else:
            print(f"    ⚠️ GitHub搜索失败 (状态码: {response.status_code})")
    except Exception as e:
        print(f"    ⚠️ GitHub搜索异常: {str(e)[:50]}")
    
    return ""


def download_source_code(repository: str, file_path: str) -> str:
    """
    下载源代码文件
    
    Args:
        repository: GitHub 仓库名 (如 "StarRocks/starrocks")
        file_path: 文件路径
        
    Returns:
        本地保存路径，如果下载失败返回空字符串
    """
    import requests
    
    github_token = os.environ.get("GITHUB_TOKEN", "")
    
    api_url = f"https://api.github.com/repos/{repository}/contents/{file_path}"
    headers = {"Accept": "application/vnd.github.v3.raw"}
    if github_token:
        headers["Authorization"] = f"token {github_token}"
    
    try:
        response = requests.get(api_url, headers=headers, timeout=15)
        if response.status_code == 200:
            repo_dir = os.path.join(SOURCE_CODE_DIR, repository.replace("/", "_"))
            os.makedirs(repo_dir, exist_ok=True)
            
            local_path = os.path.join(repo_dir, file_path.replace("/", "_"))
            with open(local_path, "w", encoding="utf-8") as f:
                f.write(response.text)
            
            return local_path
        else:
            print(f"    ⚠️ 下载失败 (状态码: {response.status_code}): {repository}/{file_path}")
            return ""
    except Exception as e:
        print(f"    ⚠️ 下载异常: {repository}/{file_path} - {str(e)[:50]}")
        return ""


def build_verification_dataset(language: str) -> Dict[str, Any]:
    """
    构建验证数据集
    
    输入: node_1_labeled_results.json
    处理: 
      1. 下载每个 issue 对应的源代码
      2. 提取与漏洞相关的代码片段
    输出: verification_dataset.json
    """
    print(f"\n{'='*60}")
    print(f"🚀 节点 2_3 (Step 1): 构建验证数据集")
    print(f"{'='*60}")

    try:
        if not os.path.exists(NODE2_3_LABEL_FILE):
            print(f"❌ 未找到标签文件: {NODE2_3_LABEL_FILE}")
            return {"success": False, "error": f"标签文件不存在: {NODE2_3_LABEL_FILE}"}

        with open(NODE2_3_LABEL_FILE, "r", encoding="utf-8") as f:
            labeled_issues = json.load(f)

        print(f"📋 加载到 {len(labeled_issues)} 个带标签的 issue")

        os.makedirs(SOURCE_CODE_DIR, exist_ok=True)

        verification_dataset = []
        downloaded_count = 0
        skipped_count = 0

        for issue in labeled_issues:
            url = issue.get("url", "")
            repository = issue.get("repository", "")
            title = issue.get("title", "")
            body = issue.get("body", "")
            labeled_pattern = issue.get("labeled_pattern", "UNKNOWN")

            if labeled_pattern == "UNKNOWN":
                skipped_count += 1
                print(f"\n⏭️ 跳过 UNKNOWN 标签的 issue: {title}")
                continue

            print(f"\n📦 处理 issue: {title}")
            print(f"   仓库: {repository}")
            print(f"   标签: {labeled_pattern}")

            file_paths = extract_file_paths_from_issue(body)
            
            if not file_paths and body:
                print("   🤖 使用 LLM 分析 issue 描述，提取文件名...")
                llm_files = llm_extract_files_from_issue(body)
                if llm_files:
                    for file_info in llm_files:
                        filename = file_info.get("filename", "")
                        confidence = file_info.get("confidence", 0)
                        if filename.endswith(".java") and confidence >= 0.5:
                            file_paths.append(filename)
                    print(f"   📋 LLM 提取文件: {', '.join([f.get('filename', '') for f in llm_files[:3]])}")
                else:
                    print("   ⚠️ LLM 未提取到文件")
            
            if not file_paths:
                print("   ⚠️ 未从描述中提取到文件路径")
                
                class_names = extract_class_names_from_title(title)
                if class_names:
                    for class_name in class_names[:3]:
                        file_paths.append(class_name + ".java")
                    print(f"   📋 从标题提取类名: {', '.join(class_names[:3])}")
                else:
                    print("   ⚠️ 标题中未找到有效类名")
            
            if not file_paths:
                pr_match = re.search(r'/pull/(\d+)', url)
                if pr_match:
                    pr_number = int(pr_match.group(1))
                    print(f"   🔍 尝试获取 PR #{pr_number} 的变更文件")
                    pr_files = get_pr_changed_files(repository, pr_number)
                    if pr_files:
                        file_paths = pr_files[:5]
                        print(f"   📋 PR 变更文件: {', '.join(file_paths[:3])}")

            source_files = []
            for file_path in file_paths[:5]:
                base_name = os.path.basename(file_path).replace(".java", "")
                
                if len(base_name) < 3 or base_name.lower() in COMMON_WORDS:
                    print(f"   ⏭️ 跳过无效文件名: {file_path}")
                    continue
                
                print(f"   📥 尝试下载: {file_path}")
                local_path = download_source_code(repository, file_path)
                
                if local_path:
                    print(f"   ✅ 下载成功: {local_path}")
                    downloaded_count += 1
                    source_files.append({
                        "original_path": file_path,
                        "local_path": local_path,
                        "downloaded": True
                    })
                else:
                    print(f"   🔍 尝试在 GitHub 搜索: {base_name}")
                    found_path = search_github_repo_for_file(repository, base_name)
                    
                    if found_path:
                        print(f"   📥 通过搜索找到: {found_path}")
                        local_path = download_source_code(repository, found_path)
                        if local_path:
                            print(f"   ✅ 下载成功: {local_path}")
                            downloaded_count += 1
                            source_files.append({
                                "original_path": file_path,
                                "local_path": local_path,
                                "downloaded": True,
                                "searched_path": found_path
                            })
                        else:
                            print(f"   ❌ 下载失败: {found_path}")
                            source_files.append({
                                "original_path": file_path,
                                "local_path": "",
                                "downloaded": False
                            })
                    else:
                        print(f"   ❌ 未找到文件: {file_path}")
                        source_files.append({
                            "original_path": file_path,
                            "local_path": "",
                            "downloaded": False
                        })

            dataset_item = {
                "issue_url": url,
                "repository": repository,
                "title": title,
                "labeled_pattern": labeled_pattern,
                "source_files": source_files,
                "total_files_found": len(file_paths),
                "files_downloaded": len([sf for sf in source_files if sf["downloaded"]])
            }

            verification_dataset.append(dataset_item)

        with open(VERIFICATION_DATASET_FILE, "w", encoding="utf-8") as f:
            json.dump(verification_dataset, f, ensure_ascii=False, indent=2)

        print(f"\n📊 下载统计:")
        print(f"   总 issue 数: {len(labeled_issues)}")
        print(f"   UNKNOWN 跳过: {skipped_count}")
        print(f"   下载成功文件数: {downloaded_count}")

        print(f"\n✅ 验证数据集构建完成！")
        print(f"📝 数据集已保存 -> {VERIFICATION_DATASET_FILE}")
        print(f"📂 源代码已保存到 -> {SOURCE_CODE_DIR}")

        return {
            "success": True,
            "total_issues": len(labeled_issues),
            "downloaded_files": downloaded_count,
            "dataset_file": VERIFICATION_DATASET_FILE,
            "source_code_dir": SOURCE_CODE_DIR
        }

    except Exception as e:
        print(f"\n❌ 构建验证数据集失败: {e}")
        import traceback
        traceback.print_exc()
        return {"success": False, "error": str(e)}


# Language to file extension mapping
LANG_EXT_MAP = {
    "Java": ".java",
    "Python": ".py",
    "JavaScript": ".js",
    "TypeScript": ".ts",
    "C": ".c",
    "C++": ".cpp",
    "Go": ".go",
    "Rust": ".rs",
    "Ruby": ".rb",
    "PHP": ".php",
    "Swift": ".swift",
    "Kotlin": ".kt",
}


def _get_file_extension(language: str) -> str:
    """根据语言获取文件扩展名"""
    return LANG_EXT_MAP.get(language, f".{language.lower()}")


def _extract_keywords_from_rules(rules: List[Dict]) -> List[str]:
    """
    从漏洞规则中动态提取关键词，用于代码提取和测试文件选择。
    
    Args:
        rules: 漏洞规则列表
        
    Returns:
        关键词列表
    """
    keywords = set()
    
    for rule in rules:
        # 从 target_frameworks_or_classes 提取类名
        for cls in rule.get("target_frameworks_or_classes", []):
            # 取简单类名（去掉包路径）
            simple_name = cls.split(".")[-1] if "." in cls else cls
            keywords.add(simple_name)
            keywords.add(cls)
        
        # 从 vulnerable_methods 提取方法名
        for method in rule.get("vulnerable_methods", []):
            keywords.add(method)
        
        # 从 sink_functions 提取函数名
        for func in rule.get("sink_functions", []):
            keywords.add(func)
    
    # 过滤掉太短的关键词
    return [k for k in keywords if len(k) >= 2]


def _extract_target_classes_and_methods(rules: List[Dict]) -> Tuple[List[str], List[str]]:
    """
    从规则中提取目标类名和方法名列表，用于 tree-sitter 分析。
    
    Args:
        rules: 漏洞规则列表
        
    Returns:
        (target_classes, target_methods) 元组
    """
    target_classes = set()
    target_methods = set()
    
    for rule in rules:
        for cls in rule.get("target_frameworks_or_classes", []):
            target_classes.add(cls.split(".")[-1] if "." in cls else cls)
            target_classes.add(cls)
        
        for method in rule.get("vulnerable_methods", []):
            target_methods.add(method)
        
        for func in rule.get("sink_functions", []):
            target_methods.add(func)
    
    return list(target_classes), list(target_methods)


def _find_test_file(source_code_dir: str, keywords: List[str] = None, language: str = None) -> str:
    """
    从 source_code 目录中找一个较小的源代码测试文件，用于运行时验证。
    如果提供了 keywords，优先选择包含关键词的文件。
    
    Args:
        source_code_dir: 源码目录
        keywords: 用于优先选择的关键词列表（从规则动态提取）
        language: 编程语言，用于确定文件扩展名
        
    Returns:
        测试文件路径，或 None
    """
    if not os.path.exists(source_code_dir):
        return None

    ext = _get_file_extension(language) if language else ".java"

    code_files = []
    for root, dirs, files in os.walk(source_code_dir):
        for f in files:
            if f.endswith(ext):
                code_files.append(os.path.join(root, f))

    if not code_files:
        return None

    # 按文件大小排序，选最小的
    code_files.sort(key=lambda p: os.path.getsize(p))

    # 如果有关键词，优先选包含关键词的文件
    if keywords:
        for f in code_files[:10]:
            try:
                with open(f, "r", encoding="utf-8") as fh:
                    content = fh.read(2000)
                    for kw in keywords:
                        if kw in content:
                            return f
            except Exception:
                continue

    # 返回最小的文件
    return code_files[0]


def run_detector_on_verification_data(detector_path: str, source_code_dir: str, language: str = "Java") -> List[Dict]:
    """
    用检测脚本扫描验证数据集中的源代码文件
    
    Args:
        detector_path: 检测脚本路径
        source_code_dir: 源代码目录
        language: 编程语言（用于确定文件扩展名）
        
    Returns:
        检测结果列表
    """
    import subprocess
    
    results = []
    
    if not os.path.exists(detector_path):
        print(f"❌ 检测脚本不存在: {detector_path}")
        return results
    
    if not os.path.exists(source_code_dir):
        print(f"❌ 源代码目录不存在: {source_code_dir}")
        return results
    
    ext = get_extension(language)
    code_files = []
    for root, dirs, files in os.walk(source_code_dir):
        for file in files:
            if file.endswith(ext):
                code_files.append(os.path.join(root, file))
    
    print(f"📋 找到 {len(code_files)} 个 {language} 文件")
    
    for code_file in code_files:
        print(f"   🔍 扫描: {os.path.basename(code_file)}")
        try:
            result = subprocess.run(
                ["python", detector_path, code_file],
                capture_output=True,
                text=True,
                timeout=60
            )
            
            if result.stdout:
                try:
                    json_start = result.stdout.find('[')
                    json_end = result.stdout.rfind(']') + 1
                    if json_start != -1 and json_end != 0:
                        file_results = json.loads(result.stdout[json_start:json_end])
                        for r in file_results:
                            r["file_path"] = java_file
                            results.append(r)
                except json.JSONDecodeError:
                    print(f"   ⚠️ 无法解析检测结果: {result.stdout[:200]}...")
            else:
                print(f"   ⚠️ 无检测结果")
                
        except subprocess.TimeoutExpired:
            print(f"   ⚠️ 检测超时")
        except Exception as e:
            print(f"   ❌ 检测异常: {str(e)[:50]}")
    
    print(f"📊 扫描完成，共找到 {len(results)} 个潜在漏洞")
    return results


def compare_and_evaluate(
    detection_results: List[Dict], 
    verification_dataset: List[Dict],
    rules: List[Dict]
) -> Dict:
    """
    对比检测结果与 ground truth
    
    Args:
        detection_results: 检测脚本的结果
        verification_dataset: 验证数据集（带 labeled_pattern）
        rules: 漏洞规则列表
        
    Returns:
        评估报告
    """
    pattern_names = [rule.get("misuse_pattern_name") for rule in rules]
    
    file_to_issues = {}
    issue_detection_map = {}
    
    for issue in verification_dataset:
        issue_url = issue.get("issue_url", "")
        labeled_pattern = issue.get("labeled_pattern", "")
        source_files = issue.get("source_files", [])
        
        detected_patterns = set()
        detected_files = []
        
        for source_file in source_files:
            local_path = source_file.get("local_path", "")
            if local_path:
                if local_path not in file_to_issues:
                    file_to_issues[local_path] = []
                file_to_issues[local_path].append(issue_url)
                
                for result in detection_results:
                    if result.get("file_path") == local_path:
                        detected_patterns.add(result.get("pattern_name", ""))
                        detected_files.append(local_path)
        
        issue_detection_map[issue_url] = {
            "labeled_pattern": labeled_pattern,
            "detected_patterns": list(detected_patterns),
            "detected_files": detected_files,
            "source_files": source_files,
            "title": issue.get("title", ""),
            "has_detection": len(detected_patterns) > 0
        }
    
    total_issues = len(verification_dataset)
    correctly_detected = 0
    partially_detected = 0
    missed_count = 0
    
    by_pattern = {}
    for pattern in pattern_names:
        by_pattern[pattern] = {
            "total": 0,
            "correctly_detected": 0,
            "partially_detected": 0,
            "missed": 0,
            "missed_examples": []
        }
    
    for issue_url, data in issue_detection_map.items():
        labeled = data["labeled_pattern"]
        detected = data["detected_patterns"]
        
        if labeled != "UNKNOWN":
            by_pattern[labeled]["total"] += 1
            
            if labeled in detected:
                correctly_detected += 1
                by_pattern[labeled]["correctly_detected"] += 1
            elif len(detected) > 0:
                partially_detected += 1
                by_pattern[labeled]["partially_detected"] += 1
                by_pattern[labeled]["missed_examples"].append({
                    "issue_url": issue_url,
                    "title": data["title"],
                    "detected_patterns": detected,
                    "labeled_pattern": labeled,
                    "reason": f"检测到其他模式: {', '.join(detected)}"
                })
            else:
                missed_count += 1
                by_pattern[labeled]["missed"] += 1
                by_pattern[labeled]["missed_examples"].append({
                    "issue_url": issue_url,
                    "title": data["title"],
                    "detected_patterns": detected,
                    "labeled_pattern": labeled,
                    "reason": "未检测到任何漏洞"
                })
    
    any_detection_count = correctly_detected + partially_detected
    correct_coverage_rate = correctly_detected / total_issues if total_issues > 0 else 0
    any_coverage_rate = any_detection_count / total_issues if total_issues > 0 else 0
    
    report = {
        "summary": {
            "total_issues": total_issues,
            "correctly_detected": correctly_detected,
            "partially_detected": partially_detected,
            "missed": missed_count,
            "any_detection_count": any_detection_count,
            "correct_coverage_rate": round(correct_coverage_rate, 4),
            "any_coverage_rate": round(any_coverage_rate, 4),
            "target_coverage": 0.80
        },
        "by_pattern": by_pattern,
        "issue_results": issue_detection_map,
        "all_detection_results": detection_results,
        "file_to_issues": file_to_issues
    }
    
    return report


def _print_react_dashboard(
    iteration: int,
    max_iterations: int,
    current_coverage: float,
    current_any_coverage: float,
    target_coverage: float,
    summary: Dict[str, Any],
    best_coverage: float,
    best_any_coverage: float,
    rollback_count: int,
    iteration_history: List[Dict[str, Any]] = None,
) -> None:
    """
    打印 ReAct 循环进度仪表盘
    
    Args:
        iteration: 当前迭代次数
        max_iterations: 最大迭代次数
        current_coverage: 当前正确覆盖率
        current_any_coverage: 当前任何检测覆盖率
        target_coverage: 目标覆盖率
        summary: 验证报告摘要
        best_coverage: 历史最佳正确覆盖率
        best_any_coverage: 历史最佳任何检测覆盖率
        rollback_count: 回退次数
        iteration_history: 历史迭代记录
    """
    progress_pct = (iteration / max_iterations) * 100
    filled = int(progress_pct / 5)
    bar = "█" * filled + "░" * (20 - filled)
    
    cov_filled = int(current_coverage * 20)
    cov_bar = "█" * cov_filled + "░" * (20 - cov_filled)
    
    any_cov_filled = int(current_any_coverage * 20)
    any_cov_bar = "█" * any_cov_filled + "░" * (20 - any_cov_filled)
    
    target_filled = int(target_coverage * 20)
    target_bar = "▓" * target_filled + "░" * (20 - target_filled)
    
    print(f"\n{'╔' + '═' * 58 + '╗'}")
    print(f"║{' ReAct 进度仪表盘':^56}║")
    print(f"╠{'═' * 58 + '╣'}")
    
    # 迭代进度
    print(f"║ 迭代进度: {bar} {iteration}/{max_iterations} ({progress_pct:.0f}%){'':>8}║")
    
    # 覆盖率进度
    print(f"║{'':56}║")
    print(f"║ 正确覆盖率: {cov_bar} {current_coverage*100:5.1f}%{'':>10}║")
    print(f"║ 任何覆盖率: {any_cov_bar} {current_any_coverage*100:5.1f}%{'':>10}║")
    print(f"║ 目标覆盖率: {target_bar} {target_coverage*100:5.1f}%{'':>10}║")
    
    # 关键指标
    print(f"║{'':56}║")
    print(f"║ 总 Issue: {summary.get('total_issues', 0):>4}  │ 正确: {summary.get('correctly_detected', 0):>3}  │ 部分: {summary.get('partially_detected', 0):>3}  │ 遗漏: {summary.get('missed', 0):>3}  ║")
    
    # 历史最佳
    best_indicator = " ★" if current_any_coverage >= best_any_coverage and iteration > 0 else "  "
    print(f"║{'':56}║")
    print(f"║ 历史最佳: 正确 {best_coverage*100:.1f}% │ 任何 {best_any_coverage*100:.1f}%{best_indicator}{'':>12}║")
    print(f"║ 回退次数: {rollback_count}{'':42}║")
    
    # 迭代历史
    if iteration_history:
        print(f"║{'':56}║")
        print(f"║ 迭代历史:{'':44}║")
        for h in iteration_history[-3:]:
            idx = h.get("iteration", "?")
            rep = h.get("report", {})
            if rep and "summary" in rep:
                s = rep["summary"]
                marker = " ← 当前" if idx == iteration else ""
                marker2 = " ★最佳" if h.get("is_best") else ""
                print(f"║   #{idx}: 正确 {s.get('correct_coverage_rate', 0)*100:5.1f}% │ 任何 {s.get('any_coverage_rate', 0)*100:5.1f}%{marker}{marker2}{'':>8}║")
    
    print(f"╚{'═' * 58 + '╝'}")


def run_node2_3(language: str, max_iterations: int = 3) -> Dict[str, Any]:
    """
    Node 2_3: ReAct 循环验证优化检测脚本
    
    Args:
        language: 编程语言
        max_iterations: 最大迭代次数
    
    Returns:
        优化后的检测结果和验证报告
    """
    print(f"\n{'='*60}")
    print(f"🚀 节点 2_3: ReAct 循环验证优化")
    print(f"{'='*60}")

    try:
        if not os.path.exists(VERIFICATION_DATASET_FILE):
            print(f"❌ 未找到验证数据集: {VERIFICATION_DATASET_FILE}")
            return {"success": False, "error": f"验证数据集不存在"}

        if not os.path.exists(NODE2_1_DETECTOR_FILE):
            print(f"❌ 未找到检测脚本: {NODE2_1_DETECTOR_FILE}")
            return {"success": False, "error": f"检测脚本不存在"}

        with open(VERIFICATION_DATASET_FILE, "r", encoding="utf-8") as f:
            verification_dataset = json.load(f)

        with open(NODE_2_OUTPUT_JSON, "r", encoding="utf-8") as f:
            rules = json.load(f)

        print(f"📋 加载到 {len(verification_dataset)} 个验证数据项")
        print(f"📋 加载到 {len(rules)} 个漏洞规则")

        # 从规则动态提取关键词，用于测试文件选择和代码提取
        rule_keywords = _extract_keywords_from_rules(rules)
        target_classes, target_methods = _extract_target_classes_and_methods(rules)

        detector_file = NODE2_1_DETECTOR_FILE
        node23_cfg = get_node_config("node_2_3")
        target_coverage = node23_cfg.get("target_coverage", 0.80)
        regression_threshold = get_regression_threshold()
        runtime_validation_timeout = get_runtime_validation_timeout()
        final_report = None
        iteration_reports = []

        # 回归保护：跟踪最佳版本
        best_coverage = -1.0
        best_any_coverage = -1.0
        best_detector_file = detector_file
        best_report = None
        rollback_count = 0

        for iteration in range(max_iterations):
            print(f"\n{'='*60}")
            print(f"🔄 ReAct 迭代 {iteration + 1}/{max_iterations}")
            print(f"{'='*60}")

            with open(detector_file, "r", encoding="utf-8") as f:
                detector_code = f.read()

            detection_results = run_detector_on_verification_data(
                detector_file,
                SOURCE_CODE_DIR,
                language=language
            )

            evaluation_report = compare_and_evaluate(
                detection_results,
                verification_dataset,
                rules
            )

            summary = evaluation_report["summary"]
            current_coverage = summary["correct_coverage_rate"]
            current_any_coverage = summary["any_coverage_rate"]

            # 回归保护：检查是否退步
            if iteration > 0 and current_any_coverage < best_any_coverage - regression_threshold:
                rollback_count += 1
                print(f"\n⚠️ 回归警告！检测效果退步：")
                print(f"   当前任何检测覆盖率: {current_any_coverage*100:.2f}%")
                print(f"   历史最佳覆盖率: {best_any_coverage*100:.2f}%")
                print(f"   回退到最佳版本: {best_detector_file}")
                print(f"   已发生 {rollback_count} 次回退")
                # 回退：恢复到最佳版本
                if best_detector_file != detector_file:
                    # 将最佳版本的代码写回当前 detector_file
                    with open(best_detector_file, "r", encoding="utf-8") as f:
                        best_code = f.read()
                    with open(detector_file, "w", encoding="utf-8") as f:
                        f.write(best_code)
                # 重新运行检测以获取回退后的结果
                detection_results = run_detector_on_verification_data(
                    detector_file,
                    SOURCE_CODE_DIR,
                    language=language
                )
                evaluation_report = compare_and_evaluate(
                    detection_results,
                    verification_dataset,
                    rules
                )
                summary = evaluation_report["summary"]
                current_coverage = summary["correct_coverage_rate"]
                current_any_coverage = summary["any_coverage_rate"]

            # 更新最佳版本
            if current_any_coverage > best_any_coverage:
                best_coverage = current_coverage
                best_any_coverage = current_any_coverage
                best_detector_file = detector_file
                best_report = evaluation_report

            iteration_reports.append({
                "iteration": iteration + 1,
                "report": evaluation_report,
                "is_best": detector_file == best_detector_file,
                "rollback_triggered": rollback_count
            })

            # 打印 ReAct 进度仪表盘
            if is_dashboard_enabled():
                _print_react_dashboard(
                    iteration=iteration + 1,
                    max_iterations=max_iterations,
                    current_coverage=current_coverage,
                    current_any_coverage=current_any_coverage,
                    target_coverage=target_coverage,
                    summary=summary,
                    best_coverage=best_coverage,
                    best_any_coverage=best_any_coverage,
                    rollback_count=rollback_count,
                    iteration_history=iteration_reports,
                )
            else:
                # 无仪表盘时的降级显示
                print(f"\n📊 迭代 {iteration + 1} 验证报告:")
                print(f"   总 issue 数: {summary['total_issues']}")
                print(f"   正确检测: {summary['correctly_detected']}")
                print(f"   部分检测(分类错误): {summary['partially_detected']}")
                print(f"   完全遗漏: {summary['missed']}")
                print(f"   正确覆盖率: {current_coverage*100:.2f}%")
                print(f"   任何检测覆盖率: {current_any_coverage*100:.2f}%")
                if rollback_count > 0:
                    print(f"   ⚠️ 回退次数: {rollback_count}")
                if detector_file == best_detector_file and iteration > 0:
                    print(f"   ✅ 已恢复到历史最佳版本")
                print(f"   目标覆盖率: {target_coverage*100:.2f}%")

            if current_coverage >= target_coverage:
                print(f"\n🎉 达到目标覆盖率 {target_coverage*100:.2f}%，停止迭代")
                final_report = evaluation_report
                break

            if iteration == max_iterations - 1:
                print(f"\n⏹️ 已达到最大迭代次数，停止优化")
                final_report = best_report if best_report else evaluation_report
                # 确保最终使用的是最佳版本
                detector_file = best_detector_file
                break

            print("\n🔍 开始分析失败案例...")
            analysis_result = analyze_failures(evaluation_report, rules, detector_code, language=language)

            if not analysis_result.get("success", True) and "analysis" not in analysis_result:
                print("❌ 分析失败，停止优化")
                final_report = best_report if best_report else evaluation_report
                detector_file = best_detector_file
                break

            print("\n🔧 开始优化检测脚本...")
            failed_cases_with_code = analysis_result.get("failed_cases_with_code", [])
            optimized_code = optimize_detector(analysis_result, detector_code, rules, failed_cases_with_code)

            if optimized_code == detector_code:
                print("⚠️ 检测脚本未发生变化，停止优化")
                final_report = best_report if best_report else evaluation_report
                detector_file = best_detector_file
                break

            import py_compile
            import tempfile
            
            new_detector_file = f"{NODE2_1_DETECTOR_FILE}.optimized_{iteration + 1}.py"
            
            with open(new_detector_file, "w", encoding="utf-8") as f:
                f.write(optimized_code)
            
            try:
                py_compile.compile(new_detector_file, doraise=True)
                print("✅ 优化后的脚本语法检查通过")
            except py_compile.PyCompileError as e:
                print(f"❌ 优化后的脚本语法错误: {e}")
                print("   保留上一版本，继续迭代")
                os.remove(new_detector_file)
                continue

            # 运行时验证：在一个小的测试文件上真实执行，防止 AttributeError/TypeError 等运行时错误
            print("🔍 运行时验证：在测试文件上执行...")
            runtime_ok = False
            try:
                test_file = _find_test_file(SOURCE_CODE_DIR, keywords=rule_keywords, language=language)
                if test_file:
                    result = subprocess.run(
                        ["python", new_detector_file, test_file],
                        capture_output=True,
                        text=True,
                        timeout=runtime_validation_timeout
                    )
                    if result.returncode != 0:
                        print(f"❌ 运行时错误 (退出码 {result.returncode}):")
                        error_output = result.stderr or result.stdout or ""
                        # 只打印前几行关键错误信息
                        error_lines = error_output.strip().split('\n')
                        for el in error_lines[:10]:
                            print(f"   {el}")
                        print("   保留上一版本，继续迭代")
                        os.remove(new_detector_file)
                        continue
                    else:
                        print(f"✅ 运行时验证通过 (在 {os.path.basename(test_file)} 上执行成功)")
                        runtime_ok = True
                else:
                    print("⚠️ 未找到测试文件，跳过运行时验证")
                    runtime_ok = True  # 无测试文件时跳过验证
            except subprocess.TimeoutExpired:
                print(f"❌ 运行时验证超时 ({runtime_validation_timeout}s)")
                os.remove(new_detector_file)
                continue
            except Exception as e:
                print(f"❌ 运行时验证异常: {str(e)[:100]}")
                os.remove(new_detector_file)
                continue

            detector_file = new_detector_file
            print(f"✅ 优化后的检测脚本已保存 -> {detector_file}")

        # 最终回归保护：确保使用最佳版本
        if best_detector_file != detector_file:
            print(f"\n🔄 最终回归保护：恢复到历史最佳版本 -> {best_detector_file}")
            detector_file = best_detector_file
            if final_report and final_report != best_report:
                final_report = best_report

        # 打印最终仪表盘
        if is_dashboard_enabled() and final_report:
            _print_react_dashboard(
                iteration=len(iteration_reports),
                max_iterations=max_iterations,
                current_coverage=final_report["summary"]["correct_coverage_rate"],
                current_any_coverage=final_report["summary"]["any_coverage_rate"],
                target_coverage=target_coverage,
                summary=final_report["summary"],
                best_coverage=best_coverage,
                best_any_coverage=best_any_coverage,
                rollback_count=rollback_count,
                iteration_history=iteration_reports,
            )

        with open(NODE2_3_VERIFICATION_REPORT_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "final_report": final_report,
                "iteration_reports": iteration_reports,
                "optimized_detector_file": detector_file,
                "best_detector_file": best_detector_file,
                "best_any_coverage": best_any_coverage,
                "rollback_count": rollback_count
            }, f, ensure_ascii=False, indent=2)

        print(f"\n📊 最终验证报告:")
        if final_report:
            summary = final_report["summary"]
            print(f"   总 issue 数: {summary['total_issues']}")
            print(f"   正确检测: {summary['correctly_detected']}")
            print(f"   部分检测(分类错误): {summary['partially_detected']}")
            print(f"   完全遗漏: {summary['missed']}")
            print(f"   正确覆盖率: {summary['correct_coverage_rate']*100:.2f}%")
            print(f"   任何检测覆盖率: {summary['any_coverage_rate']*100:.2f}%")

            print(f"\n📊 按漏洞模式统计:")
            for pattern, stats in final_report["by_pattern"].items():
                if stats["total"] > 0:
                    correct_rate = stats["correctly_detected"] / stats["total"] if stats["total"] > 0 else 0
                    any_rate = (stats["correctly_detected"] + stats["partially_detected"]) / stats["total"] if stats["total"] > 0 else 0
                    print(f"   {pattern}:")
                    print(f"      总数: {stats['total']}")
                    print(f"      正确检测: {stats['correctly_detected']}")
                    print(f"      部分检测: {stats['partially_detected']}")
                    print(f"      遗漏: {stats['missed']}")
                    print(f"      正确覆盖率: {correct_rate*100:.2f}%")
                    print(f"      任何检测覆盖率: {any_rate*100:.2f}%")

        print(f"\n✅ 节点 2_3 完成！")
        print(f"📝 验证报告已保存 -> {NODE2_3_VERIFICATION_REPORT_FILE}")

        return {
            "success": True,
            "correct_coverage_rate": summary["correct_coverage_rate"] if final_report else 0,
            "any_coverage_rate": summary["any_coverage_rate"] if final_report else 0,
            "verification_report": NODE2_3_VERIFICATION_REPORT_FILE,
            "optimized_detector_file": detector_file,
            "report": final_report
        }

    except Exception as e:
        print(f"\n❌ 节点 2_3 运行失败: {e}")
        import traceback
        traceback.print_exc()
        return {"success": False, "error": str(e)}


def _extract_code_snippets(file_path: str, keywords: List[str], context_lines: int = 10, target_classes: List[str] = None, target_methods: List[str] = None, language: str = "Java") -> str:
    """
    从文件中提取包含关键字的代码片段（使用 tree-sitter 提取完整方法体）
    
    Args:
        file_path: 文件路径
        keywords: 关键字列表
        context_lines: 上下文行数
        target_classes: 目标类名列表（用于 tree-sitter 精确提取）
        target_methods: 目标方法名列表（用于 tree-sitter 精确提取）
        language: 编程语言（用于 tree-sitter 多语言支持）
        
    Returns:
        代码片段字符串
    """
    try:
        try:
            from tree_sitter_helper import extract_target_context, extract_class_context
            
            ts_classes = target_classes or keywords[:5]
            ts_methods = target_methods or keywords[5:]
            
            target_ctx = extract_target_context(file_path, target_classes=ts_classes, target_methods=ts_methods, language=language)
            class_context = extract_class_context(file_path, language=language)
            
            snippets = []
            
            if target_ctx["fields"]:
                snippets.append("=== 目标字段声明 ===")
                for field in target_ctx["fields"]:
                    snippets.append(f"第{field['line']}行: {field['text']}")
            
            if target_ctx["methods"]:
                snippets.append("\n=== 包含目标使用的方法 ===")
                for method in target_ctx["methods"]:
                    markers = []
                    for m in method.get("has_target_methods", []):
                        markers.append(m.upper())
                    if method.get("has_target_class"):
                        markers.append("CLASS_REF")
                    markers_str = f" [{', '.join(markers)}]" if markers else ""
                    snippets.append(f"第{method['line']}行{markers_str}:")
                    snippets.append(method["text"])
            
            if class_context["classes"]:
                snippets.append("\n=== 类声明 ===")
                for cls in class_context["classes"]:
                    snippets.append(f"第{cls['line']}行: {cls['text'][:500]}")
            
            if snippets:
                return "\n".join(snippets)[:5000]
            
        except ImportError as e:
            print(f"   ⚠️ tree-sitter 导入失败，使用正则回退: {e}")
        
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        
        snippet_lines = []
        for i, line in enumerate(lines):
            if any(keyword in line for keyword in keywords):
                start = max(0, i - context_lines)
                end = min(len(lines), i + context_lines + 1)
                for j in range(start, end):
                    snippet_lines.append(f"{j + 1}: {lines[j]}")
        
        if snippet_lines:
            return "".join(snippet_lines)
        else:
            return "".join(lines[:50])
    except Exception as e:
        print(f"   ⚠️ 读取文件失败: {file_path}, 错误: {e}")
        return ""


def analyze_failures(
    verification_report: Dict,
    rules: List[Dict],
    detector_code: str,
    language: str = "Java"
) -> Dict:
    """
    使用 LLM 分析验证报告中的失败案例
    
    Args:
        verification_report: 验证报告
        rules: 漏洞规则列表
        detector_code: 当前检测脚本代码
        language: 编程语言（用于 tree-sitter 多语言支持）
        
    Returns:
        分析结果
    """
    print("🔍 正在分析失败案例...")
    
    summary = verification_report["summary"]
    failed_cases = []
    
    keywords = _extract_keywords_from_rules(rules)
    target_classes, target_methods = _extract_target_classes_and_methods(rules)
    
    for issue_url, data in verification_report["issue_results"].items():
        labeled = data["labeled_pattern"]
        detected = data["detected_patterns"]
        
        if labeled != "UNKNOWN" and (labeled not in detected):
            failure_type = "classification_error" if len(detected) > 0 else "missed"
            
            source_files_with_code = []
            for sf in data["source_files"]:
                local_path = sf.get("local_path", "")
                if local_path and os.path.exists(local_path):
                    code_snippet = _extract_code_snippets(local_path, keywords, target_classes=target_classes, target_methods=target_methods, language=language)
                    source_files_with_code.append({
                        "original_path": sf.get("original_path", ""),
                        "local_path": local_path,
                        "code_snippet": code_snippet[:3000]
                    })
            
            failed_cases.append({
                "issue_url": issue_url,
                "title": data["title"],
                "labeled_pattern": labeled,
                "detected_patterns": detected,
                "failure_type": failure_type,
                "source_files": source_files_with_code
            })
    
    if len(failed_cases) == 0:
        print("✅ 没有失败案例，无需优化")
        return {"success": True, "analysis": [], "general_improvements": []}
    
    print(f"📋 发现 {len(failed_cases)} 个失败案例")
    
    verification_summary_str = json.dumps({
        "total_issues": summary["total_issues"],
        "correctly_detected": summary["correctly_detected"],
        "partially_detected": summary["partially_detected"],
        "missed": summary["missed"],
        "correct_coverage_rate": summary["correct_coverage_rate"],
        "any_coverage_rate": summary["any_coverage_rate"]
    }, ensure_ascii=False, indent=2)
    
    failed_cases_str = json.dumps(failed_cases[:5], ensure_ascii=False, indent=2)
    rules_str = json.dumps(rules, ensure_ascii=False, indent=2)
    
    prompt_template_path = os.path.join(PROMPTS_DIR, "node2_3_analyze_prompt.txt")
    if not os.path.exists(prompt_template_path):
        print(f"❌ 未找到分析 prompt: {prompt_template_path}")
        return {"success": False, "error": "分析 prompt 不存在"}
    
    with open(prompt_template_path, "r", encoding="utf-8") as f:
        prompt_template = f.read()
    
    prompt = prompt_template.replace(
        "{verification_summary}", verification_summary_str
    ).replace(
        "{failed_cases}", failed_cases_str
    ).replace(
        "{rules}", rules_str
    ).replace(
        "{detector_code}", detector_code
    )
    
    try:
        llm_client = _get_llm_client()
        response = llm_client.chat.completions.create(
            model=_llm_cfg.get("model", "deepseek-v4-pro"),
            messages=[
                {"role": "system", "content": "你是一位代码安全分析专家，擅长分析漏洞检测脚本的误报和漏报问题。"},
                {"role": "user", "content": prompt}
            ],
            max_tokens=12000,
            temperature=0.1
        )
        
        raw_content = response.choices[0].message.content.strip()
        
        if "```json" in raw_content:
            raw_content = raw_content.replace("```json", "").replace("```", "").strip()
        
        analysis_result = json.loads(raw_content)
        analysis_result["failed_cases_with_code"] = failed_cases
        return analysis_result
        
    except json.JSONDecodeError as e:
        print(f"❌ LLM 返回的 JSON 解析失败: {raw_content[:200]}")
        return {"success": False, "error": f"JSON 解析失败: {e}", "raw_content": raw_content}
    except Exception as e:
        print(f"❌ 分析失败: {e}")
        import traceback
        traceback.print_exc()
        return {"success": False, "error": str(e)}


def optimize_detector(
    analysis_result: Dict,
    detector_code: str,
    rules: List[Dict],
    failed_cases_with_code: List[Dict] = None
) -> str:
    """
    根据分析结果优化检测脚本
    
    Args:
        analysis_result: 失败分析结果
        detector_code: 当前检测脚本代码
        rules: 漏洞规则列表
        failed_cases_with_code: 包含源代码的失败案例
        
    Returns:
        优化后的检测脚本代码
    """
    print("🔧 正在优化检测脚本...")
    
    if not analysis_result.get("success", True) or "analysis" not in analysis_result:
        print("❌ 分析结果无效，跳过优化")
        return detector_code
    
    analysis_items = analysis_result.get("analysis", [])
    general_improvements = analysis_result.get("general_improvements", [])
    enhancements = analysis_result.get("detector_enhancements", {})
    
    if len(analysis_items) == 0 and len(general_improvements) == 0:
        print("✅ 没有需要优化的内容")
        return detector_code
    
    rules_str = json.dumps(rules, ensure_ascii=False, indent=2)
    analysis_str = json.dumps(analysis_items[:5], ensure_ascii=False, indent=2)
    
    code_examples_str = ""
    if failed_cases_with_code and len(failed_cases_with_code) > 0:
        code_examples = []
        for case in failed_cases_with_code[:3]:
            example = {
                "issue_url": case["issue_url"],
                "title": case["title"],
                "labeled_pattern": case["labeled_pattern"],
                "source_files": []
            }
            for sf in case.get("source_files", []):
                if sf.get("code_snippet"):
                    example["source_files"].append({
                        "original_path": sf["original_path"],
                        "code_snippet": sf["code_snippet"][:2000]
                    })
            code_examples.append(example)
        code_examples_str = "\n## 失败案例源代码（应检测到但未检测到）\n" + json.dumps(code_examples, ensure_ascii=False, indent=2)
    
    # 从规则中提取 tree-sitter 示例用的目标类和方法
    ts_target_classes, ts_target_methods = _extract_target_classes_and_methods(rules)
    ts_example_classes = ts_target_classes[:3] if ts_target_classes else ["ExampleClass"]
    ts_example_methods = ts_target_methods[:4] if ts_target_methods else ["methodA", "methodB"]
    
    tree_sitter_example = f"""

## tree-sitter 使用指南（强烈推荐）

你可以使用 tree-sitter 进行 AST 级别的代码分析，这比正则表达式更准确。

### 安装依赖（重要：API 用法）
```python
import tree_sitter
import tree_sitter_java

# 正确的 API 用法：直接使用 tree_sitter_java.language()
JAVA_LANGUAGE = tree_sitter_java.language()

def parse_file(file_path):
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()
    parser = tree_sitter.Parser()
    parser.set_language(JAVA_LANGUAGE)
    tree = parser.parse(bytes(content, "utf-8"))
    return tree, content
```

### 注意事项
- 不要使用 `tree_sitter.Language(tree_sitter_java.language())`，这会报错
- 直接使用 `tree_sitter_java.language()` 返回的 Language 对象
- 如果 tree-sitter 导入失败，必须有回退到正则表达式的机制

### 基于规则的 AST 分析（通用示例）
以下示例展示如何基于漏洞规则中的 target_classes 和 vulnerable_methods 进行 AST 分析：
```python
# 从规则中提取的目标类和方法（示例）
TARGET_CLASSES = {ts_example_classes}
TARGET_METHODS = {ts_example_methods}

def find_target_usage(tree, content):
    results = []
    def traverse(node):
        node_text = content[node.start_byte:node.end_byte]
        if node.type == "method_declaration":
            # 检查方法中是否使用了目标类
            class_used = any(cls in node_text for cls in TARGET_CLASSES)
            # 检查方法中是否调用了目标方法
            methods_called = [m for m in TARGET_METHODS if f".{{m}}(" in node_text]
            if class_used or methods_called:
                results.append({{
                    "line": node.start_point[0] + 1,
                    "class_used": class_used,
                    "methods_called": methods_called,
                    "text": node_text
                }})
        for child in node.children:
            traverse(child)
    traverse(tree.root_node)
    return results
```

### 查找目标类字段声明
```python
def find_target_fields(tree, content, target_classes):
    fields = []
    def traverse(node):
        if node.type == "field_declaration":
            node_text = content[node.start_byte:node.end_byte]
            if any(cls in node_text for cls in target_classes):
                fields.append({{
                    "line": node.start_point[0] + 1,
                    "text": node_text
                }})
        for child in node.children:
            traverse(child)
    traverse(tree.root_node)
    return fields
```

### 使用 tree-sitter 的优势
1. 精确识别方法边界，不会误匹配注释中的代码
2. 可以识别完整的控制流结构（if/else/try/catch/finally）
3. 可以区分字段声明和局部变量声明
4. 可以追踪方法调用链

### 回退机制
如果 tree-sitter 导入失败，应使用正则表达式作为回退方案：
```python
try:
    import tree_sitter
    use_tree_sitter = True
except ImportError:
    use_tree_sitter = False
```"""
    
    prompt = f"""你是一位代码安全专家。请根据以下分析结果优化检测脚本。

## 当前检测脚本
{detector_code}

## 漏洞规则
{rules_str}

## 失败案例分析
{analysis_str}

{code_examples_str}

## 通用改进建议
{json.dumps(general_improvements, ensure_ascii=False, indent=2)}

## 检测脚本增强建议
{json.dumps(enhancements, ensure_ascii=False, indent=2)}

{tree_sitter_example}

## 任务要求
1. 根据失败案例分析和源代码示例，修改检测脚本的逻辑
2. **强烈建议使用 tree-sitter 进行 AST 级别的代码分析**，替代简单的正则表达式匹配
3. 修复分类错误的问题
4. 添加遗漏的检测逻辑
5. 确保优化后的脚本能够正确检测所有漏洞模式
6. 保持脚本结构不变，只修改必要的部分
7. 输出完整的优化后脚本，不要包含任何其他文字

注意：
- 不要改变脚本的整体结构和函数签名
- 只修改检测逻辑部分
- 确保脚本仍然可以直接运行
- 如果 tree-sitter 导入失败，应有回退到正则表达式的机制
- 输出必须是纯代码，不要包含 markdown 格式"""
    
    try:
        llm_client = _get_llm_client()
        response = llm_client.chat.completions.create(
            model=_llm_cfg.get("model", "deepseek-v4-pro"),
            messages=[
                {"role": "system", "content": "你是一位代码安全专家，擅长编写和优化漏洞检测脚本。"},
                {"role": "user", "content": prompt}
            ],
            max_tokens=16000,
            temperature=0.2
        )
        
        raw_content = response.choices[0].message.content.strip()
        
        if "```python" in raw_content:
            raw_content = raw_content.replace("```python", "").replace("```", "").strip()
        
        return raw_content
        
    except Exception as e:
        print(f"❌ 优化失败: {e}")
        import traceback
        traceback.print_exc()
        return detector_code