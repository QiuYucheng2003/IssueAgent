# Node 25：把 Node 24 的每一对图拆开，各写一条事实。
# 程序先数敏感调用的增减，模型只根据这张短表解释这一对。
# 每写完一对就落盘。已有可用事实的下次跳过，失败的下次重试。
# 不归类，不改 Node 24。

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from typing import Any

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover
    OpenAI = None  # type: ignore

try:
    from config_loader import (
        get_base_dir,
        get_llm_api_key,
        get_llm_config,
        get_node_config,
        get_prompts_dir,
    )
except ImportError:
    from Agentic_workflow.config_loader import (
        get_base_dir,
        get_llm_api_key,
        get_llm_config,
        get_node_config,
        get_prompts_dir,
    )

try:
    from node_22 import _load_jsonl, _write_jsonl
except ImportError:
    from Agentic_workflow.node_22 import _load_jsonl, _write_jsonl

BASE_DIR = get_base_dir()
SAMPLES_PATH = os.path.join(BASE_DIR, "node_24_samples.jsonl")
FACTS_PATH = os.path.join(BASE_DIR, "node_25_case_facts.jsonl")
REPORT_PATH = os.path.join(BASE_DIR, "node_25_report.jsonl")
PROMPT_PATH = os.path.join(get_prompts_dir(), "node_25_case_fact_prompt.txt")


class _CallFailed(Exception):
    pass


def _strip_fence(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_object(content: str) -> dict[str, Any] | None:
    text = _strip_fence(content)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _sensitive_counts(side: dict[str, Any]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for node in side.get("nodes") or []:
        if node.get("type") != "call" or not node.get("sensitive"):
            continue
        if node.get("expanded_from"):
            continue
        name = str(node.get("name") or "").strip()
        if name:
            counts[name] += 1
    return dict(sorted(counts.items()))


def _changed_sensitive(side_name: str, side: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
    on_path = set()
    for path in side.get("paths") or []:
        on_path.update(path.get("nodes") or [])
    rows = []
    for node in side.get("nodes") or []:
        if node.get("type") != "call" or not node.get("sensitive") or not node.get("changed"):
            continue
        if node.get("id") not in on_path:
            continue
        rows.append({
            "side": side_name,
            "function": node.get("function") or "",
            "name": node.get("name") or "",
            "line": node.get("line"),
            "kind": node.get("kind") or "",
        })
    rows.sort(key=lambda item: (item["function"], item["line"] or 0, item["name"]))
    return rows[:limit]


def _graph_delta(sample: dict[str, Any]) -> dict[str, Any]:
    yes = _sensitive_counts(sample.get("yes") or {})
    no = _sensitive_counts(sample.get("no") or {})
    names = sorted(set(yes) | set(no))
    increased = {name: yes.get(name, 0) - no.get(name, 0) for name in names if yes.get(name, 0) > no.get(name, 0)}
    decreased = {name: no.get(name, 0) - yes.get(name, 0) for name in names if no.get(name, 0) > yes.get(name, 0)}
    unchanged = {name: yes[name] for name in names if yes.get(name, 0) == no.get(name, 0) and yes.get(name, 0)}
    return {
        "yes_sensitive": yes,
        "no_sensitive": no,
        "increased": increased,
        "decreased": decreased,
        "unchanged": unchanged,
        "evidence": list(sample.get("evidence") or []),
        "changed_sensitive": (
            _changed_sensitive("yes", sample.get("yes") or {})
            + _changed_sensitive("no", sample.get("no") or {})
        ),
        "unresolved_calls": {
            "yes": list((sample.get("yes") or {}).get("unresolved_calls") or []),
            "no": list((sample.get("no") or {}).get("unresolved_calls") or []),
        },
    }


def _allowed_names(delta: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for key in ("yes_sensitive", "no_sensitive", "increased", "decreased", "unchanged"):
        names.update((delta.get(key) or {}).keys())
    for item in delta.get("evidence") or []:
        if item.get("name"):
            names.add(str(item["name"]))
    for item in delta.get("changed_sensitive") or []:
        if item.get("name"):
            names.add(str(item["name"]))
    for side_names in (delta.get("unresolved_calls") or {}).values():
        names.update(str(name) for name in side_names if name)
    return names


def _usable(fact: dict[str, Any]) -> bool:
    if fact.get("parse_error") or fact.get("error"):
        return False
    if not str(fact.get("root_cause_summary") or "").strip():
        return False
    try:
        return float(fact.get("confidence") or 0) > 0
    except (TypeError, ValueError):
        return False


def _blank_fact(sample: dict[str, Any], case_id: int, delta: dict[str, Any], error: str) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "group_id": sample.get("group_id") or "",
        "repository": sample.get("repository") or "",
        "sha": sample.get("sha") or "",
        "topic": sample.get("topic") or "",
        "functions": list(sample.get("functions") or []),
        "graph_delta": delta,
        "root_cause_summary": "",
        "bug_mechanism": "",
        "missing_or_wrong_behavior": "",
        "fix_signal": "",
        "bad_api_usage": [],
        "relevant_methods": [],
        "evidence": [],
        "confidence": 0.0,
        "parse_error": True,
        "error": error,
    }


def _lock_program_fields(
    fact: dict[str, Any],
    sample: dict[str, Any],
    case_id: int,
    delta: dict[str, Any],
) -> dict[str, Any]:
    allowed = _allowed_names(delta)
    functions = {str(name) for name in (sample.get("functions") or []) if name}
    bad = [str(name) for name in (fact.get("bad_api_usage") or []) if str(name) in allowed]
    methods = [str(name) for name in (fact.get("relevant_methods") or []) if str(name) in functions]
    evidence = [str(item) for item in (fact.get("evidence") or []) if str(item).strip()]
    try:
        confidence = float(fact.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(1.0, max(0.0, confidence))
    locked = {
        "case_id": case_id,
        "group_id": sample.get("group_id") or "",
        "repository": sample.get("repository") or "",
        "sha": sample.get("sha") or "",
        "topic": sample.get("topic") or "",
        "functions": list(sample.get("functions") or []),
        "graph_delta": delta,
        "root_cause_summary": str(fact.get("root_cause_summary") or "").strip(),
        "bug_mechanism": str(fact.get("bug_mechanism") or "").strip(),
        "missing_or_wrong_behavior": str(fact.get("missing_or_wrong_behavior") or "").strip(),
        "fix_signal": str(fact.get("fix_signal") or "").strip(),
        "bad_api_usage": list(dict.fromkeys(bad)),
        "relevant_methods": list(dict.fromkeys(methods)),
        "evidence": evidence,
        "confidence": confidence,
    }
    return locked


def _client(timeout: int) -> tuple[Any, str]:
    if OpenAI is None:
        raise _CallFailed("未安装 openai")
    llm_cfg = get_llm_config()
    api_key = str(get_llm_api_key() or "").strip()
    if not api_key:
        raise _CallFailed("没有配置模型密钥")
    model = str(llm_cfg.get("model") or "deepseek-v4-flash")
    client = OpenAI(
        api_key=api_key,
        base_url=llm_cfg.get("base_url", "https://api.deepseek.com/v1"),
        timeout=timeout,
    )
    return client, model


def _ask(client: Any, model: str, max_tokens: int, prompt: str) -> str:
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": "你只根据给定短表提取一对图的事实，只输出 JSON 对象。",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.1,
            max_tokens=max_tokens,
        )
    except Exception as exc:
        raise _CallFailed(str(exc)) from exc
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise _CallFailed("模型没有返回内容")
    content = (choices[0].message.content or "").strip()
    if not content:
        raise _CallFailed("模型返回是空的")
    return content


def _analyze_one(
    client: Any,
    model: str,
    *,
    sample: dict[str, Any],
    case_id: int,
    delta: dict[str, Any],
    template: str,
    max_tokens: int,
    retries: int,
    retry_sleep: float,
) -> dict[str, Any]:
    material = json.dumps(
        {
            "group_id": sample.get("group_id") or "",
            "repository": sample.get("repository") or "",
            "sha": sample.get("sha") or "",
            "topic": sample.get("topic") or "",
            "functions": sample.get("functions") or [],
            "graph_delta": delta,
        },
        ensure_ascii=False,
    )
    prompt = template.replace("{case_material}", material) if template else material
    last_error = "没有得到可用事实"
    attempts = retries + 1
    for attempt in range(attempts):
        if attempt:
            print(f"    重试 {attempt}/{retries}")
            time.sleep(retry_sleep)
        try:
            content = _ask(client, model, max_tokens, prompt)
        except _CallFailed as exc:
            last_error = str(exc)
            print(f"    调用失败：{last_error[:180]}")
            continue
        parsed = _parse_object(content)
        if not parsed:
            last_error = "返回不是 JSON"
            print(f"    {last_error}")
            continue
        fact = _lock_program_fields(parsed, sample, case_id, delta)
        if _usable(fact):
            return fact
        last_error = "摘要为空或信心是 0"
        print(f"    {last_error}")
    return _blank_fact(sample, case_id, delta, last_error)


def _ordered(samples: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for case_id, sample in enumerate(samples, start=1):
        fact = by_id.get(sample.get("group_id") or "")
        if not fact:
            continue
        item = dict(fact)
        item["case_id"] = case_id
        rows.append(item)
    return rows


def _report(samples: list[dict[str, Any]], facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {row.get("group_id") or "": row for row in facts}
    rows = []
    usable = 0
    failed = 0
    missing = 0
    for sample in samples:
        fact = by_id.get(sample.get("group_id") or "")
        if fact is None:
            missing += 1
            status = "missing"
            error = ""
        elif _usable(fact):
            usable += 1
            status = "usable"
            error = ""
        else:
            failed += 1
            status = "failed"
            error = str(fact.get("error") or "")
        rows.append({
            "group_id": sample.get("group_id") or "",
            "sha": sample.get("sha") or "",
            "functions": sample.get("functions") or [],
            "status": status,
            "error": error,
        })
    rows.append({
        "summary": True,
        "input": len(samples),
        "usable": usable,
        "failed": failed,
        "missing": missing,
    })
    return rows


def run_node_25(**kwargs: Any) -> dict[str, Any]:
    node_cfg = get_node_config("node_25") or {}
    max_tokens = int(kwargs.get("max_tokens") or node_cfg.get("case_fact_max_tokens") or 8000)
    retries = int(kwargs.get("retries") if kwargs.get("retries") is not None else node_cfg.get("case_fact_retries") or 4)
    timeout = int(kwargs.get("timeout") or node_cfg.get("timeout") or 180)
    retry_sleep = float(kwargs.get("retry_sleep_seconds") or node_cfg.get("retry_sleep_seconds") or 2)

    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 逐对图写事实")
    print(f"{'=' * 60}")
    samples = [row for row in _load_jsonl(SAMPLES_PATH) if not row.get("summary")]
    if not samples:
        print(f"❌ 没有输入: {SAMPLES_PATH}")
        return {"success": False, "error": f"没有输入: {SAMPLES_PATH}", "input": 0}

    by_id = {row.get("group_id") or "": row for row in _load_jsonl(FACTS_PATH) if not row.get("summary")}
    template = ""
    if os.path.isfile(PROMPT_PATH):
        template = open(PROMPT_PATH, encoding="utf-8").read()

    client = None
    model = ""
    reused = 0
    written = 0
    failed = 0
    for case_id, sample in enumerate(samples, start=1):
        group_id = sample.get("group_id") or ""
        label = f"{sample.get('repository') or ''} {str(sample.get('sha') or '')[:8]}"
        existing = by_id.get(group_id)
        if existing and _usable(existing):
            reused += 1
            continue
        if client is None:
            try:
                client, model = _client(timeout)
            except _CallFailed as exc:
                print(str(exc))
                return {"success": False, "error": str(exc), "input": len(samples), "reused": reused}
        delta = _graph_delta(sample)
        print(f"  [{case_id}/{len(samples)}] 分析 {label} {group_id}")
        fact = _analyze_one(
            client,
            model,
            sample=sample,
            case_id=case_id,
            delta=delta,
            template=template,
            max_tokens=max_tokens,
            retries=retries,
            retry_sleep=retry_sleep,
        )
        by_id[group_id] = fact
        ordered = _ordered(samples, by_id)
        _write_jsonl(FACTS_PATH, ordered)
        _write_jsonl(REPORT_PATH, _report(samples, ordered))
        if _usable(fact):
            written += 1
            print(f"    已保存 {fact.get('root_cause_summary')}")
        else:
            failed += 1
            print(f"    失败，已记下，下次会重试：{fact.get('error')}")

    ordered = _ordered(samples, by_id)
    report = _report(samples, ordered)
    _write_jsonl(FACTS_PATH, ordered)
    _write_jsonl(REPORT_PATH, report)
    summary = report[-1]
    print(
        f"读入 {summary['input']} | 可用 {summary['usable']} | 失败 {summary['failed']}"
        f" | 还没有 {summary['missing']} | 沿用 {reused} | 新写 {written}"
    )
    if failed:
        print("失败的对已经落盘，下次运行这个节点会重试")
    print(f"写出 {FACTS_PATH}")
    print(f"写出 {REPORT_PATH}")
    return {
        "success": summary["failed"] == 0 and summary["missing"] == 0,
        "input": summary["input"],
        "usable": summary["usable"],
        "failed": summary["failed"],
        "missing": summary["missing"],
        "reused": reused,
        "written": written,
        "facts_file": FACTS_PATH,
        "report_file": REPORT_PATH,
        "error": f"{summary['failed']} 对失败，下次运行会重试" if summary["failed"] else "",
    }
