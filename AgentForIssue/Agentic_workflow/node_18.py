# Node 18：逐条看补丁，判定这次改动是不是在修当前 topic 的误用。
# 输入 node_17_useful_data.jsonl。
# 样本语言 diff 整段送模型，不截断。没有补丁不调模型，直接记丢。
# 判过的写在 node_18_judgments.jsonl，同一 topic 再跑沿用。
# 贴近 topic 的写入 node_18_kept.jsonl。不改 Node 17 的文件。

from __future__ import annotations

import json
import os
import re
from typing import Any

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover
    OpenAI = None  # type: ignore

try:
    from config_loader import (
        get_base_dir,
        get_default,
        get_llm_api_key,
        get_llm_config,
        get_node_config,
        get_prompts_dir,
    )
except ImportError:
    from Agentic_workflow.config_loader import (
        get_base_dir,
        get_default,
        get_llm_api_key,
        get_llm_config,
        get_node_config,
        get_prompts_dir,
    )

BASE_DIR = get_base_dir()
INPUT_PATH = os.path.join(BASE_DIR, "node_17_useful_data.jsonl")
JUDGMENTS_PATH = os.path.join(BASE_DIR, "node_18_judgments.jsonl")
KEPT_PATH = os.path.join(BASE_DIR, "node_18_kept.jsonl")
PROMPT_NAME = "node_18_purity_prompt.txt"

class _BadVerdict(ValueError):
    pass


class _CallFailed(RuntimeError):
    pass


def _load_jsonl(path: str) -> list[dict[str, Any]]:
    if not os.path.isfile(path):
        return []
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    return rows


def _write_jsonl(path: str, rows: list[dict[str, Any]]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def _normalize_extension(raw: str) -> str:
    text = (raw or "").strip().lower()
    if not text or text in {".", "none", "null"}:
        return ""
    if not text.startswith("."):
        text = "." + text
    return text


def _file_extension(path: str) -> str:
    return _normalize_extension(os.path.splitext(path)[1])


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


def sample_diff(row: dict[str, Any]) -> str:
    """样本语言文件的完整 diff，含文件头和 hunk 上下文。不截断。"""
    exts = {_normalize_extension(ext) for ext in (row.get("sample_extensions") or [])}
    exts.discard("")
    text = _patch_text(row)
    if not text.strip() or not exts:
        return ""
    out: list[str] = []
    in_sample = False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            match = re.match(r"^diff --git a/(.+?) b/", line)
            path = match.group(1) if match else ""
            in_sample = _file_extension(path) in exts
        if in_sample:
            out.append(line)
    return "\n".join(out)


def _title(row: dict[str, Any]) -> str:
    message = str(row.get("message") or "").replace("\r\n", "\n").replace("\r", "\n")
    line = message.split("\n", 1)[0].strip()
    return line or "（无）"


def _load_prompt() -> str:
    path = os.path.join(get_prompts_dir(), PROMPT_NAME)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _render_prompt(template: str, topic: str, title: str, diff: str) -> str:
    return template.replace("@@TOPIC@@", topic).replace("@@TITLE@@", title).replace("@@DIFF@@", diff)


def _parse_verdict(text: str) -> tuple[bool, str]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw).strip()
    data: Any
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            raise _BadVerdict
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise _BadVerdict from exc
    if not isinstance(data, dict):
        raise _BadVerdict
    keep = data.get("keep")
    if isinstance(keep, str):
        keep = keep.strip().lower() in {"true", "yes", "1"}
    elif isinstance(keep, (int, float)) and keep in (0, 1):
        keep = bool(int(keep))
    if not isinstance(keep, bool):
        raise _BadVerdict
    reason = re.sub(r"\s+", " ", str(data.get("reason") or "")).strip()
    if not reason:
        raise _BadVerdict
    return keep, reason


def _cache_key(row: dict[str, Any]) -> tuple[str, str]:
    return str(row.get("sha") or ""), str(row.get("topic") or "").strip()


def _load_cache(path: str) -> list[dict[str, Any]]:
    """同一 sha、同一 topic 只留文件里最后一条。"""
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []
    for row in _load_jsonl(path):
        key = _cache_key(row)
        if not key[0] or not key[1]:
            continue
        if key not in unique:
            order.append(key)
        unique[key] = row
    return [unique[key] for key in order]


def _can_reuse(cached: dict[str, Any], diff: str) -> bool:
    if not isinstance(cached.get("keep"), bool):
        return False
    # 当时没有补丁。后来补丁下载好了，就重新判。
    if cached.get("verdict_source") == "no_patch":
        return not diff.strip()
    return True


def _stamp(
    row: dict[str, Any],
    *,
    topic: str,
    keep: bool,
    reason: str,
    shown_lines: int,
    verdict_source: str,
) -> dict[str, Any]:
    item = dict(row)
    item["topic"] = topic
    item["keep"] = keep
    item["reason"] = reason
    item["truncated"] = False
    item["shown_lines"] = shown_lines
    item["verdict_source"] = verdict_source
    return item


def _refresh(row: dict[str, Any], cached: dict[str, Any], topic: str) -> dict[str, Any]:
    return _stamp(
        row,
        topic=topic,
        keep=bool(cached.get("keep")),
        reason=str(cached.get("reason") or "").strip(),
        shown_lines=int(cached.get("shown_lines") or 0),
        verdict_source=str(cached.get("verdict_source") or "llm"),
    )


def _upsert(
    cache_rows: list[dict[str, Any]],
    positions: dict[tuple[str, str], int],
    item: dict[str, Any],
) -> None:
    key = _cache_key(item)
    pos = positions.get(key)
    if pos is None:
        positions[key] = len(cache_rows)
        cache_rows.append(item)
    else:
        cache_rows[pos] = item


def _ask_once(client: Any, model: str, max_tokens: int, prompt: str) -> str:
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=max_tokens,
        )
    except Exception as exc:
        raise _CallFailed(str(exc)) from exc
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise _CallFailed("模型没有返回内容")
    content = (choices[0].message.content or "").strip()
    if not content:
        raise _CallFailed("模型没有给出判定")
    return content


def _judge(client: Any, model: str, max_tokens: int, prompt: str) -> tuple[bool, str]:
    last_call_error = ""
    for attempt in range(2):
        try:
            content = _ask_once(client, model, max_tokens, prompt)
        except _CallFailed as exc:
            last_call_error = str(exc)
            if attempt == 0:
                print("  调用失败，重试一次")
                continue
            raise _CallFailed(last_call_error) from exc
        try:
            return _parse_verdict(content)
        except _BadVerdict:
            if attempt == 0:
                print("  返回不是有效 JSON，重试一次")
                continue
            return False, "判定无效"
    return False, "判定无效"


def run_node_18(**kwargs: Any) -> dict[str, Any]:
    input_path = kwargs.get("input_path") or INPUT_PATH
    judgments_path = kwargs.get("judgments_path") or JUDGMENTS_PATH
    kept_path = kwargs.get("kept_path") or KEPT_PATH
    topic = str(kwargs.get("topic") or get_default("topic") or "").strip()
    node_cfg = get_node_config("node_18") or {}
    # 这个模型会先内部推理再给 JSON。预算太小会把推理用完，正文是空的。
    max_tokens = int(kwargs.get("max_tokens") or node_cfg.get("max_tokens") or 8000)
    timeout = int(kwargs.get("timeout") or node_cfg.get("timeout") or 180)

    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 逐条判定补丁是否贴近 topic")
    print(f"{'=' * 60}")
    if not topic:
        print("没有 topic，不调用模型")
        return {"success": False, "error": "没有 topic", "topic": ""}
    if not os.path.exists(input_path):
        message = f"未找到 {input_path}，请先运行菜单 17"
        print(message)
        return {"success": False, "error": message, "topic": topic}

    useful = _load_jsonl(input_path)
    cache_rows = _load_cache(judgments_path)
    positions = {_cache_key(row): index for index, row in enumerate(cache_rows)}
    template = _load_prompt()

    client = None
    model = ""
    reused = 0
    judged = 0
    failed = 0
    current: list[dict[str, Any]] = []

    for index, row in enumerate(useful, start=1):
        diff = sample_diff(row)
        key = (str(row.get("sha") or ""), topic)
        cached = cache_rows[positions[key]] if key in positions else None
        label = f"{row.get('repository')} {str(row.get('sha') or '')[:8]}"
        if cached and _can_reuse(cached, diff):
            current.append(_refresh(row, cached, topic))
            reused += 1
            continue

        shown_lines = len(diff.splitlines()) if diff.strip() else 0
        if not diff.strip():
            reason = "没有补丁" if not _patch_text(row).strip() else "没有样本语言补丁"
            item = _stamp(
                row,
                topic=topic,
                keep=False,
                reason=reason,
                shown_lines=0,
                verdict_source="no_patch",
            )
            _upsert(cache_rows, positions, item)
            _write_jsonl(judgments_path, cache_rows)
            current.append(item)
            judged += 1
            print(f"  [{index}/{len(useful)}] 丢掉 {label} {reason}")
            continue

        if client is None:
            if OpenAI is None:
                print("未安装 openai，无法判定")
                return {
                    "success": False,
                    "error": "未安装 openai",
                    "topic": topic,
                    "input": len(useful),
                }
            llm_cfg = get_llm_config()
            model = str(llm_cfg.get("model") or "deepseek-v4-flash")
            client = OpenAI(
                api_key=get_llm_api_key(),
                base_url=llm_cfg.get("base_url", "https://api.deepseek.com/v1"),
                timeout=timeout,
            )

        prompt = _render_prompt(template, topic, _title(row), diff)
        try:
            keep, reason = _judge(client, model, max_tokens, prompt)
        except _CallFailed as exc:
            failed += 1
            print(f"  [{index}/{len(useful)}] 调用失败 {label}：{exc}")
            continue

        item = _stamp(
            row,
            topic=topic,
            keep=keep,
            reason=reason,
            shown_lines=shown_lines,
            verdict_source="llm",
        )
        _upsert(cache_rows, positions, item)
        _write_jsonl(judgments_path, cache_rows)
        current.append(item)
        judged += 1
        mark = "留下" if keep else "丢掉"
        print(f"  [{index}/{len(useful)}] {mark} {label} {reason}")

    kept = [row for row in current if row.get("keep")]
    _write_jsonl(judgments_path, cache_rows)
    _write_jsonl(kept_path, kept)

    dropped = [row for row in current if not row.get("keep")]
    print(
        f"输入 {len(useful)} | 留下 {len(kept)} | 丢掉 {len(dropped)} | "
        f"沿用缓存 {reused} | 新判 {judged} | 截断 0 | 调用失败 {failed}"
    )
    for row in dropped:
        print(f"  丢掉 {row.get('repository')} {str(row.get('sha') or '')[:8]} {row.get('reason')}")
    if failed:
        print("调用失败的没有写入缓存，下次运行会重试")
    print(f"写出 {judgments_path}")
    print(f"写出 {kept_path}")
    return {
        "success": failed == 0,
        "topic": topic,
        "input": len(useful),
        "kept": len(kept),
        "dropped": len(dropped),
        "reused": reused,
        "judged": judged,
        "truncated": 0,
        "failed": failed,
        "judgments_file": judgments_path,
        "kept_file": kept_path,
        "error": f"{failed} 条调用失败，下次运行会重试" if failed else "",
    }
