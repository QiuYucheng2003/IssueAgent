# Node 19：把 Node 18 留下的补丁切成改动块，再按 topic 留一块或丢一块。
# 输入 node_18_kept.jsonl。一块是 diff 里的一个 @@ 段，不按行拆。
# 整块与 topic 无关就丢。块里在修 topic，哪怕还夹着别的问题，整块留。
# 判过的块写在 node_19_judgments.jsonl，同一 topic 再跑沿用。
# 至少留下一块的 commit 写入 node_19_kept.jsonl，附上拼好的 filtered_diff。
# 不改 Node 18 的文件，也不覆盖磁盘上的 patch.diff。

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
INPUT_PATH = os.path.join(BASE_DIR, "node_18_kept.jsonl")
JUDGMENTS_PATH = os.path.join(BASE_DIR, "node_19_judgments.jsonl")
KEPT_PATH = os.path.join(BASE_DIR, "node_19_kept.jsonl")
PROMPT_NAME = "node_19_hunk_prompt.txt"


class _BadVerdict(ValueError):
    pass


class _CallFailed(RuntimeError):
    pass


class Hunk:
    def __init__(self, path: str, index: int, lines: list[str]) -> None:
        self.path = path
        self.index = index
        self.lines = lines
        self.header = lines[0] if lines else ""

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def shown_lines(self) -> int:
        return len(self.lines)


class FileDiff:
    def __init__(self, path: str) -> None:
        self.path = path
        self.header: list[str] = []
        self.hunks: list[Hunk] = []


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


def _sample_extensions(row: dict[str, Any]) -> set[str]:
    exts = {_normalize_extension(ext) for ext in (row.get("sample_extensions") or [])}
    exts.discard("")
    return exts


def _diff_path(line: str) -> str:
    match = re.match(r"^diff --git a/(.+?) b/", line)
    return match.group(1) if match else ""


def split_sample_hunks(row: dict[str, Any]) -> list[FileDiff]:
    """样本语言文件里的改动块。一块对应 diff 的一个 @@ 段，含上下文。"""
    exts = _sample_extensions(row)
    text = _patch_text(row)
    if not text.strip() or not exts:
        return []

    files: list[FileDiff] = []
    current: FileDiff | None = None
    in_sample = False
    hunk_lines: list[str] | None = None

    def close_hunk() -> None:
        nonlocal hunk_lines
        if current is None or hunk_lines is None:
            hunk_lines = None
            return
        current.hunks.append(Hunk(current.path, len(current.hunks), hunk_lines))
        hunk_lines = None

    def close_file() -> None:
        nonlocal current
        close_hunk()
        if current is not None and current.hunks:
            files.append(current)
        current = None

    for line in text.splitlines():
        if line.startswith("diff --git "):
            close_file()
            path = _diff_path(line)
            in_sample = _file_extension(path) in exts
            if in_sample:
                current = FileDiff(path)
                current.header.append(line)
            continue
        if not in_sample or current is None:
            continue
        if line.startswith("@@"):
            close_hunk()
            hunk_lines = [line]
            continue
        if hunk_lines is None:
            current.header.append(line)
        else:
            hunk_lines.append(line)
    close_file()
    return files


def render_hunks(files: list[FileDiff], kept: set[tuple[str, int]]) -> str:
    """按原顺序拼回留下的块。一个文件一块都没留，文件头也不留。"""
    out: list[str] = []
    for item in files:
        chosen = [hunk for hunk in item.hunks if (hunk.path, hunk.index) in kept]
        if not chosen:
            continue
        out.extend(item.header)
        for hunk in chosen:
            out.extend(hunk.lines)
    return "\n".join(out)


def _title(row: dict[str, Any]) -> str:
    message = str(row.get("message") or "").replace("\r\n", "\n").replace("\r", "\n")
    line = message.split("\n", 1)[0].strip()
    return line or "（无）"


def _load_prompt() -> str:
    path = os.path.join(get_prompts_dir(), PROMPT_NAME)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _render_prompt(template: str, topic: str, title: str, path: str, hunk: str) -> str:
    return (
        template.replace("@@TOPIC@@", topic)
        .replace("@@TITLE@@", title)
        .replace("@@FILE@@", path)
        .replace("@@HUNK@@", hunk)
    )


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


def _cache_key(row: dict[str, Any]) -> tuple[str, str, str, int, str]:
    return (
        str(row.get("sha") or ""),
        str(row.get("topic") or "").strip(),
        str(row.get("file") or ""),
        int(row.get("hunk_index") or 0),
        str(row.get("hunk_header") or ""),
    )


def _hunk_key(sha: str, topic: str, hunk: Hunk) -> tuple[str, str, str, int, str]:
    return (sha, topic, hunk.path, hunk.index, hunk.header)


def _load_cache(path: str) -> list[dict[str, Any]]:
    """同一 sha、同一 topic、同一块只留文件里最后一条。"""
    unique: dict[tuple[str, str, str, int, str], dict[str, Any]] = {}
    order: list[tuple[str, str, str, int, str]] = []
    for row in _load_jsonl(path):
        key = _cache_key(row)
        if not key[0] or not key[1] or not key[2] or not key[4]:
            continue
        if key not in unique:
            order.append(key)
        unique[key] = row
    return [unique[key] for key in order]


def _can_reuse(cached: dict[str, Any]) -> bool:
    return isinstance(cached.get("keep"), bool) and bool(str(cached.get("reason") or "").strip())


def _stamp(
    row: dict[str, Any],
    hunk: Hunk,
    *,
    topic: str,
    keep: bool,
    reason: str,
    verdict_source: str,
) -> dict[str, Any]:
    return {
        "sha": str(row.get("sha") or ""),
        "topic": topic,
        "repository": row.get("repository") or "",
        "file": hunk.path,
        "hunk_index": hunk.index,
        "hunk_header": hunk.header,
        "keep": keep,
        "reason": reason,
        "shown_lines": hunk.shown_lines,
        "verdict_source": verdict_source,
    }


def _upsert(
    cache_rows: list[dict[str, Any]],
    positions: dict[tuple[str, str, str, int, str], int],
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


def _client(timeout: int) -> tuple[Any, str]:
    if OpenAI is None:
        raise _CallFailed("未安装 openai")
    llm_cfg = get_llm_config()
    model = str(llm_cfg.get("model") or "deepseek-v4-flash")
    client = OpenAI(
        api_key=get_llm_api_key(),
        base_url=llm_cfg.get("base_url", "https://api.deepseek.com/v1"),
        timeout=timeout,
    )
    return client, model


def run_node_19(**kwargs: Any) -> dict[str, Any]:
    input_path = kwargs.get("input_path") or INPUT_PATH
    judgments_path = kwargs.get("judgments_path") or JUDGMENTS_PATH
    kept_path = kwargs.get("kept_path") or KEPT_PATH
    topic = str(kwargs.get("topic") or get_default("topic") or "").strip()
    node_cfg = get_node_config("node_19") or {}
    # 这个模型会先内部推理再给 JSON。预算太小会把推理用完，正文是空的。
    max_tokens = int(kwargs.get("max_tokens") or node_cfg.get("max_tokens") or 8000)
    timeout = int(kwargs.get("timeout") or node_cfg.get("timeout") or 180)

    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 按改动块再切一刀")
    print(f"{'=' * 60}")
    if not topic:
        print("没有 topic，不调用模型")
        return {"success": False, "error": "没有 topic", "topic": ""}
    if not os.path.exists(input_path):
        message = f"未找到 {input_path}，请先运行菜单 18"
        print(message)
        return {"success": False, "error": message, "topic": topic}

    kept_rows = _load_jsonl(input_path)
    cache_rows = _load_cache(judgments_path)
    positions = {_cache_key(row): index for index, row in enumerate(cache_rows)}
    template = _load_prompt()

    client = None
    model = ""
    reused = 0
    judged = 0
    failed = 0
    hunks_total = 0
    hunks_kept = 0
    hunks_dropped = 0
    current: list[dict[str, Any]] = []
    dropped_commits = 0
    incomplete = 0

    for index, row in enumerate(kept_rows, start=1):
        files = split_sample_hunks(row)
        hunks = [hunk for item in files for hunk in item.hunks]
        label = f"{row.get('repository')} {str(row.get('sha') or '')[:8]}"
        if not hunks:
            dropped_commits += 1
            print(f"  [{index}/{len(kept_rows)}] 丢掉 {label} 没有改动块")
            continue

        sha = str(row.get("sha") or "")
        title = _title(row)
        verdicts: list[dict[str, Any]] = []
        commit_failed = False
        for hunk in hunks:
            hunks_total += 1
            key = _hunk_key(sha, topic, hunk)
            cached = cache_rows[positions[key]] if key in positions else None
            place = f"{hunk.path}#{hunk.index}"
            if cached and _can_reuse(cached):
                item = _stamp(
                    row,
                    hunk,
                    topic=topic,
                    keep=bool(cached.get("keep")),
                    reason=str(cached.get("reason") or "").strip(),
                    verdict_source=str(cached.get("verdict_source") or "llm"),
                )
                verdicts.append(item)
                reused += 1
                if item["keep"]:
                    hunks_kept += 1
                else:
                    hunks_dropped += 1
                continue

            if client is None:
                try:
                    client, model = _client(timeout)
                except _CallFailed as exc:
                    print(str(exc))
                    return {
                        "success": False,
                        "error": str(exc),
                        "topic": topic,
                        "input": len(kept_rows),
                    }

            prompt = _render_prompt(template, topic, title, hunk.path, hunk.text)
            try:
                keep, reason = _judge(client, model, max_tokens, prompt)
            except _CallFailed as exc:
                failed += 1
                commit_failed = True
                print(f"  [{index}/{len(kept_rows)}] 调用失败 {label} {place}：{exc}")
                continue

            item = _stamp(
                row,
                hunk,
                topic=topic,
                keep=keep,
                reason=reason,
                verdict_source="llm",
            )
            _upsert(cache_rows, positions, item)
            _write_jsonl(judgments_path, cache_rows)
            verdicts.append(item)
            judged += 1
            if keep:
                hunks_kept += 1
            else:
                hunks_dropped += 1
            mark = "留下" if keep else "丢掉"
            print(f"  [{index}/{len(kept_rows)}] {mark} {label} {place} {reason}")

        if commit_failed or len(verdicts) != len(hunks):
            incomplete += 1
            print(f"  [{index}/{len(kept_rows)}] 未完成 {label}，下次运行会重试失败的块")
            continue

        kept_keys = {
            (item["file"], int(item["hunk_index"]))
            for item in verdicts
            if item.get("keep")
        }
        if not kept_keys:
            dropped_commits += 1
            print(f"  [{index}/{len(kept_rows)}] 整条丢掉 {label} 没有一块贴近 topic")
            continue

        saved = dict(row)
        saved["topic"] = topic
        saved["filtered_diff"] = render_hunks(files, kept_keys)
        saved["hunks_total"] = len(hunks)
        saved["hunks_kept"] = len(kept_keys)
        saved["hunks_dropped"] = len(hunks) - len(kept_keys)
        saved["hunks"] = [
            {
                "file": item["file"],
                "hunk_index": item["hunk_index"],
                "hunk_header": item["hunk_header"],
                "keep": item["keep"],
                "reason": item["reason"],
            }
            for item in verdicts
        ]
        current.append(saved)
        print(
            f"  [{index}/{len(kept_rows)}] 完成 {label} "
            f"留下 {len(kept_keys)}/{len(hunks)} 块"
        )

    _write_jsonl(judgments_path, cache_rows)
    _write_jsonl(kept_path, current)
    print(
        f"输入 {len(kept_rows)} | 留下 {len(current)} | 丢掉 {dropped_commits} | "
        f"未完成 {incomplete} | 改动块 {hunks_total} | 块留下 {hunks_kept} | "
        f"块丢掉 {hunks_dropped} | 沿用缓存 {reused} | 新判 {judged} | 调用失败 {failed}"
    )
    if failed:
        print("调用失败的块没有写入缓存，下次运行会重试")
    print(f"写出 {judgments_path}")
    print(f"写出 {kept_path}")
    return {
        "success": failed == 0,
        "topic": topic,
        "input": len(kept_rows),
        "kept": len(current),
        "dropped": dropped_commits,
        "incomplete": incomplete,
        "hunks": hunks_total,
        "hunks_kept": hunks_kept,
        "hunks_dropped": hunks_dropped,
        "reused": reused,
        "judged": judged,
        "failed": failed,
        "judgments_file": judgments_path,
        "kept_file": kept_path,
        "error": f"{failed} 块调用失败，下次运行会重试" if failed else "",
    }
