# Node 27：把样本收成训练输入。
# pattern_id 为空就收节点 24 的全部样本，文件名用 topic。
# 填了 pattern_id 才只收那一类。一对拆成 yes / no 两张。
# 点上留类型、是否敏感、角色、调用名，以及短参数。边留 next、calls、releases。
# 整课题只留下修复前后不一样的图。指定一类时仍对照这一类的增减。
# 不调模型，不改 Node 22、Node 24 和 Node 26。

from __future__ import annotations

import json
import os
import re
from collections import Counter
from typing import Any

try:
    from config_loader import get_base_dir, get_node_config
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir, get_node_config

try:
    from node_22 import _load_jsonl, _write_jsonl
except ImportError:
    from Agentic_workflow.node_22 import _load_jsonl, _write_jsonl

BASE_DIR = get_base_dir()
PATTERNS_PATH = os.path.join(BASE_DIR, "node_26_patterns.json")
SAMPLES_PATH = os.path.join(BASE_DIR, "node_24_samples.jsonl")

NODE_FIELDS = ("id", "type", "sensitive", "kind", "name", "args")
TOPIC_ID = "topic"
EDGE_FIELDS = ("from", "to", "type")
EDGE_KEEP = {"next", "calls", "releases"}
FORBIDDEN = {
    "changed",
    "line",
    "start_line",
    "end_line",
    "function",
    "function_index",
    "arg_root",
    "resource",
    "lhs_root",
    "paths",
    "evidence",
    "resolved",
}


def _load_patterns() -> dict[str, Any]:
    if not os.path.isfile(PATTERNS_PATH):
        return {}
    with open(PATTERNS_PATH, encoding="utf-8") as handle:
        payload = json.load(handle)
    return payload if isinstance(payload, dict) else {}


def _primary_pattern(payload: dict[str, Any], pattern_id: str) -> dict[str, Any] | None:
    patterns = [item for item in (payload.get("patterns") or []) if isinstance(item, dict)]
    if pattern_id:
        return next((item for item in patterns if item.get("pattern_id") == pattern_id), None)
    primary_id = str(payload.get("primary_pattern_id") or "")
    if primary_id:
        found = next((item for item in patterns if item.get("pattern_id") == primary_id), None)
        if found:
            return found
    return next((item for item in patterns if item.get("primary")), None)


def _kept_args(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    found: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        found.append(text)
    found.sort()
    return found[:8]


def _skeleton(side: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    kept: list[dict[str, Any]] = []
    kept_ids: set[str] = set()
    for node in side.get("nodes") or []:
        if node.get("expanded_from"):
            continue
        node_type = str(node.get("type") or "")
        name = str(node.get("name") or "")
        if node_type in {"entry", "exit", "block"}:
            item = {
                "id": node.get("id") or "",
                "type": node_type,
                "sensitive": False,
                "kind": "",
                "name": "",
                "args": [],
            }
        elif node_type == "call" and node.get("sensitive"):
            item = {
                "id": node.get("id") or "",
                "type": "call",
                "sensitive": True,
                "kind": str(node.get("kind") or ""),
                "name": name,
                "args": _kept_args(node.get("args")),
            }
        else:
            continue
        if not item["id"] or item["id"] in kept_ids:
            continue
        kept.append(item)
        kept_ids.add(item["id"])
    edges = []
    for edge in side.get("edges") or []:
        edge_type = str(edge.get("type") or "")
        src = str(edge.get("from") or "")
        dst = str(edge.get("to") or "")
        if edge_type not in EDGE_KEEP or src not in kept_ids or dst not in kept_ids:
            continue
        edges.append({"from": src, "to": dst, "type": edge_type})
    return kept, edges


def _file_stem(pattern_id: str, output_id: str) -> tuple[str, str]:
    """文件名用 output_id。空则沿用这一类的 pattern_id。"""
    output_id = (output_id or "").strip()
    pattern_id = (pattern_id or "").strip()
    if output_id and not re.fullmatch(r"[A-Za-z0-9_]+", output_id):
        return "", "output_id 只能用字母、数字和下划线"
    stem = output_id or pattern_id
    if not stem:
        return "", "没有可用来命名的类"
    return stem, ""


def _count_names(nodes: list[dict[str, Any]], names: list[str]) -> int:
    wanted = set(names)
    return sum(1 for node in nodes if node.get("type") == "call" and node.get("name") in wanted)


def _forbidden_present(graphs: list[dict[str, Any]]) -> list[str]:
    found: set[str] = set()
    for graph in graphs:
        for node in graph.get("nodes") or []:
            found.update(set(node) & FORBIDDEN)
            if set(node) - set(NODE_FIELDS):
                found.add("extra_node_field")
        for edge in graph.get("edges") or []:
            found.update(set(edge) & FORBIDDEN)
            if set(edge) - set(EDGE_FIELDS):
                found.add("extra_edge_field")
    return sorted(found)


def _vocab(graphs: list[dict[str, Any]]) -> dict[str, list[str]]:
    types: set[str] = set()
    kinds: set[str] = set()
    names: set[str] = set()
    arg_tokens: set[str] = set()
    edge_types: set[str] = set()
    for graph in graphs:
        for node in graph["nodes"]:
            types.add(node["type"])
            kinds.add(node["kind"])
            names.add(node["name"])
            arg_tokens.update(str(token) for token in (node.get("args") or []) if str(token))
        for edge in graph["edges"]:
            edge_types.add(edge["type"])
    return {
        "type": sorted(types),
        "kind": sorted(kinds),
        "name": sorted(names),
        "args": sorted(arg_tokens),
        "edge_type": sorted(edge_types),
    }


def _graph_key(graph: dict[str, Any]) -> tuple[Any, ...]:
    """比调用名、短参数和边。不比行号，也不比点的编号。"""
    nodes = graph.get("nodes") or []
    labels = {
        node["id"]: (
            node.get("type") or "",
            bool(node.get("sensitive")),
            node.get("kind") or "",
            node.get("name") or "",
            tuple(node.get("args") or []),
        )
        for node in nodes
    }
    neighbors: dict[str, list[tuple[str, str, Any]]] = {node["id"]: [] for node in nodes}
    for edge in graph.get("edges") or []:
        src = str(edge.get("from") or "")
        dst = str(edge.get("to") or "")
        edge_type = str(edge.get("type") or "")
        neighbors.setdefault(src, []).append(("out", edge_type, dst))
        neighbors.setdefault(dst, []).append(("in", edge_type, src))
    for _ in range(2):
        labels = {
            node_id: (
                labels.get(node_id),
                tuple(sorted(
                    (place, edge_type, labels.get(other))
                    for place, edge_type, other in neighbors.get(node_id, [])
                )),
            )
            for node_id in labels
        }
    return tuple(sorted(labels.values()))


def _names(pattern: dict[str, Any], key: str) -> list[str]:
    return [str(name) for name in (pattern.get(key) or []) if str(name)]


# 节点 28 仍导入这个名字。敏感调用已经由规则决定，这里不再另加一份名单。
PRODUCE_APIS: frozenset[str] = frozenset()


def _topic_members(samples: dict[str, dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    group_ids = sorted(group_id for group_id in samples if group_id)
    if not group_ids:
        return None, f"没有样本: {SAMPLES_PATH}"
    return {
        "pattern_id": TOPIC_ID,
        "misuse_pattern_name": "TopicMisuse",
        "group_ids": group_ids,
        "increased": [],
        "decreased": [],
        "topic": True,
    }, ""


def _load_members(payload: dict[str, Any], pattern_id: str) -> tuple[dict[str, Any] | None, str]:
    """返回要画的那一类。只在填了 pattern_id 时使用。"""
    pattern = _primary_pattern(payload, pattern_id)
    if not pattern or str(pattern.get("pattern_id") or "") == "hold":
        return None, f"没有找到主类: {PATTERNS_PATH}"
    increased = _names(pattern, "increased_apis")
    decreased = _names(pattern, "decreased_apis")
    if not increased and not decreased:
        return None, "这一类没有变多或变少的调用"
    group_ids = [str(item) for item in (pattern.get("group_ids") or []) if str(item)]
    if not group_ids:
        return None, "这一类没有样本"
    return {
        "pattern_id": str(pattern.get("pattern_id") or pattern_id),
        "misuse_pattern_name": str(pattern.get("misuse_pattern_name") or ""),
        "group_ids": group_ids,
        "increased": increased,
        "decreased": decreased,
    }, ""


def _pair_matches(
    yes_nodes: list[dict[str, Any]],
    no_nodes: list[dict[str, Any]],
    increased: list[str],
    decreased: list[str],
) -> bool:
    if not increased and not decreased:
        return False
    for name in increased:
        if _count_names(yes_nodes, [name]) <= _count_names(no_nodes, [name]):
            return False
    for name in decreased:
        if _count_names(yes_nodes, [name]) >= _count_names(no_nodes, [name]):
            return False
    return True


def _output_paths(file_stem: str) -> tuple[str, str, str]:
    name = file_stem
    return (
        os.path.join(BASE_DIR, f"node_27_{name}_graphs.jsonl"),
        os.path.join(BASE_DIR, f"node_27_{name}_vocab.json"),
        os.path.join(BASE_DIR, f"node_27_{name}_report.jsonl"),
    )


def _write_json(path: str, payload: dict[str, Any]) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def run_node_27(**kwargs: Any) -> dict[str, Any]:
    node_cfg = get_node_config("node_27") or {}
    if kwargs.get("pattern_id") is not None:
        pattern_id = str(kwargs.get("pattern_id") or "").strip()
    else:
        pattern_id = str(node_cfg.get("pattern_id") or "").strip()
    if kwargs.get("output_id") is not None:
        output_id = str(kwargs.get("output_id") or "").strip()
    else:
        output_id = str(node_cfg.get("output_id") or "").strip()
    min_ratio = float(kwargs.get("baseline_min_ratio") or node_cfg.get("baseline_min_ratio") or 0.8)
    split_share = float(kwargs.get("split_repository_share") or node_cfg.get("split_repository_share") or 0.2)

    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 做成训练图")
    print(f"{'=' * 60}")
    if output_id and not re.fullmatch(r"[A-Za-z0-9_]+", output_id):
        message = "output_id 只能用字母、数字和下划线"
        print(f"❌ {message}")
        return {"success": False, "error": message, "input": 0}

    samples = {
        str(row.get("group_id") or ""): row
        for row in _load_jsonl(SAMPLES_PATH)
        if not row.get("summary")
    }
    topic_mode = pattern_id in {"", TOPIC_ID}
    if topic_mode:
        members, member_error = _topic_members(samples)
    else:
        members, member_error = _load_members(_load_patterns(), pattern_id)
    if members is None:
        print(f"❌ {member_error}")
        return {"success": False, "error": member_error, "input": 0}
    file_stem, stem_error = _file_stem(members["pattern_id"], output_id)
    if stem_error:
        print(f"❌ {stem_error}")
        return {"success": False, "error": stem_error, "input": 0}
    graphs_path, vocab_path, report_path = _output_paths(file_stem)

    group_ids = list(members["group_ids"])
    increased = members["increased"]
    decreased = members["decreased"]
    missing = [group_id for group_id in group_ids if group_id not in samples]
    if missing or not group_ids:
        message = f"有 {len(missing)} 对在样本里找不到"
        print(f"❌ {message}")
        return {
            "success": False,
            "error": message,
            "input": len(group_ids),
            "missing": len(missing),
        }

    built: list[dict[str, Any]] = []
    for group_id in group_ids:
        sample = samples[group_id]
        for side_name in ("yes", "no"):
            side = sample.get(side_name) or {}
            nodes, edges = _skeleton(side)
            label = str(side.get("label") or side_name)
            built.append({
                "graph_id": f"{group_id}:{side_name}",
                "group_id": group_id,
                "repository": sample.get("repository") or "",
                "sha": sample.get("sha") or "",
                "label": label,
                "nodes": nodes,
                "edges": edges,
            })

    by_pair: dict[str, dict[str, dict[str, Any]]] = {}
    for graph in built:
        by_pair.setdefault(graph["group_id"], {})[graph["graph_id"].rsplit(":", 1)[-1]] = graph
    source_count = len(group_ids)
    dropped_same = 0
    dropped_half = 0
    if topic_mode:
        graphs = []
        kept_ids: list[str] = []
        for group_id in group_ids:
            pair = by_pair.get(group_id) or {}
            if set(pair) != {"yes", "no"}:
                dropped_half += 1
                continue
            if _graph_key(pair["yes"]) == _graph_key(pair["no"]):
                dropped_same += 1
                continue
            kept_ids.append(group_id)
            graphs.extend((pair["yes"], pair["no"]))
        group_ids = kept_ids
        correct = len(group_ids)
        baseline_total = source_count
        baseline_rule = "修复前后的图不一样"
        baseline_line = f"留下 {correct}/{baseline_total} | 一样丢掉 {dropped_same} | 缺一边丢掉 {dropped_half}"
    else:
        graphs = built
        correct = 0
        for group_id in group_ids:
            pair = by_pair[group_id]
            correct += int(_pair_matches(pair["yes"]["nodes"], pair["no"]["nodes"], increased, decreased))
        baseline_total = len(group_ids)
        baseline_rule = "变多的调用修复后更多，变少的调用修复后更少"
        baseline_line = f"对照 {increased} 变多、{decreased} 变少：{correct}/{baseline_total}"

    forbidden = _forbidden_present(graphs)
    dangling = 0
    for graph in graphs:
        ids = {node["id"] for node in graph["nodes"]}
        dangling += sum(1 for edge in graph["edges"] if edge["from"] not in ids or edge["to"] not in ids)
    labels = Counter(graph["label"] for graph in graphs)
    names = sorted({
        node["name"]
        for graph in graphs
        for node in graph["nodes"]
        if node["type"] == "call" and node["name"]
    })
    if group_ids:
        repos = Counter(samples[group_id].get("repository") or "" for group_id in group_ids)
        top_repo, top_count = repos.most_common(1)[0]
        share = top_count / len(group_ids)
        split = "repository" if share >= split_share else "commit"
    else:
        top_repo, top_count, share, split = "", 0, 0.0, "commit"
    if topic_mode:
        ready = bool(group_ids) and not forbidden and dangling == 0 and labels.get("yes") == len(group_ids) and labels.get("no") == len(group_ids)
    else:
        ready = (
            not forbidden
            and dangling == 0
            and labels.get("yes") == len(group_ids)
            and labels.get("no") == len(group_ids)
            and correct >= min_ratio * baseline_total
            and bool(increased or decreased)
        )
    not_ready = "没有两边不一样的图" if topic_mode else "对照差得比较多，先不要交给训练"
    report = {
        "summary": True,
        "pattern_id": members["pattern_id"],
        "output_id": output_id,
        "misuse_pattern_name": members["misuse_pattern_name"],
        "pairs": len(group_ids),
        "graphs": len(graphs),
        "yes": labels.get("yes", 0),
        "no": labels.get("no", 0),
        "sensitive_names": names,
        "forbidden_fields_present": forbidden,
        "dangling_edges": dangling,
        "baseline_feature": increased,
        "baseline_decreased": decreased,
        "baseline_rule": baseline_rule,
        "baseline_correct": correct,
        "baseline_total": baseline_total,
        "dropped_same": dropped_same,
        "dropped_half": dropped_half,
        "split": split,
        "max_repository": top_repo,
        "max_repository_pairs": top_count,
        "max_repository_share": round(share, 4),
        "ready_for_training": ready,
    }
    vocab = _vocab(graphs)
    _write_jsonl(graphs_path, graphs)
    _write_json(vocab_path, vocab)
    _write_jsonl(report_path, [report])

    print(
        f"{'课题' if topic_mode else '主类'} {report['pattern_id']} | 对 {report['pairs']} | 图 {report['graphs']}"
        f" | yes {report['yes']} | no {report['no']}"
    )
    print(f"敏感调用名 {names}")
    print(
        f"{baseline_line}"
        f" | 划分 {split} | {top_repo} 占 {top_count}/{len(group_ids) or 0}"
    )
    if forbidden or dangling:
        print(f"❌ 特征里有不该出现的字段或悬空边：{forbidden} 悬空 {dangling}")
    if ready:
        print("可以交给下一步训练")
    else:
        print(not_ready)
    print(f"写出 {graphs_path}")
    print(f"写出 {vocab_path}")
    print(f"写出 {report_path}")
    return {
        "success": ready,
        "pattern_id": report["pattern_id"],
        "input": source_count,
        "pairs": len(group_ids),
        "graphs": len(graphs),
        "yes": report["yes"],
        "no": report["no"],
        "baseline_correct": correct,
        "baseline_total": baseline_total,
        "split": split,
        "ready_for_training": ready,
        "graphs_file": graphs_path,
        "vocab_file": vocab_path,
        "report_file": report_path,
        "error": "" if ready else not_ready,
    }
