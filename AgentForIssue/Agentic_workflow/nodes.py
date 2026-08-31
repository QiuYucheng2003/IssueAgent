import argparse
import base64
import glob
import hashlib
import json
import math
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from github import Auth, Github, GithubException
from openai import OpenAI

from config_loader import (
    get_config, get_llm_config, get_github_config, get_node_config,
    get_extension, get_base_dir, get_prompts_dir, get_default,
    get_node_llm_max_tokens, get_node_sleep, get_node_max_code_chars,
    get_github_timeout, get_http_timeout,
    reload_config, get_llm_api_key, get_github_token,
    get_language_stdlib_path_markers,
)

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
NODE_1_PROFILE_FILE = os.path.join(BASE_DIR, "node_1_topic_profile.json")
NODE_1_REQUIRED_SLOTS = (
    "consequence_patterns",
    "misuse_signal_examples",
    "self_check_narrative",
    "mention_noise_terms",
    "no_deprecation_example",
    "no_spurious_example",
    "no_omnibus_example",
    "no_correct_adoption_example",
)

NODE_2_RESULT_FILE = os.path.join(BASE_DIR, "node_2_result.json")
NODE_3_SOURCE_DIR = os.path.join(BASE_DIR, "node_3_source_code")
NODE_4_COMMITS_FILE = os.path.join(BASE_DIR, "node_4_commits.jsonl")
NODE_4_REPORT_FILE = os.path.join(BASE_DIR, "node_4_report.md")
NODE_4_SOURCE_DIR = os.path.join(BASE_DIR, "node_4_source_code")

NODE_5_CASE_FACTS_JSONL = os.path.join(BASE_DIR, "node_5_case_facts.jsonl")
NODE_6_RULES_JSON = os.path.join(BASE_DIR, "node_6_rules.json")
NODE_7_TOPIC_FILTERS_FILE = os.path.join(BASE_DIR, "node_7_topic_filters.json")

NODE_7_PATHS = {
    "rules": NODE_6_RULES_JSON,
    "report": os.path.join(BASE_DIR, "node_7_0day_report.md"),
    "candidates": os.path.join(BASE_DIR, "node_7_candidates.jsonl"),
    "findings": os.path.join(BASE_DIR, "node_7_findings.jsonl"),
}

NODE_8_SOURCE_DIR = os.path.join(BASE_DIR, "node_8_source_code")

NODE_9_PATHS = {
    "candidates": NODE_7_PATHS["candidates"],
    "rules": NODE_6_RULES_JSON,
    "verified": os.path.join(BASE_DIR, "node_9_verified.jsonl"),
    "report": os.path.join(BASE_DIR, "node_9_verification_report.md"),
}
NODE_SUMMARY_FILE = os.path.join(BASE_DIR, "node_summary.md")

def _resolve_under_base(name: str, default_name: str) -> str:
    token = str(name or "").strip() or default_name
    return token if os.path.isabs(token) else os.path.join(BASE_DIR, token)

def _node7_rules_path() -> str:
    """节点 7/8/9 共用的规则文件；默认 node_6_rules.json。"""
    cfg = get_node_config("node_7") or {}
    return _resolve_under_base(
        str(cfg.get("rules_file") or ""),
        "node_6_rules.json",
    )

def _node7_candidates_stem() -> str:
    """
    候选 jsonl 前缀。默认 node_7 → node_7_mode{N}_candidates.jsonl。
    """
    cfg = get_node_config("node_7") or {}
    stem = str(cfg.get("candidates_stem") or "node_7").strip()
    return stem or "node_7"

def _node7_mode_candidates_path(pattern_index: int, stem: str | None = None) -> str:
    return os.path.join(
        BASE_DIR,
        f"{stem or _node7_candidates_stem()}_mode{int(pattern_index)}_candidates.jsonl",
    )

def _list_node7_mode_candidate_files(stem: str | None = None) -> list[str]:
    import glob

    stem = stem or _node7_candidates_stem()
    files = glob.glob(os.path.join(BASE_DIR, f"{stem}_mode*_candidates.jsonl"))
    return sorted(
        files,
        key=lambda p: _pattern_index_from_candidates_stem(
            os.path.splitext(os.path.basename(p))[0]
        ),
    )

@dataclass
class Node7Config:
    language: str
    max_queries: int
    llm_expand_queries: int
    max_per_query: int
    context_lines: int
    sleep: float
    min_stars: int
    path_exclude_substrings: list[str]
    filename_exclude_suffixes: list[str]
    repo_exclude_substrings: list[str]
    false_friend_terms: list[str]
    real_api_evidence: list[str]
    definition_basenames: list[str]
    stdlib_path_markers: list[str]
    query_required_terms: list[str]
    rules_file: str
    candidates_stem: str
    api_key: str
    github_token: str
    model: str
    base_url: str

    @classmethod
    def from_params(cls, **kwargs) -> "Node7Config":
        node7_cfg = get_node_config("node_7")
        # candidates_per_mode 已废弃（方案 A）：即使旧调用方传入也忽略

        def _str_list(key: str, default: list[str] | None = None) -> list[str]:
            if key in kwargs and kwargs[key] is not None:
                raw = kwargs[key]
            else:
                raw = node7_cfg.get(key, default or [])
            if not isinstance(raw, list):
                return list(default or [])
            return [str(x).strip() for x in raw if str(x).strip()]

        return cls(
            language=kwargs.get("language", _config.get("defaults", {}).get("language", "Java")),
            max_queries=kwargs.get("max_queries", node7_cfg.get("max_queries", 20)),
            llm_expand_queries=kwargs.get(
                "llm_expand_queries", node7_cfg.get("llm_expand_queries", 5)
            ),
            max_per_query=kwargs.get("max_per_query", node7_cfg.get("max_per_query", 100)),
            context_lines=kwargs.get("context_lines", node7_cfg.get("context_lines", 45)),
            sleep=kwargs.get("sleep", node7_cfg.get("sleep", 0.8)),
            min_stars=int(kwargs.get("min_stars", node7_cfg.get("min_stars", 50))),
            path_exclude_substrings=_str_list("path_exclude_substrings"),
            filename_exclude_suffixes=_str_list("filename_exclude_suffixes"),
            repo_exclude_substrings=_str_list("repo_exclude_substrings"),
            # 课题相关列表不从 config.yaml 读取：由 topic + language + rules 自动生成
            false_friend_terms=[],
            real_api_evidence=[],
            definition_basenames=[],
            stdlib_path_markers=get_language_stdlib_path_markers(
                str(kwargs.get("language", _config.get("defaults", {}).get("language", "Java")))
            ),
            query_required_terms=[],
            rules_file=_resolve_under_base(
                str(kwargs.get("rules_file", node7_cfg.get("rules_file", "")) or ""),
                "node_6_rules.json",
            ),
            candidates_stem=str(
                kwargs.get(
                    "candidates_stem",
                    node7_cfg.get("candidates_stem", "node_7"),
                )
                or "node_7"
            ).strip(),
            api_key=get_llm_api_key(),
            github_token=get_github_token(),
            model=kwargs.get("model", _llm_cfg.get("model", "deepseek-v4-pro")),
            base_url=_llm_cfg.get("base_url", "https://api.deepseek.com/v1"),
        )

    def validate(self) -> None:
        missing = []
        if not self.api_key:
            missing.append("llm.api_key")
        if not self.github_token:
            missing.append("github.token")
        if missing:
            raise RuntimeError(f"缺少 config.yaml 配置: {', '.join(missing)}。请先配置后再运行 Search_Node。")

@dataclass
class Node9Config:
    max_candidates: int
    sleep: float
    github_token: str
    api_key: str
    model: str
    base_url: str
    max_code_chars: int

    @classmethod
    def from_params(cls, **kwargs) -> "Node9Config":
        node9_cfg = get_node_config("node_9")
        return cls(
            max_candidates=kwargs.get("max_candidates", node9_cfg.get("max_candidates", 5)),
            sleep=kwargs.get("sleep", node9_cfg.get("sleep", 2.0)),
            github_token=get_github_token(),
            api_key=get_llm_api_key(),
            model=kwargs.get("model", _llm_cfg.get("model", "deepseek-v4-pro")),
            base_url=kwargs.get("base_url", _llm_cfg.get("base_url", "https://api.deepseek.com/v1")),
            max_code_chars=kwargs.get("max_code_chars", node9_cfg.get("max_code_chars", 8000)),
        )

    def validate(self) -> None:
        # 节点 9 从本地 node_8_source_code 读源码，不再强制要求 GitHub token
        if not self.api_key:
            raise RuntimeError("缺少 config.yaml 配置: llm.api_key。请先配置后再运行 Verify_Node。")

def _pattern_key_apis(pattern: Dict[str, Any]) -> List[str]:
    """读取规则中的关键 API 列表；兼容旧字段 sink_functions。"""
    return list(pattern.get("key_apis") or pattern.get("sink_functions") or [])

def _candidate_pattern_metadata(
    pattern: Dict[str, Any],
    pattern_index: int,
) -> Dict[str, Any]:
    """从 node_6 单条规则提取写入 Node7 候选的模式说明字段。"""
    return {
        "pattern_index": int(pattern_index),
        "misuse_pattern_name": str(pattern.get("misuse_pattern_name") or "Unknown"),
        "pattern_description": str(pattern.get("description") or ""),
        "target_frameworks_or_classes": list(
            pattern.get("target_frameworks_or_classes") or []
        ),
        "vulnerable_methods": list(pattern.get("vulnerable_methods") or []),
        "key_apis": _pattern_key_apis(pattern),
        "detection_strategy": str(pattern.get("detection_strategy") or ""),
    }

def _load_node6_patterns() -> list[dict[str, Any]]:
    """加载节点 7 当前规则文件（默认 node_6_rules.json）。"""
    raw = _load_json(_node7_rules_path())
    return raw if isinstance(raw, list) else [raw]

def _pattern_index_from_candidates_stem(stem: str) -> int:
    m = re.search(r"mode(\d+)_candidates", stem or "")
    return int(m.group(1)) if m else 0

def _resolve_single_rule_for_candidate(
    candidate: "CodeCandidate",
    patterns: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    为 Node9 解析“仅一条”规则：
      1) 候选上的 misuse_pattern_name
      2) 候选上的 pattern_index
      3) 从 candidates_stem 的 modeN 推断
    """
    if not patterns:
        return {}

    name = (candidate.misuse_pattern_name or "").strip()
    if name:
        for p in patterns:
            if str(p.get("misuse_pattern_name") or "").strip() == name:
                return p

    idx = int(candidate.pattern_index or 0)
    if not idx:
        idx = _pattern_index_from_candidates_stem(candidate.candidates_stem)
    if 1 <= idx <= len(patterns):
        return patterns[idx - 1]
    return patterns[0]

def backfill_node7_candidates_pattern_metadata() -> Dict[str, Any]:
    """
    给已有 {candidates_stem}_mode*_candidates.jsonl 按 modeN ↔ rules[N-1] 回填模式字段。
    不改变行序与其它字段。
    """
    patterns = _load_node6_patterns()
    files = _list_node7_mode_candidate_files()
    updated_files = 0
    updated_rows = 0
    for path in files:
        stem = os.path.splitext(os.path.basename(path))[0]
        idx = _pattern_index_from_candidates_stem(stem)
        if not (1 <= idx <= len(patterns)):
            print(f"⚠️ 无法对齐规则，跳过: {path}")
            continue
        meta = _candidate_pattern_metadata(patterns[idx - 1], idx)
        rows: list[dict[str, Any]] = []
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line.strip())
                except json.JSONDecodeError:
                    continue
                row.update(meta)
                rows.append(row)
                updated_rows += 1
        _save_jsonl(path, rows)
        updated_files += 1
        print(
            f"✅ 回填 {os.path.basename(path)}: {len(rows)} 条 -> "
            f"{meta['misuse_pattern_name']}"
        )
    return {
        "success": True,
        "updated_files": updated_files,
        "updated_rows": updated_rows,
        "patterns": len(patterns),
    }

@dataclass
class RuleBook:
    raw: dict[str, Any]
    targets: list[str]
    methods: list[str]
    key_apis: list[str]
    patterns: list[dict]

    @classmethod
    def from_file(cls, path: str) -> "RuleBook":
        rules = _load_json(path)
        
        if isinstance(rules, list):
            patterns = rules
            all_targets = []
            all_methods = []
            all_key_apis = []
            for pattern in patterns:
                all_targets.extend(pattern.get("target_frameworks_or_classes", []))
                all_methods.extend(pattern.get("vulnerable_methods", []))
                all_key_apis.extend(_pattern_key_apis(pattern))
            
            raw = {
                "misuse_pattern_name": f"MultiplePatterns({len(patterns)})",
                "target_frameworks_or_classes": all_targets,
                "vulnerable_methods": all_methods,
                "key_apis": all_key_apis,
                "_patterns": patterns,
            }
            return cls(
                raw=raw,
                targets=_clean_list(all_targets),
                methods=_clean_list(all_methods),
                key_apis=_clean_list(all_key_apis),
                patterns=patterns,
            )
        else:
            return cls(
                raw=rules,
                targets=_clean_list(rules.get("target_frameworks_or_classes")),
                methods=_clean_list(rules.get("vulnerable_methods")),
                key_apis=_clean_list(_pattern_key_apis(rules)),
                patterns=[rules],
            )

    @property
    def name(self) -> str:
        return str(self.raw.get("misuse_pattern_name", "UnknownPattern"))

    def anchors(self) -> list[str]:
        anchors = []
        for item in self.targets + self.methods + self.key_apis:
            anchors.extend([item, _short_name(item), _method_name(item)])
        return _unique([anchor for anchor in anchors if anchor])

    def issue_keywords(self) -> list[str]:
        keywords = [self.name] + [_short_name(target) for target in self.targets[:3]]
        return _unique([keyword for keyword in keywords if keyword])

    def fallback_queries(self, language: str, limit: int) -> list[str]:
        """本地兜底 query：类名 + 入口方法 + 关键 API（均为正向搜索词）。"""
        queries = []
        for target in self.targets:
            short = _short_name(target)
            if len(short) > 2:
                queries.append(f'"{short}" language:{language}')
        for method in self.methods:
            name = _method_name(method)
            if name:
                queries.append(f'"{name}(" language:{language}')
        for target in self.targets:
            short = _short_name(target)
            if len(short) > 2:
                for method in self.methods:
                    name = _method_name(method)
                    if name:
                        queries.append(f'"{short}" "{name}(" language:{language}')
        for api in self.key_apis:
            name = _method_name(api)
            if not name:
                continue
            queries.append(f'"{name}(" language:{language}')
            for target in self.targets:
                short = _short_name(target)
                if len(short) > 2:
                    queries.append(f'"{short}" "{name}(" language:{language}')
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
    candidates_file: str = ""
    candidates_stem: str = ""
    line_no: int = 0
    local_source_path: str = ""
    # Node6 模式说明（写入 Node7 候选，供 Node9 按单条规则判定）
    pattern_index: int = 0
    misuse_pattern_name: str = ""
    pattern_description: str = ""
    target_frameworks_or_classes: list[str] = field(default_factory=list)
    vulnerable_methods: list[str] = field(default_factory=list)
    key_apis: list[str] = field(default_factory=list)
    detection_strategy: str = ""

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
    query: str = ""
    candidates_file: str = ""
    candidates_stem: str = ""
    line_no: int = 0
    local_source_path: str = ""
    pattern_index: int = 0
    expected_misuse_pattern: str = ""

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

def _write_jsonl(path: str, items: list[dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for item in items:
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

def _sanitize_code_search_query(query: str) -> str:
    """
    清洗 LLM 生成的 GitHub Code Search query，修复常见语法错误，避免 422。

    GitHub Code Search 语法硬限制（与 Issue Search 不同）：
    - ❌ 禁止使用大写 AND / OR / NOT
    - ❌ 禁止括号分组 (A OR B)
    - ✅ 用空格 = AND，用 -keyword = NOT

    返回清洗后的合法 query，如无法修复则返回空字符串（由调用方丢弃）。
    """
    if not query:
        return ""
    q = query.strip()

    # 1. 独立大写 NOT → 前缀减号。例: "... NOT keyword" → "... -keyword"
    q = re.sub(r"(^|\s)NOT\s+", r"\1-", q, flags=re.IGNORECASE)

    # 2. 去除独立大写 AND / OR（只替换作为单词的 AND/OR，保留类名/方法名中的字母）
    q = re.sub(r"\s+AND\s+", " ", q, flags=re.IGNORECASE)
    q = re.sub(r"\s+OR\s+", " ", q, flags=re.IGNORECASE)

    def _remove_group_parens(s: str) -> str:
        """
        去除作为逻辑分组使用的括号对（保留括号中的内容）。
        策略：遇到 "(" 且其 前一个字符 / 后一个字符 都不像函数调用就删。
        函数调用特征：".method(" 或 "method("（字母/数字/_紧挨 "("）。
        """
        s_list = list(s)
        skip_map = {}
        for i, ch in enumerate(s_list):
            if ch != "(":
                continue
            before = s[i - 1] if i > 0 else " "
            # 判定是否像函数调用括号：字母/数字/_ 直接 "("，如 "set(" "get_data("
            looks_like_func_call = before.isalnum() or before == "_" or before == "."
            # 剩下的都是分组括号（如 "(A B C)"）→ 清理
            if not looks_like_func_call:
                depth = 1
                j = i + 1
                while j < len(s_list) and depth > 0:
                    if s_list[j] == "(" and not (j > 0 and s_list[j - 1] == "\\"):
                        depth += 1
                    elif s_list[j] == ")" and not (j > 0 and s_list[j - 1] == "\\"):
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                if j < len(s_list):
                    skip_map[i] = True
                    skip_map[j] = True
        return "".join(ch for idx, ch in enumerate(s_list) if idx not in skip_map)

    # 3. 第一次清理普通分组括号
    q = _remove_group_parens(q)

    # 4. 再次清理：处理 NOT / AND / OR 大写残余（括号展开后可能仍有残留）
    q = re.sub(r"\s+AND\s+", " ", q, flags=re.IGNORECASE)
    q = re.sub(r"\s+OR\s+", " ", q, flags=re.IGNORECASE)
    q = re.sub(r"(^|\s)NOT\s+", r"\1-", q, flags=re.IGNORECASE)

    # 5. 修正减号后接空格的情况（"- keyword" → "-keyword"），-后有引号保留（-"xxx"合法）
    #    注意：不要把 "a - b"（算术运算符）误删，但在搜索 query 里基本不会出现这种场景
    q = re.sub(r"-\s+(?![\"'])", "-", q)

    # 6. 第二次清理括号，以防 2-5 步骤后仍有残留（如 NOT (X Y) → -(X Y) → 展开）
    q = _remove_group_parens(q)

    # 7. 修正残留的 "孤立减号" 情况："--X" → "-X"，"a- -b" → "a -b"
    q = re.sub(r"-{2,}", "-", q)
    q = re.sub(r"\s+-+", " -", q)

    # 8. 合并多余空格
    q = re.sub(r"\s+", " ", q).strip()

    # 9. 必须含 language: 限定符（Code Search 强烈建议，否则范围过广 + 易触发解析异常）
    if not re.search(r"\blanguage\s*:", q, flags=re.IGNORECASE):
        return ""

    return q

def _ensure_code_search_language(query: str, language: str) -> str:
    """若 query 缺少 language: 限定符则追加；已有则原样返回。"""
    q = (query or "").strip()
    if not q:
        return ""
    if re.search(r"\blanguage\s*:", q, flags=re.IGNORECASE):
        return q
    return f"{q} language:{language}"

def _ensure_query_required_terms(query: str, terms: list[str]) -> str:
    """
    宽 seed（如 FilterChain.doFilter）若不含课题锚点，补上 query_required_terms 的第一项。
    已含子串则不动。列表为空则关闭。
    """
    q = (query or "").strip()
    required = [str(t).strip() for t in (terms or []) if str(t).strip()]
    if not q or not required:
        return q
    q_lower = q.lower()
    if any(term.lower() in q_lower for term in required):
        return q
    token = required[0]
    match = re.search(r"\s+language\s*:", q, flags=re.IGNORECASE)
    if match:
        return f"{q[:match.start()]} {token}{q[match.start():]}"
    return f"{q} {token}"

def _normalize_code_search_queries(
    raw_queries: list[Any],
    language: str,
    required_terms: list[str] | None = None,
) -> list[str]:
    """补全 language: → 补课题锚点 → sanitize → 去重；丢弃无法修复的非法 query。"""
    normalized: list[str] = []
    for raw in raw_queries or []:
        with_lang = _ensure_code_search_language(str(raw).strip(), language)
        with_terms = _ensure_query_required_terms(with_lang, required_terms or [])
        cleaned = _sanitize_code_search_query(with_terms)
        if cleaned:
            normalized.append(cleaned)
    return _unique(normalized)

def _build_snippet_for_candidate(
    lines: list[str],
    anchors: list[str],
    context_lines: int,
) -> str:
    """按锚点命中行截取带行号片段；无命中则取文件开头窗口。"""
    if not lines:
        return ""
    if len(lines) <= context_lines * 2:
        return "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines))

    hit_indexes = [
        i for i, line in enumerate(lines) if any(anchor in line for anchor in anchors)
    ] if anchors else []
    if not hit_indexes:
        return "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines[: context_lines * 2]))

    selected: list[str] = []
    for start, end in _merge_windows(hit_indexes[:4], len(lines), context_lines):
        if selected:
            selected.append("...")
        selected.extend(f"{i + 1}: {lines[i]}" for i in range(start, end))
    return "\n".join(selected)

def _node7_path_noise_reason(
    file_path: str,
    repository: str,
    config: "Node7Config",
) -> str:
    """
    路径/仓名噪声。返回跳过原因；空串表示通过。
    机制普适：规则全来自 config 列表。
    """
    path = (file_path or "").replace("\\", "/").lower()
    path_norm = "/" + path.strip("/") + "/"
    repo = (repository or "").lower()
    base = os.path.basename(file_path or "")

    for sub in config.path_exclude_substrings:
        s = (sub or "").lower().replace("\\", "/")
        if not s:
            continue
        token = s.strip("/")
        if token and f"/{token}/" in path_norm:
            return f"路径噪声:{sub}"

    ext = get_extension(config.language)
    base_lower = base.lower()
    for suf in config.filename_exclude_suffixes:
        token = (suf or "").strip()
        if not token:
            continue
        if base_lower.endswith(f"{token.lower()}{ext.lower()}"):
            return f"文件名噪声:*{token}{ext}"

    for sub in config.repo_exclude_substrings:
        s = (sub or "").lower()
        if s and s in repo:
            return f"仓名噪声:{sub}"
    return ""

def _node7_false_friend_reason(snippet: str, config: "Node7Config") -> str:
    """
    假亲缘/名字碰撞：片段含 false_friend，却缺少 real_api_evidence。
    例：ThreadLocalRandom 沾了 ThreadLocal 名字，但不是 java.lang.ThreadLocal 误用。
    """
    if not config.false_friend_terms:
        return ""
    text = snippet or ""
    hit_friends = [t for t in config.false_friend_terms if t and t in text]
    if not hit_friends:
        return ""
    if any(ev and ev in text for ev in config.real_api_evidence):
        return ""
    return f"假亲缘:{hit_friends[0]}"

def _node7_definition_site_reason(file_path: str, config: "Node7Config") -> str:
    """
    定义站：命中的是 API/标准库类自身源码文件，而非业务误用点。
    basename 在名单内即跳过（ThreadLocal.java / ArrayDeque.java 等）。
    """
    if not config.definition_basenames:
        return ""
    path = (file_path or "").replace("\\", "/")
    base_l = os.path.basename(path).lower()
    for name in config.definition_basenames:
        if name and base_l == name.lower():
            # 若配置了 stdlib marker，优先要求 path 像标准库；否则 basename 命中即拦
            markers = [m for m in config.stdlib_path_markers if m]
            if markers:
                path_l = path.lower()
                if any(m.lower() in path_l for m in markers):
                    return f"定义站:{name}"
                # JDK 镜像常把标准类放在奇怪前缀下；对「恰好标准类名」仍拦
                return f"定义站:{name}"
            return f"定义站:{name}"
    return ""


_NODE7_FILTER_LIST_KEYS = (
    "query_required_terms",
    "false_friend_terms",
    "real_api_evidence",
    "definition_basenames",
)

_TOPIC_STOPWORDS = {
    "a", "an", "the", "in", "on", "of", "or", "and", "to", "for", "with", "from",
    "due", "via", "using", "use", "into", "over", "under",
    "java", "python", "javascript", "typescript", "golang", "rust", "kotlin",
    "misuse", "leak", "leaks", "memory", "bug", "bugs", "issue", "error",
    "native", "method", "methods", "code", "codes", "thread", "threads",
    "pool", "pools", "local", "global", "reference", "references",
}


def _clean_str_list(value: Any, limit: int = 12) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        token = str(item or "").strip()
        if token and token not in out:
            out.append(token)
        if len(out) >= limit:
            break
    return out


def _type_token_from_symbol(sym: str) -> str:
    """从 key_api / seed 抽出类型或导出宏短名：ThreadLocal.set → ThreadLocal。"""
    raw = re.sub(r'[*&,;()\[\]{}<>"\']', " ", str(sym or "").strip())
    parts = [p for p in re.split(r"[.\s:/]+", raw) if p]
    pascal = [
        p for p in parts
        if re.match(r"^[A-Z][A-Za-z0-9_]*$", p) and len(p) >= 3
    ]
    return pascal[-1] if pascal else ""


def _collect_rule_symbols(patterns: list[dict[str, Any]]) -> dict[str, list[str]]:
    apis: list[str] = []
    seeds: list[str] = []
    types: list[str] = []
    for pattern in patterns or []:
        for api in _pattern_key_apis(pattern):
            token = str(api).strip()
            if token:
                apis.append(token)
                t = _type_token_from_symbol(token)
                if t:
                    types.append(t)
        for seed in pattern.get("search_query_seeds") or []:
            token = str(seed).strip()
            if token:
                seeds.append(token)
                t = _type_token_from_symbol(token)
                if t:
                    types.append(t)
    return {
        "key_apis": _unique(apis)[:30],
        "seeds": _unique(seeds)[:30],
        "type_tokens": _unique(types)[:24],
    }


def _node7_rules_fingerprint(patterns: list[dict[str, Any]]) -> str:
    payload = []
    for pattern in patterns or []:
        payload.append(
            {
                "name": pattern.get("misuse_pattern_name"),
                "apis": list(pattern.get("key_apis") or []),
                "seeds": list(pattern.get("search_query_seeds") or []),
            }
        )
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


_GENERIC_TYPE_TOKENS = {
    "Thread", "Object", "String", "Class", "Exception", "Runnable", "Callable",
    "List", "Map", "Set", "Optional", "System", "Runtime", "File", "Path",
    "Executor", "Executors", "ExecutorService", "Filter", "FilterChain",
    "Closeable", "AutoCloseable", "Collection", "Collections", "Throwable",
    "Error", "Integer", "Long", "Boolean", "Void", "Number", "Arrays",
    "Handler", "Context", "Request", "Response", "Application", "Component",
}


def _token_mentioned_in_topic(token: str, topic: str) -> bool:
    """整词、区分大小写：ThreadLocal 能命中课题，Thread 不能靠 thread pools / ThreadLocal 误中。"""
    token = (token or "").strip()
    if not token:
        return False
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", topic or "") is not None


def _fallback_node7_topic_filters(
    topic: str,
    language: str,
    symbols: dict[str, list[str]],
) -> dict[str, list[str]]:
    """无 LLM 时的确定性兜底：用规则符号 ∩ 课题词当锚点。"""
    types = list(symbols.get("type_tokens") or [])
    apis = list(symbols.get("key_apis") or [])
    topic_ids = [
        w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", topic or "")
        if w.lower() not in _TOPIC_STOPWORDS and len(w) >= 3
    ]

    required: list[str] = []
    for token in types:
        if token not in _GENERIC_TYPE_TOKENS and _token_mentioned_in_topic(token, topic):
            required.append(token)
    for tid in topic_ids:
        if any(tid.lower() in t.lower() or t.lower() in tid.lower() for t in types + apis):
            required.append(tid)
    if not required:
        specific = [t for t in types if t not in _GENERIC_TYPE_TOKENS]
        required = (specific or types)[:3]
    required = _unique(required)[:8]

    evidence = list(apis)
    ext = get_extension(language)
    for t in required:
        evidence.append(t)
        evidence.append(f"new {t}")
        if language == "Java":
            evidence.append(f"{t}<")
    evidence = _unique(evidence)[:12]

    basenames = [f"{t}{ext}" for t in required]
    if language in ("C", "C++"):
        basenames.extend(f"{t}.h" for t in required)
    basenames = _unique(basenames)[:8]

    return {
        "query_required_terms": required,
        "false_friend_terms": [],
        "real_api_evidence": evidence,
        "definition_basenames": basenames,
    }


def _normalize_node7_topic_filters(raw: Any) -> dict[str, list[str]] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, list[str]] = {}
    for key in _NODE7_FILTER_LIST_KEYS:
        items = _clean_str_list(raw.get(key), 12)
        if key == "query_required_terms" and not items:
            return None
        out[key] = items
    return out


def _load_cached_node7_topic_filters(
    topic: str,
    language: str,
    fingerprint: str,
) -> dict[str, list[str]] | None:
    if not os.path.exists(NODE_7_TOPIC_FILTERS_FILE):
        return None
    try:
        with open(NODE_7_TOPIC_FILTERS_FILE, "r", encoding="utf-8") as f:
            cached = json.load(f)
    except Exception:
        return None
    if not isinstance(cached, dict):
        return None
    if cached.get("topic") != topic or cached.get("language") != language:
        return None
    if cached.get("rules_fingerprint") != fingerprint:
        return None
    return _normalize_node7_topic_filters(cached)


def _save_node7_topic_filters(
    topic: str,
    language: str,
    fingerprint: str,
    filters: dict[str, list[str]],
    source: str,
) -> None:
    payload = {
        "topic": topic,
        "language": language,
        "rules_fingerprint": fingerprint,
        "source": source,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **filters,
    }
    with open(NODE_7_TOPIC_FILTERS_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _llm_node7_topic_filters(
    topic: str,
    language: str,
    symbols: dict[str, list[str]],
    fallback: dict[str, list[str]],
    llm_client: OpenAI,
) -> dict[str, list[str]] | None:
    base_prompt = _load_prompt("node_7_topic_filters_prompt.txt")
    if not base_prompt:
        return None
    prompt = base_prompt.format(
        topic=topic,
        language=language,
        extension=get_extension(language),
        type_tokens=json.dumps(symbols.get("type_tokens") or [], ensure_ascii=False),
        key_apis=json.dumps(symbols.get("key_apis") or [], ensure_ascii=False),
        seeds=json.dumps(symbols.get("seeds") or [], ensure_ascii=False),
        fallback_json=json.dumps(fallback, ensure_ascii=False, indent=2),
    )
    try:
        response = llm_client.chat.completions.create(
            model=_llm_cfg.get("model", "deepseek-v4-pro"),
            messages=[
                {
                    "role": "system",
                    "content": "You output only valid JSON for code-search topic filters.",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
        )
        raw = response.choices[0].message.content or ""
        parsed = json.loads(_strip_json_fence(raw))
    except Exception as e:
        print(f"  ⚠️ Search_Node 课题过滤槽 LLM 失败，将用规则兜底: {e}")
        return None
    normalized = _normalize_node7_topic_filters(parsed)
    if not normalized:
        print("  ⚠️ Search_Node 课题过滤槽 LLM 输出不完整，将用规则兜底")
    return normalized


def _resolve_node7_topic_filters(
    topic: str,
    language: str,
    patterns: list[dict[str, Any]],
    llm_client: OpenAI,
) -> dict[str, list[str]]:
    """
    从 topic + language + 规则生成 Node 7 课题过滤槽。
    换课题无需改 config.yaml；结果缓存于 node_7_topic_filters.json。
    """
    fingerprint = _node7_rules_fingerprint(patterns)
    cached = _load_cached_node7_topic_filters(topic, language, fingerprint)
    if cached:
        print(f"✅ 已有课题过滤槽且 topic/规则一致，跳过生成")
        print(f"💾 复用 -> {NODE_7_TOPIC_FILTERS_FILE}")
        return cached

    symbols = _collect_rule_symbols(patterns)
    fallback = _fallback_node7_topic_filters(topic, language, symbols)
    llm_filters = _llm_node7_topic_filters(
        topic, language, symbols, fallback, llm_client
    )
    filters = llm_filters or fallback
    source = "llm" if llm_filters else "fallback"
    _save_node7_topic_filters(topic, language, fingerprint, filters, source)
    print(f"🤖 已生成课题过滤槽（{source}）-> {NODE_7_TOPIC_FILTERS_FILE}")
    return filters


def _apply_node7_topic_filters(config: "Node7Config", filters: dict[str, list[str]]) -> None:
    config.query_required_terms = list(filters.get("query_required_terms") or [])
    config.false_friend_terms = list(filters.get("false_friend_terms") or [])
    config.real_api_evidence = list(filters.get("real_api_evidence") or [])
    config.definition_basenames = list(filters.get("definition_basenames") or [])


def _node7_reject_reason(
    *,
    repository: str,
    file_path: str,
    stars: int,
    snippet: str,
    config: "Node7Config",
) -> str:
    """写入前统一过滤；返回跳过原因，空串=保留。"""
    if config.min_stars > 0 and stars < config.min_stars:
        return f"stars<{config.min_stars}({stars})"
    reason = _node7_path_noise_reason(file_path, repository, config)
    if reason:
        return reason
    reason = _node7_definition_site_reason(file_path, config)
    if reason:
        return reason
    reason = _node7_false_friend_reason(snippet, config)
    if reason:
        return reason
    return ""

def _node7_overly_broad_example(pattern: dict[str, Any]) -> str:
    """
    从规则中提炼一个「过宽单关键词」反例，供 prompt 警示。
    优先取 key_api 的类型名（如 ThreadLocal.remove → ThreadLocal），
    否则取 target 短名。
    """
    for api in pattern.get("key_apis") or []:
        parts = [p for p in str(api).replace("()", "").split(".") if p]
        if len(parts) >= 2 and parts[-1][0].islower() and parts[-2][0].isupper():
            return parts[-2]
        if len(parts) >= 1 and len(parts[-1]) > 2:
            return parts[-1] if parts[-1][0].isupper() else (parts[-2] if len(parts) >= 2 else parts[-1])
    for target in pattern.get("target_frameworks_or_classes") or []:
        name = _short_name(str(target))
        if name and len(name) > 2:
            return name
    return "CoreApi"

def _node7_example_symbols(pattern: dict[str, Any]) -> dict[str, str]:
    """从当前模式规则提炼 prompt 示例里用的符号，保证换课题后示例仍贴题。"""
    apis = [str(x).strip() for x in (pattern.get("key_apis") or []) if str(x).strip()]
    methods = [str(x).strip() for x in (pattern.get("vulnerable_methods") or []) if str(x).strip()]
    excludes = [str(x).strip() for x in (pattern.get("search_exclude_keywords") or []) if str(x).strip()]
    targets = [str(x).strip() for x in (pattern.get("target_frameworks_or_classes") or []) if str(x).strip()]

    example_api = apis[0] if apis else (f"{_short_name(targets[0])}.method" if targets else "Type.method")
    # 示例里用可搜索的短符号，避免过长 FQCN
    if "." in example_api:
        parts = example_api.replace("()", "").split(".")
        example_api = ".".join(parts[-2:]) if len(parts) >= 2 else parts[-1]

    example_exclude = excludes[0] if excludes else "cleanup"
    example_symbol_a = _short_name(apis[0]) if apis else (_short_name(targets[0]) if targets else "SymbolA")
    if apis and len(apis) >= 2:
        example_symbol_b = _method_name(apis[1]) or _short_name(apis[1])
    elif methods:
        example_symbol_b = _method_name(methods[0]) or methods[0]
    else:
        example_symbol_b = "entryMethod"

    return {
        "example_api": example_api,
        "example_exclude": example_exclude,
        "example_symbol_a": example_symbol_a,
        "example_symbol_b": example_symbol_b,
        "overly_broad_example": _node7_overly_broad_example(pattern),
    }

def _build_node7_queries(
    pattern: dict[str, Any],
    pattern_rules: "RuleBook",
    config: "Node7Config",
    llm_client: OpenAI,
) -> tuple[list[str], list[str], list[str]]:
    """
    seeds 为主 + LLM 少量扩写。

    返回: (最终 queries, seed_queries, llm_expanded_queries)
    """
    raw_seeds = pattern.get("search_query_seeds") or []
    seed_queries = _normalize_code_search_queries(
        raw_seeds, config.language, config.query_required_terms
    )

    if not seed_queries:
        # 规则未带 seeds 时，用 RuleBook 本地兜底，避免本模式完全无法搜
        fallback = pattern_rules.fallback_queries(config.language, config.max_queries)
        seed_queries = _normalize_code_search_queries(
            fallback, config.language, config.query_required_terms
        )
        print("  ⚠️ 规则无 search_query_seeds，已降级使用 fallback_queries")

    llm_expanded: list[str] = []
    expand_budget = max(0, int(config.llm_expand_queries))
    if expand_budget > 0 and seed_queries:
        base_prompt = _load_prompt("node_7_query_prompt.txt")
        seeds_text = "\n".join(f"- {q}" for q in seed_queries)
        example_vars = _node7_example_symbols(pattern)
        extension = get_extension(config.language)
        if base_prompt:
            prompt = base_prompt.format(
                expand_count=expand_budget,
                language=config.language,
                extension=extension,
                pattern=json.dumps(pattern, ensure_ascii=False, indent=2),
                seed_queries=seeds_text,
                **example_vars,
            )
        else:
            prompt = (
                f"基于以下 GitHub Code Search seeds，再扩写 {expand_budget} 条互补 query，"
                f"每条必须含 language:{config.language}，禁止 AND/OR/NOT/括号。"
                f"不要重复 seeds，不要单独搜 \"{example_vars['overly_broad_example']}\"。只输出 JSON 数组。\n\n"
                f"规则:\n{json.dumps(pattern, ensure_ascii=False, indent=2)}\n\n"
                f"Seeds:\n{seeds_text}"
            )
        try:
            response = llm_client.chat.completions.create(
                model=config.model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You expand precise GitHub code search queries for software testing research. "
                            "Output a JSON array of new queries only."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
            )
            llm_raw = _parse_json_from_llm(response.choices[0].message.content or "", list)
            llm_expanded = _normalize_code_search_queries(
                [str(q).strip() for q in llm_raw if str(q).strip()],
                config.language,
                config.query_required_terms,
            )
            # 去掉与 seeds 重复的扩写
            seed_set = set(seed_queries)
            llm_expanded = [q for q in llm_expanded if q not in seed_set][:expand_budget]
        except Exception as exc:
            print(f"  ⚠️ LLM 扩写 query 失败，仅使用 seeds: {exc}")
            llm_expanded = []

    queries = _unique(seed_queries + llm_expanded)[: config.max_queries]
    return queries, seed_queries, llm_expanded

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
    llm_cfg = get_llm_config()
    api_key = get_llm_api_key()
    base_url = llm_cfg.get("base_url", "https://api.deepseek.com/v1")
    return OpenAI(api_key=api_key, base_url=base_url)

def _get_github_client() -> Github:
    token = get_github_token()
    return Github(auth=Auth.Token(token), per_page=30)

_GITHUB_QUALIFIER_RE = re.compile(
    r"\b(?:is|language|state|repo|org|user):[^\s]+",
    re.IGNORECASE,
)
_DUMP_FINGERPRINT_RE = re.compile(
    r"(?:"
    r"\(\s*max\s*=\s*\d+\s*\)"
    r"|\bmax\s*=\s*\d+\b"
    r"|\bpid\s*[:=]\s*\S+"
    r"|\btid\s*[:=]\s*\S+"
    r"|\bAbort\s+message\s*:\s*"
    r"|\(\s*app\s+bug\s*\)\s*:?"
    r")",
    re.IGNORECASE,
)
_LOG_LEVEL_RE = re.compile(r"\b(?:FATAL|ERROR|WARN|WARNING)\s*:?")


def _sanitize_issue_search_phrase(raw: str) -> str:
    """
    把 LLM 输出收成可搜的短短语。机制普适：去掉 GitHub 限定符和运行时 dump 指纹，
    不绑定任何课题专名。
    """
    q = (raw or "").strip().strip("`").strip()
    q = re.sub(r"^\s*[-*\d.]+\s*", "", q)
    q = q.replace('"', "").replace("'", "")
    q = _GITHUB_QUALIFIER_RE.sub("", q)
    q = _DUMP_FINGERPRINT_RE.sub(" ", q)
    q = _LOG_LEVEL_RE.sub(" ", q)
    q = re.sub(r"\s+", " ", q).strip(" :-")
    if len(q.split()) < 2:
        return ""
    return q


def run_node_0(topic: str, num_queries: int = 10) -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 启动 Keyword_Node")
    print(f"{'='*60}")

    existing_queries = []
    if os.path.exists(NODE_0_KEYWORDS_FILE):
        with open(NODE_0_KEYWORDS_FILE, "r", encoding="utf-8") as f:
            existing_queries = _unique(
                [
                    _sanitize_issue_search_phrase(line)
                    for line in f
                    if line.strip()
                ]
            )
        print(f"📄 已读取已有关键词: {len(existing_queries)} 个（已去掉限定符/dump 指纹）")

    if len(existing_queries) >= num_queries:
        with open(NODE_0_KEYWORDS_FILE, "w", encoding="utf-8") as f:
            for q in existing_queries:
                f.write(f"{q}\n")
        print(f"✅ 关键词已足够（{len(existing_queries)} >= {num_queries}），跳过 LLM 生成")
        print(f"📋 使用已有关键词:")
        for i, query in enumerate(existing_queries, 1):
            print(f"   {i}. {query}")
        print(f"\n✨ Keyword_Node 执行完毕！")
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
    new_queries = _unique(
        [
            _sanitize_issue_search_phrase(line)
            for line in (response.choices[0].message.content or "").split("\n")
            if line.strip()
        ]
    )
    existing_set = set(existing_queries)
    new_queries = [q for q in new_queries if q and q not in existing_set][:needed]

    queries = existing_queries + new_queries

    with open(NODE_0_KEYWORDS_FILE, "w", encoding="utf-8") as f:
        for q in queries:
            f.write(f"{q}\n")

    print(f"🤖 课题: {topic}")
    print(f"📋 关键词列表（已有 {len(existing_queries)} + 新生成 {len(new_queries)} = {len(queries)}）:")
    for i, query in enumerate(queries, 1):
        print(f"   {i}. {query}")

    print(f"\n✨ Keyword_Node 执行完毕！生成了 {len(new_queries)} 个新关键词。")
    return {"queries": queries, "topic": topic, "keywords_file": NODE_0_KEYWORDS_FILE, "generated": True}

def _strip_json_fence(text: str) -> str:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    return raw.strip()

def _validate_topic_profile(profile: Dict[str, Any], topic: str) -> List[str]:
    """返回缺失/不合法字段说明；空列表表示可用。"""
    errors: List[str] = []
    if not isinstance(profile, dict):
        return ["profile 不是 JSON 对象"]
    if profile.get("topic") != topic:
        errors.append(f"topic 不匹配（profile={profile.get('topic')!r}, expected={topic!r}）")
    for key in NODE_1_REQUIRED_SLOTS:
        val = profile.get(key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"缺少或为空: {key}")
    return errors

def _load_topic_profile(topic: str) -> Dict[str, Any]:
    """
    读取并校验 node_1_topic_profile.json。
    失败时抛出 RuntimeError（供节点 2 报错退出）。
    """
    if not os.path.exists(NODE_1_PROFILE_FILE):
        raise RuntimeError(
            f"未找到课题过滤画像: {NODE_1_PROFILE_FILE}\n"
            f"请先运行 Profile_Node 后再跑 Issue_Node。"
        )
    try:
        with open(NODE_1_PROFILE_FILE, "r", encoding="utf-8") as f:
            profile = json.load(f)
    except Exception as e:
        raise RuntimeError(f"读取/解析 topic profile 失败: {e}") from e

    errors = _validate_topic_profile(profile, topic)
    if errors:
        raise RuntimeError(
            "topic profile 不可用（请重新运行 Profile_Node）:\n  - " + "\n  - ".join(errors)
        )
    return profile

def run_node_1(topic: str, language: str = "Java", **kwargs) -> Dict[str, Any]:
    """
    节点 1：根据 topic 生成节点 2 过滤用 Topic Profile（填槽），落盘复用。

    缓存：文件存在且 profile.topic == 当前 topic 且槽位齐全 → 跳过 LLM。
    topic 变化 / 解析失败 / 缺槽 → 覆盖重生成。
    """
    print(f"\n{'='*60}")
    print(f"🚀 启动 Profile_Node")
    print(f"{'='*60}")
    print(f"📋 topic: {topic}")
    print(f"📋 language: {language}")

    if os.path.exists(NODE_1_PROFILE_FILE):
        try:
            with open(NODE_1_PROFILE_FILE, "r", encoding="utf-8") as f:
                existing = json.load(f)
            errors = _validate_topic_profile(existing, topic)
            if not errors:
                print(f"✅ 已有 profile 且 topic 一致，跳过 LLM 生成")
                print(f"💾 复用 -> {NODE_1_PROFILE_FILE}")
                for key in NODE_1_REQUIRED_SLOTS:
                    print(f"   - {key}: {existing.get(key, '')}")
                print(f"\n✨ Profile_Node 执行完毕！（复用缓存）")
                return {
                    "skipped": True,
                    "generated": False,
                    "profile_file": NODE_1_PROFILE_FILE,
                    "profile": existing,
                    "topic": topic,
                    "language": language,
                }
            print(f"ℹ️ 已有 profile 不可直接复用，将重生成: {'; '.join(errors)}")
        except Exception as e:
            print(f"ℹ️ 读取已有 profile 失败，将重生成: {e}")

    fewshot_path = os.path.join(PROMPTS_DIR, "node_1_fewshot.json")
    if os.path.exists(fewshot_path):
        with open(fewshot_path, "r", encoding="utf-8") as f:
            fewshot_json = f.read().strip()
    else:
        fewshot_json = "{}"
        print("⚠️ 未找到 node_1_fewshot.json，将在无金样情况下生成")

    base_prompt = _load_prompt("node_1_profile_prompt.txt")
    if not base_prompt:
        raise RuntimeError("未找到 prompts/node_1_profile_prompt.txt")

    prompt = base_prompt.format(
        topic=topic,
        language=language,
        fewshot_json=fewshot_json,
    )

    llm_client = _get_llm_client()
    node1_cfg = get_node_config("node_1")
    temperature = float(kwargs.get("temperature", node1_cfg.get("temperature", 0.0)))

    print("🤖 正在调用 LLM 生成 Topic Profile ...")
    response = llm_client.chat.completions.create(
        model=_llm_cfg.get("model", "deepseek-v4-pro"),
        messages=[
            {
                "role": "system",
                "content": "You output only valid JSON for a research topic filter profile.",
            },
            {"role": "user", "content": prompt},
        ],
        temperature=temperature,
    )
    raw = response.choices[0].message.content or ""
    try:
        profile = json.loads(_strip_json_fence(raw))
    except Exception as e:
        raise RuntimeError(f"Profile_Node LLM 输出不是合法 JSON: {e}\n原始输出:\n{raw[:800]}") from e

    if not isinstance(profile, dict):
        raise RuntimeError("Profile_Node LLM 输出必须是 JSON 对象")

    # 强制与运行参数对齐，防止模型改写 topic/language
    profile["topic"] = topic
    profile["language"] = language
    profile["generated_at"] = datetime.now(timezone.utc).isoformat()

    errors = _validate_topic_profile(profile, topic)
    if errors:
        raise RuntimeError("Profile_Node 生成的 profile 缺字段:\n  - " + "\n  - ".join(errors))

    with open(NODE_1_PROFILE_FILE, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"💾 已写入 -> {NODE_1_PROFILE_FILE}")
    for key in NODE_1_REQUIRED_SLOTS:
        print(f"   - {key}: {profile.get(key, '')}")
    print(f"\n✨ Profile_Node 执行完毕！")
    return {
        "skipped": False,
        "generated": True,
        "profile_file": NODE_1_PROFILE_FILE,
        "profile": profile,
        "topic": topic,
        "language": language,
    }

def run_node_2(
    queries: List[str],
    topic: str,
    language: str = "Java",
    issues_per_query: int = 3,
    sleep: float = 1.0,
    **kwargs,
) -> Dict[str, Any]:
    """
    节点 2：按关键词搜索 Issue/PR，边搜边 LLM 过滤，YES 立即追加入库。

    每个 keyword：
      - 目标：写入 issues_per_query 条 YES（与历史库 URL 不重复）
      - 上限：最多向 LLM 送 max_llm_candidates_per_query 条新候选
      - 凑满或触达上限后换下一 keyword

    依赖节点 1 产物 node_1_topic_profile.json；缺失或 topic 不一致则报错。
    max_cases 已弃用，即使经 kwargs / 旧配置传入也完全忽略。
    """
    print(f"\n{'='*60}")
    print(f"🚀 启动 Issue_Node | 历史缺陷溯源")
    print(f"{'='*60}")

    try:
        topic_profile = _load_topic_profile(topic)
    except RuntimeError as e:
        print(f"❌ {e}")
        return {
            "added_count": 0,
            "result_file": NODE_2_RESULT_FILE,
            "used_queries": queries,
            "per_query_stats": [],
            "source_download": {"skipped": True},
            "success": False,
            "error": str(e),
        }

    print(f"📑 已加载 Topic Profile（topic 一致）: {NODE_1_PROFILE_FILE}")

    llm_client = _get_llm_client()
    github_client = _get_github_client()
    node2_cfg = get_node_config("node_2")

    body_max_chars = int(kwargs.get("body_max_chars", node2_cfg.get("body_max_chars", 3000)))
    max_llm_candidates = int(
        kwargs.get(
            "max_llm_candidates_per_query",
            node2_cfg.get("max_llm_candidates_per_query", 500),
        )
    )

    total_added = 0
    seen_urls = set()
    per_query_stats: List[Dict[str, Any]] = []

    print(f"⚙️ 参数配置:")
    print(f"   - 每词目标 YES 入库: {issues_per_query}")
    print(f"   - 每词最多送 LLM 新候选: {max_llm_candidates}")
    print(f"   - Issue body 截断长度: {body_max_chars} 字符")
    print(f"   - max_cases: 已忽略（本轮无总写入上限）")

    if os.path.exists(NODE_2_RESULT_FILE):
        try:
            with open(NODE_2_RESULT_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        historical_data = json.loads(line.strip())
                        if "url" in historical_data:
                            seen_urls.add(historical_data["url"])
            print(f"💾 成功加载本地历史数据，已自动锁定 {len(seen_urls)} 个已存在 URL，本次将跳过。")
        except Exception as e:
            print(f"⚠️ 读取历史数据失败: {e}")

    print(f"🔍 使用 Keyword_Node 生成的关键词进行搜索: {queries}\n")

    filter_prompt_template = _load_prompt("node_2_filter_prompt.txt")

    for query in queries:
        print(f"\n🔍 正在检索关键词: '{query}' ...")
        accepted = 0
        llm_seen = 0
        stop_reason = "search_exhausted"

        try:
            search_q = f"{query} language:{language} state:closed"
            for issue in github_client.search_issues(query=search_q):
                if accepted >= issues_per_query:
                    stop_reason = "target_reached"
                    break
                if llm_seen >= max_llm_candidates:
                    stop_reason = "llm_cap_reached"
                    break

                if not issue.body or len(issue.body) < 50:
                    continue
                if issue.html_url in seen_urls:
                    continue

                llm_seen += 1
                candidate = {
                    "title": issue.title,
                    "url": issue.html_url,
                    "repository": issue.repository.full_name,
                    "body": issue.body[:body_max_chars],
                    "matched_query": query,
                }

                if not filter_prompt_template:
                    prompt = (
                        f"评估该 GitHub Issue 是否与检索词【{query}】直接相关，"
                        f"且属于课题【{topic}】下的误用/缺陷案例。只需回答 YES 或 NO：\n\n"
                        f"检索词: {query}\n标题: {candidate['title']}\n描述: {candidate['body']}"
                    )
                else:
                    prompt = filter_prompt_template.format(
                        topic=topic,
                        keyword=query,
                        title=candidate["title"],
                        body=candidate["body"],
                        consequence_patterns=topic_profile["consequence_patterns"],
                        misuse_signal_examples=topic_profile["misuse_signal_examples"],
                        self_check_narrative=topic_profile["self_check_narrative"],
                        mention_noise_terms=topic_profile["mention_noise_terms"],
                        no_deprecation_example=topic_profile["no_deprecation_example"],
                        no_spurious_example=topic_profile["no_spurious_example"],
                        no_omnibus_example=topic_profile["no_omnibus_example"],
                        no_correct_adoption_example=topic_profile["no_correct_adoption_example"],
                    )

                try:
                    res = llm_client.chat.completions.create(
                        model="deepseek-v4-pro",
                        messages=[{"role": "user", "content": prompt}],
                        temperature=0.0,
                    ).choices[0].message.content.strip().upper()
                    verdict = res.split()[0] if res else ""
                    is_yes = verdict == "YES" or res == "YES"
                except Exception as e:
                    print(f"  [跳过-LLM失败] -> {candidate['repository']}: {candidate['title']} | {e}")
                    time.sleep(sleep)
                    continue

                # 本轮内存去重：YES/NO 都加入，避免同轮跨 keyword 对同一 URL 重复烧 LLM
                seen_urls.add(candidate["url"])

                if is_yes:
                    with open(NODE_2_RESULT_FILE, "a", encoding="utf-8") as f_res:
                        f_res.write(json.dumps(candidate, ensure_ascii=False) + "\n")
                    accepted += 1
                    total_added += 1
                    print(
                        f"  [保留+写入] ({accepted}/{issues_per_query}) -> "
                        f"{candidate['repository']}: {candidate['title']}"
                    )
                    time.sleep(sleep)
                    if accepted >= issues_per_query:
                        stop_reason = "target_reached"
                        break
                else:
                    print(f"  [过滤] -> {candidate['repository']}: {candidate['title']}")
                    time.sleep(sleep)
                    if llm_seen >= max_llm_candidates:
                        stop_reason = "llm_cap_reached"
                        break

        except Exception as e:
            print(f"⚠️ 检索 '{query}' 失败: {e}")
            stop_reason = "error"

        if stop_reason == "target_reached" or accepted >= issues_per_query:
            stop_reason = "target_reached"
            print(f"  ✅ 本词结束: 入库 {accepted}/{issues_per_query}，LLM 新候选 {llm_seen}（已凑满）")
        elif stop_reason == "llm_cap_reached" or llm_seen >= max_llm_candidates:
            stop_reason = "llm_cap_reached"
            print(
                f"  ⚠️ 本词结束: 入库 {accepted}/{issues_per_query}，"
                f"LLM 新候选已达 {llm_seen}/{max_llm_candidates}（未凑满）"
            )
        elif stop_reason == "error":
            print(
                f"  ⚠️ 本词结束: 入库 {accepted}/{issues_per_query}，"
                f"LLM 新候选 {llm_seen}（检索出错）"
            )
        else:
            print(
                f"  ⚠️ 本词结束: 入库 {accepted}/{issues_per_query}，"
                f"LLM 新候选 {llm_seen}（搜索结果耗尽）"
            )

        per_query_stats.append(
            {
                "query": query,
                "accepted": accepted,
                "llm_seen": llm_seen,
                "stop_reason": stop_reason,
            }
        )
        time.sleep(sleep)

    if total_added:
        print(f"\n💾 本轮新增已追加写入 -> {NODE_2_RESULT_FILE}")
        print(f"\n✨ 成功录入 {total_added} 个高价值学术素材。")
    else:
        print("\n⚠️ 未发现高度相关的案例，未执行文件写入。")

    source_result = {"skipped": True}
    if node2_cfg.get("source_download", False) and os.path.exists(NODE_2_RESULT_FILE):
        print("\nℹ️ node_2.source_download=true，自动执行源码下载（也可稍后单独跑 IssueCode_Node 补全）")
        node3_cfg = get_node_config("node_3") or {}
        source_result = ensure_node3_source_codes(
            sleep=float(node3_cfg.get("sleep", sleep)),
        )
    else:
        print("\nℹ️ 源码下载已分离为【IssueCode_Node】：main 菜单选 3 可单独下载/补全（跳过已 True 的条目）")

    print(f"\n{'='*50}")
    print(f"✨ Issue_Node 执行完毕！本次成功录入 {total_added} 个高价值学术素材。")

    return {
        "added_count": total_added,
        "result_file": NODE_2_RESULT_FILE,
        "used_queries": queries,
        "per_query_stats": per_query_stats,
        "source_download": source_result,
        "success": True,
        "topic_profile_file": NODE_1_PROFILE_FILE,
    }

def run_node_3(sleep: float = None) -> Dict[str, Any]:
    """
    节点 3：根据 node_2_result.json 下载/补全相关源码。

    - source_code == True：跳过
    - 无字段或 False：重新拉取完整 Issue 并下载到 node_3_source_code/{行号}/
    网络失败后可单独重跑本节点，无需再跑节点 2 搜索过滤。
    """
    node3_cfg = get_node_config("node_3") or {}
    if sleep is None:
        sleep = float(node3_cfg.get("sleep", 1.0))
    return ensure_node3_source_codes(sleep=sleep)

def _node4_github_headers(accept: str = "application/vnd.github+json") -> Dict[str, str]:
    headers = {"Accept": accept}
    token = get_github_token()
    if token:
        headers["Authorization"] = f"token {token}"
    return headers

def _node4_request_json(
    url: str,
    params: Dict[str, Any] | None = None,
    accept: str = "application/vnd.github+json",
) -> Any:
    """GET GitHub API，返回 JSON；失败返回 None。"""
    import requests

    headers = _node4_github_headers(accept)
    timeout = max(get_github_timeout(), 30)
    try:
        response = requests.get(url, headers=headers, params=params, timeout=timeout)
        if response.status_code == 403:
            wait = _github_cfg.get("rate_limit_wait", 5)
            print(f"    ⚠️ GitHub API 限流，等待 {wait}s...")
            time.sleep(wait)
            response = requests.get(url, headers=headers, params=params, timeout=timeout)
        if response.status_code != 200:
            print(f"    ⚠️ GitHub API 失败 ({response.status_code}): {url}")
            return None
        return response.json()
    except Exception as e:
        print(f"    ⚠️ GitHub API 异常: {str(e)[:100]}")
        return None

def _node4_request_text(
    url: str,
    accept: str = "application/vnd.github.diff",
) -> str:
    """GET GitHub API，返回文本（用于 patch.diff）。"""
    import requests

    headers = _node4_github_headers(accept)
    timeout = max(get_github_timeout(), 60)
    try:
        response = requests.get(url, headers=headers, timeout=timeout)
        if response.status_code == 403:
            wait = _github_cfg.get("rate_limit_wait", 5)
            time.sleep(wait)
            response = requests.get(url, headers=headers, timeout=timeout)
        if response.status_code != 200:
            return ""
        return response.text or ""
    except Exception as e:
        print(f"    ⚠️ 拉取 patch 异常: {str(e)[:80]}")
        return ""

def _node4_get_pr_meta(repository: str, pr_number: int) -> Dict[str, Any]:
    data = _node4_request_json(f"https://api.github.com/repos/{repository}/pulls/{pr_number}")
    if not isinstance(data, dict):
        return {}
    return {
        "merge_commit_sha": (data.get("merge_commit_sha") or "").strip(),
        "html_url": data.get("html_url") or "",
        "merged": bool(data.get("merged")),
        "state": data.get("state") or "",
        "title": data.get("title") or "",
    }

def _node4_list_pr_commits(repository: str, pr_number: int) -> List[Dict[str, Any]]:
    """分页列出 PR commits（sha/message/url/date）。"""
    commits: List[Dict[str, Any]] = []
    page = 1
    while True:
        data = _node4_request_json(
            f"https://api.github.com/repos/{repository}/pulls/{pr_number}/commits",
            params={"per_page": 100, "page": page},
        )
        if not isinstance(data, list) or not data:
            break
        for item in data:
            sha = (item.get("sha") or "").strip()
            if not sha:
                continue
            commit_obj = item.get("commit") or {}
            author = commit_obj.get("author") or {}
            commits.append(
                {
                    "sha": sha,
                    "message": commit_obj.get("message") or "",
                    "url": item.get("html_url") or f"https://github.com/{repository}/commit/{sha}",
                    "author_date": author.get("date") or "",
                    "is_merge_commit": False,
                }
            )
        if len(data) < 100:
            break
        page += 1
    return commits

def _node4_get_commit(repository: str, sha: str) -> Dict[str, Any]:
    """获取单个 commit 详情（message/files/date/url）。"""
    data = _node4_request_json(f"https://api.github.com/repos/{repository}/commits/{sha}")
    if not isinstance(data, dict):
        return {}
    commit_obj = data.get("commit") or {}
    author = commit_obj.get("author") or {}
    files = []
    for f in data.get("files") or []:
        name = (f.get("filename") or "").strip()
        if name:
            files.append(name)
    return {
        "sha": (data.get("sha") or sha).strip(),
        "message": commit_obj.get("message") or "",
        "url": data.get("html_url") or f"https://github.com/{repository}/commit/{sha}",
        "author_date": author.get("date") or "",
        "files": files,
    }

def _node4_collect_from_issue_timeline(
    repository: str,
    issue_number: int,
) -> Tuple[List[Dict[str, Any]], List[int]]:
    """
    从 Issue timeline 收集：
    - referenced / committed 的 commit 摘要
    - cross-referenced 的关联 PR 编号
    若 timeline 不可用，回退 issues/events。
    """
    commits_by_sha: Dict[str, Dict[str, Any]] = {}
    pr_numbers: List[int] = []

    def _ingest_commit(sha: str, message: str = "", url: str = "") -> None:
        sha = (sha or "").strip()
        if not sha or sha in commits_by_sha:
            return
        commits_by_sha[sha] = {
            "sha": sha,
            "message": message or "",
            "url": url or f"https://github.com/{repository}/commit/{sha}",
            "author_date": "",
            "is_merge_commit": False,
        }

    page = 1
    timeline_ok = False
    while True:
        data = _node4_request_json(
            f"https://api.github.com/repos/{repository}/issues/{issue_number}/timeline",
            params={"per_page": 100, "page": page},
            accept="application/vnd.github+json",
        )
        if not isinstance(data, list):
            break
        if not data:
            timeline_ok = timeline_ok or page == 1
            break
        timeline_ok = True
        for event in data:
            if not isinstance(event, dict):
                continue
            etype = event.get("event") or ""
            if etype in ("committed", "referenced") or event.get("commit_id") or event.get("sha"):
                _ingest_commit(
                    event.get("sha") or event.get("commit_id") or "",
                    message=event.get("message") or "",
                    url=event.get("html_url") or "",
                )
            if etype == "closed":
                _ingest_commit(event.get("commit_id") or "")
            if etype == "cross-referenced":
                source = event.get("source") or {}
                issue = source.get("issue") or {}
                if issue.get("pull_request"):
                    num = issue.get("number")
                    if isinstance(num, int) and num not in pr_numbers:
                        pr_numbers.append(num)
        if len(data) < 100:
            break
        page += 1

    if not timeline_ok or (not commits_by_sha and not pr_numbers):
        page = 1
        while True:
            data = _node4_request_json(
                f"https://api.github.com/repos/{repository}/issues/{issue_number}/events",
                params={"per_page": 100, "page": page},
            )
            if not isinstance(data, list) or not data:
                break
            for event in data:
                if not isinstance(event, dict):
                    continue
                _ingest_commit(event.get("commit_id") or "")
            if len(data) < 100:
                break
            page += 1

    return list(commits_by_sha.values()), pr_numbers

def _node4_llm_commit_yes(
    llm_client: OpenAI,
    topic: str,
    keyword: str,
    message: str,
    prompt_template: str,
    message_max_chars: int,
) -> bool:
    msg = (message or "").strip()
    if not msg:
        return False
    if len(msg) > message_max_chars:
        msg = msg[:message_max_chars]
    if prompt_template:
        prompt = prompt_template.format(topic=topic, keyword=keyword, message=msg)
    else:
        prompt = (
            f"判断该 commit message 是否与检索词【{keyword}】和课题【{topic}】直接相关。"
            f"只回答 YES 或 NO。\n\nmessage:\n{msg}"
        )
    try:
        res = llm_client.chat.completions.create(
            model=_llm_cfg.get("model", "deepseek-v4-pro"),
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
        ).choices[0].message.content.strip().upper()
        verdict = res.split()[0] if res else ""
        return verdict == "YES" or res == "YES"
    except Exception as e:
        print(f"    ⚠️ LLM 过滤失败: {e}")
        return False

def _node4_filter_language_files(files: List[str], language: str) -> List[str]:
    ext = get_extension(language).lower()
    kept = []
    for path in files or []:
        p = (path or "").strip()
        if p.lower().endswith(ext):
            kept.append(p)
    return kept


def _node4_files_to_download(files: List[str], language: str) -> List[str]:
    """
    优先下当前 language 的变更文件；若提交里没有该扩展名（例如 JNI 修正在 .c），
    则退回下载该 commit 列出的全部变更文件。
    """
    raw = [(p or "").strip() for p in (files or []) if (p or "").strip()]
    lang_files = _node4_filter_language_files(raw, language)
    return lang_files or raw


def _node4_local_source_rels(local_dir: str) -> List[str]:
    rels: List[str] = []
    if not local_dir or not os.path.isdir(local_dir):
        return rels
    for root, _, names in os.walk(local_dir):
        for name in names:
            if name.startswith(".") or name == "patch.diff":
                continue
            full = os.path.join(root, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, local_dir).replace("\\", "/")
            rels.append(rel)
    return rels


def _node4_commit_has_local_source(commit: Dict[str, Any]) -> bool:
    """本地是否已有该 commit 的源码文件（patch.diff 不算）。"""
    local_dir = str(commit.get("local_dir") or "")
    downloaded = [str(p).strip() for p in (commit.get("downloaded_files") or []) if str(p).strip()]
    if downloaded and local_dir:
        return all(
            os.path.isfile(os.path.join(local_dir, p.lstrip("./")))
            for p in downloaded
        )
    return bool(_node4_local_source_rels(local_dir))


def _node4_record_needs_source_retry(record: Dict[str, Any]) -> bool:
    """已有 commit 记录，但至少一条还没落到本地源码 → 与节点 3 一样应补下。"""
    commits = record.get("commits") or []
    if not isinstance(commits, list) or not commits:
        return False
    return any(not _node4_commit_has_local_source(c) for c in commits if isinstance(c, dict))

def _node4_download_commit_assets(
    repository: str,
    sha: str,
    files: List[str],
    language: str,
    save_patch: bool,
    sleep: float,
) -> Dict[str, Any]:
    """
    下载语言源码到 node_4_source_code/{sha}/（保留相对路径），可选保存 patch.diff。
    返回 source_code / has_patch / local_dir / downloaded_files。
    """
    import requests

    dest_dir = os.path.join(NODE_4_SOURCE_DIR, sha)
    os.makedirs(dest_dir, exist_ok=True)
    lang_only = _node4_filter_language_files(files, language)
    lang_files = _node4_files_to_download(files, language)
    if lang_files and not lang_only:
        print(
            f"    ℹ️ 提交无 {get_extension(language)} 变更，改为下载 "
            f"{len(lang_files)} 个变更文件"
        )
    downloaded: List[str] = []

    github_token = get_github_token()
    headers = {"Accept": "application/vnd.github.v3.raw"}
    if github_token:
        headers["Authorization"] = f"token {github_token}"
    timeout = get_github_timeout()

    for rel in lang_files:
        rel = (rel or "").strip().lstrip("./")
        if not rel or ".." in rel:
            continue
        api_url = f"https://api.github.com/repos/{repository}/contents/{rel}"
        try:
            response = requests.get(
                api_url, headers=headers, params={"ref": sha}, timeout=timeout
            )
            if response.status_code == 404:
                response = requests.get(api_url, headers=headers, timeout=timeout)
            if response.status_code == 403:
                time.sleep(_github_cfg.get("rate_limit_wait", 5))
                response = requests.get(
                    api_url, headers=headers, params={"ref": sha}, timeout=timeout
                )
            if response.status_code != 200:
                print(f"    ⚠️ 下载失败 ({response.status_code}): {rel}")
                time.sleep(max(0.15, sleep * 0.25))
                continue
            local_path = os.path.join(dest_dir, rel)
            parent = os.path.dirname(local_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(local_path, "w", encoding="utf-8", errors="replace") as f:
                f.write(response.text)
            downloaded.append(rel)
            print(f"    ✅ 源码 -> {rel}")
        except Exception as e:
            print(f"    ⚠️ 下载异常 {rel}: {str(e)[:80]}")
        time.sleep(max(0.15, sleep * 0.25))

    has_patch = False
    if save_patch:
        patch_text = _node4_request_text(
            f"https://api.github.com/repos/{repository}/commits/{sha}",
            accept="application/vnd.github.diff",
        )
        if patch_text.strip():
            patch_path = os.path.join(dest_dir, "patch.diff")
            with open(patch_path, "w", encoding="utf-8", errors="replace") as f:
                f.write(patch_text)
            has_patch = True
            print("    ✅ 已保存 patch.diff")

    return {
        "source_code": len(downloaded) >= 1,
        "has_patch": has_patch,
        "local_dir": dest_dir,
        "downloaded_files": downloaded,
        "language_files": lang_files,
    }

def _node4_enrich_and_select_commits(
    llm_client: OpenAI,
    repository: str,
    topic: str,
    keyword: str,
    candidates: List[Dict[str, Any]],
    merge_commit_sha: str,
    prompt_template: str,
    message_max_chars: int,
    sleep: float,
) -> Tuple[List[Dict[str, Any]], str]:
    """
    按 M1/B 策略筛选：
    - 有 merge_commit_sha：先滤 merge；YES 则只收它；NO 则退回全量候选过滤
    - 无 merge：对所有候选做 message 过滤，全收 YES
    返回 (selected_raw_commits, note)
    """
    # 先补全缺 message 的候选
    enriched: List[Dict[str, Any]] = []
    seen = set()
    for c in candidates:
        sha = (c.get("sha") or "").strip()
        if not sha or sha in seen:
            continue
        seen.add(sha)
        detail = dict(c)
        if not (detail.get("message") or "").strip() or "files" not in detail:
            full = _node4_get_commit(repository, sha)
            time.sleep(sleep)
            if full:
                detail["message"] = full.get("message") or detail.get("message") or ""
                detail["url"] = full.get("url") or detail.get("url") or ""
                detail["author_date"] = full.get("author_date") or detail.get("author_date") or ""
                detail["files"] = full.get("files") or detail.get("files") or []
            else:
                detail.setdefault("files", [])
        enriched.append(detail)

    merge_sha = (merge_commit_sha or "").strip()
    if merge_sha:
        merge_detail = next((x for x in enriched if x.get("sha") == merge_sha), None)
        if merge_detail is None:
            merge_detail = _node4_get_commit(repository, merge_sha)
            time.sleep(sleep)
            if merge_detail:
                merge_detail["is_merge_commit"] = True
                enriched.insert(0, merge_detail)
        else:
            merge_detail["is_merge_commit"] = True

        if merge_detail and (merge_detail.get("message") or "").strip():
            print(f"    🔎 优先检查 merge commit: {merge_sha[:12]}...")
            ok = _node4_llm_commit_yes(
                llm_client, topic, keyword, merge_detail.get("message", ""),
                prompt_template, message_max_chars,
            )
            time.sleep(sleep)
            if ok:
                print("    ✅ merge commit 过闸，按 1 条最终合并 commit 收录")
                return [merge_detail], "selected_merge_commit"
            print("    ℹ️ merge commit 未过闸（M1），改为过滤全部候选")
        else:
            print("    ℹ️ 无法获取 merge commit message，改为过滤全部候选")

    selected: List[Dict[str, Any]] = []
    for detail in enriched:
        sha = detail.get("sha", "")
        msg = detail.get("message") or ""
        print(f"    🔎 过滤 commit {sha[:12]}... | {msg.splitlines()[0][:80] if msg else '(empty)'}")
        ok = _node4_llm_commit_yes(
            llm_client, topic, keyword, msg, prompt_template, message_max_chars,
        )
        time.sleep(sleep)
        if ok:
            print("       ✅ YES")
            selected.append(detail)
        else:
            print("       ❌ NO")
    return selected, ("selected_all_qualified" if selected else "no_qualified_commit")

def _node4_build_record(
    issue: Dict[str, Any],
    source: str,
    status: str,
    commits_payload: List[Dict[str, Any]],
    associated_pr: str | None = None,
) -> Dict[str, Any]:
    return {
        "linked_node1_url": issue.get("url") or "",  # 历史键名；值为节点 2 的 Issue/PR URL
        "repository": issue.get("repository") or "",
        "matched_query": issue.get("matched_query") or "",
        "source": source,
        "status": status,
        "associated_pr": associated_pr,
        "commits": commits_payload,
    }

def run_node_4(
    topic: str | None = None,
    language: str | None = None,
    sleep: float | None = None,
    **kwargs,
) -> Dict[str, Any]:
    """
    节点 4：从 node_2_result.json 的 Issue/PR 反查相关提交，写入独立提交库。

    - 一条 Issue/PR → commit 库一条记录（commits 数组可含多条）
    - 优先 PR.merge_commit_sha；不过闸则退回全量 YES（M1）
    - 按 linked_node1_url 去重；源码未落地的记录重跑时只补下载（同节点 3）
    - 源码：node_4_source_code/{sha}/ + 可选 patch.diff
    """
    print(f"\n{'='*60}")
    print(f"🚀 启动 Commit_Node | 从 Issue/PR 反查提交入库")
    print(f"{'='*60}")

    node4_cfg = get_node_config("node_4") or {}
    if sleep is None:
        sleep = float(kwargs.get("sleep", node4_cfg.get("sleep", 1.0)))
    save_patch = bool(kwargs.get("save_patch", node4_cfg.get("save_patch", True)))
    message_max_chars = int(
        kwargs.get("message_max_chars", node4_cfg.get("message_max_chars", 4000))
    )
    if topic is None:
        topic = get_config().get("defaults", {}).get(
            "topic", "ThreadLocal misuse in Java thread pools"
        )
    if language is None:
        language = get_config().get("defaults", {}).get("language", "Java")

    if not os.path.exists(NODE_2_RESULT_FILE):
        print(f"❌ 未找到 {NODE_2_RESULT_FILE}，请先运行 Issue_Node")
        return {"success": False, "error": "node_2_result.json 不存在"}

    issues: List[Dict[str, Any]] = []
    with open(NODE_2_RESULT_FILE, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    issues.append(json.loads(line.strip()))
                except json.JSONDecodeError:
                    continue
    if not issues:
        print("⚠️ node_2_result.json 为空")
        return {"success": True, "total": 0, "added": 0, "skipped": 0}

    node4_records: List[Dict[str, Any]] = []
    records_by_url: Dict[str, Dict[str, Any]] = {}
    if os.path.exists(NODE_4_COMMITS_FILE):
        loaded: List[Dict[str, Any]] = []
        with open(NODE_4_COMMITS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    loaded.append(json.loads(line.strip()))
                except json.JSONDecodeError:
                    continue
        for row in loaded:
            u = str(row.get("linked_node1_url") or "")
            if u and u in records_by_url:
                node4_records[node4_records.index(records_by_url[u])] = row
                records_by_url[u] = row
                continue
            node4_records.append(row)
            if u:
                records_by_url[u] = row
        print(
            f"💾 已加载历史 commit 库 {len(node4_records)} 条 "
            f"（源码未落地的将补下，不整条跳过）"
        )

    llm_client = _get_llm_client()
    prompt_template = _load_prompt("node_4_commit_filter_prompt.txt")
    os.makedirs(NODE_4_SOURCE_DIR, exist_ok=True)

    stats = {
        "total": len(issues),
        "skipped": 0,
        "retried_source": 0,
        "added": 0,
        "ok": 0,
        "no_commit_found": 0,
        "no_qualified_commit": 0,
        "commits_saved": 0,
        "with_source_code": 0,
        "with_patch": 0,
    }
    per_issue_notes: List[str] = []

    print(f"⚙️ topic={topic}")
    print(f"⚙️ language={language}（优先 {get_extension(language)}；提交里没有则下载全部变更文件）")
    print(f"⚙️ save_patch={save_patch}")

    def _persist_node4() -> None:
        _write_jsonl(NODE_4_COMMITS_FILE, node4_records)

    def _upsert_node4_record(record: Dict[str, Any]) -> None:
        u = str(record.get("linked_node1_url") or "")
        if u and u in records_by_url:
            old = records_by_url[u]
            replaced = False
            for i, row in enumerate(node4_records):
                if row is old:
                    node4_records[i] = record
                    replaced = True
                    break
            if not replaced:
                node4_records.append(record)
        else:
            node4_records.append(record)
        if u:
            records_by_url[u] = record
        _persist_node4()

    for idx, issue in enumerate(issues, 1):
        url = issue.get("url") or ""
        title = issue.get("title") or ""
        keyword = issue.get("matched_query") or ""
        print(f"\n—— [{idx}/{len(issues)}] {title[:80]}")
        print(f"   URL: {url}")
        print(f"   keyword: {keyword}")

        if not url:
            print("   ⚠️ 无 URL，跳过")
            continue

        existing = records_by_url.get(url)
        if existing is not None:
            if not _node4_record_needs_source_retry(existing):
                print("   ⏭️ 已有记录且本地源码齐全，跳过")
                stats["skipped"] += 1
                continue
            print("   🔄 已有 commit，但本地源码缺失/为空，补下源码（不重查 GitHub）")
            repo = existing.get("repository") or issue.get("repository") or ""
            updated_commits: List[Dict[str, Any]] = []
            filled = 0
            for commit in existing.get("commits") or []:
                if not isinstance(commit, dict):
                    continue
                if _node4_commit_has_local_source(commit):
                    print(f"   ⏭️ commit {(commit.get('sha') or '')[:12]} 本地已有源码")
                    updated_commits.append(commit)
                    continue
                sha = commit.get("sha") or ""
                files = commit.get("files") or []
                print(f"   📥 补下 commit {sha[:12]} ...")
                assets = _node4_download_commit_assets(
                    repository=repo,
                    sha=sha,
                    files=files,
                    language=language,
                    save_patch=save_patch,
                    sleep=sleep,
                )
                commit = {
                    **commit,
                    "source_code": assets["source_code"],
                    "has_patch": assets["has_patch"] or bool(commit.get("has_patch")),
                    "local_dir": assets["local_dir"] or commit.get("local_dir") or "",
                    "downloaded_files": assets["downloaded_files"],
                }
                updated_commits.append(commit)
                if assets["source_code"]:
                    filled += 1
                    stats["with_source_code"] += 1
                if assets["has_patch"]:
                    stats["with_patch"] += 1
            existing = {**existing, "commits": updated_commits}
            _upsert_node4_record(existing)
            stats["retried_source"] += 1
            per_issue_notes.append(
                f"- [{idx}] 补下源码 commits={len(updated_commits)} filled={filled}"
            )
            print(f"   ✅ 补下完成 source_ok={filled}/{len(updated_commits)}")
            continue

        parsed = _parse_github_issue_url(url)
        repository = parsed.get("repository") or issue.get("repository") or ""
        number = parsed.get("number")
        is_pr = bool(parsed.get("is_pr"))
        if not repository or not number:
            print("   ⚠️ 无法解析仓库/编号，记为 no_commit_found")
            record = _node4_build_record(
                {**issue, "repository": repository},
                source="from_pr" if is_pr else "from_issue",
                status="no_commit_found",
                commits_payload=[],
            )
            _upsert_node4_record(record)
            stats["added"] += 1
            stats["no_commit_found"] += 1
            per_issue_notes.append(f"- [{idx}] 无法解析 URL → `no_commit_found`")
            continue

        issue = {**issue, "repository": repository}
        source = "from_pr" if is_pr else "from_issue"
        associated_pr = None
        candidates: List[Dict[str, Any]] = []
        merge_sha = ""

        if is_pr:
            print(f"   🔀 PR #{number}：拉取 commits")
            meta = _node4_get_pr_meta(repository, int(number))
            time.sleep(sleep)
            merge_sha = meta.get("merge_commit_sha") or ""
            associated_pr = meta.get("html_url") or url
            candidates = _node4_list_pr_commits(repository, int(number))
            time.sleep(sleep)
            print(f"   📋 PR commits={len(candidates)} | merge_sha={merge_sha[:12] if merge_sha else '-'}")
        else:
            print(f"   🐞 Issue #{number}：timeline + 关联 PR")
            timeline_commits, pr_nums = _node4_collect_from_issue_timeline(
                repository, int(number)
            )
            time.sleep(sleep)
            candidates.extend(timeline_commits)
            print(f"   📋 timeline commits={len(timeline_commits)} | linked PRs={pr_nums}")
            for prn in pr_nums:
                meta = _node4_get_pr_meta(repository, int(prn))
                time.sleep(sleep)
                if not associated_pr:
                    associated_pr = meta.get("html_url") or None
                if not merge_sha and meta.get("merge_commit_sha"):
                    merge_sha = meta.get("merge_commit_sha") or ""
                pr_commits = _node4_list_pr_commits(repository, int(prn))
                time.sleep(sleep)
                candidates.extend(pr_commits)
                print(f"   📋 PR #{prn} commits={len(pr_commits)}")

        # sha 去重
        uniq: Dict[str, Dict[str, Any]] = {}
        for c in candidates:
            sha = (c.get("sha") or "").strip()
            if sha and sha not in uniq:
                uniq[sha] = c
        candidates = list(uniq.values())

        if not candidates and not merge_sha:
            print("   📭 未挂到任何 commit → no_commit_found")
            record = _node4_build_record(
                issue, source=source, status="no_commit_found",
                commits_payload=[], associated_pr=associated_pr,
            )
            _upsert_node4_record(record)
            stats["added"] += 1
            stats["no_commit_found"] += 1
            per_issue_notes.append(f"- [{idx}] {repository}#{number} → `no_commit_found`")
            continue

        selected, note = _node4_enrich_and_select_commits(
            llm_client=llm_client,
            repository=repository,
            topic=topic,
            keyword=keyword or topic,
            candidates=candidates,
            merge_commit_sha=merge_sha,
            prompt_template=prompt_template,
            message_max_chars=message_max_chars,
            sleep=sleep,
        )

        commits_payload: List[Dict[str, Any]] = []
        for detail in selected:
            sha = detail.get("sha") or ""
            files = detail.get("files") or []
            if not files:
                full = _node4_get_commit(repository, sha)
                time.sleep(sleep)
                if full:
                    files = full.get("files") or []
                    detail["files"] = files
                    detail["message"] = detail.get("message") or full.get("message") or ""
                    detail["author_date"] = detail.get("author_date") or full.get("author_date") or ""
                    detail["url"] = detail.get("url") or full.get("url") or ""

            assets = _node4_download_commit_assets(
                repository=repository,
                sha=sha,
                files=files,
                language=language,
                save_patch=save_patch,
                sleep=sleep,
            )
            commits_payload.append(
                {
                    "sha": sha,
                    "url": detail.get("url") or "",
                    "message": detail.get("message") or "",
                    "author_date": detail.get("author_date") or "",
                    "files": files,
                    "is_merge_commit": bool(detail.get("is_merge_commit")),
                    "source_code": assets["source_code"],
                    "has_patch": assets["has_patch"],
                    "local_dir": assets["local_dir"],
                    "downloaded_files": assets["downloaded_files"],
                }
            )
            stats["commits_saved"] += 1
            if assets["source_code"]:
                stats["with_source_code"] += 1
            if assets["has_patch"]:
                stats["with_patch"] += 1
            print(
                f"   💾 commit {sha[:12]} source_code={assets['source_code']} "
                f"has_patch={assets['has_patch']} files={len(assets['downloaded_files'])}"
            )

        if commits_payload:
            status = "ok"
            stats["ok"] += 1
        else:
            status = "no_qualified_commit"
            stats["no_qualified_commit"] += 1

        record = _node4_build_record(
            issue,
            source=source,
            status=status,
            commits_payload=commits_payload,
            associated_pr=associated_pr,
        )
        _upsert_node4_record(record)
        stats["added"] += 1
        per_issue_notes.append(
            f"- [{idx}] {repository}#{number} → `{status}` "
            f"(commits={len(commits_payload)}, note={note})"
        )
        print(f"   ✅ 写入记录 status={status} commits={len(commits_payload)}")

    # 统计报告
    report_lines = [
        "# Commit_Node 统计报告",
        "",
        f"- topic: `{topic}`",
        f"- language: `{language}`",
        f"- 输入 Issue/PR 总数: **{stats['total']}**",
        f"- 本轮跳过（源码已齐全）: **{stats['skipped']}**",
        f"- 本轮补下源码: **{stats['retried_source']}**",
        f"- 本轮新增记录: **{stats['added']}**",
        f"- status=ok: **{stats['ok']}**",
        f"- status=no_commit_found: **{stats['no_commit_found']}**",
        f"- status=no_qualified_commit: **{stats['no_qualified_commit']}**",
        f"- 入库 commit 条数: **{stats['commits_saved']}**",
        f"- 成功下载源码的 commit: **{stats['with_source_code']}**",
        f"- 保存 patch.diff 的 commit: **{stats['with_patch']}**",
        "",
        "## 逐条结果",
        "",
    ]
    report_lines.extend(per_issue_notes or ["- （无新增）"])
    report_lines.extend(
        [
            "",
            "## 产物路径",
            "",
            f"- Commit 库: `{NODE_4_COMMITS_FILE}`",
            f"- 源码目录: `{NODE_4_SOURCE_DIR}/{{sha}}/`",
            f"- 本报告: `{NODE_4_REPORT_FILE}`",
            "",
        ]
    )
    with open(NODE_4_REPORT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(report_lines))

    print(f"\n📊 Commit_Node 汇总:")
    print(f"   总 Issue/PR: {stats['total']}")
    print(f"   跳过: {stats['skipped']}")
    print(f"   新增记录: {stats['added']}")
    print(f"   ok / no_commit_found / no_qualified: "
          f"{stats['ok']} / {stats['no_commit_found']} / {stats['no_qualified_commit']}")
    print(f"   commits 入库: {stats['commits_saved']} "
          f"(源码 {stats['with_source_code']} / patch {stats['with_patch']})")
    print(f"💾 Commit 库 -> {NODE_4_COMMITS_FILE}")
    print(f"📝 报告 -> {NODE_4_REPORT_FILE}")
    print(f"\n✨ Commit_Node 执行完毕！")

    return {
        "success": True,
        "result_file": NODE_4_COMMITS_FILE,
        "report_file": NODE_4_REPORT_FILE,
        "source_code_dir": NODE_4_SOURCE_DIR,
        **stats,
    }

def _parse_github_issue_url(url: str) -> Dict[str, Any]:
    """从 GitHub Issue/PR URL 解析 owner/repo/number/是否为 PR。"""
    if not url:
        return {}
    match = re.search(
        r"github\.com/([^/]+)/([^/]+)/(issues|pull|pulls)/(\d+)",
        url,
    )
    if not match:
        return {}
    owner, repo, kind, number = match.groups()
    return {
        "repository": f"{owner}/{repo}",
        "number": int(number),
        "is_pr": kind in ("pull", "pulls"),
    }

def fetch_full_issue_from_url(url: str) -> Dict[str, Any]:
    """
    通过 URL 调用 GitHub API 获取 Issue/PR 的完整信息（完整 body，非本地截断）。
    GitHub 中 PR 也可通过 issues API 读取标题与 body。
    """
    import requests

    parsed = _parse_github_issue_url(url)
    if not parsed:
        print(f"    ⚠️ 无法解析 URL: {url}")
        return {}

    repository = parsed["repository"]
    number = parsed["number"]
    github_token = get_github_token()
    api_url = f"https://api.github.com/repos/{repository}/issues/{number}"
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"token {github_token}"

    timeout = get_github_timeout()
    try:
        response = requests.get(api_url, headers=headers, timeout=timeout)
        if response.status_code == 403:
            wait = _github_cfg.get("rate_limit_wait", 5)
            print(f"    ⚠️ GitHub API 限流，等待 {wait}s 后重试...")
            time.sleep(wait)
            response = requests.get(api_url, headers=headers, timeout=timeout)
        if response.status_code != 200:
            print(f"    ⚠️ 获取 Issue/PR 失败 (状态码: {response.status_code}): {url}")
            return {}
        data = response.json()
        return {
            "title": data.get("title") or "",
            "body": data.get("body") or "",
            "repository": repository,
            "number": number,
            "is_pr": parsed["is_pr"] or bool(data.get("pull_request")),
            "url": data.get("html_url") or url,
        }
    except Exception as e:
        print(f"    ⚠️ 获取 Issue/PR 异常: {str(e)[:80]}")
        return {}

def llm_extract_files_for_node3(title: str, issue_body: str) -> List[str]:
    """用 LLM 从完整 Issue/PR body 中提取相关源文件路径/文件名。"""
    base_prompt = _load_prompt("node_3_extract_files_prompt.txt")
    if not base_prompt:
        print("    ⚠️ 未找到 node_3_extract_files_prompt.txt，跳过 LLM 提取")
        return []

    # 完整 body 可能很长，保留足够上下文（非 node_2_result.json 里的截断字段）
    body_for_llm = issue_body if issue_body else ""
    max_body = int(get_node_config("node_2").get("extract_body_max_chars", 20000))
    if len(body_for_llm) > max_body:
        body_for_llm = body_for_llm[:max_body]

    prompt = (
        base_prompt
        .replace("{title}", title or "")
        .replace("{issue_body}", body_for_llm)
    )

    llm_client = _get_llm_client()
    model = _llm_cfg.get("model", "deepseek-v4-pro")
    try:
        response = llm_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "你是代码安全分析专家，只输出 JSON 数组，不要解释。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
            max_tokens=get_node_llm_max_tokens("search", 4000),
        )
        raw = (response.choices[0].message.content or "").strip()
        raw = raw.replace("```json", "").replace("```", "").strip()
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return []
        paths = []
        for item in parsed:
            if isinstance(item, dict):
                path = (item.get("path") or item.get("filename") or "").strip()
            else:
                path = str(item).strip()
            if path and path not in paths:
                paths.append(path)
        return paths
    except json.JSONDecodeError as e:
        print(f"    ⚠️ LLM 文件列表 JSON 解析失败: {e}")
        return []
    except Exception as e:
        print(f"    ⚠️ LLM 提取相关文件失败: {str(e)[:80]}")
        return []

def search_github_repo_for_filename(repository: str, filename: str) -> str:
    """在仓库中按文件名搜索，返回完整 path；失败返回空串。"""
    import requests

    filename = os.path.basename(filename.strip())
    if not filename:
        return ""

    github_token = get_github_token()
    search_url = "https://api.github.com/search/code"
    params = {"q": f"repo:{repository} filename:{filename}", "per_page": 5}
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"token {github_token}"

    try:
        response = requests.get(
            search_url, params=params, headers=headers, timeout=get_github_timeout()
        )
        if response.status_code == 403:
            time.sleep(_github_cfg.get("rate_limit_wait", 5))
            response = requests.get(
                search_url, params=params, headers=headers, timeout=get_github_timeout()
            )
        if response.status_code != 200:
            print(f"    ⚠️ Code Search 失败 (状态码: {response.status_code}): {filename}")
            return ""
        items = response.json().get("items") or []
        # 优先精确文件名匹配
        for item in items:
            path = item.get("path") or ""
            if os.path.basename(path) == filename:
                return path
        if items:
            return items[0].get("path") or ""
    except Exception as e:
        print(f"    ⚠️ Code Search 异常: {str(e)[:50]}")
    return ""

def resolve_and_download_to_issue_dir(
    repository: str,
    candidate_path: str,
    issue_dir: str,
) -> str:
    """
    解析候选路径（完整路径或仅文件名），从默认分支下载到 issue 行号目录（扁平文件名）。
    成功返回本地路径，失败返回空串。
    """
    import requests

    candidate_path = (candidate_path or "").strip().lstrip("./")
    if not candidate_path or ".." in candidate_path:
        return ""

    github_token = get_github_token()
    headers = {"Accept": "application/vnd.github.v3.raw"}
    if github_token:
        headers["Authorization"] = f"token {github_token}"

    def _try_download(repo_path: str) -> str:
        api_url = f"https://api.github.com/repos/{repository}/contents/{repo_path}"
        try:
            response = requests.get(api_url, headers=headers, timeout=get_github_timeout())
            if response.status_code == 404:
                return ""
            if response.status_code == 403:
                time.sleep(_github_cfg.get("rate_limit_wait", 5))
                response = requests.get(api_url, headers=headers, timeout=get_github_timeout())
            if response.status_code != 200:
                print(f"    ⚠️ 下载失败 ({response.status_code}): {repository}/{repo_path}")
                return ""

            os.makedirs(issue_dir, exist_ok=True)
            local_name = os.path.basename(repo_path)
            local_path = os.path.join(issue_dir, local_name)
            # 扁平目录重名时用路径下划线形式避免覆盖
            if os.path.exists(local_path):
                alt_name = repo_path.replace("/", "_")
                local_path = os.path.join(issue_dir, alt_name)

            with open(local_path, "w", encoding="utf-8", errors="replace") as f:
                f.write(response.text)
            return local_path
        except Exception as e:
            print(f"    ⚠️ 下载异常: {repository}/{repo_path} - {str(e)[:50]}")
            return ""

    # 1) 像完整路径：先直接下
    if "/" in candidate_path:
        local = _try_download(candidate_path)
        if local:
            return local
        # 失败则按文件名再搜
        found = search_github_repo_for_filename(repository, os.path.basename(candidate_path))
        if found and found != candidate_path:
            return _try_download(found)
        return ""

    # 2) 仅文件名：Code Search 补全路径后再下
    found = search_github_repo_for_filename(repository, candidate_path)
    if found:
        return _try_download(found)
    # 偶发根目录文件
    return _try_download(candidate_path)

def get_pr_changed_files(repository: str, pr_number: int) -> List[str]:
    """获取 PR 变更的文件列表（全部分页）。节点 3 下载源码时与 LLM 提取结果合并。"""
    import requests

    github_token = get_github_token()
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"token {github_token}"

    all_files: List[str] = []
    page = 1
    timeout = max(get_github_timeout(), 30)

    try:
        while True:
            api_url = f"https://api.github.com/repos/{repository}/pulls/{pr_number}/files"
            response = requests.get(
                api_url,
                headers=headers,
                params={"per_page": 100, "page": page},
                timeout=timeout,
            )
            if response.status_code == 403:
                print("    ⚠️ GitHub API 速率限制，等待重试...")
                time.sleep(_github_cfg.get("rate_limit_wait", 5))
                response = requests.get(
                    api_url,
                    headers=headers,
                    params={"per_page": 100, "page": page},
                    timeout=timeout,
                )
            if response.status_code != 200:
                print(f"    ⚠️ 获取 PR 文件失败 (状态码: {response.status_code})")
                break
            files = response.json()
            if not isinstance(files, list) or not files:
                break
            for f in files:
                name = f.get("filename") or ""
                if name and name not in all_files:
                    all_files.append(name)
            if len(files) < 100:
                break
            page += 1
    except Exception as e:
        print(f"    ⚠️ 获取 PR 文件异常: {str(e)[:50]}")

    return all_files

def ensure_node3_source_codes(sleep: float = 1.0) -> Dict[str, Any]:
    """
    扫描 node_2_result.json：
    - source_code == True 且 node_3_source_code/{行号}/ 已有文件：跳过
    - True 但目录缺失/为空，或无字段/False：重新拉取完整 Issue 并下载
    - 至少成功 1 个文件 → source_code=True，否则 False
    最后整文件写回 jsonl。
    """
    print(f"\n{'='*60}")
    print(f"📥 IssueCode_Node | 下载/补全 Issue 相关源码")
    print(f"{'='*60}")

    if not os.path.exists(NODE_2_RESULT_FILE):
        print("❌ 未找到 node_2_result.json")
        return {"success": False, "error": "node_2_result.json 不存在"}

    issues: List[Dict[str, Any]] = []
    with open(NODE_2_RESULT_FILE, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    issues.append(json.loads(line.strip()))
                except json.JSONDecodeError:
                    continue

    if not issues:
        print("⚠️ node_2_result.json 为空，跳过源码下载")
        return {"success": True, "total": 0, "downloaded_issues": 0, "skipped": 0}

    os.makedirs(NODE_3_SOURCE_DIR, exist_ok=True)

    skipped = 0
    newly_true = 0
    still_false = 0

    for line_no, issue in enumerate(issues, start=1):
        title = issue.get("title", "")
        url = issue.get("url", "")
        print(f"\n—— [{line_no}/{len(issues)}] {title[:80]}")

        issue_dir = os.path.join(NODE_3_SOURCE_DIR, str(line_no))
        has_local_files = os.path.isdir(issue_dir) and any(
            os.path.isfile(os.path.join(issue_dir, name))
            and not name.startswith(".")
            for name in os.listdir(issue_dir)
        )
        if issue.get("source_code") is True and has_local_files:
            print("   ⏭️ source_code=True 且本地已有文件，跳过")
            skipped += 1
            continue
        if issue.get("source_code") is True and not has_local_files:
            print("   🔄 source_code=True 但本地目录缺失/为空，重新下载")

        # 无字段、False，或 True 但文件已丢：尝试（重新）下载
        full = fetch_full_issue_from_url(url)
        if not full:
            # 回退：用条目里的 repository + 截断 body（仍尽量跑 LLM，但优先完整 API）
            print("   ⚠️ 无法通过 API 获取完整 Issue，跳过本条下载")
            issue["source_code"] = False
            still_false += 1
            time.sleep(sleep)
            continue

        repository = full.get("repository") or issue.get("repository") or ""
        full_body = full.get("body") or ""
        full_title = full.get("title") or title

        print(f"   📄 已获取完整描述 ({len(full_body)} 字符)，仓库: {repository}")

        candidate_paths: List[str] = []
        llm_paths = llm_extract_files_for_node3(full_title, full_body)
        for p in llm_paths:
            if p not in candidate_paths:
                candidate_paths.append(p)
        print(f"   🤖 LLM 提取 {len(llm_paths)} 个候选文件")

        if full.get("is_pr"):
            parsed = _parse_github_issue_url(url)
            pr_number = parsed.get("number") or full.get("number")
            if repository and pr_number:
                print(f"   🔀 合并 PR #{pr_number} 变更文件...")
                pr_files = get_pr_changed_files(repository, int(pr_number))
                for p in pr_files:
                    if p not in candidate_paths:
                        candidate_paths.append(p)
                print(f"   📋 PR 变更文件 {len(pr_files)} 个；合并后候选 {len(candidate_paths)} 个")

        if not candidate_paths:
            print("   ⚠️ 未找到可下载的相关文件")
            issue["source_code"] = False
            still_false += 1
            time.sleep(sleep)
            continue

        success = 0
        for cand in candidate_paths:
            print(f"   📥 下载: {cand}")
            local = resolve_and_download_to_issue_dir(repository, cand, issue_dir)
            if local:
                success += 1
                print(f"   ✅ -> {local}")
            else:
                print(f"   ❌ 失败: {cand}")
            time.sleep(max(0.2, sleep * 0.3))

        # 宽松标准：至少 1 个成功即为 True
        ok = success >= 1
        issue["source_code"] = ok
        if ok:
            newly_true += 1
            print(f"   ✅ source_code=True（成功 {success}/{len(candidate_paths)}）")
        else:
            still_false += 1
            print(f"   ❌ source_code=False（成功 0/{len(candidate_paths)}）")

        time.sleep(sleep)

    with open(NODE_2_RESULT_FILE, "w", encoding="utf-8") as f:
        for issue in issues:
            f.write(json.dumps(issue, ensure_ascii=False) + "\n")

    print(f"\n📊 源码下载汇总:")
    print(f"   总条目: {len(issues)}")
    print(f"   跳过(已 True): {skipped}")
    print(f"   本轮标为 True: {newly_true}")
    print(f"   本轮仍为 False: {still_false}")
    print(f"   目录: {NODE_3_SOURCE_DIR}/{{行号}}/")
    print(f"💾 已写回 -> {NODE_2_RESULT_FILE}")

    return {
        "success": True,
        "total": len(issues),
        "skipped": skipped,
        "newly_true": newly_true,
        "still_false": still_false,
        "source_code_dir": NODE_3_SOURCE_DIR,
    }

def _format_source_files_for_prompt(source_files: list[dict[str, str]]) -> str:
    """将源码文件格式化进 LLM 语料。"""
    if not source_files:
        return "Source files: （未找到或未成功下载，基于 Issue 文本分析）\n"

    chunks = [f"Source files ({len(source_files)}):"]
    for source in source_files:
        rel_path = source.get("relative_path", "")
        content = source.get("content", "")
        chunks.append(
            f"\n```file:{rel_path}\n{content}\n```"
        )
    return "\n".join(chunks) + "\n"


def _print_flush(msg: str) -> None:
    print(msg, flush=True)

def _llm_call_with_wait(label: str, fn):
    """阻塞等 LLM 时每 15s 打一次心跳，避免看起来像卡死。"""
    stop = threading.Event()
    started = time.time()

    def _beat() -> None:
        while not stop.wait(15):
            elapsed = int(time.time() - started)
            _print_flush(f"   … {label}仍在等待 LLM（已 {elapsed}s）")

    _print_flush(f"   ⏳ {label}：正在请求 LLM…")
    thread = threading.Thread(target=_beat, daemon=True)
    thread.start()
    try:
        return fn()
    finally:
        stop.set()
        elapsed = int(time.time() - started)
        _print_flush(f"   ✅ {label}：LLM 已返回（耗时 {elapsed}s）")

def _compact_facts_for_rule_synthesis(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stage2 只送归纳所需字段；不改磁盘上的 case facts 文件。"""
    keep = (
        "case_id",
        "repository",
        "title",
        "root_cause_summary",
        "bug_mechanism",
        "trigger_context",
        "bad_api_usage",
        "cleanup_or_propagation_expectation",
        "missing_or_wrong_behavior",
        "relevant_methods",
        "relevant_types",
        "fix_signal",
        "confidence",
    )
    compacted = []
    for fact in facts:
        compacted.append({k: fact.get(k) for k in keep if k in fact})
    return compacted


def _synthesize_node6_rules_from_facts(
    llm_client: OpenAI,
    facts: list[dict[str, Any]],
    prompt_filename: str = "node_6_rule_synthesis_prompt.txt",
) -> str:
    """基于逐案例 facts 汇总最终规则 JSON 数组字符串；解析失败会按配置重试。"""
    compact_facts = _compact_facts_for_rule_synthesis(facts)
    facts_json = json.dumps(compact_facts, ensure_ascii=False, indent=2)
    prompt_tmpl = _load_prompt(prompt_filename)
    if prompt_tmpl:
        user_prompt = prompt_tmpl.replace("{case_facts}", facts_json)
    else:
        user_prompt = f"""请根据以下 case facts 归纳误用模式规则 JSON 数组。

{facts_json}

[START_JSON]
(JSON 数组)
[END_JSON]
"""

    llm_cfg = get_llm_config()
    model = llm_cfg.get("model", "deepseek-v4-pro")
    max_tokens = get_node_llm_max_tokens("node_5", 16000)
    node5_cfg = get_node_config("node_5") or {}
    retries = max(0, int(node5_cfg.get("rule_synthesis_retries") or 2))

    last_extracted = "[]"
    last_response = ""
    for attempt in range(retries + 1):
        if attempt > 0:
            _print_flush(f"   🔁 Stage2 重试 {attempt}/{retries}（重新请求完整规则 JSON）...")
        label = f"Stage2 合成规则 [{attempt + 1}/{retries + 1}]"

        def _do_call(prompt=user_prompt):
            return (
                llm_client.chat.completions.create(
                    model=model,
                    messages=[
                        {
                            "role": "system",
                            "content": "你根据结构化 case facts 合并提炼误用模式规则，只输出完整 JSON 数组，必须用 [START_JSON] 与 [END_JSON] 包裹。",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.2,
                    max_tokens=max_tokens,
                )
                .choices[0]
                .message.content
                or ""
            ).strip()

        response = _llm_call_with_wait(label, _do_call)
        last_response = response
        extracted = _extract_json_array(response)
        last_extracted = extracted
        try:
            parsed = json.loads(extracted)
            if isinstance(parsed, list) and parsed:
                _print_flush(f"   ✅ Stage2 合成得到 {len(parsed)} 条规则")
                return extracted
        except json.JSONDecodeError:
            pass
        preview = response.replace("\n", " ")[:240]
        _print_flush(
            f"   ⚠️ Stage2 JSON 无效/被截断（attempt {attempt + 1}/{retries + 1}），"
            f"预览: {preview or '(empty)'}"
        )

    raw_name = "node_6_rules.stage2.raw.txt"
    raw_path = os.path.join(BASE_DIR, raw_name)
    try:
        with open(raw_path, "w", encoding="utf-8") as f_raw:
            f_raw.write(last_response)
        print(f"   ⚠️ Stage2 原始回复已保存 -> {raw_path}")
    except Exception:
        pass
    return last_extracted

def _mutex_check_node6_rules(
    llm_client: OpenAI,
    rules: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    对已合成规则做 LLM 互斥检查与轻量修正。
    解析失败则原样返回输入 rules。
    """
    if not rules:
        return rules

    rules_json = json.dumps(rules, ensure_ascii=False, indent=2)
    prompt_tmpl = _load_prompt("node_6_rule_mutex_check_prompt.txt")
    if prompt_tmpl:
        user_prompt = prompt_tmpl.replace("{rules_json}", rules_json)
    else:
        user_prompt = f"""请对下列误用规则做互斥检查：相同机制合并，不同机制保持分开；修正 search_query_seeds 为符号化短片段。只输出 JSON 数组。

{rules_json}

[START_JSON]
(JSON 数组)
[END_JSON]
"""

    llm_cfg = get_llm_config()
    model = llm_cfg.get("model", "deepseek-v4-pro")
    max_tokens = get_node_llm_max_tokens("node_5", 16000)

    print("🧠 Stage 2.5：LLM 互斥检查 / 轻量修正规则...")
    node5_cfg = get_node_config("node_5") or {}
    retries = max(0, int(node5_cfg.get("rule_mutex_retries") or node5_cfg.get("rule_synthesis_retries") or 2))

    last_response = ""
    for attempt in range(retries + 1):
        if attempt > 0:
            _print_flush(f"   🔁 Stage2.5 重试 {attempt}/{retries}（重新请求互斥检查 JSON）...")
        label = f"Stage2.5 互斥检查 [{attempt + 1}/{retries + 1}]"

        def _do_mutex():
            content = llm_client.chat.completions.create(
                model=model,
                messages=[
                    {
                        "role": "system",
                        "content": "你检查误用规则的互斥性并做必要修正，只输出完整 JSON 数组，必须用 [START_JSON] 与 [END_JSON] 包裹。",
                    },
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                max_tokens=max_tokens,
            ).choices[0].message.content
            return (content or "").strip()

        response = _llm_call_with_wait(label, _do_mutex)
        last_response = response
        checked_str = _extract_json_array(response)
        try:
            checked = json.loads(checked_str)
            if isinstance(checked, list) and checked:
                _print_flush(f"   ✅ 互斥检查完成：{len(rules)} → {len(checked)} 条")
                return checked
        except Exception as exc:
            _print_flush(f"   ⚠️ 互斥检查解析失败（attempt {attempt + 1}/{retries + 1}）: {exc}")
            continue
        preview = (response or "").replace("\n", " ")[:240]
        _print_flush(
            f"   ⚠️ 互斥检查结果无效/为空（attempt {attempt + 1}/{retries + 1}），"
            f"预览: {preview or '(empty)'}"
        )

    raw_path = os.path.join(BASE_DIR, "node_6_rules.mutex.raw.txt")
    try:
        with open(raw_path, "w", encoding="utf-8") as f_raw:
            f_raw.write(last_response)
        _print_flush(f"   ⚠️ 互斥检查原始回复已保存 -> {raw_path}")
    except Exception:
        pass
    _print_flush("   ⚠️ 互斥检查多次失败，保留 Stage2 原规则")
    return rules

def _extract_json_array(response: str) -> str:
    """从 LLM 回复中提取 JSON 数组字符串。必须同时有 [START_JSON] 与 [END_JSON]，否则尝试整段解析。"""
    if "[START_JSON]" in (response or "") and "[END_JSON]" in (response or ""):
        json_content = response.split("[START_JSON]")[1].split("[END_JSON]")[0].strip()
        if json_content:
            return json_content

    text = (response or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    text = text.strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return json.dumps(parsed, ensure_ascii=False)
    except json.JSONDecodeError:
        pass
    preview = (response or "").strip().replace("\n", " ")[:300]
    if preview:
        print(f"   ⚠️ 无法从 LLM 回复提取完整 JSON 数组，预览: {preview}")
    else:
        print("   ⚠️ LLM 回复为空，无法提取 JSON 数组")
    return "[]"

def _node5_commit_eligible(commit: dict[str, Any]) -> bool:
    """合格主 commit：需有本地源码或 patch。"""
    if not commit or not (commit.get("sha") or "").strip():
        return False
    return bool(commit.get("source_code")) or bool(commit.get("has_patch"))

def _node5_select_primary_commit(
    commits: list[dict[str, Any]],
    keyword: str = "",
) -> dict[str, Any] | None:
    """
    一条 Issue 多 commit 时只取 1 条主 commit：
    1) 优先 is_merge_commit 且合格
    2) 否则在合格 commit 中按 message 与 keyword 词重叠打分，取最高
    3) 仍并列则取列表中第一条合格者
    """
    eligible = [c for c in (commits or []) if _node5_commit_eligible(c)]
    if not eligible:
        return None

    merge_hits = [c for c in eligible if c.get("is_merge_commit")]
    if merge_hits:
        return merge_hits[0]

    tokens = [t.lower() for t in re.split(r"\W+", keyword or "") if len(t) >= 3]

    def _score(c: dict[str, Any]) -> int:
        msg = (c.get("message") or "").lower()
        if not tokens:
            return 0
        return sum(1 for t in tokens if t in msg)

    ranked = sorted(
        enumerate(eligible),
        key=lambda iv: (-_score(iv[1]), iv[0]),
    )
    return ranked[0][1]

def _node5_load_issue_index() -> dict[str, dict[str, Any]]:
    """url -> issue 记录。"""
    index: dict[str, dict[str, Any]] = {}
    if not os.path.exists(NODE_2_RESULT_FILE):
        return index
    with open(NODE_2_RESULT_FILE, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                item = json.loads(line.strip())
            except json.JSONDecodeError:
                continue
            url = item.get("url") or ""
            if url:
                index[url] = item
    return index

def _node5_read_commit_local_assets(
    commit: dict[str, Any],
    max_source_files: int,
    source_file_max_chars: int,
    patch_max_chars: int,
) -> dict[str, Any]:
    """读取 patch.diff + 源码文件内容。各 max_*=0 表示不截断/不限数量。"""
    local_dir = commit.get("local_dir") or ""
    sha = (commit.get("sha") or "").strip()
    if not local_dir:
        local_dir = os.path.join(NODE_4_SOURCE_DIR, sha)

    patch_text = ""
    patch_path = os.path.join(local_dir, "patch.diff")
    if os.path.isfile(patch_path):
        try:
            with open(patch_path, "r", encoding="utf-8", errors="replace") as f:
                patch_text = f.read()
        except Exception:
            patch_text = ""
    if patch_max_chars > 0 and len(patch_text) > patch_max_chars:
        patch_text = patch_text[:patch_max_chars] + "\n...[patch truncated]...\n"

    source_files: list[dict[str, str]] = []
    if os.path.isdir(local_dir):
        candidates: list[str] = []
        for root, _, files in os.walk(local_dir):
            for filename in sorted(files):
                if filename.startswith(".") or filename == "patch.diff":
                    continue
                full = os.path.join(root, filename)
                if os.path.isfile(full):
                    candidates.append(full)
        # max_source_files<=0：全部；>0：只取前 N 个
        selected = candidates if max_source_files <= 0 else candidates[:max_source_files]
        for full in selected:
            rel = os.path.relpath(full, local_dir)
            try:
                with open(full, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
            except Exception:
                continue
            if source_file_max_chars > 0 and len(content) > source_file_max_chars:
                content = content[:source_file_max_chars] + "\n...[file truncated]...\n"
            source_files.append({"relative_path": rel, "content": content})

    return {
        "local_dir": local_dir,
        "patch_text": patch_text,
        "has_patch_file": bool(patch_text.strip()),
        "source_files": source_files,
    }

def _node5_build_commit_dataset() -> tuple[list[dict[str, Any]], dict[str, int]]:
    """
    组装 Issue+主Commit 双证据数据集。
    仅 status=ok 且能关联到 node_2_result.json、且主 commit 有源码/patch 的记录。
    关联键 linked_node1_url 是落盘历史字段名，值为节点 2 的 Issue/PR URL。
    """
    node5_cfg = get_node_config("node_5") or {}
    # 0 = 不截断 / 不限制数量
    issue_body_max = int(node5_cfg.get("issue_body_max_chars", 0))
    patch_max = int(node5_cfg.get("patch_max_chars", 0))
    source_max = int(node5_cfg.get("source_file_max_chars", 0))
    max_files = int(node5_cfg.get("max_source_files", 0))

    stats = {
        "commit_records": 0,
        "skipped_not_ok": 0,
        "skipped_no_issue": 0,
        "skipped_no_primary": 0,
        "skipped_dup_sha": 0,
        "accepted": 0,
    }
    if not os.path.exists(NODE_4_COMMITS_FILE):
        raise FileNotFoundError(
            f"未找到 {NODE_4_COMMITS_FILE}，请先运行 Commit_Node"
        )

    issue_index = _node5_load_issue_index()
    if not issue_index:
        raise FileNotFoundError(
            f"未找到可用 Issue 库 {NODE_2_RESULT_FILE}，请先运行 Issue_Node"
        )

    dataset: list[dict[str, Any]] = []
    seen_shas: set[str] = set()
    with open(NODE_4_COMMITS_FILE, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                rec = json.loads(line.strip())
            except json.JSONDecodeError:
                continue
            stats["commit_records"] += 1
            if rec.get("status") != "ok":
                stats["skipped_not_ok"] += 1
                continue

            # 历史字段名：节点 2 的 Issue/PR URL（已有 jsonl 不能改键）
            url = rec.get("linked_node1_url") or ""
            issue = issue_index.get(url)
            if not issue:
                stats["skipped_no_issue"] += 1
                continue

            keyword = rec.get("matched_query") or issue.get("matched_query") or ""
            primary = _node5_select_primary_commit(rec.get("commits") or [], keyword)
            if not primary:
                stats["skipped_no_primary"] += 1
                continue

            sha = (primary.get("sha") or "").strip()
            if not sha:
                stats["skipped_no_primary"] += 1
                continue
            if sha in seen_shas:
                stats["skipped_dup_sha"] += 1
                print(f"   ⏭️ sha 去重跳过: {sha[:12]}... | {url}")
                continue

            assets = _node5_read_commit_local_assets(
                primary,
                max_source_files=max_files,
                source_file_max_chars=source_max,
                patch_max_chars=patch_max,
            )
            if not assets["has_patch_file"] and not assets["source_files"]:
                stats["skipped_no_primary"] += 1
                continue

            body = issue.get("body") or ""
            if issue_body_max > 0 and len(body) > issue_body_max:
                body = body[:issue_body_max] + "\n...[issue body truncated]...\n"

            seen_shas.add(sha)
            dataset.append(
                {
                    "repository": rec.get("repository") or issue.get("repository") or "",
                    "title": issue.get("title") or "",
                    "url": url,
                    "matched_query": keyword,
                    "body": body,
                    "commit": primary,
                    "commit_sha": sha,
                    "commit_message": primary.get("message") or "",
                    "commit_url": primary.get("url") or "",
                    "patch_text": assets["patch_text"],
                    "has_patch": assets["has_patch_file"],
                    "source_files": assets["source_files"],
                    "local_dir": assets["local_dir"],
                    "all_commit_shas": [
                        c.get("sha") for c in (rec.get("commits") or []) if c.get("sha")
                    ],
                }
            )
            stats["accepted"] += 1

    return dataset, stats

def _format_single_case_material_commit(case: dict[str, Any], case_id: int) -> str:
    """Issue 文本 + patch.diff + commit 源码，供 commit 模式 case_fact。"""
    body = case.get("body") or ""
    patch = case.get("patch_text") or ""
    source_files = case.get("source_files") or []
    source_block = _format_source_files_for_prompt(source_files)
    patch_block = patch if patch.strip() else "（无 patch.diff）"
    return (
        f"Case ID: {case_id}\n"
        f"Repository: {case.get('repository', '')}\n"
        f"Title: {case.get('title', '')}\n"
        f"Issue URL: {case.get('url', '')}\n"
        f"Matched Query: {case.get('matched_query', '')}\n"
        f"Primary Commit SHA: {case.get('commit_sha', '')}\n"
        f"Commit URL: {case.get('commit_url', '')}\n"
        f"Commit Message:\n{case.get('commit_message', '')}\n\n"
        f"## Issue / PR 文本\n{body}\n\n"
        f"## 修复 patch.diff（优先证据）\n```diff\n{patch_block}\n```\n\n"
        f"## 对应源码（node_4_source_code/{case.get('commit_sha', '')}/）\n{source_block}"
    )

def _node5_empty_case_fact(
    case: dict[str, Any],
    case_id: int,
    *,
    parse_error: bool = True,
    error: str | None = None,
) -> dict[str, Any]:
    """构造空的 commit 模式 case_fact（解析失败 / 异常兜底）。"""
    has_code = bool(case.get("source_files")) or bool(case.get("has_patch"))
    considered = [sf.get("relative_path", "") for sf in (case.get("source_files") or [])]
    if case.get("has_patch"):
        considered = ["patch.diff", *considered]
    fact: dict[str, Any] = {
        "case_id": case_id,
        "repository": case.get("repository", ""),
        "title": case.get("title", ""),
        "has_source_code": has_code,
        "source_files_considered": considered,
        "commit_sha": case.get("commit_sha", ""),
        "root_cause_summary": "",
        "bug_mechanism": "",
        "trigger_context": "",
        "bad_api_usage": [],
        "cleanup_or_propagation_expectation": "",
        "missing_or_wrong_behavior": "",
        "relevant_methods": [],
        "relevant_types": [],
        "fix_signal": "",
        "evidence": [],
        "confidence": 0.0,
        "parse_error": parse_error,
        "issue_url": case.get("url", ""),
        "commit_url": case.get("commit_url", ""),
    }
    if error:
        fact["error"] = error
    return fact

def _node5_fact_usable(fact: dict[str, Any]) -> bool:
    """Stage2 只用有根因摘要且非 parse_error 的 fact。"""
    if fact.get("parse_error") or fact.get("error"):
        return False
    if not str(fact.get("root_cause_summary") or "").strip():
        return False
    try:
        if float(fact.get("confidence") or 0) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    return True

def _node5_case_key(issue_url: Any, commit_sha: Any) -> tuple[str, str]:
    return (str(issue_url or "").strip(), str(commit_sha or "").strip().lower())

def _node5_index_existing_facts(
    facts: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """同一 Issue+SHA 若有多条，优先保留可用 fact，否则保留较后的一条。"""
    indexed: dict[tuple[str, str], dict[str, Any]] = {}
    for fact in facts:
        key = _node5_case_key(fact.get("issue_url"), fact.get("commit_sha"))
        if not key[0] and not key[1]:
            continue
        prev = indexed.get(key)
        if prev is None:
            indexed[key] = fact
            continue
        prev_ok = _node5_fact_usable(prev)
        new_ok = _node5_fact_usable(fact)
        if new_ok and not prev_ok:
            indexed[key] = fact
        elif new_ok == prev_ok:
            indexed[key] = fact
    return indexed

def _node5_ordered_facts(
    dataset: list[dict[str, Any]],
    facts_by_key: dict[tuple[str, str], dict[str, Any]],
) -> list[dict[str, Any]]:
    """按当前数据集顺序写出 fact，并保留数据集之外的历史记录。"""
    ordered: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for case_id, case in enumerate(dataset, 1):
        key = _node5_case_key(case.get("url"), case.get("commit_sha"))
        fact = facts_by_key.get(key)
        if not fact:
            continue
        fact = dict(fact)
        fact["case_id"] = case_id
        facts_by_key[key] = fact
        ordered.append(fact)
        seen.add(key)
    for key, fact in facts_by_key.items():
        if key not in seen:
            ordered.append(fact)
    return ordered

def _extract_node5_case_fact(
    llm_client: OpenAI,
    case: dict[str, Any],
    case_id: int,
) -> dict[str, Any]:
    """对 Issue + 主 commit（patch/源码）提取 case_fact；解析失败会重试，必要时降级为 patch-only。"""
    prompt_tmpl = _load_prompt("node_5_case_fact_prompt.txt")

    node5_cfg = get_node_config("node_5") or {}
    max_tokens = int(node5_cfg.get("case_fact_max_tokens") or 8000)
    retries = max(0, int(node5_cfg.get("case_fact_retries") or 2))
    llm_cfg = get_llm_config()
    model = llm_cfg.get("model", "deepseek-v4-pro")

    # 解析失败则原样重试（材料不变：Issue + 完整 patch + 源码）
    last_preview = ""
    for attempt in range(retries + 1):
        if attempt > 0:
            print(f"   🔁 Stage1 重试 {attempt}/{retries}（完整材料再请求）...")

        case_material = _format_single_case_material_commit(case, case_id)
        if prompt_tmpl:
            user_prompt = prompt_tmpl.replace("{case_material}", case_material)
        else:
            user_prompt = f"请分析以下缺陷案例，只输出 JSON 对象。\n\n{case_material}"

        response = (
            llm_client.chat.completions.create(
                model=model,
                messages=[
                    {
                        "role": "system",
                        "content": "你提取单个真实缺陷案例的结构化事实（Issue+Commit），只输出 JSON 对象。",
                    },
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                max_tokens=max_tokens,
            )
            .choices[0]
            .message.content
            or ""
        ).strip()
        last_preview = response.replace("\n", " ")[:240]

        fact = _parse_json_from_llm(response, dict)
        if fact and str(fact.get("root_cause_summary") or "").strip():
            has_code = bool(case.get("source_files")) or bool(case.get("has_patch"))
            considered = [sf.get("relative_path", "") for sf in (case.get("source_files") or [])]
            if case.get("has_patch"):
                considered = ["patch.diff", *considered]
            fact.setdefault("case_id", case_id)
            fact.setdefault("repository", case.get("repository", ""))
            fact.setdefault("title", case.get("title", ""))
            fact.setdefault("has_source_code", has_code)
            fact.setdefault("source_files_considered", considered)
            fact.setdefault("commit_sha", case.get("commit_sha", ""))
            fact["issue_url"] = case.get("url", "")
            fact["commit_url"] = case.get("commit_url", "")
            fact.pop("parse_error", None)
            return fact

        print(
            f"   ⚠️ case_fact JSON 解析失败/空摘要"
            f"（attempt {attempt + 1}/{retries + 1}），预览: {last_preview or '(empty)'}"
        )

    return _node5_empty_case_fact(case, case_id, parse_error=True)


def run_node_5() -> Dict[str, Any]:
    """
    节点 5（Issue+提交双证据）：
      仅使用节点 4 中 status=ok 且能对齐 node_2_result 的案例；
      每条只取 1 个主提交；逐条写 case_fact。
      已有可用 fact 会复用，只补抽缺失或无效（parse_error/空摘要/API 失败）的案例。
      输出：node_5_case_facts.jsonl
      规则合成请运行节点 6。
    """
    print(f"\n{'='*60}")
    print(f"🚀 启动 Fact_Node | 生成 case facts（不合成规则）")
    print(f"{'='*60}")

    llm_client = _get_llm_client()
    llm_cfg = get_llm_config()
    print(f"🤖 使用模型: {llm_cfg.get('model', 'deepseek-v4-pro')}（来自 config.yaml）")

    try:
        dataset, build_stats = _node5_build_commit_dataset()
        print(
            f"📥 Commit 库记录 {build_stats['commit_records']} | "
            f"入选 {build_stats['accepted']} | "
            f"跳过 not_ok={build_stats['skipped_not_ok']} "
            f"no_issue={build_stats['skipped_no_issue']} "
            f"no_primary={build_stats['skipped_no_primary']} "
            f"dup_sha={build_stats['skipped_dup_sha']}"
        )
        if not dataset:
            raise RuntimeError("没有同时具备 Issue + 合格 Commit 的案例，无法提炼")

        facts_by_key = _node5_index_existing_facts(_load_commit_case_facts())
        existing_usable = sum(1 for f in facts_by_key.values() if _node5_fact_usable(f))
        print(
            f"💾 已加载历史 case facts {len(facts_by_key)} 条"
            f"（其中可用 {existing_usable}），将跳过已有有效记录，只补缺失/失败"
        )

        print("🧠 Stage 1：逐个 Issue + 主 Commit（patch→源码）生成 case_fact...")
        skipped = 0
        extracted = 0
        retried = 0

        for case_id, case in enumerate(dataset, 1):
            key = _node5_case_key(case.get("url"), case.get("commit_sha"))
            existing = facts_by_key.get(key)
            print(
                f"\n🧩 Node 5 CaseFact [{case_id}/{len(dataset)}] "
                f"{case.get('repository', '')} | sha={str(case.get('commit_sha', ''))[:12]} "
                f"| patch={case.get('has_patch')} files={len(case.get('source_files') or [])}"
            )
            if existing and _node5_fact_usable(existing):
                fact = dict(existing)
                fact["case_id"] = case_id
                facts_by_key[key] = fact
                skipped += 1
                print(
                    f"   ⏭️ 已有有效 fact，跳过 | confidence={fact.get('confidence', 0)} | "
                    f"{str(fact.get('root_cause_summary', ''))[:80]}"
                )
                continue

            had_invalid = existing is not None
            if had_invalid:
                print("   🔄 已有记录无效（parse_error/空摘要），重新抽取")
            try:
                fact = _extract_node5_case_fact(llm_client, case, case_id)
            except Exception as exc:
                print(f"   ⚠️ case_fact 提取失败，降级为空 fact: {exc}")
                fact = _node5_empty_case_fact(
                    case, case_id, parse_error=True, error=str(exc)
                )
            facts_by_key[key] = fact
            if had_invalid:
                retried += 1
            else:
                extracted += 1
            _write_jsonl(
                NODE_5_CASE_FACTS_JSONL,
                _node5_ordered_facts(dataset, facts_by_key),
            )
            if _node5_fact_usable(fact):
                print(
                    f"   ✅ fact: confidence={fact.get('confidence', 0)} | "
                    f"{str(fact.get('root_cause_summary', ''))[:80]}"
                )
            else:
                print("   ❌ fact 无效（parse_error/空摘要），Stage2 将跳过该条")

        facts = _node5_ordered_facts(dataset, facts_by_key)
        _write_jsonl(NODE_5_CASE_FACTS_JSONL, facts)
        dataset_keys = {
            _node5_case_key(case.get("url"), case.get("commit_sha")) for case in dataset
        }
        dataset_facts = [f for f in facts if _node5_case_key(f.get("issue_url"), f.get("commit_sha")) in dataset_keys]
        usable_facts = [f for f in dataset_facts if _node5_fact_usable(f)]
        print(f"\n💾 case facts 已写入 -> {NODE_5_CASE_FACTS_JSONL}")
        print(
            f"📊 Stage1 有效 fact: {len(usable_facts)}/{len(dataset_facts)} "
            f"（复用 {skipped} | 新抽 {extracted} | 重试 {retried} | "
            f"空/解析失败 {len(dataset_facts) - len(usable_facts)}）"
        )
        print("ℹ️ 规则合成请单独运行 Rule_Node，不会改写本 jsonl。")

        print("\n✨ Fact_Node 执行完毕！规则合成请单独运行 Rule_Node。")
        return {
            "success": True,
            "mode": "issue_commit_stage1",
            "case_facts_file": NODE_5_CASE_FACTS_JSONL,
            "rules_file": NODE_6_RULES_JSON,
            "case_fact_count": len(dataset_facts),
            "usable_case_fact_count": len(usable_facts),
            "skipped_existing": skipped,
            "extracted_new": extracted,
            "retried_invalid": retried,
            "pattern_count": 0,
            "build_stats": build_stats,
        }

    except Exception as e:
        print(f"\n❌ Fact_Node 运行失败: {e}")
        return {"success": False, "error": str(e)}

def _load_commit_case_facts() -> list[dict[str, Any]]:
    """读取 node_5_case_facts.jsonl。"""
    if not os.path.exists(NODE_5_CASE_FACTS_JSONL):
        return []
    facts: list[dict[str, Any]] = []
    with open(NODE_5_CASE_FACTS_JSONL, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                facts.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return facts

def _write_commit_rules_from_facts(
    llm_client: OpenAI,
    usable_facts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Stage2：有效 case facts → node_6_rules.json。失败不覆盖旧规则。"""
    print("\n🧠 Stage 2：基于有效 case facts 汇总生成结构化误用规则...")
    if not usable_facts:
        print("❌ 没有有效 case_fact，跳过 Stage2；旧 rules 文件未被覆盖。")
        return {
            "success": False,
            "error": "no_usable_case_facts",
            "pattern_count": 0,
        }

    print(f"   [1/3] 准备 {len(usable_facts)} 条有效 case facts")
    print("   [2/3] 合成误用规则（LLM，可能需要 1–3 分钟）")
    final_json_str = _synthesize_node6_rules_from_facts(
        llm_client,
        usable_facts,
        prompt_filename="node_6_rule_synthesis_prompt.txt",
    )

    parsed_json: list[Any] = []
    try:
        parsed_json = json.loads(final_json_str)
        if not isinstance(parsed_json, list):
            raise ValueError("规则 JSON 不是数组")
    except Exception as e:
        raw_path = NODE_6_RULES_JSON + ".raw.txt"
        with open(raw_path, "w", encoding="utf-8") as f_raw:
            f_raw.write(final_json_str if isinstance(final_json_str, str) else "")
        print(f"⚠️ 大模型吐出的 JSON 格式有误，已保存原文 -> {raw_path}。错误: {e}")
        parsed_json = []

    if not parsed_json:
        print(
            "❌ Stage2 未产出任何规则（空数组或解析失败）；"
            f"旧文件未被覆盖: {NODE_6_RULES_JSON}"
        )
        return {
            "success": False,
            "error": "stage2_empty_rules",
            "pattern_count": 0,
        }

    print("   [3/3] 互斥检查 / 轻量修正")
    try:
        parsed_json = _mutex_check_node6_rules(llm_client, parsed_json)
    except Exception as exc:
        print(f"   ⚠️ 互斥检查调用失败，保留 Stage2 原规则: {exc}")

    with open(NODE_6_RULES_JSON, "w", encoding="utf-8") as f_json:
        json.dump(parsed_json, f_json, ensure_ascii=False, indent=2)
    print(
        f"📊 结构化检测规则已落地 -> {NODE_6_RULES_JSON}"
        f"（共 {len(parsed_json)} 条模式）"
    )
    return {
        "success": True,
        "pattern_count": len(parsed_json),
        "rules": parsed_json,
    }


def run_node_6() -> Dict[str, Any]:
    """
    节点 6：只读已有 node_5_case_facts.jsonl，合成规则。
    不重新生成 case facts，不覆盖 jsonl。
    """
    print(f"\n{'='*60}")
    print("🚀 启动 Rule_Node | 从已有 case facts 合成规则")
    print(f"{'='*60}")

    llm_cfg = get_llm_config()
    print(f"🤖 使用模型: {llm_cfg.get('model', 'deepseek-v4-pro')}（来自 config.yaml）")

    try:
        facts = _load_commit_case_facts()
        if not facts:
            raise RuntimeError(
                f"未找到有效 case facts：{NODE_5_CASE_FACTS_JSONL}，请先运行 Fact_Node"
            )

        usable_facts = [f for f in facts if _node5_fact_usable(f)]
        print(
            f"📥 已读取 case facts: {len(facts)} | 有效: {len(usable_facts)} | "
            f"跳过无效: {len(facts) - len(usable_facts)}"
        )
        print(f"   文件: {NODE_5_CASE_FACTS_JSONL}")

        llm_client = _get_llm_client()
        stage2 = _write_commit_rules_from_facts(llm_client, usable_facts)

        print("\n✨ Rule_Node 执行完毕！case facts jsonl 未被改写。")
        return {
            "success": bool(stage2.get("success")),
            "mode": "issue_commit_stage2",
            "case_facts_file": NODE_5_CASE_FACTS_JSONL,
            "rules_file": NODE_6_RULES_JSON,
            "case_fact_count": len(facts),
            "usable_case_fact_count": len(usable_facts),
            "pattern_count": stage2.get("pattern_count", 0),
            "error": stage2.get("error"),
        }
    except Exception as e:
        print(f"\n❌ Rule_Node 运行失败: {e}")
        return {"success": False, "error": str(e)}

def run_node_7(language: str = "Java", topic: str | None = None, **kwargs) -> Dict[str, Any]:
    """
    节点 7：按规则中的每个 misuse pattern 做 GitHub Code Search。

    配额（方案 A）：
      - 每个模式内：对每条 query（seeds + LLM 扩写）本轮最多写入 1 条新候选
      - 该 query 搜空 / 全重复 / 过滤掉 → 跳过，继续下一条 query
      - 该模式全部 query 用完 → 进入下一模式
      - 可重跑：已有 file_url 去重；每轮每 query 仍可再 +1 条新的

    精确率过滤：
      路径/仓名噪声来自 config（跨课题通用）；
      课题锚点 / 假亲缘 / 定义站由 topic + language + 规则自动生成。
    """
    print(f"\n{'='*60}")
    print(f"🚀 启动 Search_Node | 零日漏洞搜索（每 query 本轮 +1）")
    print(f"{'='*60}")

    try:
        if not topic:
            topic = str(get_default("topic", "") or "")
        config = Node7Config.from_params(language=language, **kwargs)
        config.validate()

        llm_client = OpenAI(api_key=config.api_key, base_url=config.base_url)
        github_client = Github(auth=Auth.Token(config.github_token), per_page=30)

        rules_raw = _load_json(config.rules_file)
        patterns = rules_raw if isinstance(rules_raw, list) else [rules_raw]
        stem = config.candidates_stem or _node7_candidates_stem()

        print(f"📋 topic: {topic}")
        print(f"📋 language: {config.language}")
        print(f"📥 已加载 {len(patterns)} 种缺陷模式（{os.path.basename(config.rules_file)}）")
        print(f"   - 规则文件: {config.rules_file}")
        print(f"   - 候选写入: {stem}_modeN_candidates.jsonl")

        filters = _resolve_node7_topic_filters(
            topic=topic,
            language=config.language,
            patterns=patterns,
            llm_client=llm_client,
        )
        _apply_node7_topic_filters(config, filters)

        print(f"⚙️ 参数配置:")
        print(f"   - 策略: 每模式遍历全部 query，每条 query 本轮最多 +1")
        print(f"   - 每模式最多 query: {config.max_queries}")
        print(f"   - LLM 扩写条数: {config.llm_expand_queries}（计入上述 query）")
        print(f"   - 单 query 最多扫描: {config.max_per_query}")
        print(f"   - min_stars: {config.min_stars}")
        print(f"   - query 必含词: {config.query_required_terms or '（无）'}")
        print(f"   - 路径噪声规则: {len(config.path_exclude_substrings)} 条")
        print(f"   - 假亲缘术语: {config.false_friend_terms or '（无）'}")
        print(f"   - 定义站 basename: {config.definition_basenames or '（无）'}")
        print(f"   - 标准库路径标记: {config.stdlib_path_markers or '（无）'}")

        total_added = 0
        per_mode_stats: list[dict[str, Any]] = []

        for pattern_index, pattern in enumerate(patterns, 1):
            pattern_name = pattern.get("misuse_pattern_name", "Unknown")
            print(f"\n{'='*60}")
            print(f"🎯 处理模式 {pattern_index}/{len(patterns)}: {pattern_name}")
            print(f"{'='*60}")

            pattern_rules = RuleBook(
                raw=pattern,
                targets=_clean_list(pattern.get("target_frameworks_or_classes")),
                methods=_clean_list(pattern.get("vulnerable_methods")),
                key_apis=_clean_list(_pattern_key_apis(pattern)),
                patterns=[pattern],
            )

            mode_candidates_file = _node7_mode_candidates_path(pattern_index, stem)

            visited = _seen_urls(mode_candidates_file)
            if visited:
                print(f"💾 已锁定历史候选 {len(visited)} 个 file_url，本轮将跳过。")

            queries, seed_queries, llm_expanded = _build_node7_queries(
                pattern=pattern,
                pattern_rules=pattern_rules,
                config=config,
                llm_client=llm_client,
            )
            print(
                f"🤖 query 组装: seeds={len(seed_queries)}, "
                f"LLM扩写={len(llm_expanded)}, 最终={len(queries)}"
            )
            for i, q in enumerate(queries, 1):
                print(f"   [{i}] {q}")

            if not queries:
                print(f"⚠️ 模式 {pattern_index} 未能生成任何合法 query，跳过")
                per_mode_stats.append(
                    {
                        "pattern_index": pattern_index,
                        "pattern_name": pattern_name,
                        "accepted": 0,
                        "queries_hit": 0,
                        "queries_miss": 0,
                        "stop_reason": "no_queries",
                        "queries_used": 0,
                        "output_file": mode_candidates_file,
                    }
                )
                continue

            accepted = 0
            queries_hit = 0
            queries_miss = 0
            per_query_stats: list[dict[str, Any]] = []
            anchors = pattern_rules.anchors()
            pattern_meta = _candidate_pattern_metadata(pattern, pattern_index)

            for qi, query in enumerate(queries, 1):
                print(f"🔍 [{qi}/{len(queries)}] Code Search: {query}")
                scanned = 0
                got_one = False
                query_stop = "search_exhausted"

                try:
                    for result in github_client.search_code(query=query):
                        if scanned >= config.max_per_query:
                            query_stop = "scan_cap_reached"
                            print(
                                f"  ↪️ 已扫描 {scanned} 条仍无新候选，本 query 记 0，换下一条"
                            )
                            break
                        scanned += 1

                        repo = result.repository
                        file_url = result.html_url or ""
                        file_path = result.path or ""
                        if not file_url:
                            continue
                        if file_url in visited:
                            print(f"  [{scanned}] 跳过(已存在): {repo.full_name}/{file_path}")
                            continue

                        # 不依赖 snippet 的过滤先做，少解码
                        pre_reject = _node7_reject_reason(
                            repository=repo.full_name,
                            file_path=file_path,
                            stars=repo.stargazers_count,
                            snippet="",  # 假亲缘稍后用真实 snippet 再判
                            config=config,
                        )
                        # 空 snippet 时假亲缘不会触发；stars/路径/定义站会触发
                        if pre_reject and not pre_reject.startswith("假亲缘:"):
                            print(
                                f"  [{scanned}] 跳过({pre_reject}): "
                                f"{repo.full_name}/{file_path}"
                            )
                            continue

                        try:
                            raw = result.decoded_content
                        except Exception:
                            try:
                                raw = base64.b64decode(result.content)
                            except Exception:
                                print(
                                    f"  [{scanned}] 跳过(无法解码): "
                                    f"{repo.full_name}/{file_path}"
                                )
                                continue

                        lines = raw.decode("utf-8", errors="replace").splitlines()
                        snippet = _build_snippet_for_candidate(
                            lines, anchors, config.context_lines
                        )
                        if not snippet.strip():
                            print(
                                f"  [{scanned}] 跳过(空片段): "
                                f"{repo.full_name}/{file_path}"
                            )
                            continue

                        reject = _node7_reject_reason(
                            repository=repo.full_name,
                            file_path=file_path,
                            stars=repo.stargazers_count,
                            snippet=snippet,
                            config=config,
                        )
                        if reject:
                            print(
                                f"  [{scanned}] 跳过({reject}): "
                                f"{repo.full_name}/{file_path}"
                            )
                            continue

                        candidate = CodeCandidate(
                            repository=repo.full_name,
                            repository_stars=repo.stargazers_count,
                            repository_forks=repo.forks_count,
                            repository_updated_at=(
                                repo.updated_at.isoformat() if repo.updated_at else ""
                            ),
                            file_path=file_path,
                            file_url=file_url,
                            query=query,
                            code_snippet=snippet,
                            known_issue_hits=[],
                            pattern_index=pattern_meta["pattern_index"],
                            misuse_pattern_name=pattern_meta["misuse_pattern_name"],
                            pattern_description=pattern_meta["pattern_description"],
                            target_frameworks_or_classes=list(
                                pattern_meta["target_frameworks_or_classes"]
                            ),
                            vulnerable_methods=list(pattern_meta["vulnerable_methods"]),
                            key_apis=list(pattern_meta["key_apis"]),
                            detection_strategy=pattern_meta["detection_strategy"],
                        )
                        record = asdict(candidate)
                        # Node7 落盘不写 Node9 运行时对齐字段
                        for _k in (
                            "candidates_file",
                            "candidates_stem",
                            "line_no",
                            "local_source_path",
                        ):
                            record.pop(_k, None)
                        _append_jsonl(mode_candidates_file, record)
                        visited.add(file_url)
                        accepted += 1
                        total_added += 1
                        got_one = True
                        query_stop = "got_one"
                        print(
                            f"  [保留+写入] query[{qi}] +1 "
                            f"(本模式累计 +{accepted}/{len(queries)}) -> "
                            f"{repo.full_name}/{file_path} "
                            f"(stars={repo.stargazers_count})"
                        )
                        if config.sleep:
                            time.sleep(config.sleep)
                        # 本 query 本轮只留 1 条，立刻换下一条 query
                        break
                except GithubException as exc:
                    query_stop = "error"
                    print(f"⚠️ GitHub 搜索失败: {query} | {exc.status} {exc.data}")
                except Exception as exc:
                    query_stop = "error"
                    print(f"⚠️ GitHub 搜索失败: {query} | {exc}")

                if got_one:
                    queries_hit += 1
                else:
                    queries_miss += 1
                    if query_stop == "search_exhausted":
                        print(f"  ⚠️ 本 query 无新候选（结果耗尽或全重复），记 0，继续")

                per_query_stats.append(
                    {
                        "query": query,
                        "accepted": 1 if got_one else 0,
                        "scanned": scanned,
                        "stop_reason": query_stop,
                    }
                )

            print(
                f"  ✅ 本模式结束: 新增 {accepted}/{len(queries)} "
                f"（命中 query {queries_hit}，未命中 {queries_miss}）"
            )
            print(f"📦 模式 {pattern_index} 本轮新增 {accepted} 条 -> {mode_candidates_file}")
            per_mode_stats.append(
                {
                    "pattern_index": pattern_index,
                    "pattern_name": pattern_name,
                    "accepted": accepted,
                    "queries_hit": queries_hit,
                    "queries_miss": queries_miss,
                    "stop_reason": "queries_exhausted",
                    "queries_used": len(queries),
                    "seed_queries": len(seed_queries),
                    "llm_expanded": len(llm_expanded),
                    "per_query_stats": per_query_stats,
                    "output_file": mode_candidates_file,
                }
            )

        print(f"\n{'='*60}")
        print(f"✨ Search_Node 执行完毕！")
        print(f"   本轮总新增: {total_added}")
        print(f"   模式数: {len(patterns)}")
        for stat in per_mode_stats:
            print(
                f"   - mode{stat['pattern_index']} {stat['pattern_name']}: "
                f"+{stat['accepted']}/{stat.get('queries_used', 0)} "
                f"(hit={stat.get('queries_hit', 0)}, miss={stat.get('queries_miss', 0)})"
            )
        return {
            "success": True,
            "candidates_count": total_added,
            "patterns_count": len(patterns),
            "per_mode_stats": per_mode_stats,
            "rules_file": config.rules_file,
            "candidates_stem": stem,
            "topic_filters_file": NODE_7_TOPIC_FILTERS_FILE,
            "query_required_terms": list(config.query_required_terms),
        }

    except Exception as e:
        print(f"\n❌ Search_Node 运行失败: {e}")
        return {"success": False, "error": str(e)}

def _extract_commit_sha_from_github_blob_url(file_url: str) -> str:
    """从 https://github.com/{owner}/{repo}/blob/{sha}/path 提取 commit/blob sha。"""
    if not file_url:
        return ""
    m = re.search(r"/blob/([0-9a-fA-F]{7,40})/", file_url)
    return m.group(1) if m else ""

def _download_repo_file_to_dir(
    repository: str,
    file_path: str,
    dest_dir: str,
    ref: str = "",
) -> str:
    """
    下载仓库中的单个文件到 dest_dir（扁平保存 basename）。
    可选 ref=commit sha。成功返回本地路径，失败返回空串。
    """
    import requests

    file_path = (file_path or "").strip().lstrip("./")
    if not repository or not file_path or ".." in file_path:
        return ""

    github_token = get_github_token()
    headers = {"Accept": "application/vnd.github.v3.raw"}
    if github_token:
        headers["Authorization"] = f"token {github_token}"

    api_url = f"https://api.github.com/repos/{repository}/contents/{file_path}"
    params = {"ref": ref} if ref else None
    try:
        response = requests.get(
            api_url, headers=headers, params=params, timeout=get_github_timeout()
        )
        if response.status_code == 404 and ref:
            # ref 失效时回退默认分支
            response = requests.get(api_url, headers=headers, timeout=get_github_timeout())
        if response.status_code == 403:
            time.sleep(_github_cfg.get("rate_limit_wait", 5))
            response = requests.get(
                api_url, headers=headers, params=params, timeout=get_github_timeout()
            )
        if response.status_code != 200:
            print(f"    ⚠️ 下载失败 ({response.status_code}): {repository}/{file_path}")
            return ""

        os.makedirs(dest_dir, exist_ok=True)
        local_name = os.path.basename(file_path)
        local_path = os.path.join(dest_dir, local_name)
        if os.path.exists(local_path):
            alt_name = file_path.replace("/", "_")
            local_path = os.path.join(dest_dir, alt_name)

        with open(local_path, "w", encoding="utf-8", errors="replace") as f:
            f.write(response.text)
        return local_path
    except Exception as e:
        print(f"    ⚠️ 下载异常: {repository}/{file_path} - {str(e)[:80]}")
        return ""

def run_node_8(sleep: float = None) -> Dict[str, Any]:
    """节点 8 入口：下载 {candidates_stem}_mode*_candidates.jsonl 对应源文件。"""
    node8_cfg = get_node_config("node_8") or {}
    node7_cfg = get_node_config("node_7") or {}
    if sleep is None:
        sleep = float(node8_cfg.get("sleep", node7_cfg.get("sleep", 0.8)))
    return ensure_node8_source_codes(sleep=sleep)

def ensure_node8_source_codes(sleep: float = 0.8) -> Dict[str, Any]:
    """
    扫描所有 {candidates_stem}_mode*_candidates.jsonl：
      node_8_source_code/
        {stem}_mode{N}_candidates/
          {行号}/
            <basename(file_path)>

    - source_code == True 且目标目录已有文件：跳过
    - 否则按 repository + file_path 下载（优先 file_url 中的 commit sha）
    - 成功则 source_code=True，并写 local_source_path / local_source_dir
    - 写回各 jsonl
    """
    print(f"\n{'='*60}")
    print(f"📥 CandidateCode_Node | 下载候选源码")
    print(f"{'='*60}")

    stem = _node7_candidates_stem()
    candidates_files = _list_node7_mode_candidate_files(stem)
    if not candidates_files:
        glob_pat = os.path.join(BASE_DIR, f"{stem}_mode*_candidates.jsonl")
        print(f"❌ 未找到候选文件: {glob_pat}")
        return {"success": False, "error": f"未找到 {stem}_mode*_candidates.jsonl"}

    os.makedirs(NODE_8_SOURCE_DIR, exist_ok=True)
    print(f"📂 源码根目录: {NODE_8_SOURCE_DIR}")
    print(f"📋 候选文件数: {len(candidates_files)}")

    total = 0
    skipped = 0
    newly_true = 0
    still_false = 0
    per_file_stats: list[dict[str, Any]] = []

    for cand_file in candidates_files:
        base_name = os.path.splitext(os.path.basename(cand_file))[0]  # node_7_mode1_candidates
        mode_dir = os.path.join(NODE_8_SOURCE_DIR, base_name)
        os.makedirs(mode_dir, exist_ok=True)

        rows: list[dict[str, Any]] = []
        with open(cand_file, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    try:
                        rows.append(json.loads(line.strip()))
                    except json.JSONDecodeError:
                        continue

        print(f"\n{'='*60}")
        print(f"🎯 {base_name} | {len(rows)} 条 -> {mode_dir}/{{行号}}/")
        print(f"{'='*60}")

        file_skipped = 0
        file_ok = 0
        file_fail = 0

        for line_no, row in enumerate(rows, start=1):
            total += 1
            repo = row.get("repository", "")
            file_path = row.get("file_path", "")
            file_url = row.get("file_url", "")
            line_dir = os.path.join(mode_dir, str(line_no))
            print(f"\n—— [{line_no}/{len(rows)}] {repo}/{file_path}")

            # 已成功且目录非空：跳过
            existing_files = []
            if os.path.isdir(line_dir):
                existing_files = [
                    n for n in os.listdir(line_dir)
                    if os.path.isfile(os.path.join(line_dir, n))
                ]
            if row.get("source_code") is True and existing_files:
                print(f"   ⏭️ source_code=True 且已有文件，跳过 ({existing_files[0]})")
                skipped += 1
                file_skipped += 1
                # 补全本地路径字段
                if not row.get("local_source_path"):
                    row["local_source_path"] = os.path.join(line_dir, existing_files[0])
                row["local_source_dir"] = line_dir
                continue

            if not repo or not file_path:
                print("   ❌ 缺少 repository 或 file_path")
                row["source_code"] = False
                still_false += 1
                file_fail += 1
                continue

            ref = _extract_commit_sha_from_github_blob_url(file_url)
            if ref:
                print(f"   📌 使用 commit ref: {ref[:12]}...")
            print(f"   📥 下载: {repo}/{file_path}")
            local = _download_repo_file_to_dir(repo, file_path, line_dir, ref=ref)
            if local:
                row["source_code"] = True
                row["local_source_path"] = local
                row["local_source_dir"] = line_dir
                newly_true += 1
                file_ok += 1
                print(f"   ✅ -> {local}")
            else:
                row["source_code"] = False
                row["local_source_path"] = ""
                row["local_source_dir"] = line_dir
                still_false += 1
                file_fail += 1
                print("   ❌ 下载失败")

            if sleep:
                time.sleep(sleep)

        with open(cand_file, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"💾 已写回 -> {cand_file}")

        per_file_stats.append(
            {
                "candidates_file": cand_file,
                "mode_dir": mode_dir,
                "total": len(rows),
                "skipped": file_skipped,
                "downloaded": file_ok,
                "failed": file_fail,
            }
        )

    print(f"\n{'='*60}")
    print(f"📊 CandidateCode_Node 源码下载汇总:")
    print(f"   总条目: {total}")
    print(f"   跳过(已 True): {skipped}")
    print(f"   本轮成功: {newly_true}")
    print(f"   本轮失败: {still_false}")
    print(f"   目录: {NODE_8_SOURCE_DIR}/{stem}_mode*_candidates/{{行号}}/")
    for st in per_file_stats:
        print(
            f"   - {os.path.basename(st['candidates_file'])}: "
            f"ok={st['downloaded']} skip={st['skipped']} fail={st['failed']}"
        )

    return {
        "success": True,
        "total": total,
        "skipped": skipped,
        "newly_true": newly_true,
        "still_false": still_false,
        "source_code_dir": NODE_8_SOURCE_DIR,
        "per_file_stats": per_file_stats,
    }

def _resolve_node8_local_source_file(
    candidates_stem: str,
    line_no: int,
    row: Dict[str, Any],
) -> str:
    """
    将 jsonl 行对齐到本地源码：
      node_7_mode1_candidates.jsonl 第 N 行
      -> node_8_source_code/node_7_mode1_candidates/N/<file>
    """
    lsp = (row.get("local_source_path") or "").strip()
    if lsp and os.path.isfile(lsp):
        return lsp

    line_dir = (row.get("local_source_dir") or "").strip()
    if not line_dir:
        line_dir = os.path.join(NODE_8_SOURCE_DIR, candidates_stem, str(line_no))
    if not os.path.isdir(line_dir):
        return ""

    file_path = (row.get("file_path") or "").strip().lstrip("./")
    basename = os.path.basename(file_path) if file_path else ""
    if basename:
        direct = os.path.join(line_dir, basename)
        if os.path.isfile(direct):
            return direct
        if file_path:
            alt = os.path.join(line_dir, file_path.replace("/", "_"))
            if os.path.isfile(alt):
                return alt

    files = sorted(
        os.path.join(line_dir, name)
        for name in os.listdir(line_dir)
        if os.path.isfile(os.path.join(line_dir, name)) and not name.startswith(".")
    )
    if not files:
        return ""
    if basename:
        lower = basename.lower()
        for path in files:
            if os.path.basename(path).lower() == lower:
                return path
    return files[0]

def _load_node7_candidates_with_local_alignment() -> list[CodeCandidate]:
    """按 mode jsonl ↔ node_8_source_code/{stem}/{行号}/ 对齐加载候选。"""
    candidates_files = _list_node7_mode_candidate_files()
    if not candidates_files and os.path.exists(NODE_9_PATHS["candidates"]):
        candidates_files = [NODE_9_PATHS["candidates"]]

    loaded: list[CodeCandidate] = []
    for cand_file in candidates_files:
        stem = os.path.splitext(os.path.basename(cand_file))[0]
        print(f"📥 加载候选: {cand_file}")
        print(f"   对齐目录: {os.path.join(NODE_8_SOURCE_DIR, stem)}/{{行号}}/")

        with open(cand_file, "r", encoding="utf-8") as f:
            line_no = 0
            for raw in f:
                if not raw.strip():
                    continue
                line_no += 1
                try:
                    data = json.loads(raw.strip())
                except json.JSONDecodeError:
                    print(f"   ⚠️ 第 {line_no} 行 JSON 解析失败，跳过")
                    continue

                local_path = _resolve_node8_local_source_file(stem, line_no, data)
                loaded.append(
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
                        candidates_file=cand_file,
                        candidates_stem=stem,
                        line_no=line_no,
                        local_source_path=local_path,
                        pattern_index=int(data.get("pattern_index") or 0),
                        misuse_pattern_name=data.get("misuse_pattern_name", "") or "",
                        pattern_description=data.get("pattern_description", "") or "",
                        target_frameworks_or_classes=list(
                            data.get("target_frameworks_or_classes") or []
                        ),
                        vulnerable_methods=list(data.get("vulnerable_methods") or []),
                        key_apis=list(data.get("key_apis") or []),
                        detection_strategy=data.get("detection_strategy", "") or "",
                    )
                )
    return loaded

def run_node_9(max_candidates: int = 5, language: str = "Java", **kwargs) -> Dict[str, Any]:
    print(f"\n{'='*60}")
    print(f"🚀 启动 Verify_Node | 代码验证确认（本地源码）")
    print(f"{'='*60}")

    try:
        config = Node9Config.from_params(
            max_candidates=max_candidates,
            **kwargs,
        )
        config.validate()

        llm_client = OpenAI(api_key=config.api_key, base_url=config.base_url)
        rules_path = _node7_rules_path()
        rules_raw = _load_json(rules_path)
        patterns = rules_raw if isinstance(rules_raw, list) else [rules_raw]

        print(f"📋 已加载规则: {rules_path}（共 {len(patterns)} 条）")
        print(f"🤖 LLM 模型: {config.model}")
        print(f"📂 本地源码根目录: {NODE_8_SOURCE_DIR}")
        print("📌 判定策略: 每条候选仅注入其对应的单条 Node6 规则")

        candidates = _load_node7_candidates_with_local_alignment()
        if not candidates:
            stem = _node7_candidates_stem()
            print(f"❌ 未找到任何 Node7 候选（{stem}_mode*_candidates.jsonl）")
            return {"success": False, "error": "未找到 Node7 候选文件"}

        if max_candidates > 0:
            candidates = candidates[:max_candidates]

        print(f"🔍 待验证候选数: {len(candidates)}")

        # 本轮覆盖写回，避免与历史结果混杂
        open(NODE_9_PATHS["verified"], "w", encoding="utf-8").close()

        verified_findings: list[VerifiedFinding] = []
        for i, candidate in enumerate(candidates, 1):
            single_rule = _resolve_single_rule_for_candidate(candidate, patterns)
            rule_name = str(
                single_rule.get("misuse_pattern_name")
                or candidate.misuse_pattern_name
                or "Unknown"
            )
            rule_index = int(
                candidate.pattern_index
                or _pattern_index_from_candidates_stem(candidate.candidates_stem)
                or 0
            )
            print(f"\n{'='*60}")
            print(f"第 {i}/{len(candidates)} 个候选")
            print(
                f"🔍 验证: {candidate.candidates_stem}#{candidate.line_no} | "
                f"{candidate.repository}/{candidate.file_path}"
            )
            print(f"  📐 对应规则: [{rule_index}] {rule_name}")

            local_path = candidate.local_source_path
            full_content = ""
            if local_path and os.path.isfile(local_path):
                try:
                    with open(local_path, "r", encoding="utf-8", errors="replace") as sf:
                        full_content = sf.read()
                    print(f"  📂 本地源码: {local_path}")
                except Exception as exc:
                    print(f"  ⚠️ 读取本地文件失败: {exc}")
            else:
                expected = os.path.join(
                    NODE_8_SOURCE_DIR,
                    candidate.candidates_stem,
                    str(candidate.line_no),
                )
                print(f"  ❌ 未找到本地源码（期望目录: {expected}/）")

            if not full_content:
                finding = VerifiedFinding(
                    repository=candidate.repository,
                    repository_stars=candidate.repository_stars,
                    repository_forks=candidate.repository_forks,
                    file_path=candidate.file_path,
                    file_url=candidate.file_url,
                    is_misuse=False,
                    misuse_type="LOCAL_SOURCE_MISSING",
                    confidence=0.0,
                    root_cause="未找到 Node8 下载的本地源码文件",
                    evidence=[],
                    suggestion="请先运行 CandidateCode_Node 下载源码",
                    query=candidate.query,
                    candidates_file=candidate.candidates_file,
                    candidates_stem=candidate.candidates_stem,
                    line_no=candidate.line_no,
                    local_source_path=local_path or "",
                    pattern_index=rule_index,
                    expected_misuse_pattern=rule_name,
                )
                verified_findings.append(finding)
                _append_jsonl(NODE_9_PATHS["verified"], asdict(finding))
                if i < len(candidates):
                    time.sleep(config.sleep)
                continue

            print(f"  📄 文件共 {len(full_content.splitlines())} 行")
            print(f"  🤖 正在调用 LLM 分析...")

            code_with_lines = "\n".join(
                f"{idx + 1}: {line}" for idx, line in enumerate(full_content.splitlines())
            )
            # max_code_chars <= 0：不截断，送完整源码；>0：仅截取前 N 字符
            if config.max_code_chars and config.max_code_chars > 0:
                code_for_llm = code_with_lines[: config.max_code_chars]
                if len(code_with_lines) > config.max_code_chars:
                    print(
                        f"  ⚠️ 源码已截断: {len(code_with_lines)} -> "
                        f"{config.max_code_chars} 字符（max_code_chars）"
                    )
            else:
                code_for_llm = code_with_lines
                print(f"  📎 送入完整源码: {len(code_for_llm)} 字符（未截断）")

            # 仅注入本候选对应的单条规则
            rules_summary = json.dumps(single_rule, ensure_ascii=False, indent=2)
            pattern_description = (
                candidate.pattern_description
                or str(single_rule.get("description") or "")
            )
            key_apis = candidate.key_apis or _pattern_key_apis(single_rule)
            vulnerable_methods = candidate.vulnerable_methods or list(
                single_rule.get("vulnerable_methods") or []
            )
            detection_strategy = (
                candidate.detection_strategy
                or str(single_rule.get("detection_strategy") or "")
            )
            key_apis_text = ", ".join(str(x) for x in key_apis) if key_apis else "（无）"
            vulnerable_methods_text = (
                ", ".join(str(x) for x in vulnerable_methods)
                if vulnerable_methods
                else "（无）"
            )

            base_prompt = _load_prompt("node_9_verify_prompt.txt")
            if not base_prompt:
                prompt = f"""你是一位资深的代码安全审计专家，精通{language}语言。

## 分析任务
本候选来自模式搜索：{rule_name}（pattern_index={rule_index}）。
请判断该文件是否构成【下面这一条】缺陷规则所描述的误用。不要用其他未给出的模式凑数。

## 本候选对应的缺陷规则（仅此一条）
{rules_summary}

## 候选检索上下文
- Pattern: {rule_name}
- Description: {pattern_description}
- Key APIs: {key_apis_text}
- Vulnerable methods / 入口: {vulnerable_methods_text}
- Detection strategy: {detection_strategy}
- Search Query: {candidate.query}

## 代码文件信息
- Repository: {candidate.repository}
- File: {candidate.file_path}
- URL: {candidate.file_url}

## 代码内容
```
{code_for_llm}
```

## 判断标准
请严格依据上述【这一条】缺陷规则进行判断：
1. 检查代码是否匹配该模式的 target_frameworks_or_classes
2. 检查代码是否包含该模式的 vulnerable_methods（场景/入口）调用
3. 检查代码是否涉及该模式的 key_apis
4. 根据 detection_strategy 描述的检测逻辑进行分析
5. 若不满足本模式，输出 is_misuse=false 且 misuse_type=NOT_MISUSE（不要改判成其他模式）

## 输出要求
请严格按照以下 JSON 格式输出分析结果：
```json
{{
    "is_misuse": true/false,
    "misuse_type": "{rule_name} 或 NOT_MISUSE",
    "confidence": 0.0-1.0,
    "root_cause": "详细的中文根因分析",
    "evidence": ["第 X 行: 关键代码片段1", "第 Y 行: 关键代码片段2"],
    "suggestion": "中文修复建议"
}}
```
"""
            else:
                prompt = base_prompt.format(
                    rules=rules_summary,
                    repository=candidate.repository,
                    file_path=candidate.file_path,
                    file_url=candidate.file_url,
                    query=candidate.query,
                    code=code_for_llm,
                    language=language,
                    misuse_pattern_name=rule_name,
                    pattern_index=rule_index,
                    pattern_description=pattern_description,
                    key_apis=key_apis_text,
                    vulnerable_methods=vulnerable_methods_text,
                    detection_strategy=detection_strategy,
                )

            try:
                response = llm_client.chat.completions.create(
                    model=config.model,
                    messages=[
                        {
                            "role": "system",
                            "content": f"你是一位资深的代码安全审计专家，精通{language}语言。",
                        },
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
                    is_misuse=bool(result.get("is_misuse", False)),
                    misuse_type=result.get("misuse_type", "UNKNOWN"),
                    confidence=float(result.get("confidence", 0.0) or 0.0),
                    root_cause=result.get("root_cause", ""),
                    evidence=result.get("evidence", []) or [],
                    suggestion=result.get("suggestion", ""),
                    query=candidate.query,
                    candidates_file=candidate.candidates_file,
                    candidates_stem=candidate.candidates_stem,
                    line_no=candidate.line_no,
                    local_source_path=local_path,
                    pattern_index=rule_index,
                    expected_misuse_pattern=rule_name,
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
                    query=candidate.query,
                    candidates_file=candidate.candidates_file,
                    candidates_stem=candidate.candidates_stem,
                    line_no=candidate.line_no,
                    local_source_path=local_path,
                    pattern_index=rule_index,
                    expected_misuse_pattern=rule_name,
                )

            verified_findings.append(finding)
            _append_jsonl(NODE_9_PATHS["verified"], asdict(finding))

            if finding.is_misuse:
                print(
                    f"  ✅ 确认存在误用！类型: {finding.misuse_type} | "
                    f"置信度: {finding.confidence * 100:.1f}%"
                )
            else:
                print(f"  ❌ 不是误用 ({finding.misuse_type})")

            if i < len(candidates):
                time.sleep(config.sleep)

        lines = [
            "# Verify_Node 验证报告",
            "",
            f"生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            "",
            f"源码来源: 本地 `{NODE_8_SOURCE_DIR}`（与 `{_node7_candidates_stem()}_mode*_candidates.jsonl` 按行号对齐）",
            f"LLM 模型: `{config.model}`",
            "",
            "## 验证结果统计",
            "",
        ]

        total = len(verified_findings)
        misuse_count = sum(1 for f in verified_findings if f.is_misuse)
        non_misuse_count = total - misuse_count
        missing_count = sum(
            1 for f in verified_findings if f.misuse_type == "LOCAL_SOURCE_MISSING"
        )

        lines.append(f"- 验证候选总数: {total}")
        lines.append(f"- 确认误用: {misuse_count}")
        lines.append(f"- 排除误报: {non_misuse_count}")
        if missing_count:
            lines.append(f"- 本地源码缺失: {missing_count}")
        lines.append("")

        if misuse_count > 0:
            lines.append("## 确认的误用案例")
            lines.append("")
            for idx, finding in enumerate(
                [f for f in verified_findings if f.is_misuse], 1
            ):
                lines.append(f"### {idx}. {finding.repository}")
                lines.append("")
                lines.append(
                    f"- **对齐**: `{finding.candidates_stem}` 第 {finding.line_no} 行"
                )
                lines.append(f"- **本地源码**: `{finding.local_source_path}`")
                lines.append(f"- **文件**: [{finding.file_path}]({finding.file_url})")
                lines.append(f"- **Query**: `{finding.query}`")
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
            lines.append("## 排除的误报 / 未确认")
            lines.append("")
            for finding in [f for f in verified_findings if not f.is_misuse]:
                lines.append(
                    f"- **[{finding.candidates_stem}#{finding.line_no}] "
                    f"{finding.repository}/{finding.file_path}**: "
                    f"{finding.misuse_type} - {finding.root_cause}"
                )
                lines.append("")

        with open(NODE_9_PATHS["report"], "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        print(f"\n📝 Verify_Node 报告已写入 -> {NODE_9_PATHS['report']}")
        print(f"💾 验证结果已写入 -> {NODE_9_PATHS['verified']}")

        print(f"\n✨ Verify_Node 执行完毕！确认误用: {misuse_count} / {len(verified_findings)}")

        return {
            "success": True,
            "verified_count": len(verified_findings),
            "misuse_count": misuse_count,
            "verified_file": NODE_9_PATHS["verified"],
            "report_file": NODE_9_PATHS["report"],
        }

    except Exception as e:
        print(f"\n❌ Verify_Node 运行失败: {e}")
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


def _summary_clip(value: Any, limit: int = 480) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _summary_load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _summary_load_jsonl(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                item = json.loads(line.strip())
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows


def _summary_file_meta(path: str) -> Dict[str, Any]:
    exists = os.path.isfile(path)
    return {
        "path": path,
        "exists": exists,
        "bytes": os.path.getsize(path) if exists else 0,
    }


def collect_pipeline_digest() -> Dict[str, Any]:
    """把节点 0–9 产物收成可送 LLM 的紧凑摘要（不含源码正文）。"""
    candidate_files = sorted(
        glob.glob(os.path.join(BASE_DIR, "node_7_mode*_candidates.jsonl"))
    )

    digest: Dict[str, Any] = {
        "artifacts": {},
        "node_0_keywords": {"present": False, "count": 0, "queries": []},
        "node_1_profile": {"present": False},
        "node_2_issues": {"present": False, "count": 0, "source_code_true": 0, "items": []},
        "node_4_commits": {
            "present": False,
            "count": 0,
            "status": {},
            "ok_with_source": 0,
            "ok_without_source": 0,
            "items": [],
        },
        "node_5_case_facts": {"present": False, "count": 0, "items": []},
        "node_6_rules": {"present": False, "count": 0, "patterns": []},
        "node_7_topic_filters": {"present": False},
        "node_7_candidates": {"present": False, "count": 0, "by_file": [], "items": []},
        "node_9_verified": {
            "present": False,
            "count": 0,
            "misuse_count": 0,
            "not_misuse_count": 0,
            "items": [],
        },
        "node_9_report_excerpt": "",
    }

    # 节点 0
    digest["artifacts"]["node_0_keywords"] = _summary_file_meta(NODE_0_KEYWORDS_FILE)
    if os.path.isfile(NODE_0_KEYWORDS_FILE):
        with open(NODE_0_KEYWORDS_FILE, "r", encoding="utf-8") as f:
            queries = [ln.strip() for ln in f if ln.strip()]
        digest["node_0_keywords"] = {
            "present": True,
            "count": len(queries),
            "queries": queries,
        }

    # 节点 1
    digest["artifacts"]["node_1_topic_profile"] = _summary_file_meta(NODE_1_PROFILE_FILE)
    if os.path.isfile(NODE_1_PROFILE_FILE):
        try:
            profile = _summary_load_json(NODE_1_PROFILE_FILE)
        except Exception:
            profile = {}
        if isinstance(profile, dict):
            digest["node_1_profile"] = {
                "present": True,
                "topic": profile.get("topic") or "",
                "language": profile.get("language") or "",
                "consequence_patterns": profile.get("consequence_patterns") or "",
                "misuse_signal_examples": profile.get("misuse_signal_examples") or "",
                "self_check_narrative": profile.get("self_check_narrative") or "",
                "mention_noise_terms": profile.get("mention_noise_terms") or "",
            }

    # 节点 2
    digest["artifacts"]["node_2_result"] = _summary_file_meta(NODE_2_RESULT_FILE)
    if os.path.isfile(NODE_2_RESULT_FILE):
        issues = _summary_load_jsonl(NODE_2_RESULT_FILE)
        digest["node_2_issues"] = {
            "present": True,
            "count": len(issues),
            "source_code_true": sum(1 for r in issues if r.get("source_code") is True),
            "items": [
                {
                    "title": _summary_clip(r.get("title"), 120),
                    "url": r.get("url") or "",
                    "repository": r.get("repository") or "",
                    "matched_query": r.get("matched_query") or "",
                    "source_code": bool(r.get("source_code")),
                }
                for r in issues
            ],
        }

    # 节点 4
    digest["artifacts"]["node_4_commits"] = _summary_file_meta(NODE_4_COMMITS_FILE)
    if os.path.isfile(NODE_4_COMMITS_FILE):
        records = _summary_load_jsonl(NODE_4_COMMITS_FILE)
        status_counts: Dict[str, int] = {}
        ok_with_source = 0
        ok_without_source = 0
        items = []
        for r in records:
            st = str(r.get("status") or "unknown")
            status_counts[st] = status_counts.get(st, 0) + 1
            commits = r.get("commits") if isinstance(r.get("commits"), list) else []
            sourced = sum(1 for c in commits if isinstance(c, dict) and c.get("source_code"))
            if st == "ok":
                if sourced:
                    ok_with_source += 1
                else:
                    ok_without_source += 1
            compact_commits = []
            for c in commits:
                if not isinstance(c, dict):
                    continue
                msg = (c.get("message") or "").splitlines()[0] if c.get("message") else ""
                compact_commits.append(
                    {
                        "sha": (c.get("sha") or "")[:12],
                        "message": _summary_clip(msg, 140),
                        "source_code": bool(c.get("source_code")),
                        "downloaded": len(c.get("downloaded_files") or []),
                    }
                )
            items.append(
                {
                    "url": r.get("linked_node1_url") or "",
                    "repository": r.get("repository") or "",
                    "status": st,
                    "commit_count": len(compact_commits),
                    "commits": compact_commits,
                }
            )
        digest["node_4_commits"] = {
            "present": True,
            "count": len(records),
            "status": status_counts,
            "ok_with_source": ok_with_source,
            "ok_without_source": ok_without_source,
            "items": items,
        }

    # 节点 5
    digest["artifacts"]["node_5_case_facts"] = _summary_file_meta(NODE_5_CASE_FACTS_JSONL)
    if os.path.isfile(NODE_5_CASE_FACTS_JSONL):
        facts = _summary_load_jsonl(NODE_5_CASE_FACTS_JSONL)
        digest["node_5_case_facts"] = {
            "present": True,
            "count": len(facts),
            "items": [
                {
                    "case_id": r.get("case_id"),
                    "repository": r.get("repository") or "",
                    "title": _summary_clip(r.get("title"), 140),
                    "issue_url": r.get("issue_url") or "",
                    "commit_url": r.get("commit_url") or "",
                    "root_cause_summary": _summary_clip(r.get("root_cause_summary"), 360),
                    "bad_api_usage": (r.get("bad_api_usage") or [])[:8],
                    "confidence": r.get("confidence"),
                }
                for r in facts
            ],
        }

    # 节点 6
    digest["artifacts"]["node_6_rules"] = _summary_file_meta(NODE_6_RULES_JSON)
    if os.path.isfile(NODE_6_RULES_JSON):
        try:
            rules = _summary_load_json(NODE_6_RULES_JSON)
        except Exception:
            rules = []
        if not isinstance(rules, list):
            rules = []
        digest["node_6_rules"] = {
            "present": True,
            "count": len(rules),
            "patterns": [
                {
                    "misuse_pattern_name": r.get("misuse_pattern_name") or "",
                    "description": _summary_clip(r.get("description"), 400),
                    "key_apis": (r.get("key_apis") or [])[:12],
                    "search_query_seeds": (r.get("search_query_seeds") or [])[:12],
                    "vulnerable_methods": (r.get("vulnerable_methods") or [])[:8],
                }
                for r in rules
                if isinstance(r, dict)
            ],
        }

    # 节点 7 过滤槽
    digest["artifacts"]["node_7_topic_filters"] = _summary_file_meta(NODE_7_TOPIC_FILTERS_FILE)
    if os.path.isfile(NODE_7_TOPIC_FILTERS_FILE):
        try:
            filters = _summary_load_json(NODE_7_TOPIC_FILTERS_FILE)
        except Exception:
            filters = {}
        if isinstance(filters, dict):
            digest["node_7_topic_filters"] = {
                "present": True,
                "query_required_terms": filters.get("query_required_terms") or [],
                "false_friend_terms": filters.get("false_friend_terms") or [],
                "real_api_evidence": (filters.get("real_api_evidence") or [])[:16],
                "definition_basenames": filters.get("definition_basenames") or [],
            }

    # 节点 7 候选（所有 mode 文件）
    cand_items = []
    by_file = []
    for path in candidate_files:
        rows = _summary_load_jsonl(path)
        by_file.append({"file": os.path.basename(path), "count": len(rows)})
        for i, r in enumerate(rows, start=1):
            cand_items.append(
                {
                    "file": os.path.basename(path),
                    "line_no": i,
                    "repository": r.get("repository") or "",
                    "file_path": r.get("file_path") or "",
                    "file_url": r.get("file_url") or "",
                    "query": r.get("query") or "",
                    "misuse_pattern_name": r.get("misuse_pattern_name") or "",
                    "source_code": bool(r.get("source_code")),
                    "stars": r.get("repository_stars"),
                }
            )
    digest["artifacts"]["node_7_candidates"] = {
        "files": [_summary_file_meta(p) for p in candidate_files],
        "exists": bool(candidate_files),
    }
    if candidate_files:
        digest["node_7_candidates"] = {
            "present": True,
            "count": len(cand_items),
            "by_file": by_file,
            "items": cand_items,
        }

    # 节点 9
    verified_path = NODE_9_PATHS["verified"]
    report_path = NODE_9_PATHS["report"]
    digest["artifacts"]["node_9_verified"] = _summary_file_meta(verified_path)
    digest["artifacts"]["node_9_verification_report"] = _summary_file_meta(report_path)
    if os.path.isfile(verified_path):
        verified = _summary_load_jsonl(verified_path)
        misuse_n = sum(1 for r in verified if r.get("is_misuse") is True)
        digest["node_9_verified"] = {
            "present": True,
            "count": len(verified),
            "misuse_count": misuse_n,
            "not_misuse_count": len(verified) - misuse_n,
            "items": [
                {
                    "repository": r.get("repository") or "",
                    "file_path": r.get("file_path") or "",
                    "file_url": r.get("file_url") or "",
                    "is_misuse": bool(r.get("is_misuse")),
                    "misuse_type": r.get("misuse_type") or "",
                    "confidence": r.get("confidence"),
                    "root_cause": _summary_clip(r.get("root_cause"), 420),
                    "line_no": r.get("line_no"),
                    "candidates_stem": r.get("candidates_stem") or "",
                }
                for r in verified
            ],
        }
    if os.path.isfile(report_path):
        with open(report_path, "r", encoding="utf-8") as f:
            digest["node_9_report_excerpt"] = _summary_clip(f.read(), 4000)

    n2 = digest["node_2_issues"]
    n4 = digest["node_4_commits"]
    n5 = digest["node_5_case_facts"]
    n6 = digest["node_6_rules"]
    n7c = digest["node_7_candidates"]
    n9 = digest["node_9_verified"]
    digest["funnel"] = {
        "keywords": digest["node_0_keywords"].get("count", 0),
        "issues": n2.get("count", 0),
        "issue_source_code_true": n2.get("source_code_true", 0),
        "commit_records": n4.get("count", 0),
        "commit_ok": (n4.get("status") or {}).get("ok", 0),
        "commit_no_commit_found": (n4.get("status") or {}).get("no_commit_found", 0),
        "commit_no_qualified": (n4.get("status") or {}).get("no_qualified_commit", 0),
        "commit_ok_with_source": n4.get("ok_with_source", 0),
        "case_facts": n5.get("count", 0),
        "rules": n6.get("count", 0),
        "zero_day_candidates": n7c.get("count", 0),
        "verified": n9.get("count", 0),
        "confirmed_misuse": n9.get("misuse_count", 0),
        "excluded_false_positives": n9.get("not_misuse_count", 0),
    }
    return digest


def _render_summary_stats_markdown(topic: str, language: str, digest: Dict[str, Any]) -> str:
    funnel = digest.get("funnel") or {}
    missing = [
        os.path.basename(meta["path"])
        for key, meta in (digest.get("artifacts") or {}).items()
        if isinstance(meta, dict) and meta.get("path") and not meta.get("exists") and key != "node_7_candidates"
    ]
    n7_art = (digest.get("artifacts") or {}).get("node_7_candidates") or {}
    if isinstance(n7_art, dict) and not n7_art.get("exists"):
        missing.append("node_7_mode*_candidates.jsonl")

    lines = [
        f"# 课题运行总结",
        "",
        f"- topic: `{topic}`",
        f"- language: `{language}`",
        f"- generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        "",
        "## 漏斗（程序统计）",
        "",
        f"- 关键词（Keyword_Node）: **{funnel.get('keywords', 0)}**",
        f"- Issue/PR（Issue_Node）: **{funnel.get('issues', 0)}**（source_code=True: {funnel.get('issue_source_code_true', 0)}）",
        f"- 提交记录（Commit_Node）: **{funnel.get('commit_records', 0)}**"
        f"（ok={funnel.get('commit_ok', 0)}, "
        f"no_commit_found={funnel.get('commit_no_commit_found', 0)}, "
        f"no_qualified_commit={funnel.get('commit_no_qualified', 0)}；"
        f"ok 且已下源码={funnel.get('commit_ok_with_source', 0)}）",
        f"- case facts（Fact_Node）: **{funnel.get('case_facts', 0)}**",
        f"- 规则（Rule_Node）: **{funnel.get('rules', 0)}**",
        f"- 零日候选（Search_Node）: **{funnel.get('zero_day_candidates', 0)}**",
        f"- 验证（Verify_Node）: **{funnel.get('verified', 0)}**"
        f"（确认误用={funnel.get('confirmed_misuse', 0)}, "
        f"排除={funnel.get('excluded_false_positives', 0)}）",
        "",
    ]
    if missing:
        lines.append("本轮缺失产物: " + ", ".join(f"`{name}`" for name in missing))
        lines.append("")
    return "\n".join(lines)


def _strip_markdown_fence(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:markdown|md)?\s*", "", text, count=1, flags=re.IGNORECASE)
        text = re.sub(r"\s*```\s*$", "", text)
    return text.strip()


def run_node_summary(
    topic: str | None = None,
    language: str | None = None,
    **kwargs,
) -> Dict[str, Any]:
    """
    Summary_Node：读取 Keyword_Node–Verify_Node 产物，先写漏斗统计，再让 LLM 生成课题综述。
    可在完整流程 Verify_Node 之后自动跑，也可单独运行。
    """
    print(f"\n{'='*60}")
    print("📝 启动 Summary_Node | 汇总 Keyword_Node–Verify_Node 产物")
    print(f"{'='*60}")

    cfg = get_node_config("node_summary") or {}
    if topic is None:
        topic = get_config().get("defaults", {}).get("topic", "")
    if language is None:
        language = get_config().get("defaults", {}).get("language", "")
    temperature = float(kwargs.get("temperature", cfg.get("temperature", 0.2)))
    max_tokens = int(kwargs.get("max_tokens", get_node_llm_max_tokens("node_summary", 8000)))

    digest = collect_pipeline_digest()
    funnel = digest.get("funnel") or {}
    any_present = any(
        (digest.get(key) or {}).get("present")
        for key in (
            "node_0_keywords",
            "node_1_profile",
            "node_2_issues",
            "node_4_commits",
            "node_5_case_facts",
            "node_6_rules",
            "node_7_topic_filters",
            "node_7_candidates",
            "node_9_verified",
        )
    )
    if not any_present:
        print("❌ 未找到 Keyword_Node–Verify_Node 产物，请先运行管线")
        return {"success": False, "error": "没有可总结的产物文件"}

    print(
        f"📊 漏斗: keywords={funnel.get('keywords', 0)} "
        f"issues={funnel.get('issues', 0)} "
        f"ok_commits={funnel.get('commit_ok', 0)} "
        f"facts={funnel.get('case_facts', 0)} "
        f"rules={funnel.get('rules', 0)} "
        f"candidates={funnel.get('zero_day_candidates', 0)} "
        f"verified_misuse={funnel.get('confirmed_misuse', 0)}"
    )

    stats_md = _render_summary_stats_markdown(topic, language, digest)
    narrative = ""
    llm_used = False

    prompt_template = _load_prompt("node_summary_prompt.txt")
    if prompt_template:
        digest_for_llm = {
            k: v
            for k, v in digest.items()
            if k != "node_9_report_excerpt"
        }
        prompt = prompt_template.format(
            topic=topic,
            language=language,
            digest_json=json.dumps(digest_for_llm, ensure_ascii=False, indent=2),
        )
        try:
            llm_client = _get_llm_client()
            print("🤖 正在调用 LLM 撰写综述 ...")
            response = llm_client.chat.completions.create(
                model=_llm_cfg.get("model", "deepseek-v4-pro"),
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You write a faithful Chinese Markdown research summary "
                            "from the given pipeline digest. Do not invent counts or cases."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=temperature,
                max_tokens=max_tokens,
            )
            narrative = _strip_markdown_fence(
                response.choices[0].message.content or ""
            )
            llm_used = bool(narrative.strip())
        except Exception as e:
            print(f"⚠️ LLM 综述失败，仅写入漏斗统计: {e}")
            narrative = ""

    if narrative.strip():
        body = stats_md + "\n## LLM 综述\n\n" + narrative.strip() + "\n"
    else:
        body = stats_md + "\n## LLM 综述\n\n（本轮未生成综述，仅保留漏斗统计。）\n"

    with open(NODE_SUMMARY_FILE, "w", encoding="utf-8") as f:
        f.write(body)

    print(f"💾 总结已写入 -> {NODE_SUMMARY_FILE}")
    return {
        "success": True,
        "llm_used": llm_used,
        "summary_file": NODE_SUMMARY_FILE,
        "funnel": funnel,
        "topic": topic,
        "language": language,
    }


try:
    from .node_10 import run_node_10
    from .node_11 import run_node_11
except ImportError:  # 以脚本方式加载 nodes.py 时的回退
    from node_10 import run_node_10
    from node_11 import run_node_11

