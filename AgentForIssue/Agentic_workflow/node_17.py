# Node 17：从 commit 库里筛出小模型要用的 commit。
# 先写案例清单 node_17_data.jsonl，再写 node_17_useful_data.jsonl。
# 样本后缀按 commit 条数最多的语言类来定，不调模型。
# useful 再去掉一类：样本语言的增删行里，看不到这批提交共同在改的调用。
# 规则是状态图时，增删行里出现状态名或关卡名也留下。
# 不写死课题 API。换 topic 时扩展名可配，没配就按条数选。

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from typing import Any

try:
    from config_loader import get_base_dir, get_default, get_node_config
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir, get_default, get_node_config

try:
    from node_22 import RULES_PATH, StateNames, load_state_names
except ImportError:
    from Agentic_workflow.node_22 import RULES_PATH, StateNames, load_state_names

BASE_DIR = get_base_dir()
INPUT_PATH = os.path.join(BASE_DIR, "node_4_commits_final.jsonl")
OUTPUT_PATH = os.path.join(BASE_DIR, "node_17_data.jsonl")
USEFUL_PATH = os.path.join(BASE_DIR, "node_17_useful_data.jsonl")
EXTENSIONS_PATH = os.path.join(BASE_DIR, "node_17_sample_extensions.json")

# C/C++ 的源文件和头文件。选中这一类时，.cxx 即使这次是 0 条也保留。
_CPP_EXTENSIONS = {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh", ".hxx"}
_RUST_EXTENSIONS = {".rs"}
_JVM_EXTENSIONS = {".java", ".kt", ".kts"}
_LANGUAGE_FAMILIES = (
    ("C/C++", _CPP_EXTENSIONS),
    ("Rust", _RUST_EXTENSIONS),
    ("Java/Kotlin", _JVM_EXTENSIONS),
    ("Python", {".py", ".pyi"}),
    ("JavaScript/TypeScript", {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}),
    ("Go", {".go"}),
    ("PHP", {".php"}),
    ("Ruby", {".rb"}),
    ("Swift", {".swift"}),
)
# 选中这一类时，这些后缀即使这次是 0 条也保留。
_FAMILY_ALWAYS = {
    "C/C++": {".cxx"},
    "Python": {".pyi"},
}

# 这些是语言和标准库里的常见名字，不是某个课题的 API。
# 不能拿它们当「多条提交都在改的调用」。
_GENERIC_CALLS = {
    "append",
    "begin",
    "c_str",
    "clear",
    "data",
    "empty",
    "end",
    "erase",
    "fetch_add",
    "fetch_sub",
    "find",
    "free",
    "front",
    "get",
    "insert",
    "length",
    "log",
    "print",
    "push_back",
    "size",
    "str",
    "swap",
}
_CALL_KEYWORDS = {
    "case",
    "catch",
    "const_cast",
    "defined",
    "dynamic_cast",
    "else",
    "for",
    "if",
    "reinterpret_cast",
    "return",
    "sizeof",
    "static_cast",
    "switch",
    "throw",
    "while",
}
# 去掉注释后只剩很少几行、而且有一次调用：多半是项目自己的封装，名字不会在别的提交里重复。
_SHORT_CHANGE_LINES = 3

# 不参与扩展名选择。样本语言只从剩下的代码扩展名里定。
_IGNORED_EXTENSIONS = {
    ".md",
    ".json",
    ".txt",
    ".yml",
    ".yaml",
    ".lock",
    ".toml",
    ".list",
}


class ExtensionChoiceError(RuntimeError):
    pass


def _load_records(path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            rows.append(json.loads(line))
    return rows


def _select_primary(commits: list[dict[str, Any]], keyword: str) -> dict[str, Any] | None:
    """一条记录有多个 commit 时只留一个。

    有合并提交就留第一条合并提交。否则用提交说明和 matched_query 的词重叠打分，
    取得分最高的。分数相同留记录里更靠前的。不要求本地已经有源码。
    """
    eligible = [c for c in commits if (c.get("sha") or "").strip()]
    if not eligible:
        return None
    merges = [c for c in eligible if c.get("is_merge_commit")]
    if merges:
        return merges[0]
    tokens = [t.lower() for t in re.split(r"\W+", keyword or "") if len(t) >= 3]

    def score(commit: dict[str, Any]) -> int:
        message = (commit.get("message") or "").lower()
        if not tokens:
            return 0
        return sum(1 for token in tokens if token in message)

    ranked = sorted(enumerate(eligible), key=lambda item: (-score(item[1]), item[0]))
    return ranked[0][1]


def _commit_row(
    record: dict[str, Any],
    commit: dict[str, Any],
    *,
    select_reason: str,
    skipped_shas: list[str],
) -> dict[str, Any]:
    return {
        "linked_node1_url": record.get("linked_node1_url") or "",
        "also_linked_urls": [],
        "repository": record.get("repository") or "",
        "matched_query": record.get("matched_query") or "",
        "source": record.get("source") or "",
        "associated_pr": record.get("associated_pr"),
        "select_reason": select_reason,
        "commits_in_record": len(record.get("commits") or []),
        "skipped_commit_shas": skipped_shas,
        "sha": (commit.get("sha") or "").strip(),
        "url": commit.get("url") or "",
        "message": commit.get("message") or "",
        "author_date": commit.get("author_date") or "",
        "files": commit.get("files") or [],
        "is_merge_commit": bool(commit.get("is_merge_commit")),
        "source_code": bool(commit.get("source_code")),
        "has_patch": bool(commit.get("has_patch")),
        "local_dir": commit.get("local_dir") or "",
        "downloaded_files": commit.get("downloaded_files") or [],
    }


def build_dataset(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    stats = {
        "records": len(records),
        "skipped_not_ok": 0,
        "skipped_no_commit": 0,
        "only_commit": 0,
        "primary_commit": 0,
        "skipped_duplicate_sha": 0,
        "kept": 0,
    }
    kept_by_sha: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for record in records:
        if record.get("status") != "ok":
            stats["skipped_not_ok"] += 1
            continue
        commits = record.get("commits") or []
        if len(commits) <= 1:
            chosen = commits[0] if commits and (commits[0].get("sha") or "").strip() else None
            reason = "only_commit"
            skipped: list[str] = []
        else:
            chosen = _select_primary(commits, record.get("matched_query") or "")
            reason = "primary_commit"
            chosen_sha = (chosen.get("sha") or "").strip() if chosen else ""
            skipped = [
                (item.get("sha") or "").strip()
                for item in commits
                if (item.get("sha") or "").strip() and (item.get("sha") or "").strip() != chosen_sha
            ]
        if chosen is None:
            stats["skipped_no_commit"] += 1
            continue

        row = _commit_row(record, chosen, select_reason=reason, skipped_shas=skipped)
        sha = row["sha"]
        if sha in kept_by_sha:
            stats["skipped_duplicate_sha"] += 1
            url = row["linked_node1_url"]
            also = kept_by_sha[sha]["also_linked_urls"]
            if url and url not in also and url != kept_by_sha[sha]["linked_node1_url"]:
                also.append(url)
            continue

        kept_by_sha[sha] = row
        order.append(sha)
        stats[reason] += 1

    rows = [kept_by_sha[sha] for sha in order]
    stats["kept"] = len(rows)
    return rows, stats


def _normalize_extension(raw: str) -> str:
    text = (raw or "").strip().lower()
    if not text or text in {".", "none", "null"}:
        return ""
    if not text.startswith("."):
        text = "." + text
    return text


def _extension_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [part for part in re.split(r"[\s,]+", raw) if part.strip()]
    elif isinstance(raw, (list, tuple)):
        parts = [str(part) for part in raw]
    else:
        return []
    found: list[str] = []
    for part in parts:
        ext = _normalize_extension(part)
        if ext and ext not in found:
            found.append(ext)
    return found


def _local_root(row: dict[str, Any]) -> str:
    local = str(row.get("local_dir") or "").strip()
    if local:
        return local
    return os.path.join(BASE_DIR, "node_4_source_code", row.get("sha") or "")


def _patch_text(row: dict[str, Any]) -> str:
    path = os.path.join(_local_root(row), "patch.diff")
    if not os.path.isfile(path):
        path = os.path.join(BASE_DIR, "node_4_source_code", row.get("sha") or "", "patch.diff")
    if not os.path.isfile(path):
        return ""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _patch_files(row: dict[str, Any], text: str) -> list[str]:
    found = re.findall(r"^diff --git a/(.+?) b/", text, re.M) if text else []
    if found:
        return found
    return [str(path) for path in (row.get("files") or []) if str(path).strip()]


def _file_extension(path: str) -> str:
    return _normalize_extension(os.path.splitext(path)[1])


def _patch_fingerprint(text: str, row: dict[str, Any]) -> str:
    body: list[str] = []
    for line in text.splitlines():
        if line.startswith(("diff --git", "index ", "--- ", "+++ ", "@@")):
            continue
        if line.startswith(("+", "-", " ")):
            body.append(line)
    if not body:
        identity = row.get("sha") or ""
        return hashlib.sha256(identity.encode()).hexdigest()
    return hashlib.sha256("\n".join(body).encode()).hexdigest()


def _title(row: dict[str, Any]) -> str:
    return ((row.get("message") or "").split("\n")[0] or "").strip()[:80]


def _code_extension_stats(
    rows: list[dict[str, Any]],
) -> tuple[Counter, dict[str, list[str]]]:
    counts: Counter = Counter()
    examples: dict[str, list[str]] = {}
    for row in rows:
        text = _patch_text(row)
        seen: set[str] = set()
        for path in _patch_files(row, text):
            ext = _file_extension(path)
            if not ext or ext in _IGNORED_EXTENSIONS:
                continue
            seen.add(ext)
        for ext in seen:
            counts[ext] += 1
            bucket = examples.setdefault(ext, [])
            if len(bucket) < 2:
                title = _title(row)
                if title and title not in bucket:
                    bucket.append(title)
    return counts, examples


def _read_extension_cache(path: str) -> dict[str, Any] | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_extension_cache(path: str, topic: str, extensions: list[str], reason: str) -> None:
    payload = {"topic": topic, "method": "count", "extensions": extensions, "reason": reason}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _row_code_extensions(row: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    for path in _patch_files(row, _patch_text(row)):
        ext = _file_extension(path)
        if ext and ext not in _IGNORED_EXTENSIONS:
            found.add(ext)
    return found


def _choose_by_count(rows: list[dict[str, Any]], counts: Counter) -> tuple[list[str], str]:
    """选 commit 条数最多的语言类。没归进已知类的后缀各自成一类。"""
    family_commits = {name: 0 for name, _exts in _LANGUAGE_FAMILIES}
    loose: Counter = Counter()
    for row in rows:
        exts = _row_code_extensions(row)
        if not exts:
            continue
        hit = False
        for name, family in _LANGUAGE_FAMILIES:
            if exts & family:
                family_commits[name] += 1
                hit = True
        if not hit:
            for ext in exts:
                loose[ext] += 1
    ranked: list[tuple[int, int, str, str]] = []
    for name, _exts in _LANGUAGE_FAMILIES:
        ranked.append((family_commits[name], 1, name, "family"))
    for ext, count in loose.items():
        ranked.append((count, 0, ext, "loose"))
    if not ranked or max(item[0] for item in ranked) <= 0:
        raise ExtensionChoiceError("补丁里没有可选择的代码扩展名，不写 useful 文件")
    count, _prefer, key, kind = max(ranked, key=lambda item: (item[0], item[1], item[2]))
    parts = [f"{name} {family_commits[name]} 条" for name, _exts in _LANGUAGE_FAMILIES]
    if loose:
        parts.append("未归类 " + "、".join(f"{ext} {loose[ext]} 条" for ext, _count in loose.most_common()))
    if kind == "family":
        family = dict(_LANGUAGE_FAMILIES)[key]
        chosen = sorted((family & set(counts)) | _FAMILY_ALWAYS.get(key, set()))
        reason = f"{'；'.join(parts)}。条数最多的是 {key}（{count} 条）。"
        return chosen, reason
    reason = f"{'；'.join(parts)}。条数最多的是 {key}（{count} 条）。"
    return [key], reason


def resolve_sample_extensions(
    rows: list[dict[str, Any]],
    topic: str,
    configured: Any,
    *,
    cache_path: str = EXTENSIONS_PATH,
) -> tuple[list[str], str, str]:
    """返回 (扩展名, 来源, 理由)。来源是 config、cache 或 count。"""
    from_config = _extension_list(configured)
    if from_config:
        return from_config, "config", ""

    cached = _read_extension_cache(cache_path)
    cached_topic = str((cached or {}).get("topic") or "").strip()
    cached_exts = _extension_list((cached or {}).get("extensions"))
    if (
        cached
        and cached.get("method") == "count"
        and cached_topic == topic.strip()
        and cached_exts
    ):
        return cached_exts, "cache", str(cached.get("reason") or "").strip()

    counts, _examples = _code_extension_stats(rows)
    if not counts:
        raise ExtensionChoiceError("补丁里没有可选择的代码扩展名，不写 useful 文件")
    print("按 commit 条数选择样本扩展名...")
    chosen, reason = _choose_by_count(rows, counts)
    _write_extension_cache(cache_path, topic.strip(), chosen, reason)
    return chosen, "count", reason


def _language_files(row: dict[str, Any], extensions: set[str]) -> tuple[list[str], list[str]]:
    text = _patch_text(row)
    matched = []
    for path in _patch_files(row, text):
        if _file_extension(path) in extensions and path not in matched:
            matched.append(path)
    present = [path for path in matched if os.path.isfile(os.path.join(_local_root(row), path))]
    missing = [path for path in matched if path not in present]
    return present, missing


def build_useful(
    rows: list[dict[str, Any]],
    extensions: list[str],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    wanted = set(extensions)
    stats = {"no_extension": 0, "no_source": 0, "duplicate_patch": 0, "useful": 0}
    seen: set[str] = set()
    useful: list[dict[str, Any]] = []
    for row in rows:
        present, missing = _language_files(row, wanted)
        if not present and not missing:
            stats["no_extension"] += 1
            print(f"  跳过 无样本语言 {row['repository']} {row['sha'][:8]}")
            continue
        if not present:
            stats["no_source"] += 1
            print(f"  跳过 无本地源码 {row['repository']} {row['sha'][:8]}")
            continue
        fingerprint = _patch_fingerprint(_patch_text(row), row)
        if fingerprint in seen:
            stats["duplicate_patch"] += 1
            print(f"  跳过 重复补丁 {row['repository']} {row['sha'][:8]}")
            continue
        seen.add(fingerprint)
        item = dict(row)
        item["sample_extensions"] = list(extensions)
        item["sample_files"] = present
        item["missing_sample_files"] = missing
        useful.append(item)
    stats["useful"] = len(useful)
    return useful, stats


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//.*?$", " ", text, flags=re.M)
    text = re.sub(r'"(?:\\.|[^"\\])*"', " ", text)
    text = re.sub(r"'(?:\\.|[^'\\])*'", " ", text)
    return text


def _changed_code(row: dict[str, Any]) -> str:
    """样本语言文件里，补丁新增和删掉的行，去掉注释和字符串。"""
    exts = set(row.get("sample_extensions") or [])
    in_sample = False
    parts: list[str] = []
    for line in _patch_text(row).splitlines():
        match = re.match(r"^diff --git a/(.+?) b/", line)
        if match:
            in_sample = _file_extension(match.group(1)) in exts
            continue
        if not in_sample:
            continue
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            parts.append(line[1:])
    return _strip_comments("\n".join(parts))


def _change_calls(code: str) -> set[str]:
    names: set[str] = set()
    for name in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\s*\(", code):
        if name.lower() in _CALL_KEYWORDS or name.startswith("__"):
            continue
        names.add(name)
    return names


def _substantive_line_count(code: str) -> int:
    count = 0
    for line in code.splitlines():
        text = line.strip()
        if not text or text in {"{", "}", ";", "};"}:
            continue
        count += 1
    return count


def _mentions_state(code: str, names: StateNames) -> bool:
    if not names.active:
        return False
    for ident in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", code):
        if ident in names.states or ident in names.guards or ident in names.masks:
            return True
        if names.call_guard(ident):
            return True
    return False


def filter_shared_changes(
    rows: list[dict[str, Any]],
    state_names: StateNames | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """丢掉改动对不上这批提交共同调用的记录。

    调用名从样本语言文件的增删行里抽，注释不算。
    同一个调用至少出现在两条提交里，才算这批数据自己的信号。
    不写死任何课题的 API。只改了一两行、但有一次调用的，保留，
    避免项目自己的封装宏因为只出现一次被丢掉。
    """
    parsed: list[tuple[dict[str, Any], set[str], int]] = []
    frequency: Counter[str] = Counter()
    for row in rows:
        code = _changed_code(row)
        calls = _change_calls(code)
        parsed.append((row, calls, _substantive_line_count(code)))
        for name in calls:
            if name.lower() not in _GENERIC_CALLS:
                frequency[name] += 1

    kept: list[dict[str, Any]] = []
    dropped = 0
    kept_by_state = 0
    names = state_names or StateNames()
    for row, calls, line_count in parsed:
        shared = sorted(name for name in calls if frequency[name] >= 2)
        short_fix = line_count <= _SHORT_CHANGE_LINES and bool(calls)
        state_hit = _mentions_state(_changed_code(row), names)
        if not shared and not short_fix and not state_hit:
            dropped += 1
            print(f"  跳过 改动没有共同调用 {row['repository']} {row['sha'][:8]}")
            continue
        if state_hit and not shared and not short_fix:
            kept_by_state += 1
        item = dict(row)
        item["matched_calls"] = shared or sorted(calls)
        kept.append(item)
    return kept, {
        "no_shared_change": dropped,
        "useful": len(kept),
        "kept_by_state": kept_by_state,
    }


def _write_jsonl(path: str, rows: list[dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def run_node_17(**kwargs) -> dict[str, Any]:
    input_path = kwargs.get("input_path") or INPUT_PATH
    output_path = kwargs.get("output_path") or OUTPUT_PATH
    useful_path = kwargs.get("useful_path") or USEFUL_PATH
    cache_path = kwargs.get("extensions_path") or EXTENSIONS_PATH
    topic = str(kwargs.get("topic") or get_default("topic") or "").strip()
    node_cfg = get_node_config("node_17") or {}
    configured = kwargs.get("sample_extensions", node_cfg.get("sample_extensions"))

    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 从 commit 库筛出小模型用的 commit")
    print(f"{'=' * 60}")
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"未找到 {input_path}，请先运行 Merge_Commit_Node")

    records = _load_records(input_path)
    rows, stats = build_dataset(records)
    _write_jsonl(output_path, rows)

    print(f"记录 {stats['records']} | 非 ok {stats['skipped_not_ok']} | 无 commit {stats['skipped_no_commit']}")
    print(
        f"案例清单 {stats['kept']} | 一对一 {stats['only_commit']} | "
        f"主 commit {stats['primary_commit']} | 重复 sha 丢掉 {stats['skipped_duplicate_sha']}"
    )
    for row in rows:
        if row["select_reason"] == "primary_commit" or row["also_linked_urls"]:
            extra = ""
            if row["skipped_commit_shas"]:
                extra += " 同记录丢掉 " + ", ".join(sha[:8] for sha in row["skipped_commit_shas"])
            if row["also_linked_urls"]:
                extra += " 另一条链接已并入"
            print(f"  {row['repository']} {row['sha'][:8]} {row['select_reason']}{extra}")
    print(f"写出 {output_path}")

    try:
        extensions, source, reason = resolve_sample_extensions(
            rows,
            topic,
            configured,
            cache_path=cache_path,
        )
    except ExtensionChoiceError as exc:
        if os.path.exists(useful_path):
            os.remove(useful_path)
        print(f"扩展名没有定下来：{exc}")
        return {
            "success": False,
            "error": str(exc),
            "output_file": output_path,
            "useful_file": "",
            "topic": topic,
            **stats,
        }

    print(f"样本扩展名 ({source}): {', '.join(extensions)}")
    if reason:
        print(f"理由: {reason}")
    useful_rows, useful_stats = build_useful(rows, extensions)
    state_names = load_state_names(RULES_PATH)
    if state_names.active:
        print(
            "状态图样本。关卡 "
            + ", ".join(sorted(state_names.guards))
            + "。状态 "
            + ", ".join(sorted(state_names.states))
        )
    useful_rows, shared_stats = filter_shared_changes(useful_rows, state_names)
    useful_stats["no_shared_change"] = shared_stats["no_shared_change"]
    useful_stats["useful"] = shared_stats["useful"]
    useful_stats["kept_by_state"] = shared_stats["kept_by_state"]
    _write_jsonl(useful_path, useful_rows)
    print(
        f"useful {useful_stats['useful']} | 无这种扩展名 {useful_stats['no_extension']} | "
        f"无本地源码 {useful_stats['no_source']} | 重复补丁 {useful_stats['duplicate_patch']} | "
        f"没有共同调用 {useful_stats['no_shared_change']} | "
        f"只因状态名留下 {useful_stats['kept_by_state']}"
    )
    print(f"写出 {useful_path}")
    return {
        "success": True,
        "output_file": output_path,
        "useful_file": useful_path,
        "extensions_file": cache_path if source == "llm" else "",
        "topic": topic,
        "sample_extensions": extensions,
        "extensions_source": source,
        **stats,
        **useful_stats,
    }
