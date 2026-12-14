# Node 24：从 Node 23 的图里筛出能说明误用的样本。
# 一处误用整对留下或整对去掉。不重画图，不调模型，不改 Node 23。
# 状态图里，关卡、写入或读取有增删，这一对也留下。

from __future__ import annotations

import os
from typing import Any

try:
    from config_loader import get_base_dir
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir

try:
    from node_22 import _load_jsonl, _write_jsonl
except ImportError:
    from Agentic_workflow.node_22 import _load_jsonl, _write_jsonl

BASE_DIR = get_base_dir()
GRAPHS_PATH = os.path.join(BASE_DIR, "node_23_graphs.jsonl")
SAMPLES_PATH = os.path.join(BASE_DIR, "node_24_samples.jsonl")
REPORT_PATH = os.path.join(BASE_DIR, "node_24_report.jsonl")

_REASONS = (
    "clear",
    "edited_off_path",
    "sensitive_unchanged",
    "unresolved_macro",
    "no_sensitive_edit",
)


def _calls(side: dict[str, Any]) -> list[dict[str, Any]]:
    return [node for node in (side.get("nodes") or []) if node.get("type") == "call"]


def _path_ids(side: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    for path in side.get("paths") or []:
        found.update(path.get("nodes") or [])
    return found


def _evidence(side_name: str, side: dict[str, Any]) -> list[dict[str, Any]]:
    by_id = {node["id"]: node for node in (side.get("nodes") or []) if node.get("id")}
    on_path = _path_ids(side)
    seen: set[tuple[str, str, str, Any]] = set()
    rows: list[dict[str, Any]] = []
    for node_id in on_path:
        node = by_id.get(node_id) or {}
        if node.get("type") != "call" or not node.get("sensitive") or not node.get("changed"):
            continue
        key = (side_name, node.get("function") or "", node.get("name") or "", node.get("line"))
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "side": side_name,
            "function": node.get("function") or "",
            "name": node.get("name") or "",
            "line": node.get("line"),
        })
    rows.sort(key=lambda item: (item["function"], item["line"] or 0, item["name"]))
    return rows


_STATE_KINDS = {"guard", "write", "read"}


def _state_evidence(side_name: str, side: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, Any]] = set()
    for node in side.get("nodes") or []:
        if node.get("kind") not in _STATE_KINDS or not node.get("changed"):
            continue
        key = (side_name, node.get("name") or "", node.get("line"))
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "side": side_name,
            "function": node.get("function") or "",
            "name": node.get("name") or "",
            "line": node.get("line"),
        })
    rows.sort(key=lambda item: (item["function"], item["line"] or 0, item["name"]))
    return rows


def _classify(graph: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    evidence = _evidence("yes", graph.get("yes") or {}) + _evidence("no", graph.get("no") or {})
    if not evidence:
        evidence = _state_evidence("yes", graph.get("yes") or {}) + _state_evidence("no", graph.get("no") or {})
    if evidence:
        return "clear", evidence

    any_sensitive = False
    changed_off_path = False
    for side_name in ("yes", "no"):
        side = graph.get(side_name) or {}
        on_path = _path_ids(side)
        for node in _calls(side):
            if node.get("sensitive"):
                any_sensitive = True
            if node.get("sensitive") and node.get("changed") and node.get("id") not in on_path:
                changed_off_path = True
    if changed_off_path:
        return "edited_off_path", []
    if any_sensitive:
        return "sensitive_unchanged", []

    for side_name in ("yes", "no"):
        side = graph.get(side_name) or {}
        unresolved = set(side.get("unresolved_calls") or [])
        for node in _calls(side):
            if node.get("changed") and (node.get("name") or "") in unresolved:
                return "unresolved_macro", []
    return "no_sensitive_edit", []


def _report_row(graph: dict[str, Any], reason: str, evidence: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "group_id": graph.get("group_id") or "",
        "repository": graph.get("repository") or "",
        "sha": graph.get("sha") or "",
        "kind": graph.get("kind") or "",
        "function_count": graph.get("function_count") or 0,
        "functions": graph.get("functions") or [],
        "decision": "clear" if reason == "clear" else "drop",
        "reason": reason,
        "evidence": evidence,
    }


def run_node_24(**kwargs: Any) -> dict[str, Any]:
    del kwargs
    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 筛出能说明误用的图")
    print(f"{'=' * 60}")
    graphs = [row for row in _load_jsonl(GRAPHS_PATH) if not row.get("summary")]
    if not graphs:
        print(f"❌ 没有输入: {GRAPHS_PATH}")
        return {"success": False, "error": f"没有输入: {GRAPHS_PATH}", "input": 0, "kept": 0}

    samples: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    counts = {reason: 0 for reason in _REASONS}
    for graph in graphs:
        reason, evidence = _classify(graph)
        counts[reason] = counts.get(reason, 0) + 1
        report.append(_report_row(graph, reason, evidence))
        if reason != "clear":
            continue
        sample = dict(graph)
        sample["decision"] = "clear"
        sample["evidence"] = evidence
        samples.append(sample)

    kept = counts["clear"]
    dropped = len(graphs) - kept
    report.append({
        "summary": True,
        "input": len(graphs),
        "kept": kept,
        "dropped": dropped,
        "graphs": kept * 2,
        "edited_off_path": counts["edited_off_path"],
        "sensitive_unchanged": counts["sensitive_unchanged"],
        "unresolved_macro": counts["unresolved_macro"],
        "no_sensitive_edit": counts["no_sensitive_edit"],
    })
    _write_jsonl(SAMPLES_PATH, samples)
    _write_jsonl(REPORT_PATH, report)
    print(
        f"读入 {len(graphs)} | 留下 {kept} | 去掉 {dropped} | 图 {kept * 2}"
        f" | 改动不在路径 {counts['edited_off_path']}"
        f" | 敏感调用没被改 {counts['sensitive_unchanged']}"
        f" | 宏没展开 {counts['unresolved_macro']}"
        f" | 看不到敏感调用 {counts['no_sensitive_edit']}"
    )
    print(f"写出 {SAMPLES_PATH}")
    print(f"写出 {REPORT_PATH}")
    return {
        "success": True,
        "input": len(graphs),
        "kept": kept,
        "dropped": dropped,
        "graphs": kept * 2,
        "edited_off_path": counts["edited_off_path"],
        "sensitive_unchanged": counts["sensitive_unchanged"],
        "unresolved_macro": counts["unresolved_macro"],
        "no_sensitive_edit": counts["no_sensitive_edit"],
        "samples_file": SAMPLES_PATH,
        "report_file": REPORT_PATH,
    }
