# Node 22：把 Node 21 的函数对收成一处一处的误用。
# 默认一个被改过的函数就是一处。敏感调用从当前课题的 node_6_rules.json 读。
# 规则里同时有创建和释放时，才把同一个变量的创建和释放并到一处。
# 不调模型，不画图，不改 Node 21 的文件。

from __future__ import annotations

import json
import os
import re
from typing import Any

try:
    from config_loader import get_base_dir, get_node_config
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir, get_node_config

BASE_DIR = get_base_dir()
INPUT_PATH = os.path.join(BASE_DIR, "node_21_pairs.jsonl")
GROUPS_PATH = os.path.join(BASE_DIR, "node_22_groups.jsonl")
REPORT_PATH = os.path.join(BASE_DIR, "node_22_report.jsonl")
RULES_PATH = os.path.join(BASE_DIR, "node_6_rules.json")

_SKIP_DEFAULT = ["env", "jenv", "jEnv"]
_RELEASE_PREFIXES = ("delete", "close", "release", "pop", "unset")
_API_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_KEYWORDS = {
    "if", "for", "while", "switch", "return", "sizeof", "catch", "do", "else",
    "and", "or", "not",
}
_TYPES = {
    "jobject", "jclass", "jstring", "jarray", "jmethodID", "jfieldID", "JNIEnv",
    "void", "int", "char", "bool", "long", "short", "float", "double", "unsigned",
    "uint8_t", "uint16_t", "uint32_t", "uint64_t", "int32_t", "int64_t",
    "uintptr_t", "intptr_t", "size_t", "jsize", "jboolean", "jbyte", "jchar",
    "T", "NULL", "nullptr", "true", "false",
}
_CALL_RE = re.compile(
    r"(?:\(\s*\*\s*(?P<recv1>[A-Za-z_][A-Za-z0-9_]*)\s*\)\s*->\s*"
    r"|(?P<recv2>[A-Za-z_][A-Za-z0-9_]*)\s*(?:->|\.)\s*)?"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\("
)
_CLASS_RE = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^<>()]{0,60}>)?\s*::"
)
_GENERIC = {
    "obj", "object", "result", "value", "key", "data", "tmp", "temp", "ptr",
    "ref", "local", "clazz", "cls", "name", "type", "item", "cfg", "args",
    "arg", "str", "ret", "res", "out", "buf", "buffer", "count", "len",
    "size", "index", "array", "items", "info", "ctx", "context",
}
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class _Api:
    def __init__(self, qualifier: str, method: str, release: bool) -> None:
        self.qualifier = qualifier
        self.method = method
        self.release = release
        self.type_qualifier = bool(qualifier) and qualifier[0].isupper()


class _Catalog:
    def __init__(self, apis: list[_Api]) -> None:
        self.apis = apis
        self.creates = sum(1 for api in apis if not api.release)
        self.releases = sum(1 for api in apis if api.release)
        self.active = self.creates > 0 and self.releases > 0

    def kind(self, recv: str, name: str) -> str:
        found = ""
        for api in self.apis:
            if not _api_hit(api, recv, name):
                continue
            if api.release:
                return "release"
            found = "create"
        return found

    def role(self, recv: str, name: str) -> str:
        if not self.active:
            return ""
        return self.kind(recv, name)


class Fact:
    def __init__(self) -> None:
        self.leaves: set[str] = set()
        self.stored_roots: set[str] = set()
        self.released_roots: set[str] = set()
        self.dotted: set[str] = set()
        self.field_saves: set[str] = set()
        self.field_releases: set[str] = set()
        self.globals: set[str] = set()
        self.class_name = ""
        self.calls: list[dict[str, Any]] = []


def _load_jsonl(path: str) -> list[dict[str, Any]]:
    if not os.path.isfile(path):
        return []
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _write_jsonl(path: str, rows: list[dict[str, Any]]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def _names(cfg: dict[str, Any], key: str, default: list[str]) -> set[str]:
    raw = cfg.get(key)
    if not isinstance(raw, list) or not raw:
        return set(default)
    return {str(item).strip() for item in raw if str(item).strip()}


def _is_release(method: str) -> bool:
    low = method.lower()
    return any(low.startswith(prefix) for prefix in _RELEASE_PREFIXES)


def _parse_api(text: str) -> _Api | None:
    raw = str(text or "").strip()
    if not _API_RE.match(raw):
        return None
    if "." not in raw:
        qualifier, method = "", raw
    else:
        qualifier, method = raw.rsplit(".", 1)
    if not method:
        return None
    return _Api(qualifier, method, _is_release(method))


def _api_hit(api: _Api, recv: str, name: str) -> bool:
    if name != api.method:
        return False
    if not api.qualifier or api.type_qualifier:
        return True
    return recv == api.qualifier


def _rule_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        rows = payload.get("rules")
        if isinstance(rows, list):
            return [item for item in rows if isinstance(item, dict)]
        return [payload]
    return []


def _load_catalog(path: str) -> _Catalog:
    if not os.path.isfile(path):
        return _Catalog([])
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return _Catalog([])
    found: list[_Api] = []
    seen: set[tuple[str, str, bool]] = set()
    for row in _rule_rows(payload):
        for item in row.get("key_apis") or []:
            api = _parse_api(item)
            if api is None:
                continue
            key = (api.qualifier, api.method, api.release)
            if key in seen:
                continue
            seen.add(key)
            found.append(api)
    return _Catalog(found)


_GUARD_METHODS = {"reset", "step"}
_MASK_ALIASES = {
    "dones": ("dones", "done", "terminated", "truncated"),
    "episode_start": ("episode_start",),
}


class StateNames:
    """状态图用的关卡和状态名。没有 graph:state 的课题，active 为假。"""

    def __init__(self) -> None:
        self.active = False
        self.guards: set[str] = set()
        self.states: set[str] = set()
        self.masks: dict[str, str] = {}

    def function_guard(self, function_name: str) -> str:
        simple = (function_name or "").split(".")[-1]
        if simple in _GUARD_METHODS:
            return simple
        if simple == "reset_fn" or simple.endswith("_reset"):
            return "reset" if "reset" in self.guards else ""
        if simple.endswith("_step"):
            return "step" if "step" in self.guards else ""
        return ""

    def call_guard(self, name: str) -> str:
        if name in _GUARD_METHODS and name in self.guards:
            return name
        if (name == "reset_fn" or name.endswith("_reset")) and "reset" in self.guards:
            return "reset"
        if name.endswith("_step") and "step" in self.guards:
            return "step"
        return ""


def load_state_names(path: str) -> StateNames:
    """只读规则。graph 不是 state 的条目不参与。不写回规则文件。"""
    found = StateNames()
    if not os.path.isfile(path):
        return found
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return found
    for row in _rule_rows(payload):
        if str(row.get("graph") or "").strip() != "state":
            continue
        found.active = True
        for item in row.get("key_apis") or []:
            api = _parse_api(item)
            if api is None:
                continue
            if api.method in _GUARD_METHODS or api.method in _MASK_ALIASES:
                found.guards.add(api.method)
            else:
                found.states.add(api.method)
    for guard, aliases in _MASK_ALIASES.items():
        if guard not in found.guards:
            continue
        for alias in aliases:
            found.masks[alias] = guard
    return found


def _simple(name: str) -> str:
    name = (name or "").strip()
    if name.startswith("operator "):
        return ""
    name = name.split("::")[-1]
    name = re.sub(r"<.*$", "", name).strip()
    return name


def _callable_name(name: str) -> str:
    simple = _simple(name)
    if simple.startswith("~"):
        return ""
    return simple


def _blank_noise(text: str) -> str:
    out = list(text)
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if text[k] != "\n":
                    out[k] = " "
            i = j
            continue
        if text[i] in "\"'":
            quote = text[i]
            out[i] = " "
            i += 1
            while i < n:
                if text[i] == "\\":
                    out[i] = " "
                    if i + 1 < n and text[i + 1] != "\n":
                        out[i + 1] = " "
                    i += 2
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


def _read_args(text: str, paren: int) -> list[str]:
    depth = 0
    buf: list[str] = []
    args: list[str] = []
    i = paren
    while i < len(text):
        ch = text[i]
        if ch == "(":
            depth += 1
            if depth > 1:
                buf.append(ch)
        elif ch == ")":
            depth -= 1
            if depth == 0:
                piece = "".join(buf).strip()
                if piece:
                    args.append(piece)
                return args
            buf.append(ch)
        elif ch == "," and depth == 1:
            args.append("".join(buf).strip())
            buf = []
        elif depth >= 1:
            buf.append(ch)
        i += 1
    return args


def _call_sites(text: str) -> list[dict[str, Any]]:
    sites: list[dict[str, Any]] = []
    for match in _CALL_RE.finditer(text):
        name = match.group("name")
        if name in _KEYWORDS:
            continue
        if match.start("name") > 0 and text[match.start("name") - 1] == "~":
            continue
        paren = match.end() - 1
        sites.append({
            "name": name,
            "recv": match.group("recv1") or match.group("recv2") or "",
            "args": _read_args(text, paren),
            "start": match.start("name"),
        })
    return sites


def _strip_cast(expr: str) -> str:
    s = (expr or "").strip()
    changed = True
    while changed and s:
        changed = False
        nxt = re.sub(r"^\(\s*[A-Za-z_][A-Za-z0-9_:<>\s\*]*\)\s*", "", s, count=1)
        if nxt != s:
            s = nxt.strip()
            changed = True
        nxt = s.lstrip("*").strip()
        if nxt != s:
            s = nxt
            changed = True
    return s


def _parse_ref(expr: str) -> tuple[str, str, bool] | None:
    s = _strip_cast(expr)
    match = re.match(
        r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:(?:\.|->)\s*([A-Za-z_][A-Za-z0-9_]*))?",
        s,
    )
    if not match:
        return None
    root = match.group(1)
    leaf = match.group(2) or root
    if root in _TYPES or root in _KEYWORDS:
        return None
    return root, leaf, bool(match.group(2))


def _lhs_before(text: str, pos: int) -> tuple[str, str, bool] | None:
    i = pos - 1
    depth = 0
    while i >= 0:
        ch = text[i]
        if ch == ")":
            depth += 1
        elif ch == "(":
            if depth == 0:
                return None
            depth -= 1
        elif depth == 0 and ch in ";{}":
            return None
        elif depth == 0 and ch == "=":
            prev = text[i - 1] if i > 0 else ""
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if prev in "=!<>" or nxt == "=":
                i -= 1
                continue
            chunk = text[max(0, i - 100):i]
            match = re.search(
                r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:(?:\.|->)\s*([A-Za-z_][A-Za-z0-9_]*))?\s*(?:\[[^\]]*\])?\s*$",
                chunk,
            )
            if not match:
                return None
            root = match.group(1)
            leaf = match.group(2) or root
            if root in _TYPES or root in _KEYWORDS:
                return None
            return root, leaf, bool(match.group(2))
        i -= 1
    return None


def _assignments(text: str) -> list[tuple[tuple[str, str, bool], set[str]]]:
    found: list[tuple[tuple[str, str, bool], set[str]]] = []
    depth = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "=" and depth == 0:
            prev = text[i - 1] if i > 0 else ""
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if prev in "=!<>" or nxt == "=":
                continue
            lhs = _lhs_before(text, i + 1)
            if lhs is None:
                continue
            rhs_end = i + 1
            d2 = 0
            while rhs_end < len(text):
                if text[rhs_end] == "(":
                    d2 += 1
                elif text[rhs_end] == ")":
                    if d2 == 0:
                        break
                    d2 -= 1
                elif text[rhs_end] in ";{}" and d2 == 0:
                    break
                rhs_end += 1
            idents = {
                item for item in _IDENT_RE.findall(text[i + 1:rhs_end])
                if item not in _TYPES and item not in _KEYWORDS
            }
            found.append((lhs, idents))
    return found


def _initializer_fields(text: str) -> set[str]:
    brace = text.find("{")
    head = text if brace < 0 else text[:brace]
    depth = 0
    colon = -1
    seen_paren = False
    for i, ch in enumerate(head):
        if ch == "(":
            depth += 1
            seen_paren = True
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0 and seen_paren:
            colon = i
            break
    if colon < 0:
        return set()
    fields: set[str] = set()
    for match in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", head[colon:]):
        name = match.group(1)
        if name not in _KEYWORDS and name not in _TYPES:
            fields.add(name)
    return fields


def _class_name(function_name: str, text: str) -> str:
    match = _CLASS_RE.search(text)
    if match:
        return match.group(1)
    simple = _simple(function_name)
    if simple.startswith("~"):
        return simple[1:]
    if not simple or simple.startswith("Java_") or "::" in (function_name or ""):
        return ""
    head = text.split("{", 1)[0]
    if (
        simple[:1].isupper()
        and re.search(rf"\b{re.escape(simple)}\s*\(", head)
        and ":" in head
    ):
        return simple
    return ""


def _looks_like_field(name: str) -> bool:
    return name.startswith("m_") or name.endswith("_")


def _keep_leaf(name: str, skip: set[str]) -> bool:
    return bool(name) and name not in skip and name not in _TYPES and name not in _KEYWORDS and len(name) >= 2


def _scan(text: str, globals_found: set[str], skip: set[str], catalog: _Catalog) -> Fact:
    fact = Fact()
    fact.globals = {name for name in globals_found if name not in skip}
    blank = _blank_noise(text or "")
    created_locals: set[str] = set()
    for site in _call_sites(blank):
        name = site["name"]
        arg_idents = []
        for arg in site["args"]:
            arg_idents.extend(
                item for item in _IDENT_RE.findall(arg)
                if item not in _TYPES and item not in _KEYWORDS
            )
        fact.calls.append({"name": name, "arg_idents": arg_idents})
        role = catalog.role(site["recv"], name)
        if not role:
            continue
        recv = site["recv"]
        args = list(site["args"])
        if args:
            first = _parse_ref(args[0])
            if recv and first and first[0] == recv:
                args = args[1:]
            elif first and first[0] in skip:
                args = args[1:]
        ref = _parse_ref(args[0]) if args else None
        lhs = _lhs_before(blank, site["start"])
        if role == "create":
            if ref and _keep_leaf(ref[1], skip):
                fact.leaves.add(ref[1])
            if lhs and _keep_leaf(lhs[1], skip):
                fact.leaves.add(lhs[1])
                if lhs[2] or lhs[0] in fact.globals:
                    fact.stored_roots.add(lhs[0])
                    if lhs[2]:
                        fact.dotted.add(lhs[0])
                    if _looks_like_field(lhs[1]):
                        fact.field_saves.add(lhs[1])
                elif not lhs[2]:
                    created_locals.add(lhs[1])
        elif role == "release" and ref:
            if _keep_leaf(ref[1], skip):
                fact.leaves.add(ref[1])
            if ref[2] or ref[0] in fact.globals:
                fact.released_roots.add(ref[0])
                if ref[2]:
                    fact.dotted.add(ref[0])
            if _looks_like_field(ref[1]) or (ref[2] and _looks_like_field(ref[1])):
                fact.field_releases.add(ref[1])
            elif not ref[2] and _looks_like_field(ref[0]):
                fact.field_releases.add(ref[0])
    for lhs, idents in _assignments(blank):
        # 只认「把刚创建的引用本身存进去」。提到这个局部变量的大段赋值不算。
        if not idents or not idents <= created_locals:
            continue
        if lhs[2] or lhs[0] in fact.globals:
            fact.stored_roots.add(lhs[0])
            if lhs[2]:
                fact.dotted.add(lhs[0])
        if _looks_like_field(lhs[1]) and _keep_leaf(lhs[1], skip):
            fact.field_saves.add(lhs[1])
    for field in _initializer_fields(blank):
        if _keep_leaf(field, skip) and _looks_like_field(field):
            fact.field_saves.add(field)
    return fact


def _merge_facts(left: Fact, right: Fact) -> Fact:
    out = Fact()
    out.leaves = left.leaves | right.leaves
    out.stored_roots = left.stored_roots | right.stored_roots
    out.released_roots = left.released_roots | right.released_roots
    out.dotted = left.dotted | right.dotted
    out.field_saves = left.field_saves | right.field_saves
    out.field_releases = left.field_releases | right.field_releases
    out.globals = left.globals | right.globals
    out.calls = left.calls + right.calls
    out.class_name = left.class_name or right.class_name
    return out


def _hunk_text(pair: dict[str, Any]) -> str:
    lines: list[str] = []
    for hunk in list(pair.get("kept_hunks") or []) + list(pair.get("header_hunks") or []):
        lines.extend(hunk.get("added") or [])
        lines.extend(hunk.get("removed") or [])
    return "\n".join(lines)


def _analyze_pair(pair: dict[str, Any], skip: set[str], catalog: _Catalog) -> Fact:
    globals_found = set(pair.get("globals") or [])
    positive = _scan((pair.get("positive") or {}).get("text") or "", globals_found, skip, catalog)
    negative = _scan((pair.get("negative") or {}).get("text") or "", globals_found, skip, catalog)
    fact = _merge_facts(positive, negative)
    raw_name = pair.get("function_name") or ""
    text = ((pair.get("positive") or {}).get("text") or "") + "\n" + ((pair.get("negative") or {}).get("text") or "")
    fact.class_name = _class_name(raw_name, _blank_noise(text))
    return fact


def _cross_roots(fact: Fact, skip: set[str]) -> set[str]:
    roots: set[str] = set()
    for name in fact.stored_roots | fact.released_roots:
        if name in skip or name in _GENERIC or _looks_like_field(name):
            continue
        if name in fact.globals or name in fact.dotted:
            roots.add(name)
    return roots


def _slot_ok(name: str, left: Fact, right: Fact, skip: set[str]) -> bool:
    if name in skip or name in _GENERIC or len(name) < 3 or _looks_like_field(name):
        return False
    if name in left.globals or name in right.globals:
        return True
    return name in left.dotted and name in right.dotted


def _call_touched(hunk: str, name: str) -> bool:
    if len(name) < 4:
        return False
    return re.search(rf"(?<!~)\b{re.escape(name)}\s*\(", hunk) is not None


def _difference(pair: dict[str, Any]) -> dict[str, Any]:
    added: list[str] = []
    removed: list[str] = []
    for hunk in list(pair.get("kept_hunks") or []) + list(pair.get("header_hunks") or []):
        added.extend(line for line in (hunk.get("added") or []) if line.strip())
        removed.extend(line for line in (hunk.get("removed") or []) if line.strip())
    return {
        "path": pair.get("path") or "",
        "function_name": pair.get("function_name") or "",
        "added": added,
        "removed": removed,
    }


def _side(pair: dict[str, Any], key: str, role: str) -> dict[str, Any] | None:
    body = pair.get(key)
    if not body:
        return None
    return {
        "role": role,
        "path": pair.get("path") or "",
        "function_name": pair.get("function_name") if key == "positive" else (pair.get("before_function_name") or pair.get("function_name") or ""),
        "text": body.get("text") or "",
        "start_line": body.get("start_line"),
        "end_line": body.get("end_line"),
    }


def _related_side(item: dict[str, Any], key: str) -> dict[str, Any] | None:
    body = item.get(key)
    if not body:
        return None
    return {
        "role": "context",
        "path": "",
        "function_name": item.get("name") or "",
        "text": body.get("text") or "",
        "start_line": body.get("start_line"),
        "end_line": body.get("end_line"),
    }


class _Union:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))
        self.links: list[dict[str, Any]] = []

    def find(self, index: int) -> int:
        while self.parent[index] != index:
            self.parent[index] = self.parent[self.parent[index]]
            index = self.parent[index]
        return index

    def union(self, left: int, right: int, reason: str, evidence: str, names: list[str]) -> None:
        self.links.append({
            "left": left,
            "right": right,
            "a": names[left],
            "b": names[right],
            "reason": reason,
            "evidence": evidence,
        })
        a = self.find(left)
        b = self.find(right)
        if a != b:
            self.parent[b] = a


def _group_commit(
    pairs: list[dict[str, Any]],
    facts: list[Fact],
    skip: set[str],
    catalog: _Catalog,
) -> tuple[list[dict[str, Any]], int]:
    size = len(pairs)
    names = [pair.get("function_name") or "" for pair in pairs]
    callables = [_callable_name(name) for name in names]
    hunks = [_hunk_text(pair) for pair in pairs]
    groups = _Union(size)
    by_name: dict[str, list[int]] = {}
    for index, name in enumerate(callables):
        if len(name) >= 4:
            by_name.setdefault(name, []).append(index)

    qualifying: list[tuple[int, int, str, bool]] = []
    for caller, fact in enumerate(facts):
        seen_callee: set[int] = set()
        for site in fact.calls:
            called = site["name"]
            if called in _KEYWORDS or called == callables[caller]:
                continue
            targets = [item for item in by_name.get(called, []) if item != caller]
            if len(targets) != 1:
                continue
            callee = targets[0]
            if callee in seen_callee:
                continue
            touched = _call_touched(hunks[caller], called)
            passed = set(site["arg_idents"]) & facts[caller].leaves
            if not touched and not passed:
                continue
            seen_callee.add(callee)
            evidence = called if touched else "arg:" + ",".join(sorted(passed))
            qualifying.append((caller, callee, evidence, touched))

    indegree: dict[int, int] = {}
    for _caller, callee, _evidence, _touched in qualifying:
        indegree[callee] = indegree.get(callee, 0) + 1

    skipped_helpers = 0
    for caller, callee, evidence, touched in qualifying:
        # 多个调用者共用的帮手不能把这些调用者打通。
        # 帮手自己保存或释放了跨函数的引用，而且这次改动块改了调用，才并进同一处。
        callee_has_ref = bool(
            facts[callee].leaves or facts[callee].field_saves or facts[callee].field_releases
            or _cross_roots(facts[callee], skip)
        )
        if indegree.get(callee, 0) >= 2:
            if touched and _cross_roots(facts[callee], skip):
                groups.union(caller, callee, "call", evidence, names)
            else:
                skipped_helpers += 1
            continue
        # 只改了调用、被调函数自己不碰引用，不并。传过去的就是这次创建或释放的引用，才并。
        if evidence.startswith("arg:") or (touched and callee_has_ref):
            groups.union(caller, callee, "call", evidence, names)
        else:
            skipped_helpers += 1

    for i in range(size):
        for j in range(i + 1, size):
            shared_store = facts[i].stored_roots & facts[j].released_roots
            shared_store |= facts[j].stored_roots & facts[i].released_roots
            for name in sorted(shared_store):
                if _slot_ok(name, facts[i], facts[j], skip):
                    groups.union(i, j, "global", name, names)
            if facts[i].class_name and facts[i].class_name == facts[j].class_name:
                fields = (facts[i].field_saves & facts[j].field_releases) | (facts[j].field_saves & facts[i].field_releases)
                for field in sorted(fields):
                    groups.union(i, j, "field", field, names)

    for i in range(size):
        if not names[i].startswith("~"):
            continue
        for site in facts[i].calls:
            targets = [item for item in by_name.get(site["name"], []) if item != i]
            if len(targets) != 1:
                continue
            callee = targets[0]
            if facts[i].class_name and facts[i].class_name == facts[callee].class_name and facts[callee].field_releases:
                groups.union(i, callee, "field", "destructor-call:" + site["name"], names)

    field_classes = {
        facts[link["left"]].class_name
        for link in groups.links
        if link["reason"] == "field" and facts[link["left"]].class_name
    }
    for index in range(size):
        cls = facts[index].class_name
        if not cls or cls not in field_classes or cls in _GENERIC:
            continue
        if callables[index] != cls and not names[index].startswith("~"):
            continue
        for other in range(size):
            if other == index or facts[other].class_name != cls:
                continue
            if facts[other].field_saves or facts[other].field_releases:
                kind = "destructor" if names[index].startswith("~") else "constructor"
                groups.union(index, other, "field", kind + ":" + cls, names)
                break

    buckets: dict[int, list[int]] = {}
    for index in range(size):
        buckets.setdefault(groups.find(index), []).append(index)

    member_lines = {
        (_callable_name(pair.get("function_name") or "") or _simple(pair.get("function_name") or ""),
         (pair.get("positive") or {}).get("start_line"))
        for pair in pairs
    }
    built: list[dict[str, Any]] = []
    for indexes in buckets.values():
        indexes.sort(key=lambda item: (
            pairs[item].get("path") or "",
            (pairs[item].get("positive") or {}).get("start_line") or 0,
            names[item],
        ))
        members = []
        positive = []
        negative = []
        difference = []
        for index in indexes:
            pair = pairs[index]
            members.append({
                "source_index": pair.get("_source_index"),
                "path": pair.get("path") or "",
                "function_name": pair.get("function_name") or "",
                "before_function_name": pair.get("before_function_name") or "",
                "positive_lines": [
                    (pair.get("positive") or {}).get("start_line"),
                    (pair.get("positive") or {}).get("end_line"),
                ],
                "negative_lines": [
                    (pair.get("negative") or {}).get("start_line"),
                    (pair.get("negative") or {}).get("end_line"),
                ],
            })
            pos = _side(pair, "positive", "member")
            neg = _side(pair, "negative", "member")
            if pos:
                positive.append(pos)
            if neg:
                negative.append(neg)
            difference.append(_difference(pair))
        index_set = set(indexes)
        filtered = []
        seen_link: set[tuple[int, int, str, str]] = set()
        for link in groups.links:
            if link["left"] not in index_set or link["right"] not in index_set:
                continue
            key = (link["left"], link["right"], link["reason"], link["evidence"])
            if key in seen_link:
                continue
            seen_link.add(key)
            filtered.append({
                "a": link["a"],
                "b": link["b"],
                "reason": link["reason"],
                "evidence": link["evidence"],
            })
        context, context_positive, context_negative, missing = _context_for(
            indexes, pairs, facts, skip, member_lines, catalog,
        )
        positive.extend(context_positive)
        negative.extend(context_negative)
        built.append({
            "members": members,
            "links": filtered,
            "context": context,
            "positive": positive,
            "negative": negative,
            "difference": difference,
            "context_before_missing": missing,
            "_order": (
                pairs[indexes[0]].get("path") or "",
                (pairs[indexes[0]].get("positive") or {}).get("start_line") or 0,
            ),
        })
    built.sort(key=lambda item: item["_order"])
    for item in built:
        item.pop("_order", None)
    return built, skipped_helpers


def _context_for(
    indexes: list[int],
    pairs: list[dict[str, Any]],
    facts: list[Fact],
    skip: set[str],
    member_lines: set[tuple[str, Any]],
    catalog: _Catalog,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], int]:
    roots: set[str] = set()
    for index in indexes:
        roots |= _cross_roots(facts[index], skip)
    if not roots:
        return [], [], [], 0
    context: list[dict[str, Any]] = []
    positive: list[dict[str, Any]] = []
    negative: list[dict[str, Any]] = []
    missing = 0
    seen: set[tuple[str, Any]] = set()
    for index in indexes:
        for item in pairs[index].get("related_functions") or []:
            name = item.get("name") or ""
            pos = item.get("positive") or {}
            key = (_callable_name(name) or _simple(name), pos.get("start_line"))
            if key in member_lines or key in seen:
                continue
            globals_found = set(pairs[index].get("globals") or [])
            related_fact = _merge_facts(
                _scan(pos.get("text") or "", globals_found, skip, catalog),
                _scan((item.get("negative") or {}).get("text") or "", globals_found, skip, catalog),
            )
            shared = sorted(_cross_roots(related_fact, skip) & roots)
            if not shared:
                continue
            seen.add(key)
            before_missing = not item.get("negative")
            if before_missing:
                missing += 1
            context.append({
                "name": name,
                "before_missing": before_missing,
                "evidence": shared,
                "positive_lines": [pos.get("start_line"), pos.get("end_line")],
                "negative_lines": [
                    (item.get("negative") or {}).get("start_line"),
                    (item.get("negative") or {}).get("end_line"),
                ] if item.get("negative") else [],
            })
            pos_side = _related_side(item, "positive")
            neg_side = _related_side(item, "negative")
            if pos_side:
                positive.append(pos_side)
            if neg_side:
                negative.append(neg_side)
    return context, positive, negative, missing


def _report_row(group: dict[str, Any]) -> dict[str, Any]:
    reasons = []
    for link in group.get("links") or []:
        reasons.append(f"{link['reason']}:{link['evidence']}")
    return {
        "group_id": group["group_id"],
        "repository": group["repository"],
        "sha": group["sha"],
        "kind": group["kind"],
        "function_count": group["function_count"],
        "functions": [item["function_name"] for item in group["members"]],
        "paths": sorted({item["path"] for item in group["members"]}),
        "link_reasons": reasons,
        "context_count": len(group.get("context") or []),
        "context_before_missing": group.get("context_before_missing") or 0,
    }


def run_node_22(**kwargs: Any) -> dict[str, Any]:
    node_cfg = get_node_config("node_22")
    cfg = dict(node_cfg)
    cfg.update({key: value for key, value in kwargs.items() if value is not None})
    skip = _names(cfg, "skip_names", _SKIP_DEFAULT)
    catalog = _load_catalog(RULES_PATH)
    state_names = load_state_names(RULES_PATH)
    rows = _load_jsonl(INPUT_PATH)
    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 按一处误用分组")
    print(f"{'=' * 60}")
    if state_names.active:
        print(
            "本课题用状态图。关卡 "
            + ", ".join(sorted(state_names.guards))
            + "。状态 "
            + ", ".join(sorted(state_names.states))
        )
    elif catalog.active:
        print(f"敏感调用来自规则：创建 {catalog.creates}，释放 {catalog.releases}")
    elif catalog.creates or catalog.releases:
        print(f"规则里创建 {catalog.creates}、释放 {catalog.releases}，没有成对，每个函数单独成一处")
    else:
        print("没有可用的规则调用，每个函数单独成一处")
    if not rows:
        print(f"❌ 没有输入: {INPUT_PATH}")
        return {"success": False, "error": f"没有输入: {INPUT_PATH}", "input": 0, "groups": 0}

    for index, row in enumerate(rows):
        row["_source_index"] = index
    by_sha: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_sha.setdefault(row.get("sha") or "", []).append(row)

    groups: list[dict[str, Any]] = []
    skipped = 0
    for sha, pairs in by_sha.items():
        facts = [_analyze_pair(pair, skip, catalog) for pair in pairs]
        built, skipped_here = _group_commit(pairs, facts, skip, catalog)
        skipped += skipped_here
        for offset, group in enumerate(built):
            head = pairs[0]
            group["group_id"] = f"{sha[:12]}-{offset:02d}"
            group["repository"] = head.get("repository") or ""
            group["sha"] = sha
            group["topic"] = head.get("topic") or ""
            group["function_count"] = len(group["members"])
            group["kind"] = "multi" if group["function_count"] > 1 else "single"
            groups.append(group)

    groups.sort(key=lambda item: (item["sha"], item["group_id"]))
    seen_index: dict[int, int] = {}
    for group in groups:
        for member in group["members"]:
            source = member.get("source_index")
            if isinstance(source, int):
                seen_index[source] = seen_index.get(source, 0) + 1
    missing = [index for index in range(len(rows)) if seen_index.get(index, 0) == 0]
    if missing:
        return {
            "success": False,
            "error": f"有函数没有分进任何一处: {missing[:8]}",
            "input": len(rows),
            "groups": len(groups),
        }

    report = [_report_row(group) for group in groups]
    single = sum(1 for group in groups if group["kind"] == "single")
    multi = sum(1 for group in groups if group["kind"] == "multi")
    largest = max((group["function_count"] for group in groups), default=0)
    context_groups = sum(1 for group in groups if group.get("context"))
    missing_before = sum(group.get("context_before_missing") or 0 for group in groups)
    summary = {
        "summary": True,
        "input_pairs": len(rows),
        "groups": len(groups),
        "single": single,
        "multi": multi,
        "largest": largest,
        "context_groups": context_groups,
        "context_before_missing": missing_before,
        "helper_not_bridged": skipped,
    }
    report.append(summary)
    for group in groups:
        for member in group["members"]:
            member.pop("source_index", None)
    _write_jsonl(GROUPS_PATH, groups)
    _write_jsonl(REPORT_PATH, report)
    print(f"函数 {len(rows)} | 误用 {len(groups)} | 单函数 {single} | 多函数 {multi} | 最大一组 {largest}")
    print(f"挂上未改函数的组 {context_groups} | 帮手调用没有拿来打通 {skipped}")
    for group in groups:
        if group["kind"] != "multi":
            continue
        funcs = ", ".join(item["function_name"] for item in group["members"][:8])
        reasons = ", ".join(
            f"{link['reason']}:{link['evidence']}" for link in (group.get("links") or [])[:4]
        )
        print(f"  {group['repository'].split('/')[-1]} {group['sha'][:8]} {group['function_count']}个 | {funcs} | {reasons}")
    print(f"写出 {GROUPS_PATH}")
    print(f"写出 {REPORT_PATH}")
    return {
        "success": True,
        "input": len(rows),
        "groups": len(groups),
        "single": single,
        "multi": multi,
        "largest": largest,
        "context_groups": context_groups,
        "helper_not_bridged": skipped,
        "groups_file": GROUPS_PATH,
        "report_file": REPORT_PATH,
    }
