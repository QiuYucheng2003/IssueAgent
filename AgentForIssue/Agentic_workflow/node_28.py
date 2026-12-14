# Node 28：用 Node 27 的训练图训练 2 层 GCN。
# pattern_id 为空就训练整课题的 topic 图。填了才训练那一类。
# 按仓库整仓分折。成功后追加一行历史。正类是仍有误用（no）。
# 不改 Node 27，不重新做特征。

from __future__ import annotations

import json
import os
import random
import re
import statistics
from collections import defaultdict
from datetime import datetime
from typing import Any

try:
    from config_loader import get_base_dir, get_node_config
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir, get_node_config

try:
    from node_22 import _load_jsonl, _write_jsonl
except ImportError:
    from Agentic_workflow.node_22 import _load_jsonl, _write_jsonl

try:
    from node_27 import EDGE_FIELDS, EDGE_KEEP, FORBIDDEN, NODE_FIELDS, _file_stem, _load_patterns, _primary_pattern
except ImportError:
    from Agentic_workflow.node_27 import (
        EDGE_FIELDS,
        EDGE_KEEP,
        FORBIDDEN,
        NODE_FIELDS,
        _file_stem,
        _load_patterns,
        _primary_pattern,
    )

BASE_DIR = get_base_dir()
RUNS_PATH = os.path.join(BASE_DIR, "node_28_runs.jsonl")
FEATURE_ORDER = ["type", "kind", "name", "sensitive", "args"]
READOUT = "sum"
ADJACENCY = "undirected next+calls+releases, self-loop, symmetric normalization"


def _chosen_pattern(pattern_id: str) -> tuple[dict[str, Any] | None, str]:
    if pattern_id in {"", "topic"}:
        return {"pattern_id": "topic"}, ""
    pattern = _primary_pattern(_load_patterns(), pattern_id)
    if not pattern or str(pattern.get("pattern_id") or "") == "hold":
        return None, "没有找到要训练的类"
    return pattern, ""


def _model_name(file_stem: str) -> str:
    return f"node_28_mode1_{file_stem}.pt"


def _class_paths(file_stem: str) -> tuple[str, str, str, str, str]:
    model_name = _model_name(file_stem)
    return (
        os.path.join(BASE_DIR, f"node_27_{file_stem}_graphs.jsonl"),
        os.path.join(BASE_DIR, f"node_27_{file_stem}_vocab.json"),
        os.path.join(BASE_DIR, f"node_27_{file_stem}_report.jsonl"),
        os.path.join(BASE_DIR, f"node_28_{file_stem}_report.jsonl"),
        os.path.join(BASE_DIR, model_name),
    )


def _load_json(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    return payload if isinstance(payload, dict) else {}


def _report_row(path: str) -> dict[str, Any]:
    for row in _load_jsonl(path):
        if row.get("summary"):
            return row
    return {}


def _pairs(graphs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for graph in graphs:
        bucket = grouped.setdefault(
            graph["group_id"],
            {"repository": graph.get("repository") or "", "graphs": {}},
        )
        side = "no" if graph.get("label") == "no" else "yes"
        bucket["graphs"][side] = graph
        if graph.get("repository"):
            bucket["repository"] = graph["repository"]
    return grouped


def _repo_items(pairs: dict[str, dict[str, Any]]) -> list[tuple[str, list[str]]]:
    by_repo: dict[str, list[str]] = defaultdict(list)
    for group_id, pair in pairs.items():
        by_repo[pair["repository"]].append(group_id)
    items = []
    for name, group_ids in by_repo.items():
        items.append((name, sorted(group_ids)))
    items.sort(key=lambda item: (-len(item[1]), item[0]))
    return items


def _holdout_repos(items: list[tuple[str, list[str]]], test_ratio: float) -> list[tuple[str, list[str]]]:
    total = sum(len(group_ids) for _, group_ids in items)
    if total < 2 or len(items) < 2:
        return []
    target = min(total - 1, max(1, round(test_ratio * total)))
    ordered = sorted(items, key=lambda item: (len(item[1]), item[0]))
    chosen: list[tuple[str, list[str]]] = []
    taken = 0
    for name, group_ids in ordered:
        if taken + len(group_ids) >= total:
            continue
        if chosen and taken + len(group_ids) > target:
            continue
        chosen.append((name, group_ids))
        taken += len(group_ids)
        if taken >= target:
            break
    if not chosen:
        chosen = [ordered[0]]
    return chosen


def _assign_folds(items: list[tuple[str, list[str]]], folds: int) -> list[list[tuple[str, list[str]]]]:
    buckets: list[list[tuple[str, list[str]]]] = [[] for _ in range(folds)]
    loads = [0 for _ in range(folds)]
    for name, group_ids in items:
        index = min(range(folds), key=lambda slot: (loads[slot], slot))
        buckets[index].append((name, group_ids))
        loads[index] += len(group_ids)
    return buckets


def _validation_repos(
    train_repos: list[tuple[str, list[str]]],
    val_ratio: float,
) -> list[tuple[str, list[str]]]:
    if val_ratio <= 0 or len(train_repos) < 2:
        return []
    train_pairs = sum(len(group_ids) for _, group_ids in train_repos)
    target = max(1, round(val_ratio * train_pairs))
    ordered = sorted(train_repos, key=lambda item: (len(item[1]), item[0]))
    chosen: list[tuple[str, list[str]]] = []
    taken = 0
    for name, group_ids in ordered:
        if chosen and taken + len(group_ids) > target:
            continue
        chosen.append((name, group_ids))
        taken += len(group_ids)
        if taken >= target:
            break
    if not chosen:
        chosen = [ordered[0]]
    if len(chosen) >= len(train_repos):
        largest = max(chosen, key=lambda item: (len(item[1]), item[0]))
        chosen = [item for item in chosen if item[0] != largest[0]]
    return chosen


def _graphs_from(pairs: dict[str, dict[str, Any]], repos: list[tuple[str, list[str]]]) -> list[dict[str, Any]]:
    graphs = []
    for _, group_ids in repos:
        for group_id in group_ids:
            pair = pairs[group_id]["graphs"]
            for side in ("yes", "no"):
                if side in pair:
                    graphs.append(pair[side])
    return graphs


def _truth(graph: dict[str, Any]) -> int:
    return 1 if graph.get("label") == "no" else 0


def _confusion(pairs: list[tuple[int, int]]) -> dict[str, int]:
    counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    for pred, truth in pairs:
        if pred == 1 and truth == 1:
            counts["tp"] += 1
        elif pred == 1 and truth == 0:
            counts["fp"] += 1
        elif pred == 0 and truth == 1:
            counts["fn"] += 1
        else:
            counts["tn"] += 1
    return counts


def _rates(counts: dict[str, int]) -> dict[str, float | None]:
    tp = counts["tp"]
    fp = counts["fp"]
    fn = counts["fn"]
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    denom = (2 * tp) + fp + fn
    f1 = (2 * tp / denom) if denom else None
    return {
        "precision": None if precision is None else round(precision, 4),
        "recall": None if recall is None else round(recall, 4),
        "f1": None if f1 is None else round(f1, 4),
    }


def _metric_line(counts: dict[str, int], rates: dict[str, float | None]) -> str:
    def show(value: float | None) -> str:
        return "-" if value is None else f"{value:.4f}"

    return (
        f"TP {counts['tp']} FP {counts['fp']} FN {counts['fn']} TN {counts['tn']}"
        f" | P {show(rates['precision'])} R {show(rates['recall'])} F1 {show(rates['f1'])}"
    )


def _graph_method(pattern_id: str = "") -> dict[str, Any]:
    # 这一份决定 graph_id。点数、边数和属性出现次数不放进来。
    # 点怎么留，要和 Node 27 的 _skeleton 一致。
    del pattern_id
    return {
        "built_by": "node_27",
        "source": "node_24",
        "yes": "fixed",
        "no": "still_misuse",
        "node_keep": ["entry", "exit", "block", "sensitive call"],
        "node_drop": ["expanded_from", "ordinary call"],
        "non_call_sensitive": False,
        "non_call_kind": "",
        "non_call_name": "",
        "edge_keep": sorted(EDGE_KEEP),
        "edge_direction_in_file": "directed",
        "node_fields": list(NODE_FIELDS),
        "edge_fields": list(EDGE_FIELDS),
        "dropped_fields": sorted(FORBIDDEN),
        "node_type_domain": ["block", "call", "entry", "exit"],
        "edge_type_domain": sorted(EDGE_KEEP),
        "feature_order": list(FEATURE_ORDER),
        "feature_encoding": "one-hot type, kind, name, sensitive bit, multi-hot args",
        "adjacency": ADJACENCY,
        "readout": READOUT,
    }


def _graph_how(method: dict[str, Any]) -> str:
    edges = "、".join(str(name) for name in method["edge_keep"])
    kept = "点只留 entry、exit、block 和敏感调用，丢掉普通调用和 expanded_from。"
    release_note = ""
    if "releases" in method["edge_keep"]:
        release_note = "releases 表示同一个函数里，同一个普通变量先被创建、后被释放。变量名不写入点。"
    return (
        "Node 27 从 Node 24 抽出。一对拆成 yes / no。"
        "yes 是修复后，no 是修复前、仍有误用。"
        f"{kept}"
        f"边只留 {edges}，文件里是有向边。"
        f"{release_note}"
        "点的 type、kind、name 做 one-hot，再加一位 sensitive，短参数做 multi-hot。"
        "送进模型时，边改成无向，加自环，再做对称归一化，最后把点向量相加。"
    )


def _spread(sizes: list[int]) -> dict[str, float | int]:
    if not sizes:
        return {"sum": 0, "min": 0, "median": 0, "mean": 0, "max": 0}
    return {
        "sum": int(sum(sizes)),
        "min": int(min(sizes)),
        "median": round(float(statistics.median(sizes)), 4),
        "mean": round(sum(sizes) / len(sizes), 4),
        "max": int(max(sizes)),
    }


def _tally(values: list[str]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for value in values:
        counts[value] += 1
    return dict(sorted(counts.items()))


def _graph_record(graphs: list[dict[str, Any]], method: dict[str, Any]) -> dict[str, Any]:
    node_sizes: list[int] = []
    edge_sizes: list[int] = []
    types: list[str] = []
    sensitive: list[str] = []
    kinds: list[str] = []
    names: list[str] = []
    arg_tokens: list[str] = []
    edge_types: list[str] = []
    for graph in graphs:
        nodes = graph.get("nodes") or []
        edges = graph.get("edges") or []
        node_sizes.append(len(nodes))
        edge_sizes.append(len(edges))
        for node in nodes:
            types.append(str(node.get("type") or ""))
            sensitive.append("true" if node.get("sensitive") else "false")
            kinds.append(str(node.get("kind") or ""))
            names.append(str(node.get("name") or ""))
            arg_tokens.extend(str(token) for token in (node.get("args") or []) if str(token))
        for edge in edges:
            edge_types.append(str(edge.get("type") or ""))
    return {
        "method": method,
        "how": _graph_how(method),
        "graphs": len(graphs),
        "nodes": _spread(node_sizes),
        "edges": _spread(edge_sizes),
        "attributes": {
            "node.id": {"meaning": "点的编号", "domain": "同一张图内唯一"},
            "node.type": {
                "meaning": "节点种类",
                "domain": list(method["node_type_domain"]),
                "values": _tally(types),
            },
            "node.sensitive": {
                "meaning": "是不是敏感调用。调用点为 true，其余为 false",
                "domain": ["false", "true"],
                "values": _tally(sensitive),
            },
            "node.kind": {
                "meaning": "敏感调用是创建还是释放。非调用点为空",
                "domain": "非调用点为空，调用点沿用原图里的 kind",
                "values": _tally(kinds),
            },
            "node.name": {
                "meaning": "敏感函数名。非调用点为空",
                "domain": "非调用点为空，调用点沿用原图里的函数名",
                "values": _tally(names),
            },
            "node.args": {
                "meaning": "调用上的短关键字参数。一个点可以有多个",
                "domain": "训练词表里的短参数，没见过的过滤时忽略",
                "values": _tally(arg_tokens),
            },
            "edge.from": {"meaning": "起点的点编号", "domain": "本图节点的 id"},
            "edge.to": {"meaning": "终点的点编号", "domain": "本图节点的 id"},
            "edge.type": {
                "meaning": "边的关系",
                "domain": list(method["edge_type_domain"]),
                "values": _tally(edge_types),
            },
        },
    }


def _method_key(method: dict[str, Any]) -> str:
    return json.dumps(method, ensure_ascii=False, sort_keys=True)


def _assign_graph_id(runs: list[dict[str, Any]], method: dict[str, Any]) -> str:
    key = _method_key(method)
    for row in runs:
        previous = (row.get("graph") or {}).get("method")
        if isinstance(previous, dict) and _method_key(previous) == key and row.get("graph_id"):
            return str(row["graph_id"])
    numbers = []
    for row in runs:
        gid = str(row.get("graph_id") or "")
        if gid.startswith("g") and gid[1:].isdigit():
            numbers.append(int(gid[1:]))
    return f"g{(max(numbers) if numbers else 0) + 1}"


def _next_run_id(runs: list[dict[str, Any]]) -> int:
    numbers = [int(row["run_id"]) for row in runs if isinstance(row.get("run_id"), int)]
    return (max(numbers) if numbers else 0) + 1


def _append_jsonl(path: str, row: dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _record_run(
    pattern_id: str,
    graphs: list[dict[str, Any]],
    summary: dict[str, Any],
    output_id: str = "",
) -> dict[str, Any] | None:
    method = _graph_method(pattern_id)
    runs = _load_jsonl(RUNS_PATH)
    row = {
        "run_id": _next_run_id(runs),
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "pattern_id": pattern_id,
        "output_id": output_id.strip(),
        "graph_id": _assign_graph_id(runs, method),
        "graph": _graph_record(graphs, method),
        "summary": summary,
    }
    _append_jsonl(RUNS_PATH, row)
    return {"runs_file": RUNS_PATH, "graph_id": row["graph_id"], "run_id": row["run_id"]}


def run_node_28(**kwargs: Any) -> dict[str, Any]:
    try:
        import torch
        from torch import nn
    except ImportError:
        message = "没有安装 PyTorch，先安装 CPU 版再训"
        print(f"❌ {message}")
        return {"success": False, "error": message}

    node_cfg = get_node_config("node_28") or {}
    if kwargs.get("pattern_id") is not None:
        requested = str(kwargs.get("pattern_id") or "").strip()
    else:
        requested = str(node_cfg.get("pattern_id") or "").strip()
    if kwargs.get("output_id") is not None:
        output_id = str(kwargs.get("output_id") or "").strip()
    else:
        output_id = str(node_cfg.get("output_id") or "").strip()
    if output_id and not re.fullmatch(r"[A-Za-z0-9_]+", output_id):
        message = "output_id 只能用字母、数字和下划线"
        print(f"❌ {message}")
        return {"success": False, "error": message}
    chosen, choose_error = _chosen_pattern(requested)
    if chosen is None:
        print(f"❌ {choose_error}")
        return {"success": False, "error": choose_error}
    pattern_id = str(chosen.get("pattern_id") or "")
    file_stem, stem_error = _file_stem(pattern_id, output_id)
    if stem_error:
        print(f"❌ {stem_error}")
        return {"success": False, "error": stem_error}
    graphs_path, vocab_path, report_in_path, report_path, model_path = _class_paths(file_stem)
    folds_wanted = int(kwargs.get("folds") or node_cfg.get("folds") or 5)
    if kwargs.get("val_ratio") is not None:
        val_ratio = float(kwargs.get("val_ratio") or 0)
    else:
        val_ratio = float(node_cfg.get("val_ratio") or 0.2)
    if kwargs.get("test_ratio") is not None:
        test_ratio = float(kwargs.get("test_ratio") or 0)
    else:
        test_ratio = float(node_cfg.get("test_ratio") or 0)
    hidden = int(kwargs.get("hidden") or node_cfg.get("hidden") or 32)
    if kwargs.get("dropout") is not None:
        dropout = float(kwargs.get("dropout"))
    else:
        dropout = float(node_cfg.get("dropout") if node_cfg.get("dropout") is not None else 0.2)
    lr = float(kwargs.get("lr") or node_cfg.get("lr") or 0.001)
    batch_size = int(kwargs.get("batch_size") or node_cfg.get("batch_size") or 16)
    max_epochs = int(kwargs.get("max_epochs") or node_cfg.get("max_epochs") or 100)
    patience = int(kwargs.get("patience") or node_cfg.get("patience") or 10)
    seed = int(kwargs.get("seed") or node_cfg.get("seed") or 0)

    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 训练 GCN")
    print(f"{'=' * 60}")

    source = _report_row(report_in_path)
    if str(source.get("pattern_id") or "") != pattern_id:
        message = f"Node 27 报告不是 {pattern_id}: {report_in_path}"
        print(f"❌ {message}")
        return {"success": False, "error": message}
    if str(source.get("output_id") or "") != output_id.strip():
        message = f"Node 27 的 output_id 不是 {output_id.strip() or '空'}: {report_in_path}"
        print(f"❌ {message}")
        return {"success": False, "error": message}
    if not source.get("ready_for_training"):
        message = "Node 27 还不能交给训练"
        print(f"❌ {message}")
        return {"success": False, "error": message}

    vocab = _load_json(vocab_path)
    graphs = [row for row in _load_jsonl(graphs_path) if not row.get("summary")]
    pairs = _pairs(graphs)
    if any(set(pair["graphs"]) != {"yes", "no"} for pair in pairs.values()):
        message = "有的对不是 yes / no 两张图"
        print(f"❌ {message}")
        return {"success": False, "error": message}
    repos = _repo_items(pairs)
    if test_ratio > 0:
        held = _holdout_repos(repos, test_ratio)
        if not held or len(held) >= len(repos):
            message = "按这个比例留不出测试仓库"
            print(f"❌ {message}")
            return {"success": False, "error": message}
        folds = [held]
        fold_count = 1
        print(
            f"仓库 {len(repos)} | 一次留出 | 对 {len(pairs)} | 图 {len(graphs)}"
            f" | 测试 {sum(len(group_ids) for _, group_ids in held)} 对"
        )
    else:
        fold_count = min(folds_wanted, len(repos))
        if fold_count < 2:
            message = "仓库少于 2 个，没法按仓库留出测试"
            print(f"❌ {message}")
            return {"success": False, "error": message}
        folds = _assign_folds(repos, fold_count)
        print(f"仓库 {len(repos)} | 折 {fold_count} | 对 {len(pairs)} | 图 {len(graphs)}")
    for index, bucket in enumerate(folds, start=1):
        print(f"  第 {index} 折测试 {sum(len(group_ids) for _, group_ids in bucket)} 对")

    type_index = {name: i for i, name in enumerate(vocab.get("type") or [])}
    kind_index = {name: i for i, name in enumerate(vocab.get("kind") or [])}
    name_index = {name: i for i, name in enumerate(vocab.get("name") or [])}
    arg_index = {name: i for i, name in enumerate(vocab.get("args") or [])}
    in_dim = len(type_index) + len(kind_index) + len(name_index) + 1 + len(arg_index)

    def encode(graph: dict[str, Any]) -> tuple[Any, Any]:
        nodes = graph.get("nodes") or []
        ids = {node["id"]: i for i, node in enumerate(nodes)}
        rows = []
        for node in nodes:
            vector = [0.0] * in_dim
            cursor = 0
            for table, key in ((type_index, "type"), (kind_index, "kind"), (name_index, "name")):
                index = table.get(node.get(key) or "")
                if index is not None:
                    vector[cursor + index] = 1.0
                cursor += len(table)
            vector[cursor] = 1.0 if node.get("sensitive") else 0.0
            cursor += 1
            for token in node.get("args") or []:
                index = arg_index.get(str(token))
                if index is not None:
                    vector[cursor + index] = 1.0
            rows.append(vector)
        features = torch.tensor(rows, dtype=torch.float32)
        size = len(nodes)
        adj = torch.eye(size, dtype=torch.float32)
        for edge in graph.get("edges") or []:
            src = ids.get(edge.get("from"))
            dst = ids.get(edge.get("to"))
            if src is None or dst is None:
                continue
            adj[src, dst] = 1.0
            adj[dst, src] = 1.0
        degree = adj.sum(dim=1)
        inv = degree.pow(-0.5)
        inv = torch.where(torch.isfinite(inv), inv, torch.zeros_like(inv))
        adj = inv.unsqueeze(1) * adj * inv.unsqueeze(0)
        return features, adj

    class GCN(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.layer1 = nn.Linear(in_dim, hidden)
            self.layer2 = nn.Linear(hidden, hidden)
            self.out = nn.Linear(hidden, 2)
            self.drop = nn.Dropout(dropout)

        def forward(self, features: Any, adj: Any) -> Any:
            hidden_state = torch.relu(adj @ self.layer1(features))
            hidden_state = self.drop(hidden_state)
            hidden_state = torch.relu(adj @ self.layer2(hidden_state))
            hidden_state = self.drop(hidden_state)
            return self.out(hidden_state.sum(dim=0))

    def prepare(seed_value: int) -> GCN:
        random.seed(seed_value)
        torch.manual_seed(seed_value)
        return GCN()

    def predict(model: GCN, graph: dict[str, Any]) -> tuple[int, float]:
        features, adj = encode(graph)
        logits = model(features, adj)
        probs = torch.softmax(logits, dim=0)
        return int(torch.argmax(logits).item()), float(probs[1].item())

    def accuracy(model: GCN, rows: list[dict[str, Any]]) -> tuple[int, int]:
        correct = 0
        for graph in rows:
            pred, _ = predict(model, graph)
            correct += int(pred == _truth(graph))
        return correct, len(rows)

    def train_epoch(model: GCN, rows: list[dict[str, Any]], opt: Any) -> None:
        model.train()
        order = list(rows)
        random.shuffle(order)
        opt.zero_grad()
        pending = 0
        for index, graph in enumerate(order, start=1):
            features, adj = encode(graph)
            logits = model(features, adj)
            target = torch.tensor([_truth(graph)], dtype=torch.long)
            loss = nn.functional.cross_entropy(logits.unsqueeze(0), target)
            (loss / batch_size).backward()
            pending += 1
            if pending == batch_size or index == len(order):
                opt.step()
                opt.zero_grad()
                pending = 0

    def fit(train_rows: list[dict[str, Any]], val_rows: list[dict[str, Any]], seed_value: int) -> tuple[GCN, int, int, int]:
        model = prepare(seed_value)
        opt = torch.optim.Adam(model.parameters(), lr=lr)
        best_correct = -1
        best_epoch = 0
        best_state = None
        wait = 0
        for epoch in range(1, max_epochs + 1):
            train_epoch(model, train_rows, opt)
            model.eval()
            with torch.no_grad():
                if val_rows:
                    correct, _ = accuracy(model, val_rows)
                else:
                    correct, _ = accuracy(model, train_rows)
            if correct > best_correct:
                best_correct = correct
                best_epoch = epoch
                best_state = {key: value.detach().cpu().clone() for key, value in model.state_dict().items()}
                wait = 0
            else:
                wait += 1
                if val_rows and wait >= patience:
                    break
        if best_state is not None:
            model.load_state_dict(best_state)
        return model, best_epoch, best_correct, len(val_rows) if val_rows else len(train_rows)

    def fit_fixed(rows: list[dict[str, Any]], epochs: int, seed_value: int) -> GCN:
        model = prepare(seed_value)
        opt = torch.optim.Adam(model.parameters(), lr=lr)
        for _ in range(max(1, epochs)):
            train_epoch(model, rows, opt)
        model.eval()
        return model

    fold_rows = []
    best_epochs = []
    for index, test_repos in enumerate(folds, start=1):
        test_names = {name for name, _ in test_repos}
        train_pool = [item for item in repos if item[0] not in test_names]
        val_repos = _validation_repos(train_pool, val_ratio)
        val_names = {name for name, _ in val_repos}
        train_repos = [item for item in train_pool if item[0] not in val_names]
        train_rows = _graphs_from(pairs, train_repos)
        val_rows = _graphs_from(pairs, val_repos)
        test_rows = _graphs_from(pairs, test_repos)
        model, best_epoch, _, _ = fit(train_rows, val_rows, seed)
        best_epochs.append(best_epoch)
        model.eval()
        with torch.no_grad():
            train_correct, train_total = accuracy(model, train_rows)
            scored: dict[str, tuple[int, float, int]] = {}
            for graph in test_rows:
                pred, score = predict(model, graph)
                scored[graph["graph_id"]] = (pred, score, _truth(graph))
            test_correct = sum(int(pred == truth) for pred, _, truth in scored.values())
            test_total = len(scored)
            model_counts = _confusion([(pred, truth) for pred, _, truth in scored.values()])
            model_rates = _rates(model_counts)
            pair_higher = 0
            test_pair_ids = [group_id for _, group_ids in test_repos for group_id in group_ids]
            for group_id in test_pair_ids:
                pair = pairs[group_id]["graphs"]
                score_yes = scored[pair["yes"]["graph_id"]][1]
                score_no = scored[pair["no"]["graph_id"]][1]
                pair_higher += int(score_no > score_yes)
        fold_rows.append({
            "fold": index,
            "test_repositories": [name for name, _ in test_repos],
            "test_pairs": len(test_pair_ids),
            "train_pairs": len(train_rows) // 2,
            "val_pairs": len(val_rows) // 2,
            "best_epoch": best_epoch,
            "train_correct": train_correct,
            "train_total": train_total,
            "test_correct": test_correct,
            "test_total": test_total,
            "pair_no_higher": pair_higher,
            "pair_total": len(test_pair_ids),
            "positive_label": "no",
            "tp": model_counts["tp"],
            "fp": model_counts["fp"],
            "fn": model_counts["fn"],
            "tn": model_counts["tn"],
            "precision": model_rates["precision"],
            "recall": model_rates["recall"],
            "f1": model_rates["f1"],
        })
        print(
            f"  第 {index} 折  测试 {test_correct}/{test_total}"
            f"  训练 {train_correct}/{train_total}"
        )
        print(f"           {_metric_line(model_counts, model_rates)}")

    def mean_of(key_correct: str, key_total: str) -> float | None:
        correct = sum(row[key_correct] for row in fold_rows)
        total = sum(row[key_total] for row in fold_rows)
        if not total:
            return None
        return round(correct / total, 4)

    model_counts = {key: sum(row[key] for row in fold_rows) for key in ("tp", "fp", "fn", "tn")}
    model_rates = _rates(model_counts)
    checkpoint_epochs = max(1, round(statistics.median(best_epochs)))
    full_model = fit_fixed(graphs, checkpoint_epochs, seed)
    torch.save(
        {
            "state_dict": full_model.state_dict(),
            "in_dim": in_dim,
            "hidden": hidden,
            "dropout": dropout,
            "epochs": checkpoint_epochs,
            "vocab": vocab,
            "label": {"yes": 0, "no": 1},
            "feature_order": list(FEATURE_ORDER),
            "readout": READOUT,
            "adjacency": ADJACENCY,
            "pattern_id": pattern_id,
            "note": "全量拟合，不是测试成绩",
        },
        model_path,
    )
    summary = {
        "summary": True,
        "pattern_id": pattern_id,
        "test_ratio": test_ratio,
        "folds": fold_count,
        "seed": seed,
        "test_correct": sum(row["test_correct"] for row in fold_rows),
        "test_total": sum(row["test_total"] for row in fold_rows),
        "mean_test_accuracy": mean_of("test_correct", "test_total"),
        "pair_no_higher": sum(row["pair_no_higher"] for row in fold_rows),
        "pair_total": sum(row["pair_total"] for row in fold_rows),
        "positive_label": "no",
        "positive_meaning": "仍有误用",
        "tp": model_counts["tp"],
        "fp": model_counts["fp"],
        "fn": model_counts["fn"],
        "tn": model_counts["tn"],
        "precision": model_rates["precision"],
        "recall": model_rates["recall"],
        "f1": model_rates["f1"],
        "checkpoint_epochs": checkpoint_epochs,
        "checkpoint_is_test_score": False,
        "hidden": hidden,
        "dropout": dropout,
        "lr": lr,
        "batch_size": batch_size,
        "max_epochs": max_epochs,
        "patience": patience,
        "output_id": output_id.strip(),
    }
    _write_jsonl(report_path, fold_rows + [summary])
    recorded = _record_run(pattern_id, graphs, summary, output_id)
    print(
        f"测试 {summary['test_correct']}/{summary['test_total']}"
        f" | 改前分数更高 {summary['pair_no_higher']}/{summary['pair_total']}"
    )
    print("正类是仍有误用（no），下面是各折测试图合在一起")
    print(_metric_line(model_counts, model_rates))
    print("全量权重不是测试成绩")
    print(f"写出 {report_path}")
    print(f"写出 {model_path}")
    if recorded:
        print(f"历史 {recorded['graph_id']} | 第 {recorded['run_id']} 次")
        print(f"写出 {recorded['runs_file']}")
    return {
        "success": True,
        "folds": fold_count,
        "test_correct": summary["test_correct"],
        "test_total": summary["test_total"],
        "mean_test_accuracy": summary["mean_test_accuracy"],
        "pair_no_higher": summary["pair_no_higher"],
        "pair_total": summary["pair_total"],
        "positive_label": "no",
        "tp": summary["tp"],
        "fp": summary["fp"],
        "fn": summary["fn"],
        "tn": summary["tn"],
        "precision": summary["precision"],
        "recall": summary["recall"],
        "f1": summary["f1"],
        "dropout": dropout,
        "report_file": report_path,
        "model_file": model_path,
        "runs_file": recorded["runs_file"] if recorded else "",
        "graph_id": recorded["graph_id"] if recorded else "",
        "run_id": recorded["run_id"] if recorded else 0,
        "error": "",
    }
