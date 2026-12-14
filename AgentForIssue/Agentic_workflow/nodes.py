import argparse
import base64
import glob
import hashlib
import heapq
import json
import math
import os
import re
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from github import Auth, Github, GithubException
from openai import OpenAI

try:
    from topic_pack import ensure_topic_pack, prompt_fields
except ImportError:
    from Agentic_workflow.topic_pack import ensure_topic_pack, prompt_fields
from config_loader import (
    get_config, get_llm_config, get_github_config, get_node_config,
    get_extension, get_base_dir, get_prompts_dir, get_default,
    get_node_llm_max_tokens, get_node_sleep, get_node_max_code_chars,
    get_github_timeout, get_http_timeout,
    reload_config, get_llm_api_key, get_github_token,
    get_language_stdlib_path_markers, get_requests_proxies,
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
NODE_4_COMMITS_SEARCH_FILE = os.path.join(BASE_DIR, "node_4_commits_search.jsonl")
NODE_4_COMMITS_FINAL_FILE = os.path.join(BASE_DIR, "node_4_commits_final.jsonl")
NODE_4_REPORT_FILE = os.path.join(BASE_DIR, "node_4_report.md")
NODE_4_SOURCE_DIR = os.path.join(BASE_DIR, "node_4_source_code")

NODE_5_CASE_FACTS_JSONL = os.path.join(BASE_DIR, "node_5_case_facts.jsonl")
NODE_6_RULES_JSON = os.path.join(BASE_DIR, "node_6_rules.json")
NODE_7_TOPIC_FILTERS_FILE = os.path.join(BASE_DIR, "node_7_topic_filters.json")
NODE_7_SCOPE_FILE = os.path.join(BASE_DIR, "node_7_search_scope.json")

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
TOPIC_REPOS_FILE = os.path.join(BASE_DIR, "topic_repos.jsonl")
TOPIC_SEED_FILE = os.path.join(BASE_DIR, "topic_seed_issues.txt")
_TOPIC_TAG_SKIP = {
    "python",
    "javascript",
    "typescript",
    "java",
    "go",
    "rust",
    "cpp",
    "c",
    "ruby",
    "php",
    "swift",
    "kotlin",
    "csharp",
    "hacktoberfest",
    "good-first-issue",
}
_TOPIC_NAME_SKIP = {"awesome", "tutorial", "course", "demo", "book", "learn"}
_TOPIC_CONTENT_SKIP = {
    "awesome",
    "tutorial",
    "course",
    "demo",
    "book",
    "education",
    "teaching",
    "educational",
}
_TOPIC_REPO_FILTER = "3"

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

def _default_node7_candidates_stem() -> str:
    cfg = get_node_config("node_7") or {}
    stem = str(cfg.get("candidates_stem") or "node_7").strip()
    return stem or "node_7"


def _load_node7_search_scope() -> dict[str, Any]:
    if not os.path.isfile(NODE_7_SCOPE_FILE):
        return {}
    try:
        raw = _load_json(NODE_7_SCOPE_FILE)
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_node7_search_scope(scope: str, stem: str) -> None:
    payload = {
        "search_scope": scope,
        "candidates_stem": stem,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    with open(NODE_7_SCOPE_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _node7_candidates_stem() -> str:
    """
    候选 jsonl 前缀。默认 node_7 → node_7_mode{N}_candidates.jsonl。
    菜单 7/8/11/9 选定范围后写入 node_7_search_scope.json。
    """
    saved = str(_load_node7_search_scope().get("candidates_stem") or "").strip()
    if saved:
        return saved
    return _default_node7_candidates_stem()


def _normalize_node7_search_scope(raw: Any) -> str:
    token = str(raw or "").strip().lower().replace("-", "_")
    if token in {"android", "android_app", "androidapp"}:
        return "android_app"
    if token in {"jdk", "jdk_local", "jdklocal", "local_jdk"}:
        return "jdk_local"
    return "best_match"


def _search_scope_label(scope: str | None) -> str:
    scope = _normalize_node7_search_scope(scope)
    if scope == "android_app":
        return "Android 应用定向"
    if scope == "jdk_local":
        return "本地 JDK 源码"
    return "GitHub best match"


def _stem_for_search_scope(scope: str | None) -> str:
    scope = _normalize_node7_search_scope(scope)
    if scope == "android_app":
        stem = str(_node7_android_config().get("candidates_stem") or "node_7_android").strip()
        return stem or "node_7_android"
    if scope == "jdk_local":
        stem = str(_node7_jdk_config().get("candidates_stem") or "node_7_jdk").strip()
        return stem or "node_7_jdk"
    repo_stem = _repo_mode_stem()
    if repo_stem:
        return repo_stem
    return _default_node7_candidates_stem()


def _activate_search_scope(scope: str | None) -> tuple[str, str]:
    """选定搜索范围，写入 node_7_search_scope.json，返回 (scope, stem)。"""
    scope = _normalize_node7_search_scope(scope)
    stem = _stem_for_search_scope(scope)
    _save_node7_search_scope(scope, stem)
    return scope, stem


def _node9_output_paths(candidates_stem: str | None = None) -> dict[str, str]:
    """
    node_7 → node_9_verified.jsonl / node_9_verification_report.md
    node_7_android → node_9_android_verified.jsonl / node_9_android_verification_report.md
    """
    stem = _strip_candidates_mode_suffix(candidates_stem or _node7_candidates_stem())
    if stem == "node_7":
        return {
            "verified": os.path.join(BASE_DIR, "node_9_verified.jsonl"),
            "report": os.path.join(BASE_DIR, "node_9_verification_report.md"),
        }
    suffix = stem[len("node_7_") :] if stem.startswith("node_7_") else stem
    return {
        "verified": os.path.join(BASE_DIR, f"node_9_{suffix}_verified.jsonl"),
        "report": os.path.join(BASE_DIR, f"node_9_{suffix}_verification_report.md"),
    }


def _node7_android_config() -> dict[str, Any]:
    cfg = get_node_config("node_7") or {}
    raw = cfg.get("android_app") or {}
    return dict(raw) if isinstance(raw, dict) else {}


def _node7_jdk_config() -> dict[str, Any]:
    cfg = get_node_config("node_7") or {}
    raw = cfg.get("jdk_local") or {}
    return dict(raw) if isinstance(raw, dict) else {}


_JDK_DEFAULT_INCLUDE_GLOBS = [
    "jdk/src/**/native/**/*.c",
    "jdk/src/**/native/**/*.cpp",
    "jdk/src/**/native/**/*.cc",
    "src/**/native/**/*.c",
    "src/**/native/**/*.cpp",
    "src/**/native/**/*.cc",
]
_JDK_DEFAULT_EXCLUDE_DIRS = ["hotspot", "test", "tests"]
_JDK_INDEX_MAX_BYTES = 2 * 1024 * 1024


def _jdk_target_api_names(pattern: dict[str, Any]) -> list[str]:
    """规则 key_apis 去掉清理 API，只拿创建/注册点做本地索引。"""
    excluded: set[str] = set()
    for raw in pattern.get("search_exclude_keywords") or []:
        name = str(raw).strip().split(".")[-1].strip()
        if name:
            excluded.add(name)
    names: list[str] = []
    seen: set[str] = set()
    for raw in _pattern_key_apis(pattern):
        name = str(raw).strip().split(".")[-1].strip()
        if not name or name in excluded or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _jdk_path_excluded(rel: str, excluded_dirs: set[str]) -> bool:
    parts = [part.lower() for part in rel.replace("\\", "/").split("/") if part and part != "."]
    return any(part in excluded_dirs for part in parts)


def _iter_jdk_native_files(
    root: str,
    include_globs: list[str],
    excluded_dirs: set[str],
) -> list[str]:
    from pathlib import Path

    base = Path(root)
    base_resolved = base.resolve()
    seen: set[str] = set()
    files: list[str] = []
    for pattern in include_globs:
        for path in base.glob(pattern):
            if not path.is_file():
                continue
            resolved = path.resolve()
            try:
                rel = resolved.relative_to(base_resolved).as_posix()
            except ValueError:
                continue
            if _jdk_path_excluded(rel, excluded_dirs):
                continue
            full = str(resolved)
            if full in seen:
                continue
            seen.add(full)
            files.append(full)
    files.sort()
    return files


def index_jdk_local_candidates() -> Dict[str, Any]:
    """
    扫描 jdk_local.source_root 下的类库 native，按规则写成
    {candidates_stem}_modeN_candidates.jsonl。
    只覆盖 node_7_jdk_*，不读、不写原来的和 Android 的候选文件。
    """
    cfg = _node7_jdk_config()
    root = str(cfg.get("source_root") or "").strip()
    if not root or not os.path.isdir(root):
        shown = root or "(未配置 workflow.node_7.jdk_local.source_root)"
        return {
            "success": False,
            "error": f"本地 JDK 源码根不存在: {shown}",
            "search_scope": "jdk_local",
        }
    root = os.path.abspath(root)
    include_globs = _str_list_from(cfg.get("include_globs"), default=_JDK_DEFAULT_INCLUDE_GLOBS)
    if not include_globs:
        include_globs = list(_JDK_DEFAULT_INCLUDE_GLOBS)
    excluded = {
        str(item).strip().lower()
        for item in _str_list_from(cfg.get("exclude_dir_names"), default=_JDK_DEFAULT_EXCLUDE_DIRS)
        if str(item).strip()
    }
    stem = str(cfg.get("candidates_stem") or "node_7_jdk").strip() or "node_7_jdk"
    patterns = [item for item in _load_node6_patterns() if isinstance(item, dict)]
    if not patterns:
        return {"success": False, "error": "未读到 node_6 规则", "search_scope": "jdk_local"}

    print(f"\n{'=' * 60}")
    print("📂 本地 JDK 索引 | 只扫类库 native，不下载")
    print(f"{'=' * 60}")
    print(f"📋 源码根: {root}")
    print(f"📋 候选前缀: {stem}_modeN_candidates.jsonl")

    files = _iter_jdk_native_files(root, include_globs, excluded)
    print(f"📋 native 文件: {len(files)}（已排除 {sorted(excluded) or '无'}）")
    repo_name = os.path.basename(root.rstrip(os.sep)) or "jdk"
    repository = f"openjdk/{repo_name}"

    compiled: list[tuple[int, dict[str, Any], Any, list[str]]] = []
    for idx, pattern in enumerate(patterns, start=1):
        names = _jdk_target_api_names(pattern)
        matcher = None
        if names:
            matcher = re.compile("|".join(r"\b" + re.escape(name) + r"\b" for name in names))
        compiled.append((idx, pattern, matcher, names))

    buckets: dict[int, list[dict[str, Any]]] = {idx: [] for idx, _pattern, _matcher, _names in compiled}
    scanned = 0
    for full in files:
        try:
            if os.path.getsize(full) > _JDK_INDEX_MAX_BYTES:
                continue
        except OSError:
            continue
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        scanned += 1
        rel = os.path.relpath(full, root).replace("\\", "/")
        for idx, pattern, matcher, _names in compiled:
            if matcher is None:
                continue
            found: list[str] = []
            seen_name: set[str] = set()
            for match in matcher.finditer(text):
                name = match.group(0)
                if name in seen_name:
                    continue
                seen_name.add(name)
                found.append(name)
            if not found:
                continue
            row = {
                "repository": repository,
                "repository_stars": 0,
                "repository_forks": 0,
                "repository_updated_at": "",
                "file_path": rel,
                "file_url": "",
                "query": f"local:{repo_name}",
                "code_snippet": "",
                "known_issue_hits": [],
                "local_source_path": full,
                "local_source_dir": os.path.dirname(full),
                "source_code": True,
                "native_fetch_done": True,
                "matched_apis": found,
            }
            row.update(_candidate_pattern_metadata(pattern, idx))
            buckets[idx].append(row)

    outputs: list[str] = []
    counts: list[dict[str, Any]] = []
    for idx, pattern, _matcher, _names in compiled:
        out_path = _node7_mode_candidates_path(idx, stem)
        rows = buckets.get(idx) or []
        with open(out_path, "w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        outputs.append(out_path)
        counts.append(
            {
                "pattern_index": idx,
                "pattern_name": str(pattern.get("misuse_pattern_name") or ""),
                "candidates": len(rows),
                "file": out_path,
            }
        )
        print(f"💾 {os.path.basename(out_path)}: {len(rows)} 个文件")

    return {
        "success": True,
        "search_scope": "jdk_local",
        "candidates_stem": stem,
        "source_root": root,
        "native_files": len(files),
        "scanned": scanned,
        "output_files": outputs,
        "per_mode": counts,
    }


def _strip_candidates_mode_suffix(stem: str) -> str:
    base = os.path.splitext(os.path.basename(stem or ""))[0]
    m = re.match(r"^(.*)_mode\d+_candidates$", base)
    return m.group(1) if m else (base or "node_7")


def _node11_extract_prefix(candidates_stem: str | None = None) -> str:
    """
    node_7 → node_11
    node_7_android → node_11_android
    避免 Android 抽取覆盖原 node_11_modeN_extract.jsonl。
    """
    stem = _strip_candidates_mode_suffix(candidates_stem or _node7_candidates_stem())
    if stem == "node_7":
        return "node_11"
    if stem.startswith("node_7_"):
        return "node_11_" + stem[len("node_7_") :]
    return "node_11_" + stem


def _node11_extract_path_from_candidates_file(candidates_file: str) -> str:
    stem = os.path.splitext(os.path.basename(candidates_file or ""))[0]
    idx = _pattern_index_from_candidates_stem(stem) or 1
    prefix = _node11_extract_prefix(stem)
    return os.path.join(BASE_DIR, f"{prefix}_mode{idx}_extract.jsonl")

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

def _node7_resolve_search_languages(primary: str, kwargs: dict[str, Any] | None = None) -> list[str]:
    """
    Node 7 实际搜索语言列表。只读 node_7.search_languages，不改 defaults.language。
    空 / 未配置 → 退回 primary（通常是 defaults.language）。
    """
    node7_cfg = get_node_config("node_7") or {}
    raw = None
    if kwargs is not None and kwargs.get("search_languages") is not None:
        raw = kwargs.get("search_languages")
    else:
        raw = node7_cfg.get("search_languages")
    if isinstance(raw, str) and raw.strip():
        raw = [raw]
    langs: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            token = str(item).strip()
            if token and token not in langs:
                langs.append(token)
    if langs:
        return langs
    fallback = (primary or "").strip() or "Java"
    return [fallback]


def _github_code_search_language(language: str) -> str:
    """GitHub Code Search 的 language: 片段；C++ 等含特殊字符时加引号。"""
    lang = (language or "").strip()
    if not lang:
        return ""
    if re.search(r"[^\w]", lang):
        return f'language:"{lang}"'
    return f"language:{lang}"


def _adapt_seed_for_search_language(seed: str, language: str) -> list[str]:
    """
    按搜索语言改写种子。C/C++ 把 Type.method 拆成 Type->method 和 method；
    其他语言（Java/Python 等）原样。不绑定具体课题 API。
    """
    s = (seed or "").strip()
    if not s:
        return []
    if language in ("C", "C++"):
        match = re.fullmatch(r"([A-Za-z_][\w]*)\.([A-Za-z_][\w]*)", s)
        if match:
            typ, meth = match.group(1), match.group(2)
            return _unique([f"{typ}->{meth}", meth])
    return [s]


def _str_list_from(*raws: Any, default: list[str] | None = None) -> list[str]:
    for raw in raws:
        if raw is None:
            continue
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()]
        return []
    return list(default or [])


@dataclass
class Node7Config:
    language: str
    search_languages: list[str]
    max_queries: int
    llm_expand_queries: int
    hits_per_query: int
    max_per_query: int
    context_lines: int
    sleep: float
    min_stars: int
    path_exclude_substrings: list[str]
    filename_exclude_suffixes: list[str]
    repo_exclude_substrings: list[str]
    path_include_substrings: list[str]
    query_path_qualifiers: list[str]
    search_scope: str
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
        kwargs = dict(kwargs)
        scope = _normalize_node7_search_scope(
            kwargs.get("search_scope", node7_cfg.get("search_scope"))
        )
        android_cfg = _node7_android_config()
        jdk_cfg = _node7_jdk_config()
        if scope == "android_app":
            kwargs["search_scope"] = "android_app"
            kwargs["candidates_stem"] = str(
                android_cfg.get("candidates_stem") or "node_7_android"
            ).strip() or "node_7_android"
            if android_cfg.get("min_stars") is not None:
                kwargs["min_stars"] = android_cfg.get("min_stars")
            if android_cfg.get("search_languages") is not None:
                kwargs["search_languages"] = android_cfg.get("search_languages")
            if android_cfg.get("max_queries") is not None:
                kwargs["max_queries"] = android_cfg.get("max_queries")
            if android_cfg.get("llm_expand_queries") is not None:
                kwargs["llm_expand_queries"] = android_cfg.get("llm_expand_queries")
            extra_repo = android_cfg.get("repo_exclude_substrings") or []
            if extra_repo:
                merged = _str_list_from(
                    kwargs.get("repo_exclude_substrings"),
                    node7_cfg.get("repo_exclude_substrings"),
                    default=[],
                )
                for item in extra_repo:
                    token = str(item).strip()
                    if token and token not in merged:
                        merged.append(token)
                kwargs["repo_exclude_substrings"] = merged
        elif scope == "jdk_local":
            kwargs["search_scope"] = "jdk_local"
            kwargs["candidates_stem"] = (
                str(jdk_cfg.get("candidates_stem") or "node_7_jdk").strip() or "node_7_jdk"
            )

        def _str_list(key: str, default: list[str] | None = None) -> list[str]:
            if key in kwargs and kwargs[key] is not None:
                raw = kwargs[key]
            else:
                raw = node7_cfg.get(key, default or [])
            return _str_list_from(raw, default=default)

        if scope == "android_app":
            path_include = _str_list_from(
                kwargs.get("path_include_substrings"),
                android_cfg.get("path_include_substrings"),
                default=[],
            )
            path_qualifiers = _str_list_from(
                kwargs.get("query_path_qualifiers"),
                android_cfg.get("query_path_qualifiers"),
                default=[],
            )
        else:
            path_include = _str_list_from(kwargs.get("path_include_substrings"), default=[])
            path_qualifiers = _str_list_from(
                kwargs.get("query_path_qualifiers"), default=[]
            )

        primary_language = str(
            kwargs.get("language", _config.get("defaults", {}).get("language", "Java"))
        )
        return cls(
            language=primary_language,
            search_languages=_node7_resolve_search_languages(primary_language, kwargs),
            max_queries=kwargs.get("max_queries", node7_cfg.get("max_queries", 20)),
            llm_expand_queries=kwargs.get(
                "llm_expand_queries", node7_cfg.get("llm_expand_queries", 5)
            ),
            hits_per_query=max(
                1,
                int(kwargs.get("hits_per_query", node7_cfg.get("hits_per_query", 1))),
            ),
            max_per_query=kwargs.get("max_per_query", node7_cfg.get("max_per_query", 100)),
            context_lines=kwargs.get("context_lines", node7_cfg.get("context_lines", 45)),
            sleep=kwargs.get("sleep", node7_cfg.get("sleep", 0.8)),
            min_stars=int(kwargs.get("min_stars", node7_cfg.get("min_stars", 50))),
            path_exclude_substrings=_str_list("path_exclude_substrings"),
            filename_exclude_suffixes=_str_list("filename_exclude_suffixes"),
            repo_exclude_substrings=_str_list("repo_exclude_substrings"),
            path_include_substrings=path_include,
            query_path_qualifiers=path_qualifiers,
            search_scope=scope,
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
    resume: bool = True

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
            resume=bool(kwargs.get("resume", node9_cfg.get("resume", True))),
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
    search_language: str = ""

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
    input_mode: str = "sliced"
    slice_count: int = 0
    slice_entries: list[str] = field(default_factory=list)
    extract_status: str = ""
    verified_at: str = ""


def _node11_extract_path(pattern_index: int, candidates_stem: str | None = None) -> str:
    prefix = _node11_extract_prefix(candidates_stem)
    return os.path.join(BASE_DIR, f"{prefix}_mode{int(pattern_index)}_extract.jsonl")


def _require_node11_extract_files(
    candidates: list["CodeCandidate"], prefix: str | None = None
) -> None:
    needed: dict[int, str] = {}
    for cand in candidates:
        idx = int(cand.pattern_index or 0) or _pattern_index_from_candidates_stem(
            cand.candidates_stem
        )
        if idx:
            needed[idx] = cand.candidates_stem
    use_prefix = prefix or _node11_extract_prefix()
    missing = []
    for idx, stem in sorted(needed.items()):
        path = os.path.join(BASE_DIR, f"{use_prefix}_mode{int(idx)}_extract.jsonl")
        if not os.path.isfile(path):
            missing.append(path)
    if missing:
        raise RuntimeError(
            "未找到 Node 11 切片，请先运行 Extract_Node（菜单 11），不会退回整文件验证:\n"
            + "\n".join(f"  - {p}" for p in missing)
        )


def _load_node11_extract_index(prefix: str | None = None) -> dict[tuple[int, int], dict]:
    """(pattern_index, line_no) → 切片记录。prefix 为空时读当前范围的 Node 11。"""
    index: dict[tuple[int, int], dict] = {}
    prefix = prefix or _node11_extract_prefix()
    pattern = re.compile(rf"^{re.escape(prefix)}_mode(\d+)_extract\.jsonl$")
    for path in sorted(glob.glob(os.path.join(BASE_DIR, f"{prefix}_mode*_extract.jsonl"))):
        m = pattern.match(os.path.basename(path))
        if not m:
            continue
        idx = int(m.group(1))
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                if not raw.strip():
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict):
                    index[(idx, int(rec.get("line_no") or 0))] = rec
    return index


def _format_api_hits(items: list | None) -> str:
    bits = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        api = str(item.get("api") or "").strip()
        line = item.get("line")
        if api and line:
            bits.append(f"{api}@{line}")
        elif api:
            bits.append(api)
    return ", ".join(bits) if bits else "（无）"


def _dedupe_cleanup_else(hints: list[dict]) -> list[dict]:
    seen: set[tuple] = set()
    out: list[dict] = []
    for hint in hints:
        for item in hint.get("cleanup_else") or []:
            if not isinstance(item, dict):
                continue
            key = (
                str(item.get("file") or ""),
                str(item.get("function") or ""),
                int(item.get("line") or 0),
                str(item.get("api") or ""),
            )
            if key in seen or not key[3]:
                continue
            seen.add(key)
            out.append(item)
    return out


_NODE9_SKIP_TYPES = {"SKIPPED_NO_SLICE"}


def _format_slice_pack(hints: list[dict], max_chars: int) -> str:
    shared = _dedupe_cleanup_else(hints)
    parts: list[str] = []
    if shared:
        parts.append("## 跨函数清理（同目录其它函数中的 Delete，可能与创建点配对）")
        for item in shared:
            snip = str(item.get("snippet") or "").strip()
            line = (
                f"- {item.get('file')}:{item.get('function')} "
                f"L{item.get('line')} {item.get('api')}"
            )
            if snip:
                line += f" | {snip}"
            parts.append(line)
        parts.append("")
    for i, hint in enumerate(hints, 1):
        trunc = "（函数原文已截断）" if hint.get("body_truncated") else ""
        parts.append(
            f"### 切片 {i}: {hint.get('entry')} "
            f"({hint.get('file')} L{hint.get('start_line')}-{hint.get('end_line')}){trunc}"
        )
        parts.append(f"- creates: {_format_api_hits(hint.get('creates'))}")
        parts.append(f"- cleanup_here: {_format_api_hits(hint.get('cleanup_here'))}")
        if hint.get("reason"):
            parts.append(f"- reason: {hint.get('reason')}")
        parts.append("```")
        parts.append(str(hint.get("body") or "").rstrip())
        parts.append("```")
        parts.append("")
    text = "\n".join(parts).strip()
    if max_chars and max_chars > 0 and len(text) > max_chars:
        return text[:max_chars] + "\n/* ... slice pack truncated ... */"
    return text


def _make_verified_finding(
    candidate: "CodeCandidate",
    *,
    rule_name: str,
    rule_index: int,
    is_misuse: bool,
    misuse_type: str,
    confidence: float,
    root_cause: str,
    evidence: list | None = None,
    suggestion: str = "",
    slice_count: int = 0,
    slice_entries: list[str] | None = None,
    extract_status: str = "",
) -> VerifiedFinding:
    return VerifiedFinding(
        repository=candidate.repository,
        repository_stars=candidate.repository_stars,
        repository_forks=candidate.repository_forks,
        file_path=candidate.file_path,
        file_url=candidate.file_url,
        is_misuse=is_misuse,
        misuse_type=misuse_type,
        confidence=confidence,
        root_cause=root_cause,
        evidence=list(evidence or []),
        suggestion=suggestion,
        query=candidate.query,
        candidates_file=candidate.candidates_file,
        candidates_stem=candidate.candidates_stem,
        line_no=candidate.line_no,
        local_source_path=candidate.local_source_path or "",
        pattern_index=rule_index,
        expected_misuse_pattern=rule_name,
        input_mode="sliced",
        slice_count=slice_count,
        slice_entries=list(slice_entries or []),
        extract_status=extract_status,
        verified_at=time.strftime("%Y-%m-%d %H:%M:%S"),
    )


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


def _node9_resume_key(stem: str, line_no: int) -> tuple[str, int]:
    return (str(stem or ""), int(line_no or 0))


def _node9_finding_key(finding: VerifiedFinding) -> tuple[str, int]:
    return _node9_resume_key(finding.candidates_stem, finding.line_no)


def _node9_heading(idx: int, finding: VerifiedFinding, is_new: bool) -> str:
    title = f"### {idx}. {finding.repository}"
    ts = str(finding.verified_at or "").strip()
    if ts:
        title += f" ({ts})"
    if is_new:
        title += " 本次新增"
    return title


def _node9_new_index_line(finding: VerifiedFinding) -> str:
    loc = f"`{finding.candidates_stem}#{finding.line_no}`"
    ts = str(finding.verified_at or "").strip()
    when = f"（{ts}）" if ts else ""
    if finding.misuse_type in _NODE9_SKIP_TYPES:
        kind = f"未调用 LLM {finding.extract_status or finding.misuse_type}"
    elif finding.is_misuse:
        kind = f"确认误用 {finding.misuse_type} {finding.confidence * 100:.1f}%"
    else:
        kind = f"排除误报 {finding.misuse_type}"
    return f"- **{finding.repository}** {loc}{when}: {kind}"


def _verified_finding_from_row(row: dict[str, Any]) -> VerifiedFinding:
    return VerifiedFinding(
        repository=str(row.get("repository") or ""),
        repository_stars=int(row.get("repository_stars") or 0),
        repository_forks=int(row.get("repository_forks") or 0),
        file_path=str(row.get("file_path") or ""),
        file_url=str(row.get("file_url") or ""),
        is_misuse=bool(row.get("is_misuse", False)),
        misuse_type=str(row.get("misuse_type") or ""),
        confidence=float(row.get("confidence") or 0.0),
        root_cause=str(row.get("root_cause") or ""),
        evidence=list(row.get("evidence") or []),
        suggestion=str(row.get("suggestion") or ""),
        query=str(row.get("query") or ""),
        candidates_file=str(row.get("candidates_file") or ""),
        candidates_stem=str(row.get("candidates_stem") or ""),
        line_no=int(row.get("line_no") or 0),
        local_source_path=str(row.get("local_source_path") or ""),
        pattern_index=int(row.get("pattern_index") or 0),
        expected_misuse_pattern=str(row.get("expected_misuse_pattern") or ""),
        input_mode=str(row.get("input_mode") or "sliced"),
        slice_count=int(row.get("slice_count") or 0),
        slice_entries=list(row.get("slice_entries") or []),
        extract_status=str(row.get("extract_status") or ""),
        verified_at=str(row.get("verified_at") or ""),
    )


def _load_node9_verified_index(
    path: str | None = None,
) -> dict[tuple[str, int], VerifiedFinding]:
    """已有验证结果，按 (candidates_stem, line_no) 索引；同 key 后写覆盖先写。"""
    path = path or _node9_output_paths()["verified"]
    index: dict[tuple[str, int], VerifiedFinding] = {}
    if not os.path.isfile(path):
        return index
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            finding = _verified_finding_from_row(row)
            key = _node9_resume_key(finding.candidates_stem, finding.line_no)
            if key[1] <= 0:
                continue
            index[key] = finding
    return index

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
    qualifier = _github_code_search_language(language)
    if not qualifier:
        return q
    return f"{q} {qualifier}"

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

def _node7_path_include_reason(file_path: str, config: "Node7Config") -> str:
    """Android 定向等：路径必须命中 include 列表之一。空列表=不限制。"""
    required = [str(x).strip() for x in (config.path_include_substrings or []) if str(x).strip()]
    if not required:
        return ""
    path_norm = "/" + (file_path or "").replace("\\", "/").lower().strip("/") + "/"
    for sub in required:
        token = sub.lower().replace("\\", "/").strip("/")
        if token and f"/{token}/" in path_norm:
            return ""
    return "非目标应用路径"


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
    fields = _topic_prompt_fields(topic, language)
    prompt = _format_prompt(
        base_prompt,
        topic=topic,
        language=language,
        extension=get_extension(language),
        type_tokens=json.dumps(symbols.get("type_tokens") or [], ensure_ascii=False),
        key_apis=json.dumps(symbols.get("key_apis") or [], ensure_ascii=False),
        seeds=json.dumps(symbols.get("seeds") or [], ensure_ascii=False),
        fallback_json=json.dumps(fallback, ensure_ascii=False, indent=2),
        **fields,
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
    reason = _node7_path_include_reason(file_path, config)
    if reason:
        return reason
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
    adapted_seeds: list[str] = []
    for seed in raw_seeds:
        adapted_seeds.extend(_adapt_seed_for_search_language(str(seed), config.language))
    seed_queries = _normalize_code_search_queries(
        adapted_seeds, config.language, config.query_required_terms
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
    if config.query_path_qualifiers:
        queries = _expand_queries_with_paths(
            queries, config.query_path_qualifiers, config.max_queries
        )
    return queries, seed_queries, llm_expanded


def _query_has_path_qualifier(query: str) -> bool:
    return bool(re.search(r"\bpath\s*:", query or "", flags=re.IGNORECASE))


def _strip_path_qualifiers(query: str) -> str:
    q = re.sub(r"\bpath\s*:\s*[^\s]+", " ", query or "", flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", q).strip()


def _attach_path_qualifier(query: str, path: str) -> str:
    q = (query or "").strip()
    token = (path or "").strip().strip("/")
    if not q or not token:
        return q
    if re.search(rf"\bpath\s*:\s*{re.escape(token)}\b", q, flags=re.IGNORECASE):
        return q
    return f"{q} path:{token}"


def _expand_queries_with_paths(
    queries: list[str],
    paths: list[str],
    max_queries: int,
) -> list[str]:
    """每条 query 配上 path: 限定；GitHub 不支持 OR，所以拆成多条。"""
    tokens = [str(p).strip().strip("/") for p in (paths or []) if str(p).strip()]
    if not tokens:
        return list(queries or [])
    out: list[str] = []
    seen: set[str] = set()
    cap = max(1, int(max_queries or 0) or len(queries) * len(tokens))
    for query in queries or []:
        base = _strip_path_qualifiers(query)
        if not base:
            continue
        for path in tokens:
            cleaned = _sanitize_code_search_query(_attach_path_qualifier(base, path))
            if not cleaned or cleaned in seen:
                continue
            seen.add(cleaned)
            out.append(cleaned)
            if len(out) >= cap:
                return out
    return out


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
        model=get_llm_config().get("model", "deepseek-v4.1-flash-krill"),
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

def _topic_prompt_fields(topic: str, language: str) -> Dict[str, str]:
    """课题材料。骨架提示词用这些空；旧提示词没有这些空时，多出来的字段会被忽略。"""
    try:
        return prompt_fields(ensure_topic_pack(topic, language))
    except Exception as exc:
        print(f"⚠️ 课题材料不可用: {exc}")
        return {}


def _format_prompt(template: str, **fields: Any) -> str:
    try:
        return template.format(**fields)
    except KeyError as exc:
        raise RuntimeError(
            f"提示词缺少课题材料里的 {exc}。先跑 Profile_Node，或检查 topic_pack.json。"
        ) from exc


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
    pack_fields = _topic_prompt_fields(topic, language)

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

    fewshot_json = pack_fields.get("fewshot_json") or ""
    if not fewshot_json:
        fewshot_path = os.path.join(PROMPTS_DIR, "node_1_fewshot.json")
        if os.path.exists(fewshot_path):
            with open(fewshot_path, "r", encoding="utf-8") as f:
                raw_fewshot = f.read().strip()
            try:
                sample_topic = str(json.loads(raw_fewshot).get("topic") or "").strip()
            except json.JSONDecodeError:
                sample_topic = ""
            if sample_topic == topic:
                fewshot_json = raw_fewshot
    if not fewshot_json:
        raise RuntimeError("课题材料没有生成，不能拿别的课题的例子来写画像。")

    base_prompt = _load_prompt("node_1_profile_prompt.txt")
    if not base_prompt:
        raise RuntimeError("未找到 prompts/node_1_profile_prompt.txt")

    prompt = _format_prompt(
        base_prompt,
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
                        model=get_llm_config().get("model", "deepseek-v4.1-flash-krill"),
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

_NATIVE_SOURCE_EXTS = (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh", ".hxx")


def _node4_filter_language_files(files: List[str], language: str) -> List[str]:
    ext = get_extension(language).lower()
    kept = []
    for path in files or []:
        p = (path or "").strip()
        if p.lower().endswith(ext):
            kept.append(p)
    return kept


def _node4_native_source_files(files: List[str]) -> List[str]:
    kept = []
    for path in files or []:
        p = (path or "").strip()
        if p.lower().endswith(_NATIVE_SOURCE_EXTS):
            kept.append(p)
    return kept


def _node4_files_to_download(files: List[str], language: str) -> List[str]:
    """
    优先下当前 language 的变更文件。提交里同时有该语言文件和 C/C++ 源文件时，两类都下。
    若提交里没有该语言文件（例如 JNI 修正在 .c），则退回下载全部变更文件。
    """
    raw = [(p or "").strip() for p in (files or []) if (p or "").strip()]
    lang_files = _node4_filter_language_files(raw, language)
    if not lang_files:
        return raw
    merged: List[str] = []
    seen: set[str] = set()
    for path in lang_files + _node4_native_source_files(raw):
        if path in seen:
            continue
        seen.add(path)
        merged.append(path)
    return merged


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
    elif lang_only and len(lang_files) > len(lang_only):
        print(
            f"    ℹ️ 提交同时改了 {get_extension(language)} 和 C/C++，"
            f"两类都下，共 {len(lang_files)} 个文件"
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


def _node4_load_jsonl(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not os.path.exists(path):
        return rows
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                rec = json.loads(line.strip())
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict):
                rows.append(rec)
    return rows


def _node4_record_shas(record: Dict[str, Any]) -> set:
    shas = set()
    for commit in record.get("commits") or []:
        if not isinstance(commit, dict):
            continue
        sha = (commit.get("sha") or "").strip().lower()
        if sha:
            shas.add(sha)
    return shas


def rebuild_node4_commits_final() -> Dict[str, Any]:
    """
    由 Issue 通道 + commit 搜索通道派生 node_4_commits_final.jsonl。
    每次整文件重算；去重键为 commit sha，Issue 通道优先。
    """
    issue_rows = _node4_load_jsonl(NODE_4_COMMITS_FILE)
    search_rows = _node4_load_jsonl(NODE_4_COMMITS_SEARCH_FILE)
    issue_shas: set = set()
    for rec in issue_rows:
        issue_shas |= _node4_record_shas(rec)

    final_rows: List[Dict[str, Any]] = list(issue_rows)
    seen = set(issue_shas)
    added_search = 0
    dropped_dup = 0
    for rec in search_rows:
        shas = _node4_record_shas(rec)
        if shas and (shas & seen):
            dropped_dup += 1
            continue
        final_rows.append(rec)
        seen |= shas
        added_search += 1

    _write_jsonl(NODE_4_COMMITS_FINAL_FILE, final_rows)
    print(
        f"🔗 并集 -> {NODE_4_COMMITS_FINAL_FILE} | "
        f"issue={len(issue_rows)} search={len(search_rows)} "
        f"search入选={added_search} sha碰撞丢弃={dropped_dup} "
        f"final={len(final_rows)}"
    )
    return {
        "success": True,
        "result_file": NODE_4_COMMITS_FINAL_FILE,
        "issue_count": len(issue_rows),
        "search_count": len(search_rows),
        "search_kept": added_search,
        "search_dropped_dup": dropped_dup,
        "final_count": len(final_rows),
    }


def run_node_14(**kwargs) -> Dict[str, Any]:
    """
    Merge_Commit_Node：把 node_4_commits.jsonl 与 node_4_commits_search.jsonl
    按 sha 并集，整文件重写 node_4_commits_final.jsonl。
    """
    print(f"\n{'='*60}")
    print(f"🚀 启动 Merge_Commit_Node | 合并 Issue 通道与 commit 搜索通道")
    print(f"{'='*60}")
    if not os.path.exists(NODE_4_COMMITS_FILE) and not os.path.exists(NODE_4_COMMITS_SEARCH_FILE):
        print("❌ 未找到 node_4_commits.jsonl 和 node_4_commits_search.jsonl，请先跑 Commit_Node / Commit_Search_Node")
        return {
            "success": False,
            "error": "两边提交库都不存在",
            "result_file": NODE_4_COMMITS_FINAL_FILE,
            "final_count": 0,
        }
    result = rebuild_node4_commits_final()
    print(f"\n✨ Merge_Commit_Node 执行完毕！")
    return result


_DOC_ONLY_SUFFIXES = (".md", ".txt", ".rst", ".adoc")
_DOC_ONLY_NAMES = {"changelog", "changelog.md", "readme", "readme.md"}
_MERGE_MSG_RE = re.compile(r"^\s*(merge\b|chore\b|docs\b|ci\b|bump\b)", re.IGNORECASE)


def _node4_search_collect_shas(path: str) -> set:
    shas = set()
    if not os.path.exists(path):
        return shas
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                rec = json.loads(line.strip())
            except json.JSONDecodeError:
                continue
            for commit in rec.get("commits") or []:
                if not isinstance(commit, dict):
                    continue
                sha = (commit.get("sha") or "").strip().lower()
                if sha:
                    shas.add(sha)
    return shas


def _node4_search_files_docs_only(files: List[str]) -> bool:
    names = [(p or "").strip() for p in (files or []) if (p or "").strip()]
    if not names:
        return False
    for path in names:
        base = os.path.basename(path).lower()
        ext = os.path.splitext(base)[1]
        if base not in _DOC_ONLY_NAMES and ext not in _DOC_ONLY_SUFFIXES:
            return False
    return True


def _node4_search_load_queries(queries: List[str] | None) -> List[str]:
    if queries:
        return [q.strip() for q in queries if str(q).strip()]
    if not os.path.exists(NODE_0_KEYWORDS_FILE):
        return []
    with open(NODE_0_KEYWORDS_FILE, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def _node4_search_llm_yes(
    llm_client: OpenAI,
    prompt_template: str,
    topic_profile: Dict[str, Any],
    topic: str,
    keyword: str,
    message: str,
    files: List[str],
    message_max_chars: int,
) -> bool:
    msg = (message or "").strip()
    if not msg:
        return False
    if message_max_chars > 0 and len(msg) > message_max_chars:
        msg = msg[:message_max_chars] + "\n...[message truncated]...\n"
    file_lines = [(p or "").strip() for p in (files or []) if (p or "").strip()]
    files_block = "\n".join(file_lines[:80]) if file_lines else "（无文件列表）"
    msg_safe = msg.replace("{", "{{").replace("}", "}}")
    files_safe = files_block.replace("{", "{{").replace("}", "}}")
    if prompt_template:
        prompt = prompt_template.format(
            topic=topic,
            keyword=keyword,
            message=msg_safe,
            files=files_safe,
            consequence_patterns=topic_profile["consequence_patterns"],
            misuse_signal_examples=topic_profile["misuse_signal_examples"],
            self_check_narrative=topic_profile["self_check_narrative"],
            mention_noise_terms=topic_profile["mention_noise_terms"],
            no_deprecation_example=topic_profile["no_deprecation_example"],
            no_spurious_example=topic_profile["no_spurious_example"],
            no_omnibus_example=topic_profile["no_omnibus_example"],
            no_correct_adoption_example=topic_profile["no_correct_adoption_example"],
        )
    else:
        prompt = (
            f"判断该 commit 是否与检索词【{keyword}】和课题【{topic}】直接相关。"
            f"只回答 YES 或 NO。\n\nmessage:\n{msg}\n\nfiles:\n{files_block}"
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


def run_node_4_search(
    topic: str | None = None,
    language: str | None = None,
    queries: List[str] | None = None,
    sleep: float | None = None,
    **kwargs,
) -> Dict[str, Any]:
    """
    Commit_Search_Node：按关键词直接搜索 GitHub commit，YES 立即追加写入
    node_4_commits_search.jsonl（不覆盖）。每个关键词本轮最多 commits_per_query 条。
    """
    print(f"\n{'='*60}")
    print(f"🚀 启动 Commit_Search_Node | 直接搜索 commit 入库")
    print(f"{'='*60}")

    node_cfg = get_node_config("node_4_search") or {}
    if sleep is None:
        sleep = float(kwargs.get("sleep", node_cfg.get("sleep", 1.0)))
    commits_per_query = int(
        kwargs.get("commits_per_query", node_cfg.get("commits_per_query", 1))
    )
    max_llm_candidates = int(
        kwargs.get(
            "max_llm_candidates_per_query",
            node_cfg.get("max_llm_candidates_per_query", 50),
        )
    )
    save_patch = bool(kwargs.get("save_patch", node_cfg.get("save_patch", True)))
    message_max_chars = int(
        kwargs.get("message_max_chars", node_cfg.get("message_max_chars", 4000))
    )
    if topic is None:
        topic = get_config().get("defaults", {}).get(
            "topic", "ThreadLocal misuse in Java thread pools"
        )
    if language is None:
        language = get_config().get("defaults", {}).get("language", "Java")

    try:
        topic_profile = _load_topic_profile(topic)
    except RuntimeError as e:
        print(f"❌ {e}")
        return {
            "success": False,
            "error": str(e),
            "added_count": 0,
            "result_file": NODE_4_COMMITS_SEARCH_FILE,
        }

    queries = _node4_search_load_queries(queries)
    if not queries:
        print("❌ 没有找到关键词，请先运行 Keyword_Node 或传入 queries")
        return {
            "success": False,
            "error": "没有关键词",
            "added_count": 0,
            "result_file": NODE_4_COMMITS_SEARCH_FILE,
        }

    search_shas = _node4_search_collect_shas(NODE_4_COMMITS_SEARCH_FILE)
    issue_shas = _node4_search_collect_shas(NODE_4_COMMITS_FILE)
    seen_shas = set(search_shas) | set(issue_shas)
    print(
        f"💾 已锁定 sha {len(seen_shas)} 个"
        f"（search 库 {len(search_shas)} + Issue 通道 {len(issue_shas)}），本次跳过"
    )

    llm_client = _get_llm_client()
    github_client = _get_github_client()
    prompt_template = _load_prompt("node_4_search_filter_prompt.txt")
    os.makedirs(NODE_4_SOURCE_DIR, exist_ok=True)

    print(f"⚙️ topic={topic}")
    print(f"⚙️ language={language}")
    print(f"⚙️ 每词目标 YES: {commits_per_query}")
    print(f"⚙️ 每词最多送 LLM: {max_llm_candidates}")
    print(f"🔍 关键词: {queries}\n")

    total_added = 0
    per_query_stats: List[Dict[str, Any]] = []

    for query in queries:
        print(f"\n🔍 正在检索 commit: '{query}' ...")
        accepted = 0
        llm_seen = 0
        stop_reason = "search_exhausted"
        search_q = f"{query} merge:false"

        try:
            for hit in github_client.search_commits(query=search_q):
                if accepted >= commits_per_query:
                    stop_reason = "target_reached"
                    break
                if llm_seen >= max_llm_candidates:
                    stop_reason = "llm_cap_reached"
                    break

                try:
                    sha = (hit.sha or "").strip()
                    repo_obj = hit.repository
                    repository = (repo_obj.full_name if repo_obj else "") or ""
                    parents = hit.parents or []
                    raw_message = ""
                    if hit.commit is not None:
                        raw_message = hit.commit.message or ""
                    html_url = hit.html_url or ""
                except Exception as e:
                    print(f"  [跳过-解析失败] {e}")
                    continue

                sha_key = sha.lower()
                if not sha or not repository:
                    continue
                if sha_key in seen_shas:
                    continue
                if len(parents) >= 2:
                    seen_shas.add(sha_key)
                    continue
                if not raw_message.strip() or len(raw_message.strip()) < 12:
                    seen_shas.add(sha_key)
                    continue
                if _MERGE_MSG_RE.match(raw_message):
                    seen_shas.add(sha_key)
                    continue

                detail = _node4_get_commit(repository, sha)
                time.sleep(sleep)
                message = (detail.get("message") or raw_message or "").strip()
                files = detail.get("files") or []
                author_date = detail.get("author_date") or ""
                commit_url = detail.get("url") or html_url or (
                    f"https://github.com/{repository}/commit/{sha}"
                )

                if _node4_search_files_docs_only(files):
                    print(f"  [跳过-仅文档] {repository} {sha[:12]}")
                    seen_shas.add(sha_key)
                    continue

                llm_seen += 1
                is_yes = _node4_search_llm_yes(
                    llm_client=llm_client,
                    prompt_template=prompt_template,
                    topic_profile=topic_profile,
                    topic=topic,
                    keyword=query,
                    message=message,
                    files=files,
                    message_max_chars=message_max_chars,
                )
                seen_shas.add(sha_key)

                if not is_yes:
                    print(f"  [过滤] {repository} {sha[:12]} | {message.splitlines()[0][:80]}")
                    time.sleep(sleep)
                    continue

                assets = _node4_download_commit_assets(
                    repository=repository,
                    sha=sha,
                    files=files,
                    language=language,
                    save_patch=save_patch,
                    sleep=sleep,
                )
                record = _node4_build_record(
                    {
                        "url": commit_url,
                        "repository": repository,
                        "matched_query": query,
                    },
                    source="from_commit_search",
                    status="ok",
                    commits_payload=[
                        {
                            "sha": sha,
                            "url": commit_url,
                            "message": message,
                            "author_date": author_date,
                            "files": files,
                            "is_merge_commit": False,
                            "source_code": assets["source_code"],
                            "has_patch": assets["has_patch"],
                            "local_dir": assets["local_dir"],
                            "downloaded_files": assets["downloaded_files"],
                        }
                    ],
                    associated_pr=None,
                )
                with open(NODE_4_COMMITS_SEARCH_FILE, "a", encoding="utf-8") as f_res:
                    f_res.write(json.dumps(record, ensure_ascii=False) + "\n")
                accepted += 1
                total_added += 1
                title = message.splitlines()[0][:80]
                print(
                    f"  [保留+写入] ({accepted}/{commits_per_query}) -> "
                    f"{repository} {sha[:12]} | {title}"
                )
                time.sleep(sleep)
                if accepted >= commits_per_query:
                    stop_reason = "target_reached"
                    break
        except Exception as e:
            print(f"⚠️ 检索 '{query}' 失败: {e}")
            stop_reason = "error"

        if accepted >= commits_per_query:
            stop_reason = "target_reached"
            print(
                f"  ✅ 本词结束: 入库 {accepted}/{commits_per_query}，"
                f"LLM 新候选 {llm_seen}（已凑满）"
            )
        elif stop_reason == "llm_cap_reached":
            print(
                f"  ⚠️ 本词结束: 入库 {accepted}/{commits_per_query}，"
                f"LLM 新候选已达 {llm_seen}/{max_llm_candidates}（未凑满）"
            )
        elif stop_reason == "error":
            print(
                f"  ⚠️ 本词结束: 入库 {accepted}/{commits_per_query}，"
                f"LLM 新候选 {llm_seen}（检索出错）"
            )
        else:
            print(
                f"  ⚠️ 本词结束: 入库 {accepted}/{commits_per_query}，"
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
        print(f"\n💾 本轮新增已追加写入 -> {NODE_4_COMMITS_SEARCH_FILE}")
        print(f"\n✨ 成功录入 {total_added} 个 commit。")
    else:
        print("\n⚠️ 未发现高度相关的 commit，未执行文件写入。")

    print(f"\n✨ Commit_Search_Node 执行完毕！本次成功录入 {total_added} 个 commit。")
    return {
        "success": True,
        "added_count": total_added,
        "result_file": NODE_4_COMMITS_SEARCH_FILE,
        "used_queries": queries,
        "per_query_stats": per_query_stats,
        "source_code_dir": NODE_4_SOURCE_DIR,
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

    topic, language = str(get_default("topic") or ""), str(get_default("language") or "Java")
    reason = _topic_prompt_fields(topic, language).get("extract_reason") or ""
    if "{extract_reason}" in base_prompt and not reason:
        raise RuntimeError("提示词需要课题材料里的 extract_reason。先跑 Profile_Node，或检查 topic_pack.json。")
    prompt = (
        base_prompt
        .replace("{title}", title or "")
        .replace("{issue_body}", body_for_llm)
        .replace("{extract_reason}", reason)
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

def _node6_topic_fields() -> dict[str, str]:
    """节点 6 提示词里的课题边界。画像缺失或课题对不上时，只留课题原文。"""
    topic = str(get_default("topic", "") or "").strip()
    fields = {
        "topic": topic or "（未配置课题）",
        "consequence_patterns": "（无）",
        "self_check_narrative": "（无）",
        "no_spurious_example": "（无）",
    }
    if not topic or not os.path.exists(NODE_1_PROFILE_FILE):
        return fields
    try:
        with open(NODE_1_PROFILE_FILE, "r", encoding="utf-8") as handle:
            profile = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return fields
    if profile.get("topic") != topic:
        return fields
    for key in ("consequence_patterns", "self_check_narrative", "no_spurious_example"):
        value = str(profile.get(key) or "").strip()
        if value:
            fields[key] = value
    return fields


def _fill_node6_prompt(template: str, **extra: str) -> str:
    fields = _node6_topic_fields()
    fields.update(extra)
    text = template
    for key, value in fields.items():
        text = text.replace("{" + key + "}", value)
    return text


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
        user_prompt = _fill_node6_prompt(prompt_tmpl, case_facts=facts_json)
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
                            "content": "你只按课题边界归纳误用。错误行为相同的并成一条，不要因为字段名或 API 符号不同就拆开。对不上课题、或是另一种缺陷的 fact 丢掉，不要为它们新开规则。最多 4 条。只输出完整 JSON 数组，必须用 [START_JSON] 与 [END_JSON] 包裹。",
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


def _node6_seed_set(rule: dict[str, Any]) -> set:
    tokens = []
    for key in ("search_query_seeds", "key_apis"):
        for item in rule.get(key) or []:
            token = str(item or "").strip().lower()
            if token:
                tokens.append(token)
    return set(tokens)


def _node6_seed_jaccard(left: set, right: set) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _node6_mutex_collapsed_distinct(
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
) -> bool:
    """互斥检查收成 1 条、且原规则种子并不重合时，视为过粗。收到 2～4 条则保留。"""
    if len(before) <= 1 or len(after) >= len(before) or len(after) >= 2:
        return False
    seed_sets = [_node6_seed_set(rule) for rule in before]
    max_overlap = 0.0
    for i, left in enumerate(seed_sets):
        for right in seed_sets[i + 1 :]:
            max_overlap = max(max_overlap, _node6_seed_jaccard(left, right))
    return len(before) >= 3 and max_overlap < 0.6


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
        user_prompt = _fill_node6_prompt(prompt_tmpl, rules_json=rules_json)
    else:
        user_prompt = f"""请按错误行为合并下列规则。符号不同但错误行为相同的必须合并。对不上课题、或是另一种缺陷的整条删掉。最终 2 到 4 条，不要并成 1 条。只输出 JSON 数组。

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
                        "content": "你按错误行为合并规则，不因为符号不同就保留多条。删掉对不上课题或另一种缺陷的规则。最终 2 到 4 条，不要并成 1 条万能规则。只输出完整 JSON 数组，必须用 [START_JSON] 与 [END_JSON] 包裹。",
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
                if _node6_mutex_collapsed_distinct(rules, checked):
                    _print_flush(
                        f"   ⚠️ 互斥检查过粗（{len(rules)} → {len(checked)}），"
                        f"保留 Stage2 原规则"
                    )
                    return rules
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
    组装案例数据集。读 node_4_commits_final.jsonl（Merge_Commit_Node 产物）。
    仅 status=ok 且主 commit 有源码/patch 的记录。
    Issue 通道仍对齐 node_2_result.json；from_commit_search 允许没有 Issue。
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
        "accepted_commit_search": 0,
        "source_file": NODE_4_COMMITS_FINAL_FILE,
    }
    if not os.path.exists(NODE_4_COMMITS_FINAL_FILE):
        raise FileNotFoundError(
            f"未找到 {NODE_4_COMMITS_FINAL_FILE}，请先运行 Merge_Commit_Node"
        )

    issue_index = _node5_load_issue_index()
    dataset: list[dict[str, Any]] = []
    seen_shas: set[str] = set()
    with open(NODE_4_COMMITS_FINAL_FILE, "r", encoding="utf-8") as f:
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

            is_commit_search = rec.get("source") == "from_commit_search"
            url = rec.get("linked_node1_url") or ""
            issue = None if is_commit_search else issue_index.get(url)
            if not is_commit_search and not issue:
                stats["skipped_no_issue"] += 1
                continue

            keyword = rec.get("matched_query") or (issue.get("matched_query") if issue else "") or ""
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

            if issue:
                title = issue.get("title") or ""
                body = issue.get("body") or ""
                repository = rec.get("repository") or issue.get("repository") or ""
            else:
                title = (primary.get("message") or "").splitlines()[0].strip()
                body = (
                    "（无 Issue/PR 文本，本条来自 commit 搜索；"
                    "请以 commit message 与 patch 为主要证据。）"
                )
                repository = rec.get("repository") or ""
            if issue_body_max > 0 and len(body) > issue_body_max:
                body = body[:issue_body_max] + "\n...[issue body truncated]...\n"

            seen_shas.add(sha)
            dataset.append(
                {
                    "repository": repository,
                    "title": title,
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
                    "source": rec.get("source") or "",
                    "all_commit_shas": [
                        c.get("sha") for c in (rec.get("commits") or []) if c.get("sha")
                    ],
                }
            )
            stats["accepted"] += 1
            if is_commit_search:
                stats["accepted_commit_search"] += 1

    return dataset, stats

def _format_single_case_material_commit(case: dict[str, Any], case_id: int) -> str:
    """Issue 文本（可缺）+ patch.diff + commit 源码，供 case_fact。"""
    body = case.get("body") or ""
    patch = case.get("patch_text") or ""
    source_files = case.get("source_files") or []
    source_block = _format_source_files_for_prompt(source_files)
    patch_block = patch if patch.strip() else "（无 patch.diff）"
    issue_block = body.strip() if (body or "").strip() else "（无 Issue/PR 文本）"
    return (
        f"Case ID: {case_id}\n"
        f"Repository: {case.get('repository', '')}\n"
        f"Title: {case.get('title', '')}\n"
        f"Issue/Commit URL: {case.get('url', '')}\n"
        f"Matched Query: {case.get('matched_query', '')}\n"
        f"Primary Commit SHA: {case.get('commit_sha', '')}\n"
        f"Commit URL: {case.get('commit_url', '')}\n"
        f"Commit Message:\n{case.get('commit_message', '')}\n\n"
        f"## Issue / PR 文本（可缺）\n{issue_block}\n\n"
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
    节点 5：从 node_4_commits_final.jsonl 生成 case facts。
      status=ok 且主 commit 有源码/patch；Issue 通道对齐 node_2，
      from_commit_search 允许没有 Issue。
      已有可用 fact 会复用，只补抽缺失或无效的案例。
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
        print(f"📂 读取 commit 并集: {build_stats.get('source_file', '')}")
        print(
            f"📥 Commit 库记录 {build_stats['commit_records']} | "
            f"入选 {build_stats['accepted']}"
            f"（其中 commit 搜索 {build_stats.get('accepted_commit_search', 0)}） | "
            f"跳过 not_ok={build_stats['skipped_not_ok']} "
            f"no_issue={build_stats['skipped_no_issue']} "
            f"no_primary={build_stats['skipped_no_primary']} "
            f"dup_sha={build_stats['skipped_dup_sha']}"
        )
        if not dataset:
            raise RuntimeError("没有合格 Commit 案例（源码/patch），无法提炼")

        facts_by_key = _node5_index_existing_facts(_load_commit_case_facts())
        existing_usable = sum(1 for f in facts_by_key.values() if _node5_fact_usable(f))
        print(
            f"💾 已加载历史 case facts {len(facts_by_key)} 条"
            f"（其中可用 {existing_usable}），将跳过已有有效记录，只补缺失/失败"
        )

        print("🧠 Stage 1：逐个案例（Issue 可缺；patch→源码）生成 case_fact...")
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

def _topic_repos_for_search(topic: str, language: str) -> List[str]:
    """读 topic_repos.jsonl 里同一课题、同一语言的仓库。顺序保持文件里的顺序。"""
    wanted_topic = str(topic or "").strip()
    wanted_language = str(language or "").strip().lower()
    names: List[str] = []
    seen: set[str] = set()
    for row in _load_topic_repo_rows():
        if str(row.get("topic") or "").strip() != wanted_topic:
            continue
        if str(row.get("search_language") or "").strip().lower() != wanted_language:
            continue
        if row.get("filter_version") != _TOPIC_REPO_FILTER:
            continue
        name = str(row.get("full_name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _repo_mode_stem() -> str:
    """有对得上的仓库名单时，候选写到单独前缀，避免盖住全库搜索的旧文件。"""
    topic = str(get_default("topic", "") or "")
    language = str(get_default("language", "") or "")
    if not _topic_repos_for_search(topic, language):
        return ""
    cfg = get_node_config("node_7") or {}
    stem = str(cfg.get("repo_candidates_stem") or "node_7_repo").strip()
    return stem or "node_7_repo"


def _node7_literal_seeds(pattern: dict[str, Any], config: "Node7Config") -> tuple[list[str], list[str]]:
    """只用规则种子。源码里不会出现的双下划线写法丢掉。"""
    usable: list[str] = []
    skipped: list[str] = []
    for seed in pattern.get("search_query_seeds") or []:
        text = str(seed or "").strip()
        if not text:
            continue
        if ".__" in text:
            skipped.append(text)
            continue
        usable.append(text)
    queries = _normalize_code_search_queries(
        usable, config.language, config.query_required_terms
    )
    return queries, skipped


def _attach_repo_qualifier(query: str, full_name: str) -> str:
    if re.search(r"\brepo\s*:", query or "", flags=re.IGNORECASE):
        return query
    return f"{query} repo:{full_name}".strip()


def _saved_repo_names(path: str) -> List[str]:
    names: List[str] = []
    seen: set[str] = set()
    if not os.path.isfile(path):
        return names
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            name = str(item.get("repository") or "").strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def _github_rate_limited(exc: GithubException) -> bool:
    return getattr(exc, "status", None) in (403, 429)


def _node7_collect_one(
    github_client: Github,
    query: str,
    *,
    config: "Node7Config",
    visited: set[str],
    anchors: list[str],
    pattern_meta: dict[str, Any],
    search_lang: str,
    scan_cap: int,
    only_repo: str = "",
) -> tuple[dict[str, Any] | None, int, str]:
    """一条查询里收下第一个合格文件。"""
    scanned = 0
    stop = "search_exhausted"
    attempts = 0
    while attempts < 2:
        attempts += 1
        try:
            for result in github_client.search_code(query=query):
                if scanned >= scan_cap:
                    stop = "scan_cap_reached"
                    print(f"  ↪️ 已扫描 {scanned} 条仍无新候选")
                    return None, scanned, stop
                scanned += 1
                repo = result.repository
                file_url = result.html_url or ""
                file_path = result.path or ""
                full_name = repo.full_name
                if only_repo and full_name != only_repo:
                    continue
                if not file_url or file_url in visited:
                    print(f"  [{scanned}] 跳过(已存在): {full_name}/{file_path}")
                    continue
                pre_reject = _node7_reject_reason(
                    repository=full_name,
                    file_path=file_path,
                    stars=repo.stargazers_count,
                    snippet="",
                    config=config,
                )
                if pre_reject and not pre_reject.startswith("假亲缘:"):
                    print(f"  [{scanned}] 跳过({pre_reject}): {full_name}/{file_path}")
                    continue
                try:
                    raw = result.decoded_content
                except Exception:
                    try:
                        raw = base64.b64decode(result.content)
                    except Exception:
                        print(f"  [{scanned}] 跳过(无法解码): {full_name}/{file_path}")
                        continue
                lines = raw.decode("utf-8", errors="replace").splitlines()
                snippet = _build_snippet_for_candidate(lines, anchors, config.context_lines)
                if not snippet.strip():
                    print(f"  [{scanned}] 跳过(空片段): {full_name}/{file_path}")
                    continue
                reject = _node7_reject_reason(
                    repository=full_name,
                    file_path=file_path,
                    stars=repo.stargazers_count,
                    snippet=snippet,
                    config=config,
                )
                if reject:
                    print(f"  [{scanned}] 跳过({reject}): {full_name}/{file_path}")
                    continue
                candidate = CodeCandidate(
                    repository=full_name,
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
                    search_language=search_lang,
                )
                record = asdict(candidate)
                for key in (
                    "candidates_file",
                    "candidates_stem",
                    "line_no",
                    "local_source_path",
                ):
                    record.pop(key, None)
                return record, scanned, "got_one"
            return None, scanned, stop
        except GithubException as exc:
            if _github_rate_limited(exc) and attempts < 2:
                print("  ⚠️ 代码搜索太频繁，等 30 秒再试一次")
                time.sleep(30)
                scanned = 0
                continue
            print(f"⚠️ GitHub 搜索失败: {query} | {exc.status} {exc.data}")
            return None, scanned, "error"
        except Exception as exc:
            print(f"⚠️ GitHub 搜索失败: {query} | {exc}")
            return None, scanned, "error"
    return None, scanned, "error"


def _node7_search_pattern_in_repos(
    *,
    github_client: Github,
    config: "Node7Config",
    pattern: dict[str, Any],
    pattern_index: int,
    pattern_name: str,
    pattern_rules: "RuleBook",
    search_lang: str,
    repo_names: List[str],
    mode_candidates_file: str,
    visited: set[str],
    hits_this_round: int,
    max_repos: int,
    scan_cap: int,
    pause: float,
) -> dict[str, Any]:
    """每个仓库最多留 1 个文件。本轮再收 hits_this_round 个新文件，或扫完上限就停。"""
    queries, skipped = _node7_literal_seeds(pattern, config)
    if skipped:
        print("  跳过不会出现在源码里的种子: " + ", ".join(skipped))
    print(f"🤖 仓库内查询 {len(queries)} 条，不扩写")
    for index, query in enumerate(queries, 1):
        print(f"   [{index}] {query}")
    already = _saved_repo_names(mode_candidates_file)
    pending = [name for name in repo_names if name not in set(already)]
    print(
        f"💾 已有 {len(already)} 个仓库，还剩 {len(pending)} 个。"
        f"本轮再收 {hits_this_round} 个"
    )
    if not pending:
        print("✅ 名单里的仓库都已经留过文件，本模式不再搜")
        return {
            "search_language": search_lang,
            "pattern_index": pattern_index,
            "pattern_name": pattern_name,
            "accepted": 0,
            "queries_hit": 0,
            "queries_miss": 0,
            "stop_reason": "repos_exhausted",
            "queries_used": 0,
            "output_file": mode_candidates_file,
        }
    if not queries:
        print(f"⚠️ 模式 {pattern_index} 没有可搜的种子，跳过")
        return {
            "search_language": search_lang,
            "pattern_index": pattern_index,
            "pattern_name": pattern_name,
            "accepted": 0,
            "queries_hit": 0,
            "queries_miss": 0,
            "stop_reason": "no_queries",
            "queries_used": 0,
            "output_file": mode_candidates_file,
        }

    anchors = pattern_rules.anchors()
    pattern_meta = _candidate_pattern_metadata(pattern, pattern_index)
    accepted = 0
    repos_hit = 0
    repos_miss = 0
    scanned_repos = 0
    searches = 0
    stop_reason = "repos_exhausted"
    target = hits_this_round
    for full_name in pending:
        if accepted >= target:
            stop_reason = "hits_reached"
            break
        if scanned_repos >= max_repos:
            stop_reason = "repos_capped"
            break
        scanned_repos += 1
        print(f"\n📦 [{scanned_repos}] {full_name}")
        got = False
        for query in queries:
            if accepted >= target:
                break
            scoped = _attach_repo_qualifier(query, full_name)
            searches += 1
            print(f"🔍 {scoped}")
            record, _scanned, _why = _node7_collect_one(
                github_client,
                scoped,
                config=config,
                visited=visited,
                anchors=anchors,
                pattern_meta=pattern_meta,
                search_lang=search_lang,
                scan_cap=scan_cap,
                only_repo=full_name,
            )
            if pause:
                time.sleep(pause)
            if not record:
                continue
            _append_jsonl(mode_candidates_file, record)
            visited.add(record.get("file_url") or "")
            accepted += 1
            got = True
            print(
                f"  [保留+写入] {full_name}/{record.get('file_path')} "
                f"(本模式本轮 +{accepted}/{target})"
            )
            break
        if got:
            repos_hit += 1
        else:
            repos_miss += 1
            print(f"  ⚠️ {full_name} 没有留下文件")
        if accepted >= target:
            stop_reason = "hits_reached"
            break
    print(
        f"  ✅ 本模式结束: 新增 {accepted} "
        f"（有文件的仓库 {repos_hit}，没有的 {repos_miss}，查询 {searches} 次）"
    )
    return {
        "search_language": search_lang,
        "pattern_index": pattern_index,
        "pattern_name": pattern_name,
        "accepted": accepted,
        "queries_hit": repos_hit,
        "queries_miss": repos_miss,
        "stop_reason": stop_reason,
        "queries_used": searches,
        "output_file": mode_candidates_file,
    }


def run_node_7(language: str = "Java", topic: str | None = None, **kwargs) -> Dict[str, Any]:
    """
    节点 7：按规则中的每个 misuse pattern 做 GitHub Code Search。

    配额（方案 A）：
      - 每个模式内：对每条 query（seeds + LLM 扩写）本轮最多写入 hits_per_query 条新候选
      - 该 query 搜空 / 全重复 / 过滤掉 → 跳过，继续下一条 query
      - 该模式全部 query 用完 → 进入下一模式
      - 可重跑：已有 file_url 去重；每轮每 query 仍可再留 hits_per_query 条新的

    精确率过滤：
      路径/仓名噪声来自 config（跨课题通用）；
      课题锚点 / 假亲缘 / 定义站由 topic + defaults.language + 规则自动生成。
    搜索语言：
      只读 config.yaml → workflow.node_7.search_languages（不影响 defaults.language）。
      对每种语言把全部模式搜一遍，再换下一种。
    """
    print(f"\n{'='*60}")
    print(f"🚀 启动 Search_Node | 零日漏洞搜索")
    print(f"{'='*60}")

    try:
        if not topic:
            topic = str(get_default("topic", "") or "")
        config = Node7Config.from_params(language=language, **kwargs)
        if config.search_scope == "jdk_local":
            return {
                "success": False,
                "error": "本地 JDK 不走 GitHub 搜索。请在 Extract_Node 选择「本地 JDK 源码」。",
                "search_scope": "jdk_local",
                "candidates_stem": config.candidates_stem,
            }
        config.validate()

        llm_client = OpenAI(api_key=config.api_key, base_url=config.base_url)
        github_client = Github(auth=Auth.Token(config.github_token), per_page=30)

        rules_raw = _load_json(config.rules_file)
        patterns = rules_raw if isinstance(rules_raw, list) else [rules_raw]
        repo_names: list[str] = []
        repo_hits = 8
        repo_max = 20
        repo_scan = 15
        repo_pause = 6.0
        if config.search_scope == "best_match":
            repo_names = _topic_repos_for_search(topic or "", language)
        if repo_names:
            node7_cfg = get_node_config("node_7") or {}
            config.candidates_stem = _repo_mode_stem() or config.candidates_stem
            repo_hits = int(
                kwargs.get(
                    "repo_hits_per_round",
                    node7_cfg.get("repo_hits_per_round", node7_cfg.get("repo_hits_per_pattern", 1)),
                )
            )
            repo_hits = max(1, repo_hits)
            repo_max = int(node7_cfg.get("repo_max_repos", 20))
            repo_scan = int(node7_cfg.get("repo_max_per_query", 15))
            repo_pause = float(node7_cfg.get("repo_search_sleep", 6))
        stem = config.candidates_stem or _node7_candidates_stem()
        _save_node7_search_scope(config.search_scope, stem)
        if config.search_scope == "android_app":
            scope_label = "Android 应用定向（path:app/src/main/cpp|jni）"
        elif repo_names:
            scope_label = f"仓库名单 {len(repo_names)} 个 → {stem}_modeN"
        else:
            scope_label = "GitHub best match（全库相关度）"

        print(f"📋 topic: {topic}")
        print(f"📋 搜索范围: {scope_label}")
        if repo_names:
            print(
                f"📋 每种模式本轮再收 {repo_hits} 个新文件，"
                f"已有的仓库跳过，最多新扫 {repo_max} 个，间隔 {repo_pause:g} 秒"
            )
        configured_langs = (get_node_config("node_7") or {}).get("search_languages") or []
        if config.search_scope == "android_app":
            lang_source = "android_app"
        elif configured_langs:
            lang_source = "config.yaml workflow.node_7.search_languages"
        else:
            lang_source = "defaults.language"
        print(f"📋 defaults.language: {language}")
        print(f"📋 Node 7 搜索语言: {config.search_languages}  ← {lang_source}")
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
        print(
            f"   - 策略: 每种搜索语言 × 每模式遍历全部 query，"
            f"每条 query 本轮最多 +{config.hits_per_query}"
        )
        print(f"   - Node 7 搜索语言: {config.search_languages}")
        print(f"   - 每模式最多 query: {config.max_queries}")
        print(f"   - LLM 扩写条数: {config.llm_expand_queries}（计入上述 query）")
        print(f"   - 单 query 最多扫描: {config.max_per_query}")
        print(f"   - min_stars: {config.min_stars}")
        print(f"   - query 必含词: {config.query_required_terms or '（无）'}")
        print(f"   - path: 限定: {config.query_path_qualifiers or '（无）'}")
        print(f"   - 路径必须包含: {config.path_include_substrings or '（无）'}")
        print(f"   - 路径噪声规则: {len(config.path_exclude_substrings)} 条")
        print(f"   - 假亲缘术语: {config.false_friend_terms or '（无）'}")
        print(f"   - 定义站 basename: {config.definition_basenames or '（无）'}")
        print(f"   - 标准库路径标记: {config.stdlib_path_markers or '（无）'}")

        total_added = 0
        per_mode_stats: list[dict[str, Any]] = []
        search_languages = list(config.search_languages or [config.language])

        for search_lang in search_languages:
            config.language = search_lang
            config.stdlib_path_markers = get_language_stdlib_path_markers(search_lang)
            print(f"\n{'='*60}")
            print(f"🌐 搜索语言 {search_lang}  |  模式 1–{len(patterns)}")
            print(f"{'='*60}")
            print(f"   - 本语言标准库路径标记: {config.stdlib_path_markers or '（无）'}")

            for pattern_index, pattern in enumerate(patterns, 1):
                pattern_name = pattern.get("misuse_pattern_name", "Unknown")
                print(f"\n{'='*60}")
                print(f"🎯 处理模式 {pattern_index}/{len(patterns)} [{search_lang}]: {pattern_name}")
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

                if repo_names and search_lang.strip().lower() == str(language).strip().lower():
                    stat = _node7_search_pattern_in_repos(
                        github_client=github_client,
                        config=config,
                        pattern=pattern,
                        pattern_index=pattern_index,
                        pattern_name=pattern_name,
                        pattern_rules=pattern_rules,
                        search_lang=search_lang,
                        repo_names=repo_names,
                        mode_candidates_file=mode_candidates_file,
                        visited=visited,
                        hits_this_round=repo_hits,
                        max_repos=repo_max,
                        scan_cap=repo_scan,
                        pause=repo_pause,
                    )
                    total_added += int(stat.get("accepted") or 0)
                    per_mode_stats.append(stat)
                    print(
                        f"📦 模式 {pattern_index} [{search_lang}] "
                        f"本轮新增 {stat.get('accepted', 0)} 条 -> {mode_candidates_file}"
                    )
                    continue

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
                            "search_language": search_lang,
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
                    kept_this_query = 0
                    quota = config.hits_per_query
                    query_stop = "search_exhausted"

                    try:
                        for result in github_client.search_code(query=query):
                            if scanned >= config.max_per_query:
                                query_stop = "scan_cap_reached"
                                if kept_this_query:
                                    print(
                                        f"  ↪️ 已扫描 {scanned} 条，本 query 已留 "
                                        f"{kept_this_query} 条，换下一条"
                                    )
                                else:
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
                            search_language=search_lang,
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
                            kept_this_query += 1
                            print(
                                f"  [保留+写入] query[{qi}] +{kept_this_query}/{quota} "
                                f"(本模式累计 +{accepted}) -> "
                                f"{repo.full_name}/{file_path} "
                                f"(stars={repo.stargazers_count})"
                            )
                            if config.sleep:
                                time.sleep(config.sleep)
                            if kept_this_query >= quota:
                                query_stop = "got_quota"
                                break
                    except GithubException as exc:
                        query_stop = "error"
                        print(f"⚠️ GitHub 搜索失败: {query} | {exc.status} {exc.data}")
                    except Exception as exc:
                        query_stop = "error"
                        print(f"⚠️ GitHub 搜索失败: {query} | {exc}")

                    if kept_this_query:
                        queries_hit += 1
                    else:
                        queries_miss += 1
                        if query_stop == "search_exhausted":
                            print(f"  ⚠️ 本 query 无新候选（结果耗尽或全重复），记 0，继续")

                    per_query_stats.append(
                        {
                            "query": query,
                            "accepted": kept_this_query,
                            "scanned": scanned,
                            "stop_reason": query_stop,
                        }
                    )

                print(
                    f"  ✅ 本模式结束: 新增 {accepted}/{len(queries) * config.hits_per_query} "
                    f"（命中 query {queries_hit}，未命中 {queries_miss}）"
                )
                print(f"📦 模式 {pattern_index} [{search_lang}] 本轮新增 {accepted} 条 -> {mode_candidates_file}")
                per_mode_stats.append(
                    {
                        "search_language": search_lang,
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
        print(f"   搜索语言: {search_languages}")
        for stat in per_mode_stats:
            print(
                f"   - [{stat.get('search_language', '')}] "
                f"mode{stat['pattern_index']} {stat['pattern_name']}: "
                f"+{stat['accepted']}/{stat.get('queries_used', 0)} "
                f"(hit={stat.get('queries_hit', 0)}, miss={stat.get('queries_miss', 0)})"
            )
        return {
            "success": True,
            "candidates_count": total_added,
            "patterns_count": len(patterns),
            "search_languages": search_languages,
            "per_mode_stats": per_mode_stats,
            "rules_file": config.rules_file,
            "candidates_stem": stem,
            "search_scope": config.search_scope,
            "topic_filters_file": NODE_7_TOPIC_FILTERS_FILE,
            "query_required_terms": list(config.query_required_terms),
        }

    except Exception as e:
        print(f"\n❌ Search_Node 运行失败: {e}")
        return {"success": False, "error": str(e)}

_MAX_NATIVE_FILE_BYTES = 2 * 1024 * 1024
_C_FAMILY_EXTS = set(_NATIVE_SOURCE_EXTS)
_DEP_FETCH_KIND = "closure"
_GITHUB_MISS_CACHE: set[str] = set()
_JNI_PATH_HINTS = ("/jni", "jni/", "/native/", "/android", "android/", "ndk")
_SKIP_DEP_PATH_PARTS = (
    "/src/test/",
    "/src/tests/",
    "/example/",
    "/examples/",
    "/tutorial/",
    "/demo/",
    "/demos/",
    "/sample/",
    "/samples/",
    "/node_modules/",
    "/__pycache__/",
    "/javascriptcore/",
    "/include/wtf/",
    "/third_party/icu/",
)
_JAVA_SKIP_IMPORT_PREFIXES = (
    "java.",
    "javax.",
    "jakarta.",
    "kotlin.",
    "android.",
    "androidx.",
    "scala.",
    "groovy.",
)
_INCLUDE_QUOTE_RE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.MULTILINE)
_INCLUDE_ANGLE_RE = re.compile(r"^\s*#\s*include\s+<([^>]+)>", re.MULTILINE)
_SYSTEM_INCLUDE_PREFIXES = (
    "sys/",
    "linux/",
    "asm/",
    "asm-generic/",
    "bits/",
    "android/",
    "gles",
    "egl/",
    "vulkan/",
    "mach/",
    "netinet/",
    "arpa/",
    "openssl/",
    "unicode/",
)
_JAVA_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;?", re.MULTILINE)
_JAVA_IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;", re.MULTILINE)
_JAVA_NATIVE_RE = re.compile(r"\bnative\s+[\w.<>,\[\]]+\s+\w+\s*\(")
_JAVA_LOADLIB_RE = re.compile(r"System\.(?:loadLibrary|load)\s*\(")
_PY_FROM_REL_RE = re.compile(r"^\s*from\s+(\.+)([\w.]*)\s+import", re.MULTILINE)
_C_SIBLING_EXTS = {
    ".c": (".h",),
    ".cc": (".hh", ".h", ".hpp"),
    ".cpp": (".h", ".hpp", ".hh"),
    ".cxx": (".hxx", ".h", ".hpp"),
    ".h": (".c", ".cpp", ".cc"),
    ".hh": (".cc", ".cpp"),
    ".hpp": (".cpp", ".cc"),
    ".hxx": (".cxx", ".cpp"),
}


def _extract_commit_sha_from_github_blob_url(file_url: str) -> str:
    """从 https://github.com/{owner}/{repo}/blob/{sha}/path 提取 commit/blob sha。"""
    if not file_url:
        return ""
    m = re.search(r"/blob/([0-9a-fA-F]{7,40})/", file_url)
    return m.group(1) if m else ""


def _normalize_repo_path(file_path: str) -> str:
    return (file_path or "").strip().lstrip("./").replace("\\", "/")


def _source_exts() -> set[str]:
    exts = set(_C_FAMILY_EXTS)
    table = get_config().get("language_extensions") or {}
    for val in table.values():
        ext = str(val or "").strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        exts.add(ext)
    return exts


def _is_source_path(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in _source_exts()


def _should_skip_dep_path(path: str) -> bool:
    lower = f"/{_normalize_repo_path(path).lower()}/"
    return any(part in lower for part in _SKIP_DEP_PATH_PARTS)


def _dep_kind(path: str) -> int:
    """同深度时先处理 C/C++ 头文件依赖，避免 Java import 占满预算。"""
    ext = os.path.splitext(path or "")[1].lower()
    return 0 if ext in _C_FAMILY_EXTS else 1


def _github_headers(accept: str) -> Dict[str, str]:
    headers = {"Accept": accept}
    token = get_github_token()
    if token:
        headers["Authorization"] = f"token {token}"
    return headers


def _github_get(
    url: str,
    *,
    accept: str,
    params: dict | None = None,
    timeout: int | None = None,
    retries: int = 3,
    quiet: bool = False,
):
    """GET GitHub API；403 时等待后重试；连接失败按 retries 再试。失败返回 None。"""
    import requests

    headers = _github_headers(accept)
    timeout = timeout if timeout is not None else get_github_timeout()
    proxies = get_requests_proxies()
    last_error = ""
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            response = requests.get(
                url, headers=headers, params=params, timeout=timeout, proxies=proxies
            )
            if response.status_code == 403:
                wait = _github_cfg.get("rate_limit_wait", 5)
                print(f"    ⏳ GitHub 403，等待 {wait}s 后重试: {url}")
                time.sleep(wait)
                response = requests.get(
                    url,
                    headers=headers,
                    params=params,
                    timeout=timeout,
                    proxies=proxies,
                )
            return response
        except Exception as e:
            last_error = str(e)[:240]
            if attempt + 1 < attempts:
                time.sleep(1.0 * (attempt + 1))
    if not quiet:
        print(f"    ⚠️ GitHub 请求异常: {url} - {last_error}")
    return None


def _download_repo_file_status(
    repository: str,
    file_path: str,
    dest_dir: str,
    ref: str = "",
    *,
    log_failures: bool = True,
    retries: int = 3,
    timeout: int | None = None,
    fallback_no_ref: bool = True,
    quiet: bool = False,
) -> tuple[str, str]:
    """
    下载仓库中的单个文件。返回 (本地路径, status)。
    status: cached | downloaded | missing | error
    """
    file_path = _normalize_repo_path(file_path)
    if not repository or not file_path or ".." in file_path.split("/"):
        return "", "error"

    local_path = os.path.join(dest_dir, *file_path.split("/"))
    if os.path.isfile(local_path) and os.path.getsize(local_path) > 0:
        return local_path, "cached"

    miss_key = f"{repository}:{file_path}"
    if miss_key in _GITHUB_MISS_CACHE:
        return "", "missing"

    api_url = f"https://api.github.com/repos/{repository}/contents/{file_path}"
    params = {"ref": ref} if ref else None
    response = _github_get(
        api_url,
        accept="application/vnd.github.v3.raw",
        params=params,
        timeout=timeout,
        retries=retries,
        quiet=quiet,
    )
    if (
        fallback_no_ref
        and response is not None
        and response.status_code == 404
        and ref
    ):
        response = _github_get(
            api_url,
            accept="application/vnd.github.v3.raw",
            timeout=timeout,
            retries=retries,
            quiet=quiet,
        )
    if response is None:
        if log_failures:
            print(f"    ⚠️ 下载失败 (err): {repository}/{file_path}")
        return "", "error"
    if response.status_code == 404:
        _GITHUB_MISS_CACHE.add(miss_key)
        return "", "missing"
    if response.status_code != 200:
        if log_failures:
            print(f"    ⚠️ 下载失败 ({response.status_code}): {repository}/{file_path}")
        return "", "error"

    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    with open(local_path, "w", encoding="utf-8", errors="replace") as f:
        f.write(response.text)
    return local_path, "downloaded"


def _download_repo_file_to_dir(
    repository: str,
    file_path: str,
    dest_dir: str,
    ref: str = "",
) -> str:
    """下载仓库中的单个文件。成功返回本地路径，失败返回空串。已存在则复用。"""
    local, _status = _download_repo_file_status(repository, file_path, dest_dir, ref=ref)
    return local


def _migrate_flat_hit_file(line_dir: str, file_path: str) -> str:
    """旧版扁平文件名迁到仓库相对路径；没有扁平文件则返回空串。"""
    file_path = _normalize_repo_path(file_path)
    if not file_path:
        return ""
    nested = os.path.join(line_dir, *file_path.split("/"))
    if os.path.isfile(nested) and os.path.getsize(nested) > 0:
        return nested
    flat = os.path.join(line_dir, os.path.basename(file_path))
    alt = os.path.join(line_dir, file_path.replace("/", "_"))
    src = ""
    for candidate in (flat, alt):
        if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
            src = candidate
            break
    if not src:
        return ""
    os.makedirs(os.path.dirname(nested), exist_ok=True)
    if os.path.abspath(src) != os.path.abspath(nested):
        shutil.copy2(src, nested)
    return nested


def _list_github_dir_entries(
    repository: str,
    dir_path: str,
    ref: str = "",
) -> tuple[list[dict], bool]:
    """列出目录（非递归）。返回 (entries, ok)。404 算 ok（空目录）；网络/其它错误 ok=False。"""
    dir_path = _normalize_repo_path(dir_path)
    if not repository:
        return [], False
    api_url = (
        f"https://api.github.com/repos/{repository}/contents/{dir_path}"
        if dir_path
        else f"https://api.github.com/repos/{repository}/contents"
    )
    params = {"ref": ref} if ref else None
    response = _github_get(
        api_url, accept="application/vnd.github+json", params=params
    )
    if response is None:
        return [], False
    if response.status_code == 404:
        return [], True
    if response.status_code != 200:
        return [], False
    data = response.json()
    if isinstance(data, dict):
        return [data], True
    if isinstance(data, list):
        return data, True
    return [], True


def _java_source_root(repo_path: str, text: str = "") -> str:
    """Maven/Gradle 惯例目录，或按 package 声明反推源码根。"""
    path = _normalize_repo_path(repo_path)
    for marker in ("src/main/java/", "src/java/", "src/main/kotlin/"):
        if marker in path:
            return path.split(marker)[0] + marker.rstrip("/")
    pkg_m = _JAVA_PACKAGE_RE.search(text or "")
    if not pkg_m:
        return ""
    pkg_path = pkg_m.group(1).replace(".", "/")
    suffix = f"{pkg_path}/{os.path.basename(path)}"
    if path.endswith("/" + suffix):
        return path[: -(len(suffix) + 1)]
    if path == suffix:
        return ""
    return ""


def _is_system_c_include(include_path: str) -> bool:
    """系统/NDK 头不下。带路径且不像系统前缀的，当仓库内头文件。"""
    p = (include_path or "").replace("\\", "/").lstrip("./")
    if not p or "/" not in p:
        return True
    lower = p.lower()
    return any(lower.startswith(pref) for pref in _SYSTEM_INCLUDE_PREFIXES)


def _is_likely_native_dir_name(name: str) -> bool:
    n = (name or "").strip().lower()
    if n in {"jni", "native", "cpp", "c", "cc", "cxx", "ndk", "source", "core"}:
        return True
    return n.endswith(("_core", "_native", "_jni", "_cpp"))


def _native_scan_root(hit_path: str) -> str:
    """Android/Java 模块外侧：android/ 前面那一层，常是仓库根。"""
    path = _normalize_repo_path(hit_path)
    m = re.search(r"(^|/)android(/|$)", path)
    if m:
        return path[: m.start()].rstrip("/")
    for marker in ("src/main/java", "src/main/kotlin"):
        if marker in path:
            return path.split(marker)[0].rstrip("/")
    return ""


# Java 源码树 ↔ native 树对偶（布局惯例，不是课题）。
# share/classes 只用于同名文件映射，不要放进 mapped_dirs 做递归下载。
_JAVA_NATIVE_PATH_SWAPS = (
    ("src/main/java/", "src/main/jni/"),
    ("src/main/java/", "src/main/cpp/"),
    ("src/main/java/", "src/main/c/"),
    ("src/main/java/", "src/main/native/"),
    ("src/main/kotlin/", "src/main/jni/"),
    ("src/main/kotlin/", "src/main/cpp/"),
    ("src/main/kotlin/", "src/main/native/"),
    ("share/classes/", "share/native/"),
)
_NATIVE_PEER_EXTS = (".c", ".cc", ".cpp", ".cxx", ".h")


def _java_native_mapped_dirs(hit_path: str) -> list[str]:
    """Maven/Gradle 旁常见 native/jni 目录。不含 share/native（避免整棵 JDK native 树）。"""
    hit_path = _normalize_repo_path(hit_path)
    parent = hit_path.rsplit("/", 1)[0] if "/" in hit_path else ""
    out: list[str] = []
    seen = {parent}

    def add(path: str) -> None:
        path = _normalize_repo_path(path).rstrip("/")
        if path and path not in seen:
            seen.add(path)
            out.append(path)

    for java_root, native_root in (
        ("src/main/java", "src/main/jni"),
        ("src/main/java", "src/main/cpp"),
        ("src/main/java", "src/main/c"),
        ("src/main/java", "src/main/native"),
        ("src/main/kotlin", "src/main/jni"),
        ("src/main/kotlin", "src/main/cpp"),
        ("src/main/kotlin", "src/main/native"),
    ):
        if java_root in hit_path:
            prefix = hit_path.split(java_root)[0]
            add(prefix + native_root)
            add(prefix.rstrip("/") + "/jni" if prefix else "jni")
            add(prefix.rstrip("/") + "/cpp" if prefix else "cpp")
            add(prefix.rstrip("/") + "/native" if prefix else "native")
    return out


def _java_native_peer_paths(java_path: str) -> list[str]:
    """把 Foo.java 映射成对偶 native 树上的 Foo.c/.cpp/.h（不 JNI 改名）。"""
    path = _normalize_repo_path(java_path)
    stem, ext = os.path.splitext(os.path.basename(path))
    if ext.lower() not in {".java", ".kt"} or not stem:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def add(cand: str) -> None:
        cand = _normalize_repo_path(cand)
        if cand and cand not in seen and ".." not in cand.split("/"):
            seen.add(cand)
            out.append(cand)

    for java_root, native_root in _JAVA_NATIVE_PATH_SWAPS:
        if java_root not in path:
            continue
        swapped = path.replace(java_root, native_root, 1)
        base = os.path.splitext(swapped)[0]
        native_dir = swapped.rsplit("/", 1)[0] if "/" in swapped else ""
        for peer_ext in _NATIVE_PEER_EXTS:
            add(base + peer_ext)
            if native_dir:
                add(f"{native_dir}/{stem}{peer_ext}")
    return out


def _java_dual_native_roots(java_path: str) -> list[str]:
    """对偶 native 根目录，例如 share/classes → share/native。"""
    path = _normalize_repo_path(java_path)
    roots: list[str] = []
    seen: set[str] = set()
    for java_root, native_root in _JAVA_NATIVE_PATH_SWAPS:
        if java_root not in path:
            continue
        prefix = path.split(java_root, 1)[0]
        cand = _normalize_repo_path(prefix + native_root.rstrip("/")).rstrip("/")
        if cand and cand not in seen:
            seen.add(cand)
            roots.append(cand)
    return roots


def _list_same_stem_native_peers(
    repository: str,
    java_path: str,
    ref: str,
    *,
    budget: int,
    listed_cache: dict,
) -> tuple[list[str], bool]:
    """
    列对偶 native 根下一层：同名源码，或子目录里的同名文件。
    不递归（OpenJDK share/native/libjava/ClassLoader.c 靠这一层）。
    """
    if budget <= 0:
        return [], True
    stem = os.path.splitext(os.path.basename(_normalize_repo_path(java_path)))[0]
    if not stem:
        return [], True
    found: list[str] = []
    seen: set[str] = set()
    ok = True

    def add(cand: str) -> None:
        cand = _normalize_repo_path(cand)
        if not cand or cand in seen or _should_skip_dep_path(cand):
            return
        if not _is_source_path(cand):
            return
        seen.add(cand)
        found.append(cand)

    for native_root in _java_dual_native_roots(java_path):
        if len(found) >= budget:
            break
        cache_key = ("dual", native_root)
        if cache_key not in listed_cache:
            print(f"   🔎 列对偶 native 根 (一层): {native_root}")
            listed_cache[cache_key] = _list_github_dir_entries(
                repository, native_root, ref
            )
        entries, list_ok = listed_cache[cache_key]
        if not list_ok:
            ok = False
            continue
        for entry in entries:
            if len(found) >= budget:
                break
            entry_path = _normalize_repo_path(entry.get("path") or "")
            name = entry.get("name") or (
                entry_path.rsplit("/", 1)[-1] if entry_path else ""
            )
            etype = entry.get("type") or ""
            if etype == "file":
                if os.path.splitext(name)[0] == stem:
                    add(entry_path)
            elif etype == "dir" and entry_path:
                for peer_ext in _NATIVE_PEER_EXTS:
                    add(f"{entry_path}/{stem}{peer_ext}")
    return found, ok


def _discover_native_sibling_dirs(repository: str, hit_path: str, ref: str) -> list[str]:
    """列出 android/ 兄弟目录里像 jni、*_core 的 native 树。"""
    root = _native_scan_root(hit_path)
    entries, ok = _list_github_dir_entries(repository, root, ref)
    if not ok:
        return []
    found: list[str] = []
    for entry in entries:
        if (entry.get("type") or "") != "dir":
            continue
        entry_path = _normalize_repo_path(entry.get("path") or "")
        name = entry_path.rsplit("/", 1)[-1] if entry_path else (entry.get("name") or "")
        if _is_likely_native_dir_name(name):
            found.append(entry_path)
    return found


def _sibling_repo_paths(repo_path: str) -> list[str]:
    path = _normalize_repo_path(repo_path)
    if not path or "/" not in path:
        dirname, name = "", path
    else:
        dirname, name = path.rsplit("/", 1)
    stem, ext = os.path.splitext(name)
    ext = ext.lower()
    if not stem:
        return []
    if ext in _C_SIBLING_EXTS:
        extra_exts = _C_SIBLING_EXTS[ext]
    elif ext in {".java", ".kt"}:
        extra_exts = tuple(e for e in (".java", ".kt") if e != ext)
    else:
        extra_exts = ()
    out = []
    for other in extra_exts:
        cand = f"{dirname}/{stem}{other}" if dirname else f"{stem}{other}"
        out.append(cand)
    return out


def _resolve_c_include_candidates(from_path: str, include_path: str) -> list[str]:
    include_path = include_path.replace("\\", "/").lstrip("./")
    if not include_path or include_path.startswith("<"):
        return []
    from_path = _normalize_repo_path(from_path)
    from_dir = from_path.rsplit("/", 1)[0] if "/" in from_path else ""
    cands: list[str] = []
    seen = set()

    def add(path: str) -> None:
        path = _normalize_repo_path(path)
        if path and path not in seen and ".." not in path.split("/"):
            seen.add(path)
            cands.append(path)

    if from_dir:
        add(f"{from_dir}/{include_path}")
    else:
        add(include_path)
    parts = from_dir.split("/") if from_dir else []
    if "/" in include_path:
        include_roots = {"source", "src", "include", "inc", "jni", "native", "cpp", "c", "cc"}
        for i in range(len(parts), -1, -1):
            root = "/".join(parts[:i])
            leaf = parts[i - 1].lower() if i else ""
            if i == 0 or leaf in include_roots:
                add(f"{root}/{include_path}" if root else include_path)
    return cands


def _extract_repo_refs(repo_path: str, text: str, *, list_same_dir: bool = False) -> list[str]:
    """按文件语言抽出仓库内可能依赖的路径（尚未确认是否存在）。"""
    path = _normalize_repo_path(repo_path)
    ext = os.path.splitext(path)[1].lower()
    refs: list[str] = []
    seen = set()

    def add(cand: str) -> None:
        cand = _normalize_repo_path(cand)
        if not cand or cand == path or cand in seen or _should_skip_dep_path(cand):
            return
        if not cand.endswith("/") and not _is_source_path(cand):
            return
        seen.add(cand)
        refs.append(cand)

    for sib in _sibling_repo_paths(path):
        # C/C++ 同名 .hpp/.hh/.cc 猜测会在 GitHub 上打出大量 404/超时，只保留 Java/Kotlin 对偶。
        if ext in {".java", ".kt"}:
            add(sib)

    if ext in _C_FAMILY_EXTS:
        for m in _INCLUDE_QUOTE_RE.finditer(text or ""):
            for cand in _resolve_c_include_candidates(path, m.group(1)):
                add(cand)
        for m in _INCLUDE_ANGLE_RE.finditer(text or ""):
            inc = m.group(1)
            if _is_system_c_include(inc):
                continue
            for cand in _resolve_c_include_candidates(path, inc):
                add(cand)
        return refs

    if ext in {".java", ".kt"}:
        root = _java_source_root(path, text or "")
        dirname = path.rsplit("/", 1)[0] if "/" in path else ""
        if list_same_dir and dirname:
            add(dirname.rstrip("/") + "/")
        for m in _JAVA_IMPORT_RE.finditer(text or ""):
            imp = m.group(1).strip()
            if not imp or any(imp.startswith(p) for p in _JAVA_SKIP_IMPORT_PREFIXES):
                continue
            if not root:
                continue
            if imp.endswith(".*"):
                pkg = imp[:-2].replace(".", "/")
                add(f"{root}/{pkg}/")
            else:
                add(f"{root}/{imp.replace('.', '/')}.java")
                if ext == ".kt":
                    add(f"{root}/{imp.replace('.', '/')}.kt")
        for peer in _java_native_peer_paths(path):
            add(peer)
        if _JAVA_NATIVE_RE.search(text or "") or _JAVA_LOADLIB_RE.search(text or ""):
            for mapped in _java_native_mapped_dirs(path):
                add(mapped.rstrip("/") + "/")
        return refs

    if ext == ".py":
        parts = path.split("/")
        parent = parts[:-1]
        for m in _PY_FROM_REL_RE.finditer(text or ""):
            dots, rest = m.group(1), (m.group(2) or "").strip()
            up = max(0, len(dots) - 1)
            base = parent[:-up] if up and up <= len(parent) else parent
            if rest:
                base = list(base) + rest.split(".")
            rel = "/".join(p for p in base if p)
            if rel:
                add(f"{rel}.py")
                add(f"{rel}/__init__.py")
        return refs

    if ext == ".go":
        dirname = path.rsplit("/", 1)[0] if "/" in path else ""
        if list_same_dir and dirname:
            add(dirname.rstrip("/") + "/")
        return refs

    return refs


def _local_source_relpaths(line_dir: str) -> list[str]:
    if not os.path.isdir(line_dir):
        return []
    rels: list[str] = []
    for root, dirs, files in os.walk(line_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith(".") or not _is_source_path(name):
                continue
            full = os.path.join(root, name)
            rels.append(os.path.relpath(full, line_dir).replace("\\", "/"))
    rels.sort()
    return rels


def _collect_source_files_in_dir(
    repository: str,
    dir_path: str,
    ref: str,
    *,
    recursive: bool,
    budget: int,
) -> tuple[list[str], bool]:
    """列出 GitHub 目录中的源码文件。返回 (paths, ok)。"""
    if budget <= 0:
        return [], True
    found: list[str] = []
    start = _normalize_repo_path(dir_path).rstrip("/")
    queue = [start]
    seen_dirs: set[str] = set()
    ok = True
    while queue and len(found) < budget:
        current = queue.pop(0)
        if current in seen_dirs:
            continue
        seen_dirs.add(current)
        entries, list_ok = _list_github_dir_entries(repository, current, ref)
        if not list_ok:
            ok = False
            continue
        for entry in entries:
            if len(found) >= budget:
                break
            entry_path = _normalize_repo_path(entry.get("path") or "")
            entry_type = entry.get("type") or ""
            size = int(entry.get("size") or 0)
            if _should_skip_dep_path(entry_path):
                continue
            if entry_type == "file" and _is_source_path(entry_path):
                if size <= _MAX_NATIVE_FILE_BYTES:
                    found.append(entry_path)
            elif recursive and entry_type == "dir" and entry_path:
                queue.append(entry_path)
    return found, ok


def _should_expand_c_deps(current: str, hit_path: str) -> bool:
    """C/C++ 只从命中文件和 jni/native/android 路径继续追 include。"""
    current = _normalize_repo_path(current)
    hit_path = _normalize_repo_path(hit_path)
    if not current:
        return False
    if current == hit_path:
        return True
    lower = f"/{current.lower()}/"
    return any(hint in lower for hint in _JNI_PATH_HINTS)


def _fetch_dependency_closure(
    repository: str,
    hit_path: str,
    ref: str,
    line_dir: str,
    *,
    max_files: int,
    max_depth: int,
    sleep: float,
) -> tuple[int, bool, bool]:
    """
    从命中文件出发，按语言补仓库内邻近依赖。
    返回 (新下载数, 网络是否顺利, 是否触顶截断)。
    """
    hit_path = _normalize_repo_path(hit_path)
    seen: set[str] = set()
    heap: list[tuple[int, int, int, str]] = []
    seq = 0

    def enqueue(path: str, depth: int) -> None:
        nonlocal seq
        path = _normalize_repo_path(path)
        if not path or path in seen or _should_skip_dep_path(path):
            return
        seen.add(path)
        seq += 1
        heapq.heappush(heap, (depth, _dep_kind(path), seq, path))

    enqueue(hit_path, 0)

    downloaded = 0
    fetch_ok = True
    truncated = False
    extra_budget = max(0, max_files)
    native_mapped_cache: dict[str, set[str]] = {}
    listed_cache: dict[tuple[str, bool], tuple[list[str], bool]] = {}

    while heap:
        if downloaded >= extra_budget:
            truncated = True
            break
        depth, _kind, _seq, current = heapq.heappop(heap)
        if depth > max_depth:
            truncated = True
            continue
        local = os.path.join(line_dir, *current.split("/")) if current else ""
        if not local:
            continue
        if not (os.path.isfile(local) and os.path.getsize(local) > 0):
            saved, status = _download_repo_file_status(
                repository,
                current,
                line_dir,
                ref=ref,
                log_failures=False,
                retries=1,
                timeout=8,
                fallback_no_ref=False,
                quiet=True,
            )
            if status == "error":
                fetch_ok = False
                continue
            if status == "missing" or not saved:
                continue
            if status == "downloaded":
                downloaded += 1
                print(f"   ✅ 依赖 -> {current}")
                if sleep:
                    time.sleep(sleep)
            local = saved
        try:
            with open(local, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        # 只从命中文件和 C/C++ 邻近路径继续追依赖：Java import 只下一层
        if current != hit_path and _dep_kind(current) != 0:
            continue
        if _dep_kind(current) == 0 and not _should_expand_c_deps(current, hit_path):
            continue
        if current not in native_mapped_cache:
            native_mapped_cache[current] = {
                _normalize_repo_path(p).rstrip("/")
                for p in _java_native_mapped_dirs(current)
            }
        for ref_path in _extract_repo_refs(current, text):
            if ref_path.endswith("/"):
                dir_path = ref_path.rstrip("/")
                recursive = dir_path in native_mapped_cache[current]
                remain = max(0, extra_budget - downloaded)
                if remain <= 0:
                    truncated = True
                    continue
                cache_key = (dir_path, recursive)
                if cache_key not in listed_cache:
                    print(f"   🔎 列目录{' (递归)' if recursive else ''}: {dir_path}")
                    listed_cache[cache_key] = _collect_source_files_in_dir(
                        repository,
                        dir_path,
                        ref,
                        recursive=recursive,
                        budget=remain,
                    )
                listed, list_ok = listed_cache[cache_key]
                if not list_ok:
                    fetch_ok = False
                for child in listed:
                    enqueue(child, depth + 1)
                continue
            enqueue(ref_path, depth + 1)
        ext = os.path.splitext(current)[1].lower()
        if ext in {".java", ".kt"}:
            remain = max(0, extra_budget - downloaded)
            if remain <= 0:
                truncated = True
            else:
                peers, list_ok = _list_same_stem_native_peers(
                    repository,
                    current,
                    ref,
                    budget=remain,
                    listed_cache=listed_cache,
                )
                if not list_ok:
                    fetch_ok = False
                for child in peers:
                    enqueue(child, depth + 1)
        if current == hit_path and ext in {".java", ".kt"}:
            if _JAVA_NATIVE_RE.search(text or "") or _JAVA_LOADLIB_RE.search(text or ""):
                remain = max(0, extra_budget - downloaded)
                if remain <= 0:
                    truncated = True
                else:
                    for sibling in _discover_native_sibling_dirs(repository, current, ref):
                        cache_key = (sibling, True)
                        if cache_key not in listed_cache:
                            print(f"   🔎 列 native 树 (递归): {sibling or '/'}")
                            listed_cache[cache_key] = _collect_source_files_in_dir(
                                repository,
                                sibling,
                                ref,
                                recursive=True,
                                budget=remain,
                            )
                        listed, list_ok = listed_cache[cache_key]
                        if not list_ok:
                            fetch_ok = False
                        for child in listed:
                            enqueue(child, depth + 1)
                        remain = max(0, extra_budget - downloaded)
                        if remain <= 0:
                            truncated = True
                            break
    if heap:
        truncated = True
    return downloaded, fetch_ok, truncated


def _local_native_relpaths(line_dir: str) -> list[str]:
    """兼容旧字段名：目录内全部源码相对路径（不限 C/C++）。"""
    return _local_source_relpaths(line_dir)


def run_node_8(
    sleep: float = None,
    max_native_files: int = None,
    max_dep_files: int = None,
    max_dep_depth: int = None,
    max_dep_rounds: int = None,
    force_native_fetch: bool = None,
    skip_if_hit_exists: bool = None,
    search_scope: str | None = None,
    **_kwargs,
) -> Dict[str, Any]:
    """节点 8 入口：下载命中文件，再按语言补仓库内依赖。"""
    if search_scope is None:
        search_scope = _kwargs.get("search_scope")
    if search_scope is not None:
        _activate_search_scope(search_scope)
    node8_cfg = get_node_config("node_8") or {}
    node7_cfg = get_node_config("node_7") or {}
    if sleep is None:
        sleep = float(node8_cfg.get("sleep", node7_cfg.get("sleep", 0.8)))
    if max_dep_files is None:
        max_dep_files = int(
            node8_cfg.get("max_dep_files")
            or max_native_files
            or node8_cfg.get("max_native_files")
            or 200
        )
    if max_dep_depth is None:
        max_dep_depth = int(node8_cfg.get("max_dep_depth") or 8)
    if max_dep_rounds is None:
        max_dep_rounds = int(node8_cfg.get("max_dep_rounds") or 4)
    if force_native_fetch is None:
        force_native_fetch = bool(node8_cfg.get("force_native_fetch", False))
    if skip_if_hit_exists is None:
        skip_if_hit_exists = bool(node8_cfg.get("skip_if_hit_exists", True))
    return ensure_node8_source_codes(
        sleep=sleep,
        max_dep_files=max_dep_files,
        max_dep_depth=max_dep_depth,
        max_dep_rounds=max_dep_rounds,
        force_native_fetch=force_native_fetch,
        skip_if_hit_exists=skip_if_hit_exists,
        candidates_stem=_node7_candidates_stem(),
    )


def ensure_node8_source_codes(
    sleep: float = 0.8,
    max_native_files: int = None,
    max_dep_files: int = 200,
    max_dep_depth: int = 8,
    max_dep_rounds: int = 4,
    force_native_fetch: bool = False,
    skip_if_hit_exists: bool = True,
    candidates_stem: str | None = None,
) -> Dict[str, Any]:
    """
    扫描所有 {candidates_stem}_mode*_candidates.jsonl：
      node_8_source_code/
        {stem}_mode{N}_candidates/
          {行号}/
            {仓库相对路径...}

    - 下载 GitHub 命中文件（保留相对路径）
    - 再按文件语言补依赖闭包（include / 同包 / 相对导入 / 同名兄弟）
    - 行目录里已有命中文件：默认整行跳过
    - skip_if_hit_exists：命中文件在磁盘就跳过，不再补整个工程 include
    - force_native_fetch：命中文件在但 jsonl 仍标未完成时，只补依赖、不重下命中文件
    - 写回 local_source_path / local_source_dir / native_files / native_fetch_done
    """
    if max_native_files is not None and max_dep_files == 200:
        max_dep_files = int(max_native_files)
    try:
        import sys
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    print(f"\n{'='*60}")
    print(f"📥 CandidateCode_Node | 下载候选源码 + 按语言补依赖")
    print(f"{'='*60}")

    stem = candidates_stem or _node7_candidates_stem()
    scope = _normalize_node7_search_scope(
        _load_node7_search_scope().get("search_scope")
    )
    if scope == "jdk_local":
        print("📋 搜索范围: 本地 JDK 源码")
        print("❌ 本地 JDK 已在磁盘上，不下载、不改写候选文件。请运行 Extract_Node 并选择本地 JDK。")
        return {
            "success": False,
            "error": "本地 JDK 源码已在磁盘上，不用 CandidateCode_Node 下载。",
            "search_scope": scope,
            "candidates_stem": stem,
        }
    print(f"📋 搜索范围: {_search_scope_label(scope)}")
    candidates_files = _list_node7_mode_candidate_files(stem)
    if not candidates_files:
        glob_pat = os.path.join(BASE_DIR, f"{stem}_mode*_candidates.jsonl")
        print(f"❌ 未找到候选文件: {glob_pat}")
        return {"success": False, "error": f"未找到 {stem}_mode*_candidates.jsonl"}

    os.makedirs(NODE_8_SOURCE_DIR, exist_ok=True)
    print(f"📂 源码根目录: {NODE_8_SOURCE_DIR}")
    print(f"📋 候选前缀: {stem}_modeN_candidates.jsonl")
    print(f"📋 候选文件数: {len(candidates_files)}")
    print(f"   依赖安全阀: 每轮最多 {max_dep_files} 个 / 深度 {max_dep_depth} / 最多 {max_dep_rounds} 轮  强制补全: {force_native_fetch}  命中即跳过: {skip_if_hit_exists}")

    total = 0
    skipped = 0
    newly_true = 0
    still_false = 0
    native_downloaded = 0
    per_file_stats: list[dict[str, Any]] = []

    for cand_file in candidates_files:
        base_name = os.path.splitext(os.path.basename(cand_file))[0]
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
        file_native = 0

        def _flush_candidates() -> None:
            with open(cand_file, "w", encoding="utf-8") as out:
                for item in rows:
                    out.write(json.dumps(item, ensure_ascii=False) + "\n")

        for line_no, row in enumerate(rows, start=1):
            total += 1
            repo = row.get("repository", "")
            file_path = _normalize_repo_path(row.get("file_path", ""))
            file_url = row.get("file_url", "")
            line_dir = os.path.join(mode_dir, str(line_no))
            hit_local = (
                os.path.join(line_dir, *file_path.split("/")) if file_path else ""
            )

            already_complete = (
                bool(row.get("native_fetch_done"))
                and row.get("dep_fetch_kind") == _DEP_FETCH_KIND
            )
            migrated = _migrate_flat_hit_file(line_dir, file_path)
            hit_exists = bool(migrated) or bool(hit_local and os.path.isfile(hit_local))
            resume_deps_only = (
                hit_exists
                and force_native_fetch
                and not skip_if_hit_exists
                and row.get("source_code") is True
                and not already_complete
            )

            print(f"\n—— [{line_no}/{len(rows)}] {repo}/{file_path}")

            if hit_exists and not resume_deps_only:
                print("   ⏭️ 本地已有命中文件，跳过")
                skipped += 1
                file_skipped += 1
                row["source_code"] = True
                row["local_source_path"] = (
                    migrated or hit_local or row.get("local_source_path") or ""
                )
                row["local_source_dir"] = line_dir
                row["native_files"] = _local_source_relpaths(line_dir)
                if not row.get("dep_fetch_kind"):
                    row["dep_fetch_kind"] = _DEP_FETCH_KIND
                row["native_fetch_done"] = True
                continue

            if not repo or not file_path:
                print("   ❌ 缺少 repository 或 file_path")
                row["source_code"] = False
                still_false += 1
                file_fail += 1
                _flush_candidates()
                continue

            ref = _extract_commit_sha_from_github_blob_url(file_url)
            if ref:
                print(f"   📌 使用 commit ref: {ref[:12]}...")

            if resume_deps_only:
                print(f"   📥 命中文件已在，续补依赖: {repo}/{file_path}")
                local = migrated or hit_local
            else:
                print(f"   📥 命中文件: {repo}/{file_path}")
                local = migrated or _download_repo_file_to_dir(
                    repo, file_path, line_dir, ref=ref
                )
                if sleep and not migrated:
                    time.sleep(sleep)

            if not local:
                row["source_code"] = False
                row["local_source_path"] = ""
                row["local_source_dir"] = line_dir
                row["native_files"] = []
                row["native_fetch_done"] = False
                row["dep_fetch_kind"] = ""
                still_false += 1
                file_fail += 1
                print("   ❌ 命中文件下载失败")
                _flush_candidates()
                continue

            extra_ok = 0
            fetch_ok = True
            truncated = False
            rounds = max(1, int(max_dep_rounds or 1))
            for round_i in range(1, rounds + 1):
                got, round_ok, truncated = _fetch_dependency_closure(
                    repo,
                    file_path,
                    ref,
                    line_dir,
                    max_files=max_dep_files,
                    max_depth=max_dep_depth,
                    sleep=sleep,
                )
                extra_ok += got
                fetch_ok = bool(fetch_ok and round_ok)
                if got:
                    print(f"   … 第 {round_i}/{rounds} 轮新补 {got} 个")
                if not truncated:
                    break
                if got == 0:
                    print("   ⚠️ 依赖未补完，但本轮没有新文件（不在仓库或解析不到）")
                    break
                if round_i < rounds:
                    print(f"   🔁 触顶，同一候选续第 {round_i + 1} 轮")
            native_rels = _local_source_relpaths(line_dir)
            row["source_code"] = True
            row["local_source_path"] = local
            row["local_source_dir"] = line_dir
            row["native_files"] = native_rels
            row["dep_fetch_kind"] = _DEP_FETCH_KIND
            row["native_fetch_done"] = True
            newly_true += 1
            file_ok += 1
            file_native += extra_ok
            native_downloaded += extra_ok
            print(
                f"   ✅ 命中 -> {local}  | 本轮新补 {extra_ok} 个"
                f"（目录内共 {len(native_rels)} 个）"
                + ("" if fetch_ok and not truncated else "  | 邻近依赖未补完，已记下命中文件")
            )
            _flush_candidates()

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
                "native_downloaded": file_native,
            }
        )

    print(f"\n{'='*60}")
    print(f"📊 CandidateCode_Node 源码下载汇总:")
    print(f"   总条目: {total}")
    print(f"   跳过(已补全): {skipped}")
    print(f"   本轮成功: {newly_true}")
    print(f"   本轮失败: {still_false}")
    print(f"   本轮新补依赖: {native_downloaded}")
    print(f"   目录: {NODE_8_SOURCE_DIR}/{stem}_mode*_candidates/{{行号}}/")
    for st in per_file_stats:
        print(
            f"   - {os.path.basename(st['candidates_file'])}: "
            f"ok={st['downloaded']} skip={st['skipped']} fail={st['failed']} "
            f"deps={st['native_downloaded']}"
        )

    return {
        "success": True,
        "total": total,
        "skipped": skipped,
        "newly_true": newly_true,
        "still_false": still_false,
        "native_downloaded": native_downloaded,
        "source_code_dir": NODE_8_SOURCE_DIR,
        "candidates_stem": stem,
        "search_scope": scope,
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
    if file_path:
        nested = os.path.join(line_dir, *file_path.replace("\\", "/").split("/"))
        if os.path.isfile(nested):
            return nested
    if basename:
        direct = os.path.join(line_dir, basename)
        if os.path.isfile(direct):
            return direct
        if file_path:
            alt = os.path.join(line_dir, file_path.replace("/", "_"))
            if os.path.isfile(alt):
                return alt

    walked: list[str] = []
    for root, dirs, names in os.walk(line_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in names:
            if name.startswith("."):
                continue
            walked.append(os.path.join(root, name))
    files = sorted(walked)
    if not files:
        return ""
    if basename:
        lower = basename.lower()
        for path in files:
            if os.path.basename(path).lower() == lower:
                return path
    return files[0]

def _load_node7_candidates_with_local_alignment(
    stem: str | None = None,
) -> list[CodeCandidate]:
    """按 mode jsonl ↔ node_8_source_code/{stem}/{行号}/ 对齐加载候选。"""
    candidates_files = _list_node7_mode_candidate_files(stem)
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
    kwargs = dict(kwargs)
    search_scope = kwargs.pop("search_scope", None)
    if search_scope is not None:
        scope, stem = _activate_search_scope(search_scope)
    else:
        saved = _load_node7_search_scope()
        scope = _normalize_node7_search_scope(saved.get("search_scope"))
        stem = _node7_candidates_stem()
    paths = _node9_output_paths(stem)
    extract_prefix = _node11_extract_prefix(stem)
    source_label = "Node 11 函数切片"

    print(f"\n{'='*60}")
    print(f"🚀 启动 Verify_Node | 按{source_label}验证（不读整文件）")
    print(f"{'='*60}")
    print(f"📋 搜索范围: {_search_scope_label(scope)}")
    print(f"📋 候选前缀: {stem}_modeN_candidates.jsonl")
    print(f"📋 切片: {extract_prefix}_mode*_extract.jsonl")
    print(f"📋 验证结果: {os.path.basename(paths['verified'])}")
    print(f"📋 验证报告: {os.path.basename(paths['report'])}")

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
        print(f"📌 输入: {source_label}；无切片不调大模型")
        print("📌 判定策略: 每条候选仅注入其对应的单条 Node6 规则")
        topic = str(kwargs.get("topic") or get_default("topic") or "")
        verify_fields = _topic_prompt_fields(topic, language)

        candidates = _load_node7_candidates_with_local_alignment(stem)
        if not candidates:
            print(f"❌ 未找到任何 Node7 候选（{stem}_mode*_candidates.jsonl）")
            return {"success": False, "error": "未找到 Node7 候选文件"}

        if max_candidates > 0:
            candidates = candidates[:max_candidates]

        _require_node11_extract_files(candidates, extract_prefix)
        extract_index = _load_node11_extract_index(extract_prefix)
        print(f"🔍 待验证候选数: {len(candidates)}")
        print(f"📎 已加载 Node 11 切片记录: {len(extract_index)}")

        resume = bool(config.resume)
        existing_index: dict[tuple[str, int], VerifiedFinding] = {}
        retry_types = {"LLM_ERROR", "PARSE_ERROR"}
        if resume:
            existing_index = _load_node9_verified_index(paths["verified"])
            if existing_index:
                print(
                    f"💾 已有验证结果 {len(existing_index)} 条，"
                    "不清空 jsonl，已完成的跳过、从未完成处接着跑"
                )
        else:
            open(paths["verified"], "w", encoding="utf-8").close()
            print(f"⚠️ node_9.resume=false，已清空 {os.path.basename(paths['verified'])}，从头验证")

        verified_findings: list[VerifiedFinding] = []
        new_this_run: list[VerifiedFinding] = []
        llm_calls = 0
        resumed_announced = False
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
            resume_key = _node9_resume_key(
                candidate.candidates_stem, candidate.line_no
            )
            prior = existing_index.get(resume_key)
            if prior is not None and prior.misuse_type not in retry_types:
                verified_findings.append(prior)
                continue

            if existing_index and not resumed_announced:
                print(
                    f"📌 续跑: 已跳过 {i - 1} 条，从第 {i}/{len(candidates)} 个开始"
                )
                resumed_announced = True

            print(f"\n{'='*60}")
            print(f"第 {i}/{len(candidates)} 个候选")
            print(
                f"🔍 验证: {candidate.candidates_stem}#{candidate.line_no} | "
                f"{candidate.repository}/{candidate.file_path}"
            )
            print(f"  📐 对应规则: [{rule_index}] {rule_name}")

            rec = extract_index.get((rule_index, candidate.line_no))
            extract_status = str((rec or {}).get("extract_status") or "")
            hints = list((rec or {}).get("hit_hints") or [])
            entries = [
                str(h.get("entry") or "")
                for h in hints
                if str(h.get("entry") or "").strip()
            ]

            if rec is None or not hints:
                status = extract_status or ("missing" if rec is None else "empty")
                print(f"  ⏭️ 跳过（无切片）extract_status={status}")
                finding = _make_verified_finding(
                    candidate,
                    rule_name=rule_name,
                    rule_index=rule_index,
                    is_misuse=False,
                    misuse_type="SKIPPED_NO_SLICE",
                    confidence=0.0,
                    root_cause=(
                        "无可用切片，不调用大模型"
                        f"（extract_status={status}）"
                    ),
                    suggestion="无需验证；字符串/注释命中或未抽到可打函数",
                    extract_status=status,
                )
                verified_findings.append(finding)
                new_this_run.append(finding)
                _append_jsonl(paths["verified"], asdict(finding))
                continue

            code_for_llm = _format_slice_pack(hints, config.max_code_chars)
            print(
                f"  📎 送入切片 {len(hints)} 段 / {len(code_for_llm)} 字符"
                f"（entries: {', '.join(entries[:6])}{'…' if len(entries) > 6 else ''}）"
            )
            print("  🤖 正在调用 LLM 分析...")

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
            prompt_kwargs = dict(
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
                slice_count=len(hints),
                **verify_fields,
            )
            if base_prompt:
                prompt = _format_prompt(base_prompt, **prompt_kwargs)
            else:
                prompt = (
                    f"请根据下面 {len(hints)} 段切片判断是否构成 {rule_name}。\n"
                    f"{rules_summary}\n\n{code_for_llm}"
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
                llm_calls += 1
                content = response.choices[0].message.content.strip()
                result = _parse_json_from_llm(content, dict)
                if not result:
                    judged = {
                        "is_misuse": False,
                        "misuse_type": "PARSE_ERROR",
                        "confidence": 0.0,
                        "root_cause": "LLM 返回格式错误，无法解析结果",
                        "evidence": [],
                        "suggestion": "跳过此候选",
                    }
                else:
                    judged = {
                        "is_misuse": bool(result.get("is_misuse", False)),
                        "misuse_type": str(result.get("misuse_type") or "UNKNOWN"),
                        "confidence": float(result.get("confidence", 0.0) or 0.0),
                        "root_cause": str(result.get("root_cause") or ""),
                        "evidence": result.get("evidence") or [],
                        "suggestion": str(result.get("suggestion") or ""),
                    }
                finding = _make_verified_finding(
                    candidate,
                    rule_name=rule_name,
                    rule_index=rule_index,
                    is_misuse=bool(judged["is_misuse"]),
                    misuse_type=str(judged["misuse_type"] or "UNKNOWN"),
                    confidence=float(judged.get("confidence", 0.0) or 0.0),
                    root_cause=str(judged.get("root_cause") or ""),
                    evidence=judged.get("evidence") or [],
                    suggestion=str(judged.get("suggestion") or ""),
                    slice_count=len(hints),
                    slice_entries=entries,
                    extract_status=extract_status,
                )
            except Exception as exc:
                print(f"  ⚠️ LLM 分析失败: {exc}")
                finding = _make_verified_finding(
                    candidate,
                    rule_name=rule_name,
                    rule_index=rule_index,
                    is_misuse=False,
                    misuse_type="LLM_ERROR",
                    confidence=0.0,
                    root_cause=f"LLM 调用失败: {exc}",
                    suggestion="跳过此候选",
                    slice_count=len(hints),
                    slice_entries=entries,
                    extract_status=extract_status,
                )

            verified_findings.append(finding)
            new_this_run.append(finding)
            _append_jsonl(paths["verified"], asdict(finding))

            if finding.is_misuse:
                print(
                    f"  ✅ 确认存在误用！类型: {finding.misuse_type} | "
                    f"置信度: {finding.confidence * 100:.1f}%"
                )
            else:
                print(f"  ❌ 不是误用 ({finding.misuse_type})")

            if i < len(candidates):
                time.sleep(config.sleep)

        if existing_index and not resumed_announced:
            print("📌 全部候选已有结果，跳过 LLM，只刷新报告")

        total = len(verified_findings)
        misuse_count = sum(1 for f in verified_findings if f.is_misuse)
        skipped = [
            f for f in verified_findings if f.misuse_type in _NODE9_SKIP_TYPES
        ]
        judged_rows = [
            f for f in verified_findings if f.misuse_type not in _NODE9_SKIP_TYPES
        ]
        not_misuse = [f for f in judged_rows if not f.is_misuse]
        new_keys = {_node9_finding_key(f) for f in new_this_run}
        new_misuse = [f for f in new_this_run if f.is_misuse]
        new_not_misuse = [
            f
            for f in new_this_run
            if (not f.is_misuse) and f.misuse_type not in _NODE9_SKIP_TYPES
        ]
        new_skipped = [
            f for f in new_this_run if f.misuse_type in _NODE9_SKIP_TYPES
        ]

        lines = [
            "# Verify_Node 验证报告",
            "",
            f"生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            "",
            "输入: "
            + source_label
            + "（`"
            + extract_prefix
            + "_mode*_extract.jsonl`），不读整份源文件",
            f"LLM 模型: `{config.model}`",
            "",
            "## 验证结果统计",
            "",
            f"- 验证候选总数: {total}",
            f"- 实际调用 LLM: {llm_calls}",
            f"- 本次新增: {len(new_this_run)}",
            f"- 未调用 LLM: {len(skipped)}",
            f"- 确认误用: {misuse_count}",
            f"- 排除误报: {len(not_misuse)}",
            "",
            "## 本次新增",
            "",
        ]
        if not new_this_run:
            lines.append("本次无新增，只刷新报告。")
            lines.append("")
        else:
            lines.append(
                f"本次新验证 {len(new_this_run)} 条"
                f"（确认误用 {len(new_misuse)}，排除误报 {len(new_not_misuse)}，"
                f"未调用 LLM {len(new_skipped)}）。"
            )
            lines.append("")
            for finding in new_this_run:
                lines.append(_node9_new_index_line(finding))
            lines.append("")

        if misuse_count > 0:
            lines.append("## 确认的误用案例")
            lines.append("")
            for idx, finding in enumerate(
                [f for f in verified_findings if f.is_misuse], 1
            ):
                is_new = _node9_finding_key(finding) in new_keys
                lines.append(_node9_heading(idx, finding, is_new))
                lines.append("")
                lines.append(
                    f"- **对齐**: `{finding.candidates_stem}` 第 {finding.line_no} 行"
                )
                if finding.verified_at:
                    lines.append(f"- **验证时间**: {finding.verified_at}")
                lines.append(f"- **切片数**: {finding.slice_count}")
                if finding.slice_entries:
                    lines.append(
                        f"- **入口**: {', '.join(finding.slice_entries[:12])}"
                    )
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

        if not_misuse:
            lines.append("## 排除的误报 / 未确认")
            lines.append("")
            for finding in not_misuse:
                extra = ""
                if finding.slice_count:
                    extra = f" slices={finding.slice_count}"
                ts = f" ({finding.verified_at})" if finding.verified_at else ""
                mark = " 本次新增" if _node9_finding_key(finding) in new_keys else ""
                lines.append(
                    f"- **[{finding.candidates_stem}#{finding.line_no}] "
                    f"{finding.repository}/{finding.file_path}**{ts}{mark}: "
                    f"{finding.misuse_type}{extra} - {finding.root_cause}"
                )
                lines.append("")

        if skipped:
            lines.append("## 未调用 LLM")
            lines.append("")
            for finding in skipped:
                ts = f" ({finding.verified_at})" if finding.verified_at else ""
                mark = " 本次新增" if _node9_finding_key(finding) in new_keys else ""
                lines.append(
                    f"- **[{finding.candidates_stem}#{finding.line_no}] "
                    f"{finding.repository}/{finding.file_path}**{ts}{mark}: "
                    f"{finding.extract_status or finding.misuse_type} - {finding.root_cause}"
                )
                lines.append("")

        with open(paths["report"], "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        print(f"\n📝 Verify_Node 报告已写入 -> {paths['report']}")
        print(f"💾 验证结果已写入 -> {paths['verified']}")
        print(
            f"\n✨ Verify_Node 执行完毕！确认误用: {misuse_count} / {total}"
            f"（LLM {llm_calls} 次，跳过 {len(skipped)}，本次新增 {len(new_this_run)}）"
        )

        return {
            "success": True,
            "verified_count": total,
            "misuse_count": misuse_count,
            "skipped_count": len(skipped),
            "llm_calls": llm_calls,
            "verified_file": paths["verified"],
            "report_file": paths["report"],
            "search_scope": scope,
            "candidates_stem": stem,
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



def _topic_repo_name_skipped(full_name: str) -> bool:
    repo_name = str(full_name or "").split("/")[-1].lower()
    tokens = [token for token in re.split(r"[^a-z0-9]+", repo_name) if token]
    return any(token in _TOPIC_NAME_SKIP for token in tokens)


def _topic_repo_content_skipped(full_name: str, topics: List[str]) -> bool:
    if _topic_repo_name_skipped(full_name):
        return True
    return any(str(tag or "").strip().lower() in _TOPIC_CONTENT_SKIP for tag in topics)


def _topic_seed_names() -> List[str]:
    if not os.path.isfile(TOPIC_SEED_FILE):
        return []
    names: List[str] = []
    seen: set[str] = set()
    with open(TOPIC_SEED_FILE, "r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            parsed = _parse_github_issue_url(text)
            name = str(parsed.get("repository") or "")
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def _topic_seed_hash(names: List[str]) -> str:
    raw = "\n".join(sorted(names)).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _load_topic_repo_rows() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not os.path.isfile(TOPIC_REPOS_FILE):
        return rows
    with open(TOPIC_REPOS_FILE, "r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("full_name"):
                rows.append(row)
    return rows


def _topic_repo_cache_matches(
    rows: List[Dict[str, Any]],
    topic: str,
    language: str,
    seed_hash: str,
) -> bool:
    if not rows:
        return False
    return all(
        row.get("topic") == topic
        and row.get("search_language") == language
        and row.get("seed_hash") == seed_hash
        and row.get("filter_version") == _TOPIC_REPO_FILTER
        for row in rows
    )


def _topic_repo_language_ok(repo_language: str, wanted: str) -> bool:
    return str(repo_language or "").strip().lower() == str(wanted or "").strip().lower()


def _topic_repo_row(
    repo: Any,
    source: str,
    topic: str,
    language: str,
    seed_hash: str,
    topics: List[str],
) -> Dict[str, Any]:
    return {
        "full_name": repo.full_name,
        "url": repo.html_url,
        "description": (repo.description or "").strip(),
        "stars": int(repo.stargazers_count or 0),
        "language": repo.language or "",
        "topics": topics,
        "source": source,
        "topic": topic,
        "search_language": language,
        "seed_hash": seed_hash,
        "filter_version": _TOPIC_REPO_FILTER,
    }


def _topic_repo_topics(repo: Any) -> List[str]:
    try:
        raw = repo.get_topics() or []
    except Exception:
        return []
    topics: List[str] = []
    for item in raw:
        text = str(item or "").strip().lower()
        if text and text not in topics:
            topics.append(text)
    return topics


def _candidate_topic_tags(rows: List[Dict[str, Any]], min_repos: int) -> List[Tuple[str, int]]:
    """种子上重复出现、且不是语言名或教程类的标签。"""
    counts: Dict[str, int] = {}
    for row in rows:
        if row.get("source") != "seed":
            continue
        seen: set[str] = set()
        for tag in row.get("topics") or []:
            text = str(tag or "").strip().lower()
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", text or ""):
                continue
            if text in _TOPIC_TAG_SKIP or text in _TOPIC_CONTENT_SKIP or text in seen:
                continue
            seen.add(text)
            counts[text] = counts.get(text, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [(tag, count) for tag, count in ranked if count >= min_repos]


def _rank_expansion_tags(
    measured: List[Tuple[str, int, int]],
    limit: int,
    broad_cap: int,
) -> Tuple[List[str], bool]:
    """按种子次数和 GitHub 仓库数选标签。返回 (标签, 是否要求同时命中 2 个)。"""
    narrow: List[Tuple[int, int, str]] = []
    broad: List[Tuple[int, str]] = []
    for tag, seed_count, total in measured:
        if total >= broad_cap:
            broad.append((seed_count, tag))
        elif total > seed_count:
            narrow.append((seed_count, total, tag))
    if narrow:
        narrow.sort(key=lambda item: (-item[0], item[1], item[2]))
        return [tag for _, _, tag in narrow[:limit]], False
    broad.sort(key=lambda item: (-item[0], item[1]))
    chosen = [tag for _, tag in broad[:limit]]
    return chosen, bool(chosen)


def _topic_tags_match(topics: List[str], tags: List[str], require_two: bool) -> bool:
    hits = sum(1 for tag in tags if tag in topics)
    return hits >= (2 if require_two else 1)


def _iter_readme_repos(text: str) -> List[str]:
    names: List[str] = []
    seen: set[str] = set()
    skip_owners = {"topics", "features", "collections", "sponsors", "orgs", "settings", "apps"}
    for owner, repo in re.findall(
        r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)",
        text or "",
        flags=re.IGNORECASE,
    ):
        repo = repo.removesuffix(".git")
        if owner.lower() in skip_owners:
            continue
        name = f"{owner}/{repo}"
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def run_node_10(
    topic: str | None = None,
    language: str | None = None,
    **kwargs,
) -> Dict[str, Any]:
    """按种子 issue 的仓库和它们的 topic 标签收集仓库。不让模型报仓库名。"""
    print(f"\n{'='*60}")
    print("🚀 启动 Repo_Node | 按种子仓库和 topic 标签收集")
    print(f"{'='*60}")

    cfg = get_node_config("node_10") or {}
    if not topic:
        topic = str(get_default("topic", "") or "")
    if not language:
        language = str(get_default("language", "Python") or "Python")
    max_repos = int(kwargs.get("max_repos", cfg.get("max_repos", 40)))
    min_stars = int(kwargs.get("min_stars", cfg.get("min_stars", 100)))
    min_topic_repos = int(kwargs.get("min_topic_repos", cfg.get("min_topic_repos", 2)))
    max_topics = int(kwargs.get("max_topics", cfg.get("max_topics", 3)))
    per_query = int(kwargs.get("per_query", cfg.get("per_query", 30)))
    max_awesome_lists = int(kwargs.get("max_awesome_lists", cfg.get("max_awesome_lists", 3)))
    broad_cap = int(kwargs.get("broad_topic_cap", cfg.get("broad_topic_cap", 1000)))
    sleep = float(kwargs.get("sleep", cfg.get("sleep", 2.0)))
    print(f"📋 topic: {topic}")
    print(f"📋 language: {language}")
    print(f"⚙️ 目标 {max_repos} 个，扩展结果至少 {min_stars} 星")

    seed_names = _topic_seed_names()
    if not seed_names:
        print(f"❌ 没有种子。请把 issue 链接写入 {TOPIC_SEED_FILE}")
        return {
            "success": False,
            "skipped": False,
            "count": 0,
            "added": 0,
            "repos_file": TOPIC_REPOS_FILE,
            "repos": [],
            "error": "没有种子 issue",
        }
    seed_hash = _topic_seed_hash(seed_names)
    print(f"📌 种子仓库 {len(seed_names)} 个")

    rows = _load_topic_repo_rows()
    if not _topic_repo_cache_matches(rows, topic, language, seed_hash):
        if rows:
            print("ℹ️ 课题、语言、种子或筛选规则变了，重新收集")
        rows = []
        open(TOPIC_REPOS_FILE, "w", encoding="utf-8").close()
    if len(rows) >= max_repos:
        print(f"✅ 已有 {len(rows)} 个仓库，跳过收集")
        print(f"💾 复用 -> {TOPIC_REPOS_FILE}")
        for row in rows:
            print(f"   - {row.get('full_name')}  ⭐{row.get('stars')}  ({row.get('source')})")
        return {
            "success": True,
            "skipped": True,
            "count": len(rows),
            "added": 0,
            "repos_file": TOPIC_REPOS_FILE,
            "repos": [row.get("full_name") for row in rows],
        }

    known = {str(row.get("full_name") or "") for row in rows}
    github_client = _get_github_client()
    added = 0

    def _keep(row: Dict[str, Any]) -> None:
        nonlocal added
        rows.append(row)
        known.add(row["full_name"])
        added += 1
        with open(TOPIC_REPOS_FILE, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"   ✅ {row['full_name']}  ⭐{row['stars']}  ({row['source']})")

    def _fetch(full_name: str) -> Any | None:
        try:
            repo = github_client.get_repo(full_name)
            time.sleep(sleep)
            return repo
        except GithubException as exc:
            print(f"   ⚠️ 跳过 {full_name}: {getattr(exc, 'status', exc)}")
            time.sleep(sleep)
            return None

    for full_name in seed_names:
        if len(rows) >= max_repos:
            break
        if full_name in known:
            continue
        repo = _fetch(full_name)
        if repo is None:
            continue
        if repo.fork or repo.archived:
            print(f"   ❌ {full_name}（fork 或已归档）")
            continue
        if not _topic_repo_language_ok(repo.language or "", language):
            print(f"   ❌ {full_name}（语言 {repo.language or '未知'}）")
            continue
        topics = _topic_repo_topics(repo)
        time.sleep(sleep)
        _keep(_topic_repo_row(repo, "seed", topic, language, seed_hash, topics))

    candidates = _candidate_topic_tags(rows, min_topic_repos)
    measured: List[Tuple[str, int, int]] = []
    for tag, seed_count in candidates:
        query = f"topic:{tag} language:{language} stars:>={min_stars}"
        print(f"🏷️ 看标签 {tag}（{seed_count} 个种子）")
        try:
            found = github_client.search_repositories(query)
            time.sleep(sleep)
            total = int(found.totalCount)
        except Exception as exc:
            print(f"   ⚠️ 查不到数量: {exc}")
            time.sleep(sleep)
            continue
        print(f"   GitHub {total} 个")
        measured.append((tag, seed_count, total))
    tags, require_two = _rank_expansion_tags(measured, max_topics, broad_cap)
    if not tags:
        print("🏷️ 没有能用的 topic 标签，跳过标签扩展")
    elif require_two:
        print("🏷️ 标签都太宽，改用: " + ", ".join(tags))
        print("   一个仓库要同时带上其中 2 个才收")
    else:
        print("🏷️ 用来扩展的标签: " + ", ".join(tags))

    for tag in tags:
        if len(rows) >= max_repos:
            break
        query = f"topic:{tag} language:{language} stars:>={min_stars}"
        print(f"\n🔍 {query}")
        try:
            results = github_client.search_repositories(query=query, sort="stars", order="desc")
            time.sleep(sleep)
            try:
                print(f"   GitHub 返回 {results.totalCount} 个")
            except Exception as exc:
                print(f"   ⚠️ 读结果数失败: {exc}")
            examined = 0
            for repo in results:
                if len(rows) >= max_repos or examined >= per_query:
                    break
                examined += 1
                full_name = repo.full_name
                if full_name in known or repo.fork or repo.archived:
                    continue
                if _topic_repo_name_skipped(full_name):
                    continue
                if not _topic_repo_language_ok(repo.language or "", language):
                    continue
                if int(repo.stargazers_count or 0) < min_stars:
                    continue
                topics = _topic_repo_topics(repo)
                time.sleep(sleep)
                if _topic_repo_content_skipped(full_name, topics):
                    print(f"   ❌ {full_name}（教程、书或示例）")
                    continue
                if require_two and not _topic_tags_match(topics, tags, True):
                    continue
                _keep(_topic_repo_row(repo, f"topic:{tag}", topic, language, seed_hash, topics))
        except GithubException as exc:
            print(f"⚠️ 标签搜索失败，继续后面的来源: {getattr(exc, 'status', exc)}")

    lists_used = 0
    seen_lists: set[str] = set()
    awesome_lookups = 0
    for tag in tags:
        if len(rows) >= max_repos or lists_used >= max_awesome_lists:
            break
        for query in (f"awesome-{tag} in:name", f"awesome {tag} in:name"):
            if len(rows) >= max_repos or lists_used >= max_awesome_lists:
                break
            print(f"\n🔍 清单 {query}")
            try:
                results = github_client.search_repositories(query=query, sort="stars", order="desc")
                time.sleep(sleep)
                examined = 0
                for repo in results:
                    if lists_used >= max_awesome_lists or examined >= 5:
                        break
                    examined += 1
                    if "awesome" not in repo.full_name.lower() or repo.full_name in seen_lists:
                        continue
                    seen_lists.add(repo.full_name)
                    lists_used += 1
                    print(f"   📖 {repo.full_name}")
                    try:
                        readme = repo.get_readme().decoded_content.decode("utf-8", errors="replace")
                        time.sleep(sleep)
                    except Exception as exc:
                        print(f"   ⚠️ 读 README 失败: {exc}")
                        continue
                    for full_name in _iter_readme_repos(readme):
                        if len(rows) >= max_repos or awesome_lookups >= 40:
                            break
                        if full_name in known or _topic_repo_name_skipped(full_name):
                            continue
                        awesome_lookups += 1
                        listed = _fetch(full_name)
                        if listed is None:
                            continue
                        if listed.fork or listed.archived:
                            continue
                        if not _topic_repo_language_ok(listed.language or "", language):
                            continue
                        if int(listed.stargazers_count or 0) < min_stars:
                            continue
                        topics = _topic_repo_topics(listed)
                        time.sleep(sleep)
                        if _topic_repo_content_skipped(full_name, topics):
                            continue
                        if not _topic_tags_match(topics, tags, require_two):
                            continue
                        _keep(_topic_repo_row(listed, "awesome", topic, language, seed_hash, topics))
            except GithubException as exc:
                print(f"⚠️ 清单搜索失败: {getattr(exc, 'status', exc)}")

    print(f"\n💾 仓库名单 -> {TOPIC_REPOS_FILE}")
    print(f"✨ 共 {len(rows)} 个，本轮新增 {added} 个")
    return {
        "success": bool(rows),
        "skipped": False,
        "count": len(rows),
        "added": added,
        "repos_file": TOPIC_REPOS_FILE,
        "repos": [row.get("full_name") for row in rows],
        "error": "" if rows else "没有收集到仓库",
    }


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

