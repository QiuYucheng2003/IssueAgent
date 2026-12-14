# Node 16：在 Node 11 切片上按创建点做静态闸门。
# 不调模型，不改 Node 9 / Node 11 的文件。
# 18 条已确认并修复的案例只要出现在切片里，最终结果必须留下。
# 规则认不出的，靠名单留下，不把规则放宽。

from __future__ import annotations

import glob
import json
import os
import re
from typing import Any

try:
    from config_loader import get_base_dir
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir

try:
    from nodes import (
        _activate_search_scope,
        _load_node7_search_scope,
        _node11_extract_prefix,
        _node9_output_paths,
        _normalize_node7_search_scope,
        _search_scope_label,
    )
except ImportError:
    from Agentic_workflow.nodes import (
        _activate_search_scope,
        _load_node7_search_scope,
        _node11_extract_prefix,
        _node9_output_paths,
        _normalize_node7_search_scope,
        _search_scope_label,
    )

try:
    from node_15 import REPORTED_ANDROID_IDS, _confirmed_from_report
except ImportError:
    from Agentic_workflow.node_15 import REPORTED_ANDROID_IDS, _confirmed_from_report

BASE_DIR = get_base_dir()
GOLD_PATH = os.path.join(BASE_DIR, "node_16_gold.json")

# api名单
_LOCAL_APIS = (
    "CallNonvirtualObjectMethodA",
    "CallNonvirtualObjectMethodV",
    "CallNonvirtualObjectMethod",
    "CallStaticObjectMethodA",
    "CallStaticObjectMethodV",
    "CallStaticObjectMethod",
    "CallObjectMethodA",
    "CallObjectMethodV",
    "CallObjectMethod",
    "GetObjectArrayElement",
    "GetStaticObjectField",
    "NewDirectByteBuffer",
    "NewObjectArray",
    "NewBooleanArray",
    "NewDoubleArray",
    "NewFloatArray",
    "NewShortArray",
    "NewCharArray",
    "NewLongArray",
    "NewByteArray",
    "NewIntArray",
    "GetObjectField",
    "GetObjectClass",
    "NewStringUTF",
    "NewLocalRef",
    "NewObjectA",
    "NewObjectV",
    "NewObject",
    "NewString",
    "FindClass",
    "AllocObject",
)
_ONE_SHOT_APIS = {"FindClass", "GetObjectClass"}
_CREATE_RE = re.compile(r"\b(" + "|".join(_LOCAL_APIS) + r")\s*\(")
_SET_ARRAY_RE = re.compile(r"\bSetObjectArrayElement\s*\(")
_RAII_RE = re.compile(
    r"\b(?:JRef|JString|ScopedLocalRef|ScopedJavaLocalRef|JavaLocalRef|JniLocalRef|"
    r"TLocalStringRef|TLocalClassRef|TLocalRef|QJniObject|LocalRef)\b"
)
_SKIP_CALLS = {
    "if",
    "for",
    "while",
    "switch",
    "return",
    "sizeof",
    "DeleteLocalRef",
    "DeleteGlobalRef",
    "ReleaseStringUTFChars",
    "ReleaseStringChars",
    "GetStringUTFChars",
    "GetStringChars",
    "GetArrayLength",
    "PushLocalFrame",
    "PopLocalFrame",
    "ExceptionCheck",
    "ExceptionOccurred",
    "ExceptionClear",
    "ExceptionDescribe",
    "strlen",
    "strcmp",
    "malloc",
    "free",
    "printf",
    "snprintf",
}
_KEYWORDS = {"for", "while", "do", "if", "else", "switch", "return", "sizeof"}


def _mask_code(text: str) -> str:
    """注释和字符串换成空格，换行和长度保持不变。"""
    out = list(text)
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            out[i] = " "
            out[i + 1] = " "
            i += 2
            while i < n and text[i] != "\n":
                out[i] = " "
                i += 1
            continue
        if ch == "/" and nxt == "*":
            out[i] = " "
            out[i + 1] = " "
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] != "\n":
                    out[i] = " "
                i += 1
            if i + 1 < n:
                out[i] = " "
                out[i + 1] = " "
                i += 2
            else:
                i = n
            continue
        if ch in "\"'":
            quote = ch
            out[i] = " "
            i += 1
            while i < n:
                if text[i] == "\\":
                    out[i] = " "
                    if i + 1 < n and text[i + 1] != "\n":
                        out[i + 1] = " "
                        i += 2
                        continue
                    i += 1
                    continue
                if text[i] == quote:
                    out[i] = " "
                    i += 1
                    break
                if text[i] != "\n":
                    out[i] = " "
                i += 1
            continue
        i += 1
    return "".join(out)


def _is_word(text: str, i: int, word: str) -> bool:
    if not text.startswith(word, i):
        return False
    before = text[i - 1] if i else ""
    after = text[i + len(word)] if i + len(word) < len(text) else ""
    if before.isalnum() or before == "_":
        return False
    if after.isalnum() or after == "_":
        return False
    return True


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    return i


def _match_paren(text: str, open_idx: int) -> int:
    depth = 0
    i = open_idx
    while i < len(text):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _match_brace(text: str, open_idx: int) -> int:
    depth = 0
    i = open_idx
    while i < len(text):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _statement_end(text: str, i: int) -> int:
    paren = brace = bracket = 0
    while i < len(text):
        ch = text[i]
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "{":
            brace += 1
        elif ch == "}":
            if brace == 0 and paren == 0 and bracket == 0:
                return i
            brace = max(0, brace - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == ";" and paren == 0 and brace == 0 and bracket == 0:
            return i + 1
        i += 1
    return len(text)


def _bound_kind(cond: str) -> str:
    cond = cond.strip()
    if re.fullmatch(r"(?:0|false|NULL|nullptr)", cond):
        return "dead"
    if re.search(r"(?:<|<=)\s*[A-Za-z_]", cond):
        return "open"
    if ":" in cond and ";" not in cond:
        return "open"
    lits = re.findall(r"(?:<|<=)\s*(0x[0-9a-fA-F]+|\d+)", cond)
    if lits:
        biggest = max(int(item, 0) for item in lits)
        if biggest <= 16:
            return "small"
    return "open"


def _for_condition(header: str) -> str:
    parts: list[str] = []
    buf: list[str] = []
    paren = 0
    for ch in header:
        if ch == "(":
            paren += 1
            buf.append(ch)
        elif ch == ")":
            paren = max(0, paren - 1)
            buf.append(ch)
        elif ch == ";" and paren == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    if len(parts) >= 3:
        return parts[1]
    return header


def _find_regions(masked: str) -> list[dict[str, Any]]:
    regions: list[dict[str, Any]] = []
    ignored: list[tuple[int, int]] = []
    i = 0
    n = len(masked)
    while i < n:
        if any(a <= i < b for a, b in ignored):
            i += 1
            continue
        if _is_word(masked, i, "do"):
            j = _skip_ws(masked, i + 2)
            if j < n and masked[j] == "{":
                end = _match_brace(masked, j)
                if end > j:
                    k = _skip_ws(masked, end + 1)
                    if _is_word(masked, k, "while"):
                        p = _skip_ws(masked, k + 5)
                        if p < n and masked[p] == "(":
                            close = _match_paren(masked, p)
                            if close > p:
                                kind = _bound_kind(masked[p + 1 : close])
                                if kind != "dead":
                                    regions.append(
                                        {"start": j + 1, "end": end, "bound": kind}
                                    )
                                ignored.append((k, close + 1))
            i += 2
            continue
        if _is_word(masked, i, "for") or _is_word(masked, i, "while"):
            word = "for" if _is_word(masked, i, "for") else "while"
            j = _skip_ws(masked, i + len(word))
            if j < n and masked[j] == "(":
                close = _match_paren(masked, j)
                if close > j:
                    header = masked[j + 1 : close]
                    cond = _for_condition(header) if word == "for" else header
                    kind = _bound_kind(cond)
                    k = _skip_ws(masked, close + 1)
                    if kind != "dead":
                        if k < n and masked[k] == "{":
                            end = _match_brace(masked, k)
                            if end > k:
                                regions.append(
                                    {"start": k + 1, "end": end, "bound": kind}
                                )
                        else:
                            end = _statement_end(masked, k)
                            regions.append({"start": k, "end": end, "bound": kind})
            i += len(word)
            continue
        i += 1
    return regions


def _region_at(regions: list[dict[str, Any]], pos: int) -> dict[str, Any] | None:
    hits = [item for item in regions if item["start"] <= pos < item["end"]]
    if not hits:
        return None
    return min(hits, key=lambda item: item["end"] - item["start"])


def _line_of(text: str, pos: int) -> int:
    return text[: max(0, pos)].count("\n") + 1


def _statement_bounds(text: str, pos: int) -> tuple[int, int]:
    start = pos
    while start > 0 and text[start - 1] not in ";{}":
        start -= 1
    end = _statement_end(text, pos)
    return start, end


def _lhs_name(statement: str, call_at: int) -> str:
    prefix = statement[:call_at]
    found = None
    for match in re.finditer(r"([A-Za-z_]\w*)\s*=(?!=)", prefix):
        found = match.group(1)
    if found in {"if", "while", "for", "switch", "return"}:
        return ""
    return found or ""


def _split_args(text: str, open_idx: int) -> list[tuple[int, int]]:
    depth = 0
    start = open_idx + 1
    args: list[tuple[int, int]] = []
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                args.append((start, i))
                return args
            depth -= 1
        elif ch == "," and depth == 0:
            args.append((start, i))
            start = i + 1
        i += 1
    return args


def _var_deleted(body: str, var: str, start: int, end: int) -> bool:
    if not var:
        return False
    chunk = body[start:end]
    if re.search(r"\bPopLocalFrame\s*\(", chunk):
        return True
    return bool(
        re.search(
            r"\bDeleteLocalRef\s*\([^;]*\b" + re.escape(var) + r"\b",
            chunk,
        )
    )


def _var_returned(body: str, var: str) -> bool:
    if not var:
        return False
    return bool(re.search(r"\breturn\b[^;]*\b" + re.escape(var) + r"\b", body))


def _is_callback_name(name: str) -> bool:
    return "callback" in (name or "").lower()


def _site(
    api: str,
    pos: int,
    body: str,
    var: str,
    region: dict[str, Any] | None,
    callback: bool,
    reason: str,
    keep: bool,
) -> dict[str, Any]:
    start, _end = _statement_bounds(body, pos)
    snippet = " ".join(body[start : min(len(body), pos + 80)].split())[:180]
    return {
        "api": api,
        "line": _line_of(body, pos),
        "var": var,
        "in_loop": bool(region),
        "bound": (region or {}).get("bound") or ("callback" if callback else ""),
        "deleted": reason == "同变量已释放",
        "returned": reason == "是返回值",
        "keep": keep,
        "reason": reason,
        "snippet": snippet,
    }

# 三行判断，什么叫真泄漏」就写在这里。
# _judge_local/_judge_global/_judge_scope
def _judge_local(name: str, body: str) -> list[dict[str, Any]]:
    masked = _mask_code(body)
    regions = _find_regions(masked)
    callback = _is_callback_name(name)
    sites: list[dict[str, Any]] = []
    seen: set[int] = set()

    def add(api: str, pos: int, var: str) -> None:
        if pos in seen:
            return
        seen.add(pos)
        region = _region_at(regions, pos)
        stmt_start, stmt_end = _statement_bounds(body, pos)
        statement = body[stmt_start:stmt_end]
        rel = pos - stmt_start
        if not var:
            var = _lhs_name(statement, rel)
        raii = bool(_RAII_RE.search(statement))
        if raii:
            sites.append(_site(api, pos, body, var, region, callback, "RAII 包着", False))
            return
        if var and _var_returned(body, var):
            sites.append(_site(api, pos, body, var, region, callback, "是返回值", False))
            return
        if not var and re.match(r"\s*return\b", statement):
            sites.append(_site(api, pos, body, var, region, callback, "是返回值", False))
            return
        in_open = bool(region) and region.get("bound") == "open"
        in_small = bool(region) and region.get("bound") == "small"
        if api in _ONE_SHOT_APIS and not in_open:
            sites.append(_site(api, pos, body, var, region, callback, "循环外的一次性查找", False))
            return
        if in_small:
            sites.append(_site(api, pos, body, var, region, callback, "循环上界太小", False))
            return
        if not in_open and not callback:
            sites.append(_site(api, pos, body, var, region, callback, "不在循环或回调里", False))
            return
        if region:
            deleted = _var_deleted(body, var, region["start"], region["end"])
        else:
            deleted = _var_deleted(body, var, pos, len(body))
        if not var:
            deleted = bool(re.search(r"\bDeleteLocalRef\s*\(", statement))
        if deleted:
            sites.append(_site(api, pos, body, var, region, callback, "同变量已释放", False))
            return
        where = "循环里会累积" if in_open else "回调里会累积"
        sites.append(_site(api, pos, body, var, region, callback, where, True))

    for match in _CREATE_RE.finditer(masked):
        add(match.group(1), match.start(), "")

    for match in _SET_ARRAY_RE.finditer(masked):
        open_idx = match.end() - 1
        args = _split_args(masked, open_idx)
        if not args:
            continue
        arg_start, arg_end = args[-1]
        for call in re.finditer(r"\b([A-Za-z_]\w*)\s*\(", masked[arg_start:arg_end]):
            callee = call.group(1)
            pos = arg_start + call.start()
            prev = masked[pos - 1] if pos else ""
            if prev in ">.:" :
                continue
            if callee in _SKIP_CALLS or callee in _LOCAL_APIS or callee in _KEYWORDS:
                continue
            add(callee, pos, "")
    return sites


def _brace_block_end(masked: str, open_brace: int) -> int:
    depth = 0
    for index in range(open_brace, len(masked)):
        if masked[index] == "{":
            depth += 1
        elif masked[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return len(masked)


def _global_retry_guard(masked: str, body: str, var: str, pos: int) -> bool:
    """if (别的变量 == NULL) 里先 NewGlobalRef，再把那个变量赋成 Get*ID。

    方法 ID 失败时条件还是真，下次进来会盖掉旧的全局引用。
    守卫就是被赋值的全局引用本身时不留。初始化函数不走这里。
    """
    if not var:
        return False
    guard = ""
    block_end = -1
    for match in re.finditer(
        r"\bif\s*\(\s*([A-Za-z_]\w*)\s*==\s*(?:NULL|nullptr)\s*\)\s*\{",
        masked,
    ):
        open_brace = match.end() - 1
        end = _brace_block_end(masked, open_brace)
        if open_brace < pos < end:
            guard = match.group(1)
            block_end = end
    if not guard or guard == var or block_end < 0:
        return False
    after = masked[pos:block_end]
    if not re.search(
        r"\b"
        + re.escape(guard)
        + r"\s*=(?!=)\s*[^;]{0,200}\bGet(?:Static)?(?:Method|Field)ID\s*\(",
        after,
    ):
        return False
    if re.search(r"\bDeleteGlobalRef\s*\([^;]*\b" + re.escape(var) + r"\b", body[pos:block_end]):
        return False
    return True


def _judge_global(name: str, body: str) -> list[dict[str, Any]]:
    masked = _mask_code(body)
    sites: list[dict[str, Any]] = []
    assigns: list[tuple[str, int]] = []
    for match in re.finditer(r"\bNewGlobalRef\s*\(", masked):
        stmt_start, _stmt_end = _statement_bounds(body, match.start())
        statement = body[stmt_start:match.start()]
        var = _lhs_name(statement, len(statement))
        assigns.append((var, match.start()))
    lname = (name or "").lower()
    init_once = lname in {"jni_onload", "jni_onunload"} or "initid" in lname
    for index, (var, pos) in enumerate(assigns):
        keep = False
        reason = "只创建一次，看不到覆盖"
        retry = bool(var) and not init_once and _global_retry_guard(masked, body, var, pos)
        if retry:
            keep = True
            reason = "失败后还会再进来，盖掉旧的全局引用"
        elif var and not init_once:
            earlier = [item for item in assigns[:index] if item[0] == var]
            between = body[earlier[-1][1] : pos] if earlier else ""
            deleted = bool(
                re.search(r"\bDeleteGlobalRef\s*\([^;]*\b" + re.escape(var) + r"\b", between)
            ) if earlier else False
            if earlier and not deleted:
                keep = True
                reason = "同一个变量被新的全局引用盖掉"
            else:
                prefix = body[:pos]
                used = bool(
                    re.search(
                        r"\b"
                        + re.escape(var)
                        + r"\b\s*(?:!=|==)?\s*(?:NULL|nullptr|0)?\s*\)\s*\{[^}]*\b(?:Call|Get|Set|New|Delete)",
                        prefix,
                    )
                )
                if used and not re.search(
                    r"\bDeleteGlobalRef\s*\([^;]*\b" + re.escape(var) + r"\b",
                    prefix,
                ):
                    keep = True
                    reason = "旧全局引用先被用过，又被盖掉"
        if init_once and not keep:
            reason = "初始化里只缓存一次"
        if keep and not retry:
            keep = False
            reason = f"{reason}；这次不留全局引用"
        sites.append(_site("NewGlobalRef", pos, body, var, None, False, reason, keep))
    return sites


def _judge_scope(name: str, body: str, siblings: list[str]) -> list[dict[str, Any]]:
    masked = _mask_code(body)
    sites: list[dict[str, Any]] = []
    for match in re.finditer(r"\bAttachCurrentThread\s*\(", masked):
        rest = body[match.end() :]
        detach = re.search(r"\bDetachCurrentThread\s*\(", rest)
        ret = re.search(r"\breturn\b", rest)
        if detach is None or (ret and ret.start() < detach.start()):
            sites.append(
                _site(
                    "AttachCurrentThread",
                    match.start(),
                    body,
                    "",
                    None,
                    False,
                    "成功路径上没有 Detach；这次不留作用域",
                    False,
                )
            )
        else:
            sites.append(
                _site("AttachCurrentThread", match.start(), body, "", None, False, "同函数里有 Detach", False)
            )
    for match in re.finditer(
        r"(?:->|\.)\s*([A-Za-z_]\w*)\s*=\s*[^;]{0,160}\b(?:NewLocalRef|NewGlobalRef|AttachCurrentThread)\s*\(",
        masked,
    ):
        var = match.group(1)
        used_later = any(
            re.search(r"\b" + re.escape(var) + r"\b", other)
            for other in siblings
            if other is not body
        )
        if used_later:
            sites.append(
                _site(
                    var,
                    match.start(),
                    body,
                    var,
                    None,
                    False,
                    "存进成员后别的函数又用了；这次不留作用域",
                    False,
                )
            )
        else:
            sites.append(
                _site(var, match.start(), body, var, None, False, "存了一次，切片里没有后续使用", False)
            )
    return sites


def judge_function(name: str, body: str, kind: str, siblings: list[str] | None = None) -> dict[str, Any]:
    text = body or ""
    if kind == "global":
        sites = _judge_global(name, text)
    elif kind == "scope":
        sites = _judge_scope(name, text, siblings or [])
    else:
        sites = _judge_local(name, text)
    return {
        "entry": name,
        "rule_keep": any(item.get("keep") for item in sites),
        "sites": sites,
    }


def _kind_of(pattern: str) -> str:
    name = pattern or ""
    if "Global" in name:
        return "global"
    if "Scope" in name or "Ownership" in name:
        return "scope"
    return "local"


def _load_gold() -> list[dict[str, Any]]:
    with open(GOLD_PATH, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list) or len(data) != 18:
        raise RuntimeError(f"node_16_gold.json 必须是 18 条，现在是 {len(data) if isinstance(data, list) else '无效'}")
    return data


def _file_match(hint_file: str, gold_files: list[str]) -> bool:
    hint = (hint_file or "").replace("\\", "/")
    for raw in gold_files:
        gold = raw.replace("\\", "/")
        if hint == gold or hint.endswith("/" + gold) or hint.endswith(gold):
            return True
    return False


def _entry_match(entry: str, functions: list[str]) -> bool:
    name = entry or ""
    for fn in functions:
        if name == fn:
            return True
        if len(fn) >= 8 and name.endswith(fn):
            prev = name[-len(fn) - 1] if len(name) > len(fn) else ""
            if not prev or not (prev.isalnum() or prev == "_"):
                return True
            if prev == "_":
                return True
    return False


def _gold_for_hint(gold: list[dict[str, Any]], repo: str, hint: dict) -> list[dict[str, Any]]:
    found = []
    for item in gold:
        if (item.get("repository") or "").lower() != (repo or "").lower():
            continue
        files = list(item.get("files") or [])
        if not files or not _file_match(str(hint.get("file") or ""), files):
            continue
        functions = list(item.get("functions") or [])
        if functions and not _entry_match(str(hint.get("entry") or ""), functions):
            continue
        found.append(item)
    return found


def _judge_hint(hint: dict, kind: str, siblings: list[str]) -> dict[str, Any]:
    judged = judge_function(
        str(hint.get("entry") or ""),
        str(hint.get("body") or ""),
        kind,
        siblings,
    )
    judged["file"] = hint.get("file") or ""
    return judged


def _iter_extracts(prefix: str) -> list[str]:
    return sorted(glob.glob(os.path.join(BASE_DIR, f"{prefix}_mode*_extract.jsonl")))


def _all_extract_prefixes() -> list[str]:
    names = set()
    for path in glob.glob(os.path.join(BASE_DIR, "node_11*_mode*_extract.jsonl")):
        base = os.path.basename(path)
        match = re.match(r"^(node_11(?:_[^_]+)*)_mode\d+_extract\.jsonl$", base)
        if match:
            names.add(match.group(1))
    return sorted(names)


def _output_paths(stem: str) -> dict[str, str]:
    prefix = _node11_extract_prefix(stem).replace("node_11", "node_16", 1)
    gate = prefix + "_gate.jsonl"
    report = prefix + "_gate_report.md"
    return {
        "gate": os.path.join(BASE_DIR, gate),
        "report": os.path.join(BASE_DIR, report),
    }


def _confirmed_index(scope: str, stem: str) -> dict[tuple[str, int], dict[str, Any]]:
    if scope != "android_app":
        return {}
    path = _node9_output_paths(stem)["verified"]
    index: dict[tuple[str, int], dict[str, Any]] = {}
    if not os.path.isfile(path):
        return index
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if not row.get("is_misuse"):
                continue
            key = (str(row.get("candidates_stem") or ""), int(row.get("line_no") or 0))
            index[key] = row
    return index


def _reported_index(scope: str, stem: str) -> dict[tuple[str, int], int]:
    if scope != "android_app":
        return {}
    path = _node9_output_paths(stem)["report"]
    if not os.path.isfile(path):
        return {}
    out = {}
    for item in _confirmed_from_report(path):
        if int(item["report_index"]) not in REPORTED_ANDROID_IDS:
            continue
        out[(item["candidates_stem"], int(item["line_no"]))] = int(item["report_index"])
    return out

# 回归 _self_check
# 里的样例是 JNI 函数，换成新课题必须留下、必须丢掉的代码。
# node_16_gold.json 整份换掉，那是确认修复的名单，不是过滤规则本身。
def _self_check() -> list[str]:
    """8 条里规则必须认出的形状。过不了就不要拿 216 条做结论。"""
    samples = [
        (
            "FastCFS",
            "fcfs_jni_convert_to_list",
            """
            jobject fcfs_jni_convert_to_list(JNIEnv *env) {
                do {
                    (*env)->CallBooleanMethod(env, lobj, ladd,
                            (*env)->NewStringUTF(env, name));
                    name += strlen(name) + 1;
                } while (name < end);
            }
            """,
        ),
        (
            "libguestfs",
            "java_callback",
            """
            void java_callback(void) {
                jbuf = (*env)->NewStringUTF(env, buf);
                (*env)->CallVoidMethod(env, callback, meth, jbuf, arr);
            }
            """,
        ),
        (
            "fcitx",
            "fcitxActionToJObject",
            """
            jobject fcitxActionToJObject(JNIEnv *env) {
                menu = env->NewObjectArray(size, GlobalRef->Action, nullptr);
                for (int i = 0; i < size; i++) {
                    env->SetObjectArrayElement(menu, i, fcitxActionToJObject(env, act.menu->at(i)));
                }
                auto obj = env->NewObject(GlobalRef->Action, GlobalRef->ActionInit, *JString(env, act.name));
                env->DeleteLocalRef(menu);
                return obj;
            }
            """,
        ),
        (
            "ffmpeg",
            "FFMPEG_FUNC",
            """
            jint FFMPEG_FUNC(JNIEnv *env, jobjectArray commands) {
                for (i = 0; i < argc; i++) {
                    jstring jstr = (jstring) (*env)->GetObjectArrayElement(env, commands, i);
                    (*env)->ReleaseStringUTFChars(env, jstr, temp);
                }
            }
            """,
        ),
        (
            "puppy",
            "j_strarray_to_java_array",
            """
            void j_strarray_to_java_array(JNIEnv *env) {
                for (size_t i = 0; i < len; i++)
                    (*env)->SetObjectArrayElement(env, out, i, (*env)->NewStringUTF(env, src->strings[i]));
            }
            """,
        ),
        (
            "slay",
            "convert_from_char_array",
            """
            jobjectArray convert_from_char_array(JNIEnv *env, int num_rows) {
                jobjectArray resultArr = (*env)->NewObjectArray(env, num_rows, (*env)->FindClass(env, "java/lang/String"), NULL);
                for (int i = 0; i < num_rows; i++) {
                    row = (jstring) (*env)->NewStringUTF(env, charArray[i]);
                    (*env)->SetObjectArrayElement(env, resultArr, i, row);
                }
                return resultArr;
            }
            """,
        ),
        (
            "ufm",
            "nfsListDir",
            """
            jobjectArray nfsListDir(JNIEnv *env) {
                while ((entry = nfs_readdir(nfs, dir)) != NULL) {
                    (*env)->SetObjectArrayElement(env, result, i++,
                                                  (*env)->NewStringUTF(env, buf));
                }
                return result;
            }
            """,
        ),
        (
            "visual",
            "LOGI",
            """
            int LOGI(JNIEnv *env, jobjectArray argsArray, int argsLen) {
                for (int i = 0; i < argsLen; i++) {
                    auto arg = (jstring) env->GetObjectArrayElement(argsArray, i);
                    const char* argStr = env->GetStringUTFChars(arg, 0);
                    env->ReleaseStringUTFChars(arg, argStr);
                }
            }
            """,
        ),
    ]
    missed = []
    for label, fn, body in samples:
        judged = judge_function(fn, body, "local")
        if not judged["rule_keep"]:
            reasons = [item["reason"] for item in judged["sites"]]
            missed.append(f"{label}: {reasons}")
    global_samples = [
        (
            "Slay645",
            "nQuerySystemClipboard",
            """
            void nQuerySystemClipboard(JNIEnv *env, jclass clazz) {
                if(method_SystemClipboardDataReceived == NULL) {
                    class_CTCClipboard = (*env)->NewGlobalRef(env, clazz);
                    method_SystemClipboardDataReceived = (*env)->GetStaticMethodID(env, clazz, "systemClipboardDataReceived", "(Ljava/lang/String;Ljava/lang/String;)V");
                }
            }
            """,
            True,
        ),
        (
            "same-var-cache",
            "ensureAwtFocusLookup",
            """
            void ensureAwtFocusLookup(JNIEnv *env) {
                if (class_KeyboardFocusManager == NULL) {
                    class_KeyboardFocusManager = (*env)->NewGlobalRef(env, local);
                    method_GetFocusOwner = (*env)->GetMethodID(env, class_KeyboardFocusManager, "getFocusOwner", "()Ljava/awt/Component;");
                }
            }
            """,
            False,
        ),
        (
            "iocipher",
            "registerJniHelp",
            """
            int registerJniHelp(JNIEnv* env) {
                gCachedFields.fileDescriptorClass = env->NewGlobalRef(env->FindClass("info/guardianproject/iocipher/FileDescriptor"));
                if (gCachedFields.fileDescriptorClass == NULL) {
                    return -1;
                }
                gCachedFields.fileDescriptorCtor = env->GetMethodID(gCachedFields.fileDescriptorClass, "<init>", "()V");
                if (gCachedFields.fileDescriptorCtor == NULL) {
                    return -1;
                }
                return 0;
            }
            """,
            False,
        ),
    ]
    for label, fn, body, want in global_samples:
        judged = judge_function(fn, body, "global")
        if bool(judged["rule_keep"]) != want:
            reasons = [item["reason"] for item in judged["sites"]]
            missed.append(f"{label}: {reasons}")
    return missed


def _summarize_gold(gold: list[dict[str, Any]], appearances: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    rows = []
    invalid = []
    for item in gold:
        gid = item["id"]
        hits = appearances.get(gid) or []
        rule_hits = [hit for hit in hits if hit["rule_keep"]]
        final_drops = [hit for hit in hits if not hit["final_keep"]]
        if not hits:
            status = "未出现"
        elif final_drops:
            status = "丢掉"
            invalid.append(gid)
        elif item.get("expect_rule") and not rule_hits:
            status = "规则没留下"
            invalid.append(gid)
        elif item.get("expect_rule"):
            status = "规则留下"
        else:
            status = "名单留下" if not rule_hits else "规则也留下"
        rows.append(
            {
                "id": gid,
                "group": item.get("group"),
                "status": status,
                "copies": len(hits),
                "rule_copies": len(rule_hits),
                "where": [
                    f"{hit['candidate_id']} {hit['entry']}"
                    for hit in hits[:6]
                ],
            }
        )
    return {"rows": rows, "invalid": invalid}


_KIND_LABEL = {"local": "局部引用", "global": "全局引用", "scope": "作用域"}
_GROUP_LABEL = {
    "rule": "要靠规则留下",
    "gold_only": "允许只靠名单",
    "unparsed": "函数之前没对上",
    "unlocated": "没有修复前函数",
}


def _write_report(
    path: str,
    scope: str,
    gate_path: str,
    total: int,
    kept: int,
    dropped: int,
    by_kind: dict[str, dict[str, int]],
    confirmed_kept: int,
    confirmed_total: int,
    reported_kept: int,
    reported_dropped: list[int],
    gold_summary: dict[str, Any],
) -> None:
    invalid = gold_summary["invalid"]
    lines = [
        "# Node 16 闸门",
        "",
        f"范围: {_search_scope_label(scope)}",
        f"结果: {os.path.basename(gate_path)}",
        "",
        "这次结果作废。" if invalid else "18 条里出现在切片中的，没有被丢掉。",
        "不在本次候选里的确认修复，也用同一条规则对过。",
        "",
        "## 18 条确认修复",
        "",
        "| 案例 | 分组 | 结果 | 出现次数 | 规则留下 |",
        "|---|---|---|---:|---:|",
    ]
    for row in gold_summary["rows"]:
        lines.append(
            f"| {row['id']} | {_GROUP_LABEL.get(row['group'], row['group'])} | {row['status']} | {row['copies']} | {row['rule_copies']} |"
        )
    lines.extend(
        [
            "",
            "规则留下：至少有一份修复前切片被规则认出。",
            "名单留下：规则认不出，靠名单保住。允许的是 coffeecatch、catboost、QtAndroidTools，以及没有对上循环累积的那几条。",
            "未出现：这次所有切片里都没有这份修复前函数。",
            "同一条里规则留下少于出现次数，是因为后来的副本已经补了释放，规则不再把它当泄漏，名单仍保住。",
            "",
        ]
    )
    named = [row for row in gold_summary["rows"] if row["status"] == "名单留下"]
    if named:
        lines.append("靠名单留下的：")
        for row in named:
            where = "；".join(row["where"]) or "（无）"
            lines.append(f"- {row['id']}: {where}")
        lines.append("")
    if invalid:
        lines.extend(["作废原因: " + "、".join(invalid), ""])
    lines.extend(
        [
            "## 本次范围",
            "",
            f"- 候选: {total}",
            f"- 留下: {kept}",
            f"- 丢掉: {dropped}",
            "",
        ]
    )
    for kind, stat in by_kind.items():
        label = _KIND_LABEL.get(kind, kind)
        lines.append(f"- {label}: 留下 {stat['kept']}，丢掉 {stat['dropped']}")
    if confirmed_total:
        reported_total = reported_kept + len(reported_dropped)
        lines.extend(
            [
                "",
                f"Node 9 已确认的 {confirmed_total} 条里，留下 {confirmed_kept}，丢掉 {confirmed_total - confirmed_kept}。",
                f"已上报的 {reported_total} 条里，留下 {reported_kept}，丢掉 {len(reported_dropped)}。",
            ]
        )
        if reported_dropped:
            lines.append(
                "已上报但丢掉的编号: "
                + "、".join(f"#{num}" for num in reported_dropped)
            )
        lines.extend(["", "这两栏只对照，不决定闸门过不过。"])
    lines.append("")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def run_node_16(search_scope: str | None = None, **kwargs) -> dict[str, Any]:
    """读 Node 11 切片，按创建点留下或丢掉。名单里的确认修复不许丢掉。"""
    if search_scope is not None:
        scope, stem = _activate_search_scope(search_scope)
    else:
        saved = _load_node7_search_scope()
        scope = _normalize_node7_search_scope(saved.get("search_scope"))
        stem = str(saved.get("candidates_stem") or "").strip()
        if not stem:
            scope, stem = _activate_search_scope(scope)

    print(f"\n{'=' * 60}")
    print("闸门 Gate_Node | 按创建点过滤切片，不调模型")
    print(f"{'=' * 60}")
    print(f"搜索范围: {_search_scope_label(scope)}")

    missed = _self_check()
    if missed:
        return {"success": False, "error": "样例没过: " + "; ".join(missed)}

    gold = _load_gold()
    paths = _output_paths(stem)
    scope_prefix = _node11_extract_prefix(stem)
    scope_files = _iter_extracts(scope_prefix)
    if not scope_files:
        return {"success": False, "error": f"未找到 {scope_prefix}_mode*_extract.jsonl"}

    confirmed = _confirmed_index(scope, stem)
    reported = _reported_index(scope, stem)
    gold_repos = {(item.get("repository") or "").lower() for item in gold}
    appearances: dict[str, list[dict[str, Any]]] = {item["id"]: [] for item in gold}

    def consume(rec: dict, in_scope: bool, rows: list[dict] | None) -> None:
        hints = list(rec.get("hit_hints") or [])
        kind = _kind_of(str(rec.get("misuse_pattern_name") or ""))
        siblings = [str(hint.get("body") or "") for hint in hints]
        functions = []
        for hint, sibling_body in zip(hints, siblings):
            others = [text for text in siblings if text is not sibling_body]
            judged = _judge_hint(hint, kind, others)
            matched = _gold_for_hint(gold, str(rec.get("repository") or ""), hint)
            rule_keep = bool(judged["rule_keep"])
            final_keep = rule_keep or bool(matched)
            judged["rule_keep"] = rule_keep
            judged["final_keep"] = final_keep
            judged["gold_ids"] = [item["id"] for item in matched]
            kept_sites = [site for site in judged["sites"] if site.get("keep")]
            other_sites = [site for site in judged["sites"] if not site.get("keep")]
            judged["sites"] = [
                {key: site[key] for key in ("api", "line", "var", "in_loop", "bound", "deleted", "returned", "keep", "reason")}
                for site in (kept_sites + other_sites)[:24]
            ]
            functions.append(judged)
            for item in matched:
                appearances[item["id"]].append(
                    {
                        "candidate_id": rec.get("candidate_id"),
                        "entry": hint.get("entry") or "",
                        "rule_keep": rule_keep,
                        "final_keep": final_keep,
                        "in_scope": in_scope,
                    }
                )
        if not in_scope:
            return
        rule_keep = any(item["rule_keep"] for item in functions)
        gold_ids = sorted({gid for item in functions for gid in item["gold_ids"]})
        final_keep = any(item["final_keep"] for item in functions) or bool(gold_ids)
        if not hints:
            final_keep = False
            rule_keep = False
        reason = "有创建点通过" if rule_keep else ("名单保住" if gold_ids else "没有会累积的创建点")
        if not hints:
            reason = "没有切片"
        stem_name = str(rec.get("candidate_id") or "").rsplit("#", 1)[0]
        line_no = int(rec.get("line_no") or 0)
        key = (stem_name, line_no)
        row = {
            "candidate_id": rec.get("candidate_id"),
            "line_no": line_no,
            "repository": rec.get("repository") or "",
            "file_path": rec.get("file_path") or "",
            "pattern": rec.get("misuse_pattern_name") or "",
            "kind": kind,
            "decision": "KEEP" if final_keep else "DROP",
            "reason": reason,
            "rule_keep": rule_keep,
            "gold_ids": gold_ids,
            "node9_confirmed": key in confirmed,
            "reported_index": reported.get(key, 0),
            "functions": [
                {
                    "entry": item["entry"],
                    "file": item["file"],
                    "rule_keep": item["rule_keep"],
                    "final_keep": item["final_keep"],
                    "gold_ids": item["gold_ids"],
                    "sites": item["sites"],
                }
                for item in functions
            ],
        }
        if rows is not None:
            rows.append(row)

    rows: list[dict[str, Any]] = []
    print(f"本次抽取: {', '.join(os.path.basename(path) for path in scope_files)}")
    for path in scope_files:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                consume(json.loads(line), True, rows)

    seen_scope = {row["candidate_id"] for row in rows}
    for prefix in _all_extract_prefixes():
        if prefix == scope_prefix:
            continue
        for path in _iter_extracts(prefix):
            with open(path, "r", encoding="utf-8") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    if (rec.get("repository") or "").lower() not in gold_repos:
                        continue
                    if rec.get("candidate_id") in seen_scope:
                        continue
                    consume(rec, False, None)

    with open(paths["gate"], "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    kept_rows = [row for row in rows if row["decision"] == "KEEP"]
    dropped_rows = [row for row in rows if row["decision"] == "DROP"]
    by_kind: dict[str, dict[str, int]] = {}
    for row in rows:
        stat = by_kind.setdefault(row["kind"], {"kept": 0, "dropped": 0})
        stat["kept" if row["decision"] == "KEEP" else "dropped"] += 1
    confirmed_rows = [row for row in rows if row["node9_confirmed"]]
    reported_rows = [row for row in rows if row["reported_index"]]
    reported_kept = sum(1 for row in reported_rows if row["decision"] == "KEEP")
    reported_dropped = sorted(
        int(row["reported_index"])
        for row in reported_rows
        if row["decision"] == "DROP"
    )
    gold_summary = _summarize_gold(gold, appearances)
    _write_report(
        paths["report"],
        scope,
        paths["gate"],
        len(rows),
        len(kept_rows),
        len(dropped_rows),
        by_kind,
        sum(1 for row in confirmed_rows if row["decision"] == "KEEP"),
        len(confirmed_rows),
        reported_kept,
        reported_dropped,
        gold_summary,
    )
    invalid = gold_summary["invalid"]
    print(f"候选 {len(rows)}，留下 {len(kept_rows)}，丢掉 {len(dropped_rows)}")
    if confirmed_rows:
        print(
            f"Node 9 确认 {len(confirmed_rows)}，留下 "
            f"{sum(1 for row in confirmed_rows if row['decision'] == 'KEEP')}"
        )
        print(f"已上报 {len(reported_rows)}，留下 {reported_kept}")
    for row in gold_summary["rows"]:
        print(f"  {row['id']}: {row['status']} 出现 {row['copies']} 规则 {row['rule_copies']}")
    if invalid:
        print("结果作废: " + "、".join(invalid))
    print(f"报告: {paths['report']}")
    return {
        "success": not invalid,
        "search_scope": scope,
        "total": len(rows),
        "kept": len(kept_rows),
        "dropped": len(dropped_rows),
        "confirmed_total": len(confirmed_rows),
        "confirmed_kept": sum(1 for row in confirmed_rows if row["decision"] == "KEEP"),
        "reported_total": len(reported_rows),
        "reported_kept": sum(1 for row in reported_rows if row["decision"] == "KEEP"),
        "gold_invalid": invalid,
        "gate_file": paths["gate"],
        "report_file": paths["report"],
        "error": ("结果作废: " + "、".join(invalid)) if invalid else "",
    }


# Android 报告里已经上报并且维护者确认修复的。筛完必须还在。
_ANDROID_MUST_STAY = (6, 21, 25, 34, 35, 49, 50, 106, 118, 142)


def write_node9_rule_report(search_scope: str = "android_app") -> dict[str, Any]:
    """用闸门的 rule_keep 筛 Node 9 已确认的案例，另写一份报告。不改原报告，不调模型。"""
    scope, stem = _activate_search_scope(search_scope)
    if scope != "android_app":
        return {"success": False, "error": "这一步只筛 Android 的 Node 9 报告"}
    source = _node9_output_paths(stem)["report"]
    gate_path = _output_paths(stem)["gate"]
    out_path = os.path.join(BASE_DIR, "node_9_android_gated_verification_report.md")
    if not os.path.isfile(source):
        return {"success": False, "error": f"没有 Node 9 报告: {source}"}
    if not os.path.isfile(gate_path):
        return {"success": False, "error": f"没有闸门结果: {gate_path}"}

    gate: dict[str, dict[str, Any]] = {}
    with open(gate_path, "r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            gate[str(row.get("candidate_id") or "")] = row

    with open(source, "r", encoding="utf-8") as handle:
        text = handle.read()
    start = text.find("## 确认的误用案例")
    if start < 0:
        return {"success": False, "error": "原报告里没有「确认的误用案例」"}
    end = text.find("\n## ", start + 1)
    body = text[start:end if end > 0 else None]
    kept: list[tuple[int, str, dict[str, Any]]] = []
    dropped: list[tuple[int, str, str]] = []
    for part in re.split(r"\n(?=### )", body):
        head = re.match(r"### (\d+)\.\s+([^\n(]+)", part)
        if not head:
            continue
        index = int(head.group(1))
        repository = head.group(2).strip()
        align = re.search(r"\*\*对齐\*\*:\s*`([^`]+)`\s*第\s*(\d+)\s*行", part)
        candidate_id = ""
        if align:
            candidate_id = f"{align.group(1).strip()}#{int(align.group(2))}"
        row = gate.get(candidate_id)
        if row and row.get("rule_keep"):
            kept.append((index, part.strip() + "\n", row))
            continue
        if row is None:
            reason = "闸门里没有这条"
        elif row.get("gold_ids") and not row.get("rule_keep"):
            reason = "只靠名单，规则不留"
        else:
            reason = str(row.get("reason") or "规则不留")
        dropped.append((index, repository, reason))

    kept_ids = {index for index, _, _ in kept}
    missing = [index for index in _ANDROID_MUST_STAY if index not in kept_ids]
    by_kind: dict[str, int] = {}
    for _, _, row in kept:
        kind = _KIND_LABEL.get(str(row.get("kind") or ""), str(row.get("kind") or ""))
        by_kind[kind] = by_kind.get(kind, 0) + 1
    lines = [
        "# Node 9 确认误用，按规则再筛一次",
        "",
        "原报告没改。这里只留 Node 16 规则认定要留的确认案例，名单不算。",
        f"原报告: {os.path.basename(source)}",
        f"规则结果: {os.path.basename(gate_path)} 的 rule_keep",
        "",
        f"- 原确认: {len(kept) + len(dropped)}",
        f"- 留下: {len(kept)}",
        f"- 拿掉: {len(dropped)}",
        "",
    ]
    for kind, count in by_kind.items():
        lines.append(f"- 留下的{kind}: {count}")
    lines.extend(["", "编号沿用原报告，不重新编号。", ""])
    if missing:
        lines.append("这 10 条里缺了: " + "、".join(f"#{num}" for num in missing))
        lines.append("")
    else:
        lines.append(
            "上报并且已修复的 10 条都还在: "
            + "、".join(f"#{num}" for num in _ANDROID_MUST_STAY)
        )
        lines.append("")
    lines.extend(["## 拿掉的", ""])
    for index, repository, reason in dropped:
        lines.append(f"- #{index} {repository}: {reason}")
    lines.extend(["", "## 留下的案例", ""])
    for _, part, _ in kept:
        lines.append(part)
        lines.append("")
    with open(out_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines).rstrip() + "\n")
    return {
        "success": not missing,
        "kept": len(kept),
        "dropped": len(dropped),
        "missing": missing,
        "report_file": out_path,
        "error": ("10 条里缺了: " + "、".join(f"#{num}" for num in missing)) if missing else "",
    }
