# Node 26：读 Node 25 的事实，按敏感 API 的增减收成训练类。
# 程序先做签名，模型只提议合并和起名。归属、方向和能不能训练由程序锁定。
# 留出测试的提交写在结果目录的 node_26_holdout.txt。没有这个文件就不拿。
# 不改 Node 25，不读整张图，不写搜索规则。

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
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
    from node_22 import _load_jsonl
except ImportError:
    from Agentic_workflow.node_22 import _load_jsonl

BASE_DIR = get_base_dir()
FACTS_PATH = os.path.join(BASE_DIR, "node_25_case_facts.jsonl")
PATTERNS_PATH = os.path.join(BASE_DIR, "node_26_patterns.json")
ASSIGNMENTS_PATH = os.path.join(BASE_DIR, "node_26_assignments.jsonl")
REPORT_PATH = os.path.join(BASE_DIR, "node_26_report.jsonl")
HOLDOUT_PATH = os.path.join(BASE_DIR, "node_26_holdout.txt")
MERGE_PROMPT_PATH = os.path.join(get_prompts_dir(), "node_26_merge_prompt.txt")
NAME_PROMPT_PATH = os.path.join(get_prompts_dir(), "node_26_name_prompt.txt")


class _CallFailed(Exception):
    pass


def _usable(fact: dict[str, Any]) -> bool:
    if fact.get("parse_error") or fact.get("error"):
        return False
    if not str(fact.get("root_cause_summary") or "").strip():
        return False
    try:
        return float(fact.get("confidence") or 0) > 0
    except (TypeError, ValueError):
        return False


def _names(blob: Any) -> list[str]:
    if not isinstance(blob, dict):
        return []
    return sorted(str(name) for name in blob if str(name).strip())


def _build_signatures(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[tuple[tuple[str, ...], tuple[str, ...]], list[dict[str, Any]]] = defaultdict(list)
    for fact in facts:
        delta = fact.get("graph_delta") or {}
        key = (tuple(_names(delta.get("increased"))), tuple(_names(delta.get("decreased"))))
        buckets[key].append(fact)
    ordered = sorted(buckets.items(), key=lambda item: (-len(item[1]), item[0]))
    signatures = []
    for index, (key, members) in enumerate(ordered, start=1):
        examples = []
        ranked = sorted(members, key=lambda fact: float(fact.get("confidence") or 0), reverse=True)
        for fact in ranked:
            text = str(fact.get("root_cause_summary") or "").strip()
            if text and text not in examples:
                examples.append(text)
            if len(examples) >= 2:
                break
        signatures.append({
            "signature_id": f"s{index:02d}",
            "increased": list(key[0]),
            "decreased": list(key[1]),
            "count": len(members),
            "group_ids": [fact.get("group_id") or "" for fact in members],
            "examples": examples,
        })
    return signatures


def _strip_fence(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_payload(content: str) -> dict[str, Any] | list[Any] | None:
    text = _strip_fence(content)
    if "[START_JSON]" in text and "[END_JSON]" in text:
        text = text.split("[START_JSON]", 1)[1].split("[END_JSON]", 1)[0].strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, (dict, list)):
            return parsed
    except json.JSONDecodeError:
        pass
    for pattern in (r"\{[\s\S]*\}", r"\[[\s\S]*\]"):
        match = re.search(pattern, text)
        if not match:
            continue
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, (dict, list)):
            return parsed
    return None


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


def _ask(client: Any, model: str, max_tokens: int, system: str, prompt: str) -> str:
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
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


def _call_json(
    client: Any,
    model: str,
    *,
    system: str,
    prompt: str,
    max_tokens: int,
    retries: int,
    retry_sleep: float,
    label: str,
    raw_name: str,
) -> dict[str, Any] | list[Any] | None:
    last_text = ""
    attempts = retries + 1
    for attempt in range(attempts):
        if attempt:
            print(f"  重试 {attempt}/{retries}")
            time.sleep(retry_sleep)
        print(f"  {label} [{attempt + 1}/{attempts}]")
        try:
            content = _ask(client, model, max_tokens, system, prompt)
        except _CallFailed as exc:
            last_text = str(exc)
            print(f"  调用失败：{last_text[:180]}")
            continue
        last_text = content
        parsed = _parse_payload(content)
        if parsed is None:
            print("  返回不是 JSON")
            continue
        return parsed
    raw_path = os.path.join(BASE_DIR, raw_name)
    with open(raw_path, "w", encoding="utf-8") as handle:
        handle.write(last_text)
    print(f"  原始回复已保存 {raw_path}")
    return None


def _proposed_groups(parsed: dict[str, Any] | list[Any]) -> list[Any] | None:
    if isinstance(parsed, dict):
        rows = parsed.get("patterns")
        return rows if isinstance(rows, list) else None
    if isinstance(parsed, list):
        return parsed
    return None


def _merge_legal(signatures: list[dict[str, Any]]) -> bool:
    increased = tuple(signatures[0]["increased"])
    decreased = tuple(signatures[0]["decreased"])
    if set(increased) & set(decreased):
        return False
    for item in signatures[1:]:
        if tuple(item["increased"]) != increased or tuple(item["decreased"]) != decreased:
            return False
    return True


def _apply_merge(
    signatures: list[dict[str, Any]],
    proposed: list[Any],
) -> tuple[list[list[dict[str, Any]]], int, int]:
    by_id = {item["signature_id"]: item for item in signatures}
    used: set[str] = set()
    groups: list[list[dict[str, Any]]] = []
    rejected = 0
    for raw in proposed:
        if isinstance(raw, dict):
            raw_ids = raw.get("signature_ids") or raw.get("signatures") or []
        elif isinstance(raw, list):
            raw_ids = raw
        else:
            continue
        chosen = []
        seen: set[str] = set()
        for token in raw_ids:
            signature_id = str(token)
            if signature_id not in by_id or signature_id in used or signature_id in seen:
                continue
            seen.add(signature_id)
            chosen.append(by_id[signature_id])
        if not chosen:
            continue
        if len(chosen) > 1 and not _merge_legal(chosen):
            rejected += 1
            print(
                "  退回合并："
                + "、".join(item["signature_id"] for item in chosen)
                + "（API 集合不同或方向相反）"
            )
            for item in chosen:
                groups.append([item])
                used.add(item["signature_id"])
            continue
        groups.append(chosen)
        used.update(item["signature_id"] for item in chosen)
    omitted = 0
    for item in signatures:
        if item["signature_id"] in used:
            continue
        groups.append([item])
        omitted += 1
    groups.sort(key=lambda group: (-sum(item["count"] for item in group), group[0]["signature_id"]))
    return groups, rejected, omitted


def _direction(increased: list[str], decreased: list[str]) -> str:
    if set(increased) & set(decreased):
        return "mixed"
    if increased and decreased:
        return "mixed"
    if increased:
        return "increased"
    if decreased:
        return "decreased"
    return "unchanged"


def _fallback_name(increased: list[str], decreased: list[str]) -> str:
    def piece(names: list[str], suffix: str) -> str:
        return "".join(re.sub(r"[^A-Za-z0-9]", "", name) for name in names) + suffix

    if increased and not decreased:
        return piece(increased, "Increased") or "SensitiveCountIncreased"
    if decreased and not increased:
        return piece(decreased, "Decreased") or "SensitiveCountDecreased"
    if increased and decreased:
        return piece(increased, "Increased") + piece(decreased, "Decreased")
    return "NoSensitiveCountChange"


def _fallback_description(increased: list[str], decreased: list[str]) -> str:
    inc = "、".join(increased)
    dec = "、".join(decreased)
    if increased and not decreased:
        return f"这些样本的短表里，{inc} 的次数变多。"
    if decreased and not increased:
        return f"这些样本的短表里，{dec} 的次数变少。"
    if increased and decreased:
        return f"这些样本的短表里，{inc} 的次数变多，{dec} 的次数变少。"
    return "这些样本的短表里，敏感调用次数没有变化。"


def _clean_name(text: Any, fallback: str) -> str:
    raw = re.sub(r"[^A-Za-z0-9]", "", str(text or ""))
    if len(raw) < 3 or not raw[0].isalpha():
        return fallback
    return raw[:80]


def _clean_description(text: Any, fallback: str) -> str:
    description = " ".join(str(text or "").split())
    if len(description) < 8:
        return fallback
    return description[:300]


def _sha12(group_id: str) -> str:
    return (group_id or "").split("-", 1)[0]


def _load_holdout(path: str) -> set[str]:
    if not os.path.isfile(path):
        return set()
    found: set[str] = set()
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            token = line.split("#", 1)[0].strip()
            if token:
                found.add(token)
    return found


def _held_out(group_id: str, blocked: set[str]) -> bool:
    group_id = str(group_id)
    return group_id in blocked or _sha12(group_id) in blocked


def _hold_out_confirmed(
    patterns: list[dict[str, Any]],
    minimum: int,
    blocked: set[str],
) -> list[str]:
    held: list[str] = []
    if not blocked:
        return held
    for pattern in patterns:
        if pattern.get("pattern_id") == "hold":
            continue
        increased = list(pattern.get("increased_apis") or [])
        decreased = list(pattern.get("decreased_apis") or [])
        keep = []
        for group_id in pattern.get("group_ids") or []:
            if _held_out(str(group_id), blocked):
                held.append(str(group_id))
            else:
                keep.append(group_id)
        pattern["group_ids"] = keep
        pattern["member_count"] = len(keep)
        pattern["for_training"] = _trainable(len(keep), increased, decreased, minimum)
        pattern["primary"] = False
    for pattern in patterns:
        if pattern.get("pattern_id") != "hold":
            pattern["primary"] = False
    trainable = [item for item in patterns if item.get("for_training") and item.get("pattern_id") != "hold"]
    if trainable:
        primary = max(trainable, key=lambda item: (item["member_count"], item["pattern_id"]))
        primary["primary"] = True
    patterns[:] = [item for item in patterns if item.get("pattern_id") != "hold"]
    if held:
        patterns.append({
            "pattern_id": "hold",
            "misuse_pattern_name": "ConfirmedCaseHeldOut",
            "description": "已确认并修复的案例，从训练集拿掉，留给测试。",
            "increased_apis": [],
            "decreased_apis": [],
            "direction": "held_out",
            "member_count": len(held),
            "for_training": False,
            "primary": False,
            "signature_ids": [],
            "group_ids": held,
            "examples": [],
        })
    return held


def _trainable(count: int, increased: list[str], decreased: list[str], minimum: int) -> bool:
    if count < minimum:
        return False
    if set(increased) & set(decreased):
        return False
    return bool(increased or decreased)


def _lock_patterns(
    groups: list[list[dict[str, Any]]],
    minimum: int,
) -> list[dict[str, Any]]:
    patterns = []
    for index, group in enumerate(groups, start=1):
        increased = list(group[0]["increased"])
        decreased = list(group[0]["decreased"])
        group_ids: list[str] = []
        examples: list[str] = []
        for item in group:
            group_ids.extend(item["group_ids"])
            for text in item["examples"]:
                if text not in examples:
                    examples.append(text)
        fallback = _fallback_name(increased, decreased)
        patterns.append({
            "pattern_id": f"p{index:02d}",
            "misuse_pattern_name": fallback,
            "description": _fallback_description(increased, decreased),
            "increased_apis": increased,
            "decreased_apis": decreased,
            "direction": _direction(increased, decreased),
            "member_count": len(group_ids),
            "for_training": _trainable(len(group_ids), increased, decreased, minimum),
            "primary": False,
            "signature_ids": [item["signature_id"] for item in group],
            "group_ids": group_ids,
            "examples": examples[:2],
        })
    trainable = [item for item in patterns if item["for_training"]]
    if trainable:
        primary = max(trainable, key=lambda item: (item["member_count"], item["pattern_id"]))
        primary["primary"] = True
    return patterns


def _overlay_names(patterns: list[dict[str, Any]], parsed: dict[str, Any] | list[Any] | None) -> bool:
    rows = _proposed_groups(parsed) if parsed is not None else None
    if not rows:
        return False
    by_id = {}
    for row in rows:
        if isinstance(row, dict) and row.get("pattern_id"):
            by_id[str(row["pattern_id"])] = row
    applied = 0
    seen: set[str] = set()
    for pattern in patterns:
        row = by_id.get(pattern["pattern_id"])
        if not row:
            continue
        fallback_name = pattern["misuse_pattern_name"]
        name = _clean_name(row.get("misuse_pattern_name"), fallback_name)
        if name in seen and name != fallback_name:
            name = fallback_name
        seen.add(name)
        pattern["misuse_pattern_name"] = name
        pattern["description"] = _clean_description(row.get("description"), pattern["description"])
        applied += 1
    return applied > 0


def _prompt(path: str, placeholder: str, payload: str) -> str:
    if os.path.isfile(path):
        return open(path, encoding="utf-8").read().replace(placeholder, payload)
    return payload


def _public_pattern(pattern: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in pattern.items() if key != "examples"}


def _write_text(path: str, text: str) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


def _assignments(facts: list[dict[str, Any]], patterns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_group = {}
    for pattern in patterns:
        for group_id in pattern["group_ids"]:
            by_group[group_id] = pattern
    rows = []
    for fact in facts:
        pattern = by_group[fact.get("group_id") or ""]
        rows.append({
            "case_id": fact.get("case_id"),
            "group_id": fact.get("group_id") or "",
            "repository": fact.get("repository") or "",
            "sha": fact.get("sha") or "",
            "pattern_id": pattern["pattern_id"],
            "misuse_pattern_name": pattern["misuse_pattern_name"],
            "for_training": pattern["for_training"],
            "primary": pattern["primary"],
            "increased_apis": pattern["increased_apis"],
            "decreased_apis": pattern["decreased_apis"],
            "direction": pattern["direction"],
        })
    return rows


def _report(
    *,
    input_count: int,
    usable_count: int,
    signature_count: int,
    patterns: list[dict[str, Any]],
    rejected: int,
    omitted: int,
    named_by_model: bool,
    minimum: int,
) -> list[dict[str, Any]]:
    rows = []
    for pattern in patterns:
        rows.append({
            "pattern_id": pattern["pattern_id"],
            "misuse_pattern_name": pattern["misuse_pattern_name"],
            "direction": pattern["direction"],
            "increased_apis": pattern["increased_apis"],
            "decreased_apis": pattern["decreased_apis"],
            "member_count": pattern["member_count"],
            "for_training": pattern["for_training"],
            "primary": pattern["primary"],
            "signature_ids": pattern["signature_ids"],
        })
    primary = next((item for item in patterns if item["primary"]), None)
    rows.append({
        "summary": True,
        "input": input_count,
        "usable": usable_count,
        "signatures": signature_count,
        "patterns": len(patterns),
        "unassigned": usable_count - sum(item["member_count"] for item in patterns),
        "merge_rejected": rejected,
        "omitted_signatures": omitted,
        "min_training_count": minimum,
        "primary_pattern_id": primary["pattern_id"] if primary else "",
        "primary_count": primary["member_count"] if primary else 0,
        "for_training_patterns": [item["pattern_id"] for item in patterns if item["for_training"]],
        "named_by_model": named_by_model,
    })
    return rows


def run_node_26(**kwargs: Any) -> dict[str, Any]:
    node_cfg = get_node_config("node_26") or {}
    max_tokens = int(kwargs.get("max_tokens") or node_cfg.get("max_tokens") or 8000)
    retries = int(kwargs.get("retries") if kwargs.get("retries") is not None else node_cfg.get("retries") or 4)
    timeout = int(kwargs.get("timeout") or node_cfg.get("timeout") or 180)
    retry_sleep = float(kwargs.get("retry_sleep_seconds") or node_cfg.get("retry_sleep_seconds") or 2)
    minimum = int(kwargs.get("min_training_count") or node_cfg.get("min_training_count") or 10)

    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 事实归成训练类")
    print(f"{'=' * 60}")
    facts = [row for row in _load_jsonl(FACTS_PATH) if not row.get("summary")]
    usable = [row for row in facts if _usable(row)]
    print(f"读入 {len(facts)} | 可用 {len(usable)} | 跳过 {len(facts) - len(usable)}")
    if not usable:
        print(f"❌ 没有可用事实: {FACTS_PATH}")
        return {"success": False, "error": f"没有可用事实: {FACTS_PATH}", "input": len(facts), "usable": 0}

    signatures = _build_signatures(usable)
    print(f"签名 {len(signatures)} 条（只看哪些 API 变多、哪些变少）")
    for item in signatures:
        print(
            f"  {item['signature_id']} {item['count']:3d}"
            f"  变多 {item['increased'] or '-'}  变少 {item['decreased'] or '-'}"
        )

    try:
        client, model = _client(timeout)
    except _CallFailed as exc:
        print(str(exc))
        return {"success": False, "error": str(exc), "input": len(facts), "usable": len(usable)}
    print(f"模型 {model}")

    merge_material = json.dumps(
        [
            {
                "signature_id": item["signature_id"],
                "increased": item["increased"],
                "decreased": item["decreased"],
                "count": item["count"],
            }
            for item in signatures
        ],
        ensure_ascii=False,
        indent=2,
    )
    merge_prompt = _prompt(MERGE_PROMPT_PATH, "{signature_table}", merge_material)
    parsed = _call_json(
        client,
        model,
        system="你只合并 API 增减集合相同的签名。集合不同或方向相反必须分开。只输出 JSON 对象。",
        prompt=merge_prompt,
        max_tokens=max_tokens,
        retries=retries,
        retry_sleep=retry_sleep,
        label="合并签名",
        raw_name="node_26_merge.raw.txt",
    )
    proposed = _proposed_groups(parsed) if parsed is not None else None
    if proposed is None:
        print("❌ 合并结果没有得到，已有 Node 26 文件不覆盖")
        return {
            "success": False,
            "error": "合并结果没有得到，已有文件不覆盖",
            "input": len(facts),
            "usable": len(usable),
            "signatures": len(signatures),
        }

    groups, rejected, omitted = _apply_merge(signatures, proposed)
    patterns = _lock_patterns(groups, minimum)
    print(f"锁定 {len(patterns)} 类 | 退回合并 {rejected} | 模型漏掉的签名 {omitted}")

    name_material = json.dumps(
        [
            {
                "pattern_id": item["pattern_id"],
                "increased_apis": item["increased_apis"],
                "decreased_apis": item["decreased_apis"],
                "direction": item["direction"],
                "member_count": item["member_count"],
                "examples": item["examples"],
            }
            for item in patterns
        ],
        ensure_ascii=False,
        indent=2,
    )
    name_prompt = _prompt(NAME_PROMPT_PATH, "{locked_patterns}", name_material)
    named = _call_json(
        client,
        model,
        system="你只给已经锁定的类起名字和写说明。不要增删类别，不要改 API。只输出 JSON 对象。",
        prompt=name_prompt,
        max_tokens=max_tokens,
        retries=retries,
        retry_sleep=retry_sleep,
        label="起名",
        raw_name="node_26_names.raw.txt",
    )
    named_by_model = _overlay_names(patterns, named)
    if named_by_model:
        print("  已用模型起的名字")
    else:
        print("  起名失败，保留按 API 和方向拼的名字")

    seen_names: set[str] = set()
    for pattern in patterns:
        name = pattern["misuse_pattern_name"]
        if name in seen_names:
            pattern["misuse_pattern_name"] = f"{name}{pattern['pattern_id']}"
        seen_names.add(pattern["misuse_pattern_name"])

    held = _hold_out_confirmed(patterns, minimum, _load_holdout(HOLDOUT_PATH))
    if held:
        print(f"  已确认案例拿出 {len(held)} 对，不进训练集")

    assignments = _assignments(usable, patterns)
    if len(assignments) != len(usable):
        print("❌ 有样本没有归类，不写出文件")
        return {
            "success": False,
            "error": "有样本没有归类，不写出文件",
            "input": len(facts),
            "usable": len(usable),
        }
    report = _report(
        input_count=len(facts),
        usable_count=len(usable),
        signature_count=len(signatures),
        patterns=patterns,
        rejected=rejected,
        omitted=omitted,
        named_by_model=named_by_model,
        minimum=minimum,
    )
    payload = {
        "min_training_count": minimum,
        "primary_pattern_id": report[-1]["primary_pattern_id"],
        "patterns": [_public_pattern(item) for item in patterns],
    }
    _write_text(PATTERNS_PATH, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    _write_text(
        ASSIGNMENTS_PATH,
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in assignments),
    )
    _write_text(
        REPORT_PATH,
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in report),
    )
    summary = report[-1]
    print(
        f"类 {summary['patterns']} | 主类 {summary['primary_pattern_id']} {summary['primary_count']} 对"
        f" | 可训练 {len(summary['for_training_patterns'])} 类 | 没归上 {summary['unassigned']}"
    )
    for pattern in patterns:
        mark = "主类" if pattern["primary"] else ("可训练" if pattern["for_training"] else "先不训")
        print(
            f"  {pattern['pattern_id']} {pattern['member_count']:3d} {mark}"
            f"  {pattern['misuse_pattern_name']}"
            f"  变多 {pattern['increased_apis'] or '-'}  变少 {pattern['decreased_apis'] or '-'}"
        )
    print(f"写出 {PATTERNS_PATH}")
    print(f"写出 {ASSIGNMENTS_PATH}")
    print(f"写出 {REPORT_PATH}")
    return {
        "success": summary["unassigned"] == 0 and bool(summary["primary_pattern_id"]),
        "input": summary["input"],
        "usable": summary["usable"],
        "signatures": summary["signatures"],
        "patterns": summary["patterns"],
        "primary_pattern_id": summary["primary_pattern_id"],
        "primary_count": summary["primary_count"],
        "for_training_patterns": summary["for_training_patterns"],
        "unassigned": summary["unassigned"],
        "named_by_model": named_by_model,
        "patterns_file": PATTERNS_PATH,
        "assignments_file": ASSIGNMENTS_PATH,
        "report_file": REPORT_PATH,
        "error": "",
    }
