# Node 29：给 Node 11 的函数切片打分。
# 敏感调用用 node_6_rules.json。一个课题只用一份权重。
# 规则是状态图时，打分用和训练同一套关卡、写入、读取。
# 一个 hint 一张图，只画这个函数自己的正文。调用点带上短参数。
# 没有课题权重就停，不用别的类顶上。不删候选，不改 Node 9 / Node 11。

from __future__ import annotations

import glob
import json
import os
from collections import Counter
from typing import Any

try:
    from config_loader import get_base_dir, get_node_config
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir, get_node_config

try:
    from node_22 import (
        _lhs_before,
        _load_catalog,
        _load_jsonl,
        _write_jsonl,
        load_state_names,
        RULES_PATH,
    )
except ImportError:
    from Agentic_workflow.node_22 import (
        _lhs_before,
        _load_catalog,
        _load_jsonl,
        _write_jsonl,
        load_state_names,
        RULES_PATH,
    )

try:
    from node_23 import (
        _add_release_edges,
        _assign_calls,
        _build_cfg,
        _resource,
        _short_args,
        build_state_view,
    )
except ImportError:
    from Agentic_workflow.node_23 import (
        _add_release_edges,
        _assign_calls,
        _build_cfg,
        _resource,
        _short_args,
        build_state_view,
    )

BASE_DIR = get_base_dir()
SCOPE_PATH = os.path.join(BASE_DIR, "node_7_search_scope.json")
SCORES_PATH = os.path.join(BASE_DIR, "node_29_scores.jsonl")
REPORT_PATH = os.path.join(BASE_DIR, "node_29_report.jsonl")
_SKIP_DEFAULT = ["env", "jenv", "jEnv"]


def _extract_prefix(stem: str) -> str:
    if stem == "node_7":
        return "node_11"
    if stem.startswith("node_7_"):
        return "node_11_" + stem[len("node_7_") :]
    return "node_11_" + stem


def _extract_files() -> list[str]:
    stem = "node_7"
    if os.path.isfile(SCOPE_PATH):
        try:
            payload = json.load(open(SCOPE_PATH, encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        stem = str((payload or {}).get("candidates_stem") or stem).strip() or stem
    prefix = _extract_prefix(stem)
    return sorted(glob.glob(os.path.join(BASE_DIR, f"{prefix}_mode*_extract.jsonl")))


def _skip_names() -> set[str]:
    raw = (get_node_config("node_22") or {}).get("skip_names")
    if not isinstance(raw, list) or not raw:
        raw = _SKIP_DEFAULT
    return {str(item).strip() for item in raw if str(item).strip()}


def _topic_model_file() -> str:
    cfg = get_node_config("node_28") or {}
    output_id = str(cfg.get("output_id") or "").strip()
    requested = str(cfg.get("pattern_id") or "").strip()
    stem = output_id or requested or "topic"
    return f"node_28_mode1_{stem}.pt"


def _skeleton(
    text: str,
    catalog: Any,
    skip: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    cfg = _build_cfg(text)
    _assign_calls(cfg)
    prepared = str(cfg.get("prepared") or "")
    nodes: list[dict[str, Any]] = [
        {"id": "f0_entry", "type": "entry", "sensitive": False, "kind": "", "name": "", "args": []},
        {"id": "f0_exit", "type": "exit", "sensitive": False, "kind": "", "name": "", "args": []},
    ]
    kept = {"f0_entry", "f0_exit"}
    seen: set[int] = set()
    for block in cfg.get("blocks") or []:
        bid = f"f0_{block['id']}"
        if bid in kept:
            continue
        nodes.append({"id": bid, "type": "block", "sensitive": False, "kind": "", "name": "", "args": []})
        kept.add(bid)
        for site in block.get("calls") or []:
            start = int(site.get("start") or 0)
            if start in seen:
                continue
            seen.add(start)
            name = str(site.get("name") or "")
            kind = catalog.kind(str(site.get("recv") or ""), name)
            if not kind:
                continue
            cid = f"f0_c{len(seen)}"
            resource = ""
            if kind == "create":
                lhs = _lhs_before(prepared, start)
                if lhs and not lhs[2] and lhs[1] not in skip:
                    resource = lhs[1]
            elif kind == "release":
                ref = _resource(prepared, site, skip)
                if ref and ref[1] not in skip:
                    resource = ref[1]
            node = {
                "id": cid,
                "type": "call",
                "sensitive": True,
                "kind": kind,
                "name": name,
                "args": _short_args(site.get("args")),
                "function": "",
                "line": prepared.count("\n", 0, start) + 1,
                "_from": bid,
            }
            if resource:
                node["resource"] = resource
            nodes.append(node)
            kept.add(cid)
    edges = []
    for node in nodes:
        src = node.pop("_from", "")
        if src:
            edges.append({"from": src, "to": node["id"], "type": "calls"})
    _add_release_edges(nodes, edges)
    for node in nodes:
        node.pop("resource", None)
        node.pop("function", None)
        node.pop("line", None)
    idmap = {block["id"]: f"f0_{block['id']}" for block in cfg.get("blocks") or []}
    idmap["entry"] = "f0_entry"
    idmap["exit"] = "f0_exit"
    seen_edge: set[tuple[str, str]] = set()
    for src, dst in cfg.get("nexts") or []:
        a = idmap.get(src)
        b = idmap.get(dst)
        if not a or not b or a not in kept or b not in kept or (a, b) in seen_edge:
            continue
        seen_edge.add((a, b))
        edges.append({"from": a, "to": b, "type": "next"})
    return nodes, edges, bool(cfg.get("fallback"))


def _load_model(path: str) -> tuple[Any, dict[str, Any]]:
    import torch
    from torch import nn

    blob = torch.load(path, map_location="cpu", weights_only=False)
    vocab = blob.get("vocab") or {}
    type_index = {name: i for i, name in enumerate(vocab.get("type") or [])}
    kind_index = {name: i for i, name in enumerate(vocab.get("kind") or [])}
    name_index = {name: i for i, name in enumerate(vocab.get("name") or [])}
    arg_index = {name: i for i, name in enumerate(vocab.get("args") or [])}
    base_dim = len(type_index) + len(kind_index) + len(name_index) + 1
    in_dim = int(blob.get("in_dim") or (base_dim + len(arg_index)))
    arg_width = max(0, in_dim - base_dim)
    hidden = int(blob.get("hidden") or 32)
    dropout = float(blob.get("dropout") or 0.2)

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

    model = GCN()
    model.load_state_dict(blob["state_dict"])
    model.eval()

    def score(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> tuple[float, str]:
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
            if arg_width:
                for token in node.get("args") or []:
                    index = arg_index.get(str(token))
                    if index is not None and index < arg_width:
                        vector[cursor + index] = 1.0
            rows.append(vector)
        features = torch.tensor(rows, dtype=torch.float32)
        size = len(nodes)
        adj = torch.eye(size, dtype=torch.float32)
        ids = {node["id"]: i for i, node in enumerate(nodes)}
        for edge in edges:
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
        with torch.no_grad():
            logits = model(features, adj)
            probs = torch.softmax(logits, dim=0)
        misuse = float(probs[1].item())
        predicted = "no" if int(torch.argmax(logits).item()) == 1 else "yes"
        return misuse, predicted

    return score, blob


def run_node_29(**kwargs: Any) -> dict[str, Any]:
    del kwargs
    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 给 Node 11 切片打分")
    print(f"{'=' * 60}")
    files = _extract_files()
    if not files:
        message = "没有找到 Node 9 会读的 Node 11 抽取文件"
        print(f"❌ {message}")
        return {"success": False, "error": message}
    filename = _topic_model_file()
    model_path = os.path.join(BASE_DIR, filename)
    if not os.path.isfile(model_path):
        message = f"没有课题权重 {filename}"
        print(f"❌ {message}")
        return {"success": False, "error": message}
    model_files = {"topic": filename}
    try:
        score_fn, blob = _load_model(model_path)
        print(f"权重 {filename} | {blob.get('note') or ''}")
    except ImportError:
        message = "没有安装 PyTorch"
        print(f"❌ {message}")
        return {"success": False, "error": message}
    except Exception as exc:
        message = f"权重读不了: {exc}"
        print(f"❌ {message}")
        return {"success": False, "error": message}

    catalog = _load_catalog(RULES_PATH)
    state_names = load_state_names(RULES_PATH)
    skip = _skip_names()
    if state_names.active:
        print(
            "状态图。关卡 "
            + ", ".join(sorted(state_names.guards))
            + "。状态 "
            + ", ".join(sorted(state_names.states))
        )
    elif not catalog.apis:
        message = "没有可用的规则调用"
        print(f"❌ {message}")
        return {"success": False, "error": message}
    else:
        print(f"调用图。敏感调用 {len(catalog.apis)} 个")

    print(f"抽取文件 {len(files)}")
    rows: list[dict[str, Any]] = []
    seen = 0
    skipped: dict[str, dict[str, int]] = {}
    for path in files:
        records = [row for row in _load_jsonl(path) if not row.get("summary")]
        print(f"  {os.path.basename(path)} 候选 {len(records)}")
        for record in records:
            hints = record.get("hit_hints") or []
            if not hints:
                continue
            pattern = str(record.get("misuse_pattern_name") or "")
            for index, hint in enumerate(hints, start=1):
                seen += 1
                body = str(hint.get("body") or "")
                base = {
                    "candidate_id": record.get("candidate_id") or "",
                    "hint_index": index,
                    "repository": record.get("repository") or "",
                    "file": hint.get("file") or record.get("file_path") or "",
                    "function": hint.get("entry") or "",
                    "misuse_pattern_name": pattern,
                    "model": filename,
                    "body_truncated": bool(hint.get("body_truncated")),
                }
                if not body.strip():
                    rows.append({
                        **base,
                        "scored": False,
                        "reason": "empty_body",
                        "misuse_score": None,
                        "predicted": "",
                        "sensitive_names": [],
                        "sensitive_counts": {},
                        "release_count": 0,
                        "cfg_fallback": False,
                    })
                    continue
                if state_names.active:
                    nodes, edges, fallback = build_state_view(
                        body, str(hint.get("entry") or ""), state_names,
                    )
                else:
                    nodes, edges, fallback = _skeleton(body, catalog, skip)
                if not any(node.get("type") == "call" for node in nodes):
                    rows.append({
                        **base,
                        "scored": False,
                        "reason": "no_sensitive",
                        "misuse_score": None,
                        "predicted": "",
                        "sensitive_names": [],
                        "sensitive_counts": {},
                        "release_count": 0,
                        "cfg_fallback": fallback,
                    })
                    continue
                misuse, predicted = score_fn(nodes, edges)
                counts = Counter(
                    node["name"] for node in nodes if node.get("type") == "call" and node.get("name")
                )
                rows.append({
                    **base,
                    "scored": True,
                    "reason": "",
                    "misuse_score": round(misuse, 6),
                    "predicted": predicted,
                    "sensitive_names": sorted(counts),
                    "sensitive_counts": dict(sorted(counts.items())),
                    "release_count": sum(1 for node in nodes if node.get("kind") == "release"),
                    "cfg_fallback": fallback,
                })
                if seen % 500 == 0:
                    print(f"    已打分 {seen}")

    scored = [row for row in rows if row["scored"]]
    predicted_no = [row for row in scored if row["predicted"] == "no"]
    zero_release = sum(1 for row in predicted_no if row["release_count"] == 0)
    by_candidate: dict[str, list[str]] = {}
    for row in scored:
        by_candidate.setdefault(row["candidate_id"], []).append(row["predicted"])
    candidates_kept = sum(1 for preds in by_candidate.values() if "no" in preds)
    candidates_dropped = sum(1 for preds in by_candidate.values() if preds and "no" not in preds)
    skipped_hints = sum(item["hints"] for item in skipped.values())
    report = {
        "summary": True,
        "extract_files": [os.path.basename(path) for path in files],
        "models": model_files,
        "hints": len(rows),
        "scored": len(scored),
        "empty_body": sum(1 for row in rows if row["reason"] == "empty_body"),
        "no_sensitive": sum(1 for row in rows if row["reason"] == "no_sensitive"),
        "predicted_no": len(predicted_no),
        "predicted_yes": sum(1 for row in scored if row["predicted"] == "yes"),
        "predicted_no_without_release": zero_release,
        "candidates_scored": len(by_candidate),
        "candidates_kept": candidates_kept,
        "candidates_dropped": candidates_dropped,
        "skipped": skipped,
        "skipped_hints": skipped_hints,
        "cfg_fallback": sum(1 for row in scored if row["cfg_fallback"]),
        "filtered_candidates": False,
    }
    _write_jsonl(SCORES_PATH, rows)
    _write_jsonl(REPORT_PATH, [report])
    print(
        f"切片 {report['hints']} | 打分 {report['scored']} | 没有正文 {report['empty_body']}"
        f" | 没有敏感调用 {report['no_sensitive']}"
        f" | 判成 no {report['predicted_no']} | 其中没有释放调用 {zero_release}"
    )
    print(f"候选留下 {candidates_kept} | 拿掉 {candidates_dropped}")
    for pattern, item in sorted(skipped.items()):
        print(f"  跳过 {pattern}: 候选 {item['candidates']} | 切片 {item['hints']}")
    print("没有删掉 Node 11 的候选")
    print(f"写出 {SCORES_PATH}")
    print(f"写出 {REPORT_PATH}")
    return {
        "success": True,
        "hints": report["hints"],
        "scored": report["scored"],
        "empty_body": report["empty_body"],
        "predicted_no": report["predicted_no"],
        "predicted_yes": report["predicted_yes"],
        "predicted_no_without_release": zero_release,
        "candidates_kept": candidates_kept,
        "candidates_dropped": candidates_dropped,
        "skipped_hints": skipped_hints,
        "scores_file": SCORES_PATH,
        "report_file": REPORT_PATH,
        "error": "",
    }
