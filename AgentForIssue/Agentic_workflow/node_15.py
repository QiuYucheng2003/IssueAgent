# Node 15：只复核 Node 9 已经确认的误用。
# 不重新发现漏洞。第二个模型把根因拆成步骤，每一步都要能在 Node 11 切片里对上原文。
# 对不上就从确认里拿掉。不改 Node 9 的 jsonl 和报告。

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from openai import OpenAI

try:
    from config_loader import get_base_dir, get_default, get_llm_api_key, get_llm_config, get_node_config, get_prompts_dir
except ImportError:
    from Agentic_workflow.config_loader import (
        get_base_dir,
        get_default,
        get_llm_api_key,
        get_llm_config,
        get_node_config,
        get_prompts_dir,
    )

try:
    from nodes import (
        _activate_search_scope,
        _format_prompt,
        _format_slice_pack,
        _load_node11_extract_index,
        _load_node6_patterns,
        _node11_extract_prefix,
        _node7_candidates_stem,
        _node9_output_paths,
        _normalize_node7_search_scope,
        _parse_json_from_llm,
        _pattern_index_from_candidates_stem,
        _search_scope_label,
        _load_node7_search_scope,
        _topic_prompt_fields,
    )
except ImportError:
    from Agentic_workflow.nodes import (
        _activate_search_scope,
        _format_prompt,
        _format_slice_pack,
        _load_node11_extract_index,
        _load_node6_patterns,
        _node11_extract_prefix,
        _node7_candidates_stem,
        _node9_output_paths,
        _normalize_node7_search_scope,
        _parse_json_from_llm,
        _pattern_index_from_candidates_stem,
        _search_scope_label,
        _load_node7_search_scope,
        _topic_prompt_fields,
    )

BASE_DIR = get_base_dir()

# Android 报告里你已经上报过的编号。只用于跑完后对照，不参与判定。
REPORTED_ANDROID_IDS = {
    5, 6, 8, 14, 19, 21, 23, 25, 33, 34, 35, 45, 49, 50, 51, 53, 54, 56, 57,
    76, 77, 78, 106, 118, 123, 125, 126, 127, 128, 138, 139, 142, 144, 149,
    157, 158, 159, 161, 163, 164, 166, 172, 179,
}


def _node15_paths(candidates_stem: str | None = None, round_n: int = 1) -> dict[str, str]:
    node9 = _node9_output_paths(candidates_stem)
    verified_name = os.path.basename(node9["verified"])
    review_name = verified_name.replace("node_9_", "node_15_", 1).replace(
        "_verified.jsonl", "_review.jsonl"
    )
    report_name = review_name.replace("_review.jsonl", "_review_report.md")
    if int(round_n) == 2:
        review_name = review_name.replace("_review.jsonl", "_review_round2.jsonl")
        report_name = report_name.replace("_review_report.md", "_review_round2_report.md")
    return {
        "node9_verified": node9["verified"],
        "node9_report": node9["report"],
        "review": os.path.join(BASE_DIR, review_name),
        "report": os.path.join(BASE_DIR, report_name),
        "round1_review": os.path.join(
            BASE_DIR,
            verified_name.replace("node_9_", "node_15_", 1).replace(
                "_verified.jsonl", "_review.jsonl"
            ),
        ),
    }


def _load_prompt(round_n: int = 1) -> str:
    name = "node_15_critic_round2_prompt.txt" if int(round_n) == 2 else "node_15_critic_prompt.txt"
    path = os.path.join(get_prompts_dir(), name)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _review_bar(misuse_type: str) -> str:
    name = str(misuse_type or "")
    if name.startswith("JniLocal"):
        return (
            "这条是局部引用。supported 为 true 必须同时满足下面三条，而且每条都能抄到原文：\n"
            "1. 创建发生在 for/while，或同一次 native 调用会反复进入的回调里面\n"
            "2. 下一轮或回调返回前，没有 DeleteLocalRef、PopLocalFrame 或 RAII 释放这个变量\n"
            "3. 这个变量不是函数的返回值\n"
            "循环旁边只漏了一次性 FindClass，或只漏了拿方法 ID 用的 jclass，不算。"
        )
    if name.startswith("JniGlobal"):
        return (
            "这条是全局引用。只核对重复执行或失败路径是不是写在切片里，不要再加严。\n"
            "算写了：失败或提前 return 时丢掉刚创建的全局引用；同一次执行里用新的 NewGlobalRef 或赋值盖掉旧值。\n"
            "算没写：切片里只是没有 DeleteGlobalRef，或者理由是「如果这个函数再被调用一次」。"
        )
    return (
        "这条是作用域或所有权。supported 为 true 必须满足下面两条之一，并且能抄到原文：\n"
        "1. 局部引用或 JNIEnv 存进全局变量、静态变量或成员，并且切片里看得到别的函数后来又用了它\n"
        "2. AttachCurrentThread 成功的那条路径上没有 DetachCurrentThread\n"
        "只保存了一次，切片里看不到后续使用，不算。"
    )


def _confirmed_from_report(report_path: str) -> list[dict[str, Any]]:
    """按 Node 9 报告里「确认的误用案例」的编号读取。编号就是 ### 后面的数字。"""
    with open(report_path, "r", encoding="utf-8") as f:
        text = f.read()
    start = text.find("## 确认的误用案例")
    if start < 0:
        return []
    end = text.find("\n## ", start + 1)
    body = text[start:end if end > 0 else None]
    items = []
    for part in re.split(r"\n(?=### )", body):
        head = re.match(r"### (\d+)\.\s+([^\n(]+)", part)
        if not head:
            continue
        align = re.search(r"\*\*对齐\*\*:\s*`([^`]+)`\s*第\s*(\d+)\s*行", part)
        items.append(
            {
                "report_index": int(head.group(1)),
                "repository": head.group(2).strip(),
                "candidates_stem": align.group(1).strip() if align else "",
                "line_no": int(align.group(2)) if align else 0,
            }
        )
    return items


def _load_jsonl(path: str) -> list[dict[str, Any]]:
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _review_key(stem: str, line_no: int) -> tuple[str, int]:
    return (str(stem or ""), int(line_no or 0))


def _quote_candidates(quote: str) -> list[str]:
    raw = str(quote or "").strip().strip("`")
    pieces = [raw]
    for line in raw.splitlines():
        pieces.append(line)
        if "//" in line:
            pieces.append(line.split("//", 1)[0])
    out = []
    for item in pieces:
        text = " ".join(item.split())
        if text and text not in out:
            out.append(text)
    return out


def _quote_in_slice(quote: str, slice_text: str) -> bool:
    """原文对上即可。模型常在代码后面加自己的注释，注释对不上时改对代码本身。"""
    hay = " ".join(slice_text.split())
    hay_compact = "".join(hay.split())
    for text in _quote_candidates(quote):
        if len(text) < 12:
            continue
        if text in hay or "".join(text.split()) in hay_compact:
            return True
    return False


def _quote_is_short(quote: str) -> bool:
    texts = _quote_candidates(quote)
    return not texts or max(len(item) for item in texts) < 12


def _quote_is_prose(quote: str) -> bool:
    """说明句对不上切片时，不否决整条。代码引文仍然要能对上。"""
    text = quote.strip()
    if any(tok in text for tok in ("=", ";", "{", "}", "->", "::", "(", ")")):
        return False
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return cjk >= 8


def _strategy_for(misuse_type: str, patterns: list[dict]) -> str:
    for pattern in patterns:
        if str(pattern.get("misuse_pattern_name") or "") == misuse_type:
            return str(pattern.get("detection_strategy") or "")
    return ""


def _decide(parsed: dict | None, slice_text: str) -> dict[str, Any]:
    if not isinstance(parsed, dict) or "supported" not in parsed:
        return {
            "keep": False,
            "decision": "PARSE_ERROR",
            "missing_step": "模型没有返回可解析的 JSON",
            "steps": [],
        }
    steps_raw = parsed.get("steps") if isinstance(parsed.get("steps"), list) else []
    steps = []
    quotes_ok = True
    for item in steps_raw:
        if not isinstance(item, dict):
            quotes_ok = False
            continue
        quote = str(item.get("quote") or "")
        short = _quote_is_short(quote)
        prose = _quote_is_prose(quote)
        found = True if short else _quote_in_slice(quote, slice_text)
        if not found and not prose:
            quotes_ok = False
        steps.append(
            {
                "claim": str(item.get("claim") or ""),
                "quote": quote,
                "quote_found": found,
            }
        )
    supported = bool(parsed.get("supported"))
    missing = str(parsed.get("missing_step") or "").strip()
    if supported and steps and quotes_ok:
        return {
            "keep": True,
            "decision": "KEEP",
            "missing_step": "",
            "steps": steps,
        }
    if not supported:
        decision = "DROP"
        if not missing:
            missing = "模型判定结论有一步在切片里没有对应代码"
    elif not steps:
        decision = "DROP"
        missing = missing or "模型没有给出可以核对的步骤"
    else:
        decision = "DROP"
        missing = missing or "有步骤的原文在切片里对不上"
    return {
        "keep": False,
        "decision": decision,
        "missing_step": missing,
        "steps": steps,
    }


def _write_report(
    path: str,
    rows: list[dict[str, Any]],
    *,
    model: str,
    llm_calls: int,
    confirmed_total: int,
) -> None:
    kept = [r for r in rows if r.get("keep")]
    dropped = [r for r in rows if r.get("decision") == "DROP"]
    pending = [r for r in rows if r.get("decision") in {"PARSE_ERROR", "LLM_ERROR", "NO_SLICE"}]
    reported = [r for r in rows if int(r.get("report_index") or 0) in REPORTED_ANDROID_IDS]
    reported_kept = [r for r in reported if r.get("keep")]
    reported_dropped = [r for r in reported if r.get("decision") == "DROP"]
    lines = [
        "# Critic_Node 复核报告",
        "",
        f"生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "只复核 Node 9 已经确认的误用。第二个模型核对根因的每一步能不能在切片里对上原文。",
        "不改 Node 9 的结果文件。",
        f"LLM 模型: `{model}`",
        "",
        "## 统计",
        "",
        f"- Node 9 确认总数: {confirmed_total}",
        f"- 已核对: {len(rows)}",
        f"- 本次调用 LLM: {llm_calls}",
        f"- 留下: {len(kept)}",
        f"- 拿掉: {len(dropped)}",
        f"- 没核对完: {len(pending)}",
        f"- 已上报的 43 条里留下: {len(reported_kept)}",
        f"- 已上报的 43 条里拿掉: {len(reported_dropped)}",
        "",
        "## 已上报但被拿掉",
        "",
    ]
    if not reported_dropped:
        lines.append("没有。")
        lines.append("")
    else:
        for row in reported_dropped:
            lines.append(
                f"- #{row.get('report_index')} {row.get('repository')}: "
                f"{row.get('missing_step')}"
            )
        lines.append("")
    lines.append("## 拿掉的确认")
    lines.append("")
    if not dropped:
        lines.append("没有。")
        lines.append("")
    for row in dropped:
        lines.append(
            f"- #{row.get('report_index')} `{row.get('candidates_stem')}#{row.get('line_no')}` "
            f"{row.get('repository')} / {row.get('misuse_type')}: {row.get('missing_step')}"
        )
    lines.append("")
    lines.append("## 留下的确认")
    lines.append("")
    if not kept:
        lines.append("没有。")
        lines.append("")
    for row in kept:
        lines.append(
            f"- #{row.get('report_index')} `{row.get('candidates_stem')}#{row.get('line_no')}` "
            f"{row.get('repository')} / {row.get('misuse_type')}"
        )
    lines.append("")
    if pending:
        lines.append("## 没核对完")
        lines.append("")
        for row in pending:
            lines.append(
                f"- #{row.get('report_index')} {row.get('repository')}: "
                f"{row.get('decision')} {row.get('missing_step')}"
            )
        lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip() + "\n")


def _compare_rounds(round1_path: str, round2_rows: list[dict[str, Any]]) -> list[str]:
    """按报告编号对照第一轮。第一轮文件不存在时返回空。"""
    if not os.path.isfile(round1_path):
        return []
    first = {}
    for row in _load_jsonl(round1_path):
        first[int(row.get("report_index") or 0)] = row
    both_keep = only1 = only2 = both_drop = 0
    reported_lost = []
    for row in round2_rows:
        idx = int(row.get("report_index") or 0)
        prev = first.get(idx)
        if prev is None:
            continue
        a = bool(prev.get("keep"))
        b = bool(row.get("keep"))
        if a and b:
            both_keep += 1
        elif a and not b:
            only1 += 1
            if idx in REPORTED_ANDROID_IDS:
                reported_lost.append(idx)
        elif b and not a:
            only2 += 1
        else:
            both_drop += 1
    lines = [
        "## 和第一轮对照",
        "",
        f"- 两轮都留下: {both_keep}",
        f"- 第一轮留下、第二轮拿掉: {only1}",
        f"- 第一轮拿掉、第二轮留下: {only2}",
        f"- 两轮都拿掉: {both_drop}",
        f"- 已上报、第一轮留下但第二轮拿掉: {len(reported_lost)}",
        "",
    ]
    if reported_lost:
        lines.append(
            "已上报且第二轮新拿掉的编号: "
            + "、".join(f"#{n}" for n in reported_lost)
        )
        lines.append("")
    return lines


def run_node_15(
    search_scope: str | None = None,
    limit: int = 0,
    round_n: int = 1,
    only_report_indexes: list[int] | None = None,
    output_name: str | None = None,
    **kwargs,
) -> dict[str, Any]:
    """复核当前范围里 Node 9 的确认项。limit>0 时只新复核这么多条，便于试跑。"""
    round_n = 2 if int(round_n) == 2 else 1
    if search_scope is not None:
        scope, stem = _activate_search_scope(search_scope)
    else:
        saved = _load_node7_search_scope()
        scope = _normalize_node7_search_scope(saved.get("search_scope"))
        stem = _node7_candidates_stem()
    paths = _node15_paths(stem, round_n)
    if output_name:
        paths["review"] = os.path.join(BASE_DIR, output_name + ".jsonl")
        paths["report"] = os.path.join(BASE_DIR, output_name + "_report.md")
    cfg = get_node_config("node_15") or {}
    llm_cfg = get_llm_config()
    model = str(kwargs.get("model") or llm_cfg.get("model") or "deepseek-v4-flash")
    sleep = float(kwargs.get("sleep", cfg.get("sleep", 1.0)))
    resume = bool(kwargs.get("resume", cfg.get("resume", True)))
    max_tokens = int(kwargs.get("max_tokens", cfg.get("max_tokens", 2500)))
    language = str(get_default("language", "Java") or "Java")

    print(f"\n{'=' * 60}")
    print(f"复核 Critic_Node | 第 {round_n} 轮 | 只核对 Node 9 已确认的误用")
    print(f"{'=' * 60}")
    print(f"搜索范围: {_search_scope_label(scope)}")
    print(f"Node 9 报告: {os.path.basename(paths['node9_report'])}")
    print(f"复核结果: {os.path.basename(paths['review'])}")
    print(f"模型: {model}  温度: 0")

    if not os.path.isfile(paths["node9_report"]):
        return {"success": False, "error": f"未找到 Node 9 报告: {paths['node9_report']}"}
    if not get_llm_api_key():
        return {"success": False, "error": "缺少 config.yaml 配置: llm.api_key"}

    confirmed = _confirmed_from_report(paths["node9_report"])
    if not confirmed:
        return {"success": False, "error": "Node 9 报告里没有「确认的误用案例」"}
    if only_report_indexes:
        wanted = {int(i) for i in only_report_indexes}
        confirmed = [item for item in confirmed if int(item["report_index"]) in wanted]
        missing = sorted(wanted - {int(item["report_index"]) for item in confirmed})
        if missing:
            return {"success": False, "error": f"报告里没有这些编号: {missing}"}
        print(f"只重核 {len(confirmed)} 条: {sorted(wanted)}")

    verified = {
        _review_key(row.get("candidates_stem"), row.get("line_no")): row
        for row in _load_jsonl(paths["node9_verified"])
    }
    extract_prefix = _node11_extract_prefix(stem)
    extract_index = _load_node11_extract_index(extract_prefix)
    patterns = _load_node6_patterns()
    prompt_tmpl = _load_prompt(round_n)
    topic = str(get_default("topic") or "")
    pack_fields = _topic_prompt_fields(topic, language)

    done: dict[tuple[str, int], dict] = {}
    if resume and os.path.isfile(paths["review"]):
        for row in _load_jsonl(paths["review"]):
            if row.get("decision") in {"PARSE_ERROR", "LLM_ERROR"}:
                continue
            done[_review_key(row.get("candidates_stem"), row.get("line_no"))] = row
        print(f"已有复核 {len(done)} 条，解析失败和调用失败的会重试")
    elif not resume:
        open(paths["review"], "w", encoding="utf-8").close()

    client = OpenAI(
        api_key=get_llm_api_key(),
        base_url=str(llm_cfg.get("base_url") or "https://api.deepseek.com/v1"),
        timeout=180,
    )
    llm_calls = 0
    new_rows: list[dict[str, Any]] = []
    fresh_budget = int(limit or 0)

    for item in confirmed:
        key = _review_key(item["candidates_stem"], item["line_no"])
        prior = done.get(key)
        if prior is not None:
            continue
        if fresh_budget and llm_calls >= fresh_budget:
            break

        src = verified.get(key) or {}
        pattern_index = int(src.get("pattern_index") or 0) or _pattern_index_from_candidates_stem(
            item["candidates_stem"]
        )
        rec = extract_index.get((pattern_index, int(item["line_no"] or 0)))
        hints = list((rec or {}).get("hit_hints") or [])
        misuse_type = str(src.get("misuse_type") or "")
        root_cause = str(src.get("root_cause") or "")
        evidence = src.get("evidence") or []
        if not isinstance(evidence, list):
            evidence = [str(evidence)]
        evidence_text = "\n".join(f"- {ev}" for ev in evidence) or "- （无）"

        print(
            f"\n#{item['report_index']} {item['repository']} "
            f"{item['candidates_stem']}#{item['line_no']}"
        )
        if not hints:
            row = {
                **item,
                "pattern_index": pattern_index,
                "misuse_type": misuse_type,
                "keep": True,
                "decision": "NO_SLICE",
                "missing_step": "没有切片，不拿掉这条确认",
                "steps": [],
                "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            new_rows.append(row)
            done[key] = row
            with open(paths["review"], "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print("  没有切片，保留确认")
            continue

        slice_text = _format_slice_pack(hints, 0)
        prompt_fields = dict(
            misuse_type=misuse_type,
            root_cause=root_cause,
            evidence=evidence_text,
            detection_strategy=_strategy_for(misuse_type, patterns) or "（无）",
            code=slice_text,
        )
        prompt_fields.update(pack_fields)
        if round_n == 2:
            if "{audit_drop}" in prompt_tmpl and pack_fields.get("audit_keep"):
                prompt_fields["review_bar"] = pack_fields["audit_keep"]
            else:
                prompt_fields["review_bar"] = _review_bar(misuse_type)
        prompt = _format_prompt(prompt_tmpl, **prompt_fields)
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {
                        "role": "system",
                        "content": f"你只核对结论的步骤是否写在切片里，不重新发现漏洞。精通{language}。",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0,
                max_tokens=max_tokens,
                extra_body={"thinking": {"type": "disabled"}},
            )
            llm_calls += 1
            message = response.choices[0].message
            content = (message.content or "").strip()
            if not content:
                content = str(getattr(message, "reasoning_content", "") or "").strip()
            parsed = _parse_json_from_llm(content, dict)
            decided = _decide(parsed if parsed else None, slice_text)
        except Exception as exc:
            print(f"  调用失败: {exc}")
            decided = {
                "keep": False,
                "decision": "LLM_ERROR",
                "missing_step": str(exc),
                "steps": [],
            }
        row = {
            **item,
            "pattern_index": pattern_index,
            "misuse_type": misuse_type,
            "keep": bool(decided["keep"]),
            "decision": decided["decision"],
            "missing_step": decided["missing_step"],
            "steps": decided["steps"],
            "round": round_n,
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        new_rows.append(row)
        done[key] = row
        with open(paths["review"], "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        if row["keep"]:
            print("  留下")
        else:
            print(f"  拿掉: {row['missing_step']}")
        if sleep and item is not confirmed[-1]:
            time.sleep(sleep)

    ordered = []
    for item in confirmed:
        key = _review_key(item["candidates_stem"], item["line_no"])
        if key in done:
            ordered.append(done[key])
    _write_report(
        paths["report"],
        ordered,
        model=model,
        llm_calls=llm_calls,
        confirmed_total=len(confirmed),
    )
    if round_n == 2:
        extra = _compare_rounds(paths["round1_review"], ordered)
        if extra:
            with open(paths["report"], "a", encoding="utf-8") as f:
                f.write("\n" + "\n".join(extra).rstrip() + "\n")
            print("\n".join(extra))
    kept = sum(1 for r in ordered if r.get("keep"))
    dropped = sum(1 for r in ordered if r.get("decision") == "DROP")
    reported_rows = [r for r in ordered if int(r.get("report_index") or 0) in REPORTED_ANDROID_IDS]
    reported_kept = sum(1 for r in reported_rows if r.get("keep"))
    reported_dropped = sum(1 for r in reported_rows if r.get("decision") == "DROP")
    print(f"\n复核写到 {paths['report']}")
    print(f"已核对 {len(ordered)} / {len(confirmed)}，留下 {kept}，拿掉 {dropped}，本次调用 {llm_calls}")
    print(f"已上报 43 条里，这次结果覆盖 {len(reported_rows)} 条：留下 {reported_kept}，拿掉 {reported_dropped}")
    return {
        "success": True,
        "confirmed": len(confirmed),
        "checked": len(ordered),
        "kept": kept,
        "dropped": dropped,
        "llm_calls": llm_calls,
        "reported_kept": reported_kept,
        "reported_dropped": reported_dropped,
        "review_file": paths["review"],
        "report_file": paths["report"],
        "search_scope": scope,
        "candidates_stem": stem,
    }
