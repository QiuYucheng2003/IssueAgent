# Node 23：按一处误用画改前、改后两张图。
# 读 Node 22 的分组。敏感调用用同一份 node_6_rules.json。
# 规则里 graph 为 state 时画状态图：关卡、写入、读取。否则仍画调用图。
# 调用点记下短关键字参数，例如 shell=True。长字符串不记。
# 过宽的调用连接在画图前拆开。花括号对不上时整段一个块。
# 不调模型，不改 Node 21 / Node 22 的文件。

from __future__ import annotations

import json
import os
import re
from typing import Any

try:
    from config_loader import get_base_dir, get_node_config
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir, get_node_config

try:
    from node_22 import (
        _blank_noise,
        _call_sites,
        _lhs_before,
        _load_catalog,
        _load_jsonl,
        _parse_ref,
        _write_jsonl,
        load_state_names,
        RULES_PATH,
        StateNames,
    )
except ImportError:
    from Agentic_workflow.node_22 import (
        _blank_noise,
        _call_sites,
        _lhs_before,
        _load_catalog,
        _load_jsonl,
        _parse_ref,
        _write_jsonl,
        load_state_names,
        RULES_PATH,
        StateNames,
    )

BASE_DIR = get_base_dir()
GROUPS_PATH = os.path.join(BASE_DIR, "node_22_groups.jsonl")
PAIRS_PATH = os.path.join(BASE_DIR, "node_21_pairs.jsonl")
GRAPHS_PATH = os.path.join(BASE_DIR, "node_23_graphs.jsonl")
REPORT_PATH = os.path.join(BASE_DIR, "node_23_report.jsonl")

_SKIP_DEFAULT = ["env", "jenv", "jEnv"]
_CTRL = {
    "if", "for", "while", "switch", "do", "goto", "return", "break", "continue",
    "else", "try", "catch", "throw", "case", "default",
}
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _names(cfg: dict[str, Any], key: str, default: list[str]) -> set[str]:
    raw = cfg.get(key)
    if not isinstance(raw, list) or not raw:
        return set(default)
    return {str(item).strip() for item in raw if str(item).strip()}


def _prepare(text: str) -> str:
    blank = _blank_noise(text or "")
    lines = blank.split("\n")
    out: list[str] = []
    carry = False
    for line in lines:
        if carry or line.lstrip().startswith("#"):
            out.append(" " * len(line))
            carry = line.rstrip().endswith("\\")
            continue
        out.append(line)
        carry = False
    return "\n".join(out)


def _line_at(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _line_text(text: str, offset: int) -> str:
    start = text.rfind("\n", 0, offset) + 1
    end = text.find("\n", offset)
    if end < 0:
        end = len(text)
    return text[start:end].strip()


def _resource(text: str, site: dict[str, Any], skip: set[str]) -> tuple[str, str, bool] | None:
    args = list(site.get("args") or [])
    recv = site.get("recv") or ""
    if args:
        first = _parse_ref(args[0])
        if first and ((recv and first[0] == recv) or first[0] in skip):
            args = args[1:]
    if not args:
        return None
    return _parse_ref(args[0])


def _leaves_of(text: str, catalog: Any, skip: set[str]) -> set[str]:
    prepared = _prepare(text)
    found: set[str] = set()
    for site in _call_sites(prepared):
        kind = catalog.kind(site.get("recv") or "", site["name"])
        if kind == "create":
            lhs = _lhs_before(prepared, site["start"])
            if lhs and not lhs[2] and lhs[1] not in skip:
                found.add(lhs[1])
        elif kind == "release":
            ref = _resource(prepared, site, skip)
            if ref and ref[1] not in skip:
                found.add(ref[1])
    return found


def _call_arg_names(text: str, callee: str) -> set[str]:
    prepared = _prepare(text)
    found: set[str] = set()
    for site in _call_sites(prepared):
        if site["name"] != callee:
            continue
        for arg in site["args"]:
            found.update(item for item in _IDENT.findall(arg) if len(item) >= 2)
    return found


def _member_text(group: dict[str, Any], name: str) -> str:
    chunks: list[str] = []
    for key in ("positive", "negative"):
        for item in group.get(key) or []:
            if item.get("role") != "member":
                continue
            if item.get("function_name") == name:
                chunks.append(item.get("text") or "")
    return "\n".join(chunks)


def _link_is_weak(
    link: dict[str, Any],
    group: dict[str, Any],
    catalog: Any,
    skip: set[str],
) -> bool:
    if link.get("reason") != "call":
        return False
    caller = _member_text(group, link.get("a") or "")
    if not caller.strip():
        return False
    leaves = _leaves_of(caller, catalog, skip)
    if not leaves:
        return False
    args = _call_arg_names(caller, link.get("evidence") or "")
    return not bool(leaves & args)


def _funcs_in(names: set[str], link: dict[str, Any]) -> bool:
    return (link.get("a") or "") in names and (link.get("b") or "") in names


class _Union:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, index: int) -> int:
        while self.parent[index] != index:
            self.parent[index] = self.parent[self.parent[index]]
            index = self.parent[index]
        return index

    def union(self, left: int, right: int) -> None:
        a = self.find(left)
        b = self.find(right)
        if a != b:
            self.parent[b] = a


def _split_group(
    group: dict[str, Any],
    catalog: Any,
    skip: set[str],
) -> list[dict[str, Any]]:
    members = [item for item in (group.get("positive") or []) if item.get("role") == "member"]
    if len(members) < 2:
        return [group]
    names = [item.get("function_name") or "" for item in members]
    kept_links = []
    for link in group.get("links") or []:
        if _link_is_weak(link, group, catalog, skip):
            continue
        kept_links.append(link)
    clusters = _Union(len(members))
    name_to_indexes: dict[str, list[int]] = {}
    for index, name in enumerate(names):
        name_to_indexes.setdefault(name, []).append(index)
    for link in kept_links:
        left = name_to_indexes.get(link.get("a") or "", [])
        right = name_to_indexes.get(link.get("b") or "", [])
        for i in left:
            for j in right:
                if i != j:
                    clusters.union(i, j)
    buckets: dict[int, list[int]] = {}
    for index in range(len(members)):
        buckets.setdefault(clusters.find(index), []).append(index)
    if len(buckets) <= 1:
        group = dict(group)
        group["links"] = kept_links
        return [group]
    pieces = []
    for offset, indexes in enumerate(buckets.values()):
        chosen = {names[index] for index in indexes}
        # 同名函数只靠名字会混进另一组。这里按成员序号切。
        chosen_ids = set(indexes)
        pos_members = []
        neg_members = []
        positive_context = []
        negative_context = []
        pos_i = neg_i = 0
        for item in group.get("positive") or []:
            if item.get("role") == "member":
                if pos_i in chosen_ids:
                    pos_members.append(item)
                pos_i += 1
            else:
                positive_context.append(item)
        for item in group.get("negative") or []:
            if item.get("role") == "member":
                if neg_i in chosen_ids:
                    neg_members.append(item)
                neg_i += 1
            else:
                negative_context.append(item)
        diff = []
        for index in indexes:
            if index < len(group.get("difference") or []):
                diff.append(group["difference"][index])
        context_meta = []
        blob = "\n".join((member.get("text") or "") for member in pos_members)
        for item in group.get("context") or []:
            evidence = [name for name in (item.get("evidence") or []) if name]
            if any(re.search(rf"\b{re.escape(name)}\b", blob) for name in evidence):
                context_meta.append(item)
        context_names = {item.get("name") for item in context_meta}
        piece = {
            "group_id": f"{group.get('group_id')}-s{offset}",
            "repository": group.get("repository") or "",
            "sha": group.get("sha") or "",
            "topic": group.get("topic") or "",
            "kind": "multi" if len(indexes) > 1 else "single",
            "function_count": len(indexes),
            "members": [group["members"][index] for index in indexes if index < len(group.get("members") or [])],
            "links": [link for link in kept_links if _funcs_in(chosen, link)],
            "context": context_meta,
            "positive": pos_members + [item for item in positive_context if item.get("function_name") in context_names],
            "negative": neg_members + [item for item in negative_context if item.get("function_name") in context_names],
            "difference": diff,
            "context_before_missing": sum(1 for item in context_meta if item.get("before_missing")),
            "split_from": group.get("group_id"),
        }
        pieces.append(piece)
    return pieces


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.i = 0
        self.blocks: list[dict[str, Any]] = []
        self.nexts: list[tuple[str, str]] = []
        self.labels: dict[str, str] = {}
        self.gotos: list[tuple[str, str]] = []
        self.break_stack: list[str] = []
        self.continue_stack: list[str] = []
        self.stuck = 0
        self.failed = False

    def block(self) -> str:
        bid = f"b{len(self.blocks)}"
        self.blocks.append({"id": bid, "start": None, "end": None})
        return bid

    def begin(self, bid: str) -> None:
        for item in self.blocks:
            if item["id"] == bid and item["start"] is None:
                item["start"] = self.i
                item["end"] = self.i
                return

    def seal(self, bid: str) -> None:
        for item in self.blocks:
            if item["id"] == bid:
                if item["start"] is None:
                    item["start"] = self.i
                item["end"] = self.i
                return

    def edge(self, src: str | None, dst: str | None) -> None:
        if src and dst and src != dst:
            self.nexts.append((src, dst))

    def skip_ws(self) -> None:
        while self.i < self.n and self.text[self.i] in " \t\r\n":
            self.i += 1

    def peek_ident(self) -> str:
        self.skip_ws()
        match = _IDENT.match(self.text, self.i)
        return match.group(0) if match else ""

    def eat_ident(self) -> str:
        name = self.peek_ident()
        if name:
            self.i += len(name)
        return name

    def bump(self, before: int) -> None:
        if self.i <= before:
            self.i = min(self.n, before + 1)
            self.stuck += 1
            if self.stuck > 80:
                self.failed = True

    def skip_balanced(self, open_ch: str, close_ch: str) -> None:
        self.skip_ws()
        if self.i >= self.n or self.text[self.i] != open_ch:
            return
        depth = 0
        while self.i < self.n:
            ch = self.text[self.i]
            self.i += 1
            if ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return

    def skip_semi(self) -> None:
        paren = brace = bracket = 0
        while self.i < self.n and not self.failed:
            ch = self.text[self.i]
            if ch == "(":
                paren += 1
            elif ch == ")":
                paren = max(0, paren - 1)
            elif ch == "[":
                bracket += 1
            elif ch == "]":
                bracket = max(0, bracket - 1)
            elif ch == "{":
                if paren == 0 and bracket == 0 and brace == 0:
                    return
                brace += 1
            elif ch == "}":
                if brace == 0 and paren == 0 and bracket == 0:
                    return
                brace = max(0, brace - 1)
            elif ch == ";" and paren == 0 and brace == 0 and bracket == 0:
                self.i += 1
                return
            self.i += 1

    def is_label(self) -> str:
        self.skip_ws()
        match = _IDENT.match(self.text, self.i)
        if not match or match.group(0) in _CTRL:
            return ""
        j = match.end()
        while j < self.n and self.text[j] in " \t\r\n":
            j += 1
        if j < self.n and self.text[j] == ":" and not (j + 1 < self.n and self.text[j + 1] == ":"):
            return match.group(0)
        return ""

    def skip_case(self) -> None:
        name = self.eat_ident()
        if name == "case":
            paren = brace = 0
            while self.i < self.n:
                ch = self.text[self.i]
                if ch == "(":
                    paren += 1
                elif ch == ")":
                    paren = max(0, paren - 1)
                elif ch == "{":
                    brace += 1
                elif ch == "}":
                    brace = max(0, brace - 1)
                elif ch == ":" and paren == 0 and brace == 0:
                    self.i += 1
                    return
                self.i += 1
        elif name == "default":
            self.skip_ws()
            if self.i < self.n and self.text[self.i] == ":":
                self.i += 1

    def parse_function(self) -> bool:
        brace = self.text.find("{")
        if brace < 0:
            return False
        self.i = brace
        entry, falls = self.parse_compound()
        self.edge("entry", entry)
        for block in falls:
            self.edge(block, "exit")
        self._resolve_gotos()
        return not self.failed

    def _resolve_gotos(self) -> None:
        for src, label in self.gotos:
            dst = self.labels.get(label)
            if dst:
                self.edge(src, dst)
            else:
                self.edge(src, "unresolved")

    def parse_compound(self) -> tuple[str, list[str]]:
        if self.i < self.n and self.text[self.i] == "{":
            self.i += 1
        entry = self.block()
        self.begin(entry)
        current = entry
        open_edge = True
        while self.i < self.n and not self.failed:
            before = self.i
            self.skip_ws()
            if self.i >= self.n:
                break
            if self.text[self.i] == "}":
                self.i += 1
                break
            current, open_edge = self.parse_statement(current, open_edge)
            self.bump(before)
        self.seal(current)
        return entry, ([current] if open_edge else [])

    def parse_body(self) -> tuple[str, list[str]]:
        self.skip_ws()
        if self.i < self.n and self.text[self.i] == "{":
            return self.parse_compound()
        start = self.block()
        self.begin(start)
        end, open_edge = self.parse_statement(start, True)
        return start, ([end] if open_edge else [])

    def parse_statement(self, current: str, open_edge: bool) -> tuple[str, bool]:
        if self.failed:
            return current, False
        before = self.i
        self.skip_ws()
        if self.i >= self.n:
            return current, open_edge
        label = self.is_label()
        if label:
            self.eat_ident()
            self.skip_ws()
            if self.i < self.n and self.text[self.i] == ":":
                self.i += 1
            block = self.block()
            self.begin(block)
            self.labels[label] = block
            if open_edge:
                self.seal(current)
                self.edge(current, block)
            return block, True
        if not open_edge:
            current = self.block()
            self.begin(current)
            open_edge = True
        name = self.peek_ident()
        if name == "if":
            return self._parse_if(current, open_edge)
        if name in ("for", "while"):
            return self._parse_loop(current, open_edge)
        if name == "do":
            return self._parse_do(current, open_edge)
        if name == "switch":
            return self._parse_switch(current, open_edge)
        if name == "goto":
            self.eat_ident()
            target = self.eat_ident()
            self.gotos.append((current, target))
            self.skip_semi()
            self.seal(current)
            return current, False
        if name in ("return", "throw"):
            self.eat_ident()
            self.skip_semi()
            self.seal(current)
            if open_edge:
                self.edge(current, "exit")
            return current, False
        if name == "break":
            self.eat_ident()
            self.skip_semi()
            self.seal(current)
            target = self.break_stack[-1] if self.break_stack else "unresolved"
            if open_edge:
                self.edge(current, target)
            return current, False
        if name == "continue":
            self.eat_ident()
            self.skip_semi()
            self.seal(current)
            target = self.continue_stack[-1] if self.continue_stack else "unresolved"
            if open_edge:
                self.edge(current, target)
            return current, False
        if name == "try":
            self.eat_ident()
            self.seal(current)
            body_entry, body_falls = self.parse_body()
            if open_edge:
                self.edge(current, body_entry)
            merge = self.block()
            self.begin(merge)
            for block in body_falls:
                self.edge(block, merge)
            return merge, True
        if name == "catch":
            self.eat_ident()
            self.skip_balanced("(", ")")
            self.seal(current)
            body_entry, body_falls = self.parse_body()
            if open_edge:
                self.edge(current, body_entry)
            merge = self.block()
            self.begin(merge)
            for block in body_falls:
                self.edge(block, merge)
            # 没抛出的那条路不进 catch，直接接到后面。
            if open_edge:
                self.edge(current, merge)
            return merge, open_edge or bool(body_falls)
        if name == "else":
            self.eat_ident()
            _, falls = self.parse_body()
            self.bump(before)
            return current, open_edge or bool(falls)
        if self.i < self.n and self.text[self.i] == "{":
            self.seal(current)
            body_entry, body_falls = self.parse_compound()
            if open_edge:
                self.edge(current, body_entry)
            merge = self.block()
            self.begin(merge)
            for block in body_falls:
                self.edge(block, merge)
            if open_edge:
                self.edge(current, merge)
            return merge, open_edge
        if self.i < self.n and self.text[self.i] == "[":
            self.skip_balanced("[", "]")
            self.skip_ws()
            if self.i < self.n and self.text[self.i] == "(":
                self.skip_balanced("(", ")")
            self.skip_ws()
            if self.i < self.n and self.text[self.i] == "{":
                self.seal(current)
                body_entry, body_falls = self.parse_compound()
                if open_edge:
                    self.edge(current, body_entry)
                merge = self.block()
                self.begin(merge)
                for block in body_falls:
                    self.edge(block, merge)
                if open_edge:
                    self.edge(current, merge)
                return merge, open_edge
        self.skip_semi()
        self.seal(current)
        self.bump(before)
        return current, open_edge

    def _parse_if(self, current: str, open_edge: bool) -> tuple[str, bool]:
        self.eat_ident()
        self.skip_balanced("(", ")")
        self.seal(current)
        then_entry, then_falls = self.parse_body()
        if open_edge:
            self.edge(current, then_entry)
        self.skip_ws()
        else_falls: list[str]
        if self.peek_ident() == "else":
            self.eat_ident()
            else_entry, else_falls = self.parse_body()
            if open_edge:
                self.edge(current, else_entry)
        else:
            else_falls = [current] if open_edge else []
        merge = self.block()
        self.begin(merge)
        for block in then_falls:
            self.edge(block, merge)
        for block in else_falls:
            self.edge(block, merge)
        return merge, bool(then_falls or else_falls)

    def _parse_loop(self, current: str, open_edge: bool) -> tuple[str, bool]:
        self.eat_ident()
        self.skip_balanced("(", ")")
        self.seal(current)
        after = self.block()
        self.break_stack.append(after)
        self.continue_stack.append(current)
        body_entry, body_falls = self.parse_body()
        self.break_stack.pop()
        self.continue_stack.pop()
        if open_edge:
            self.edge(current, body_entry)
            self.edge(current, after)
        for block in body_falls:
            self.edge(block, current)
        self.begin(after)
        return after, open_edge

    def _parse_do(self, current: str, open_edge: bool) -> tuple[str, bool]:
        self.eat_ident()
        after = self.block()
        self.break_stack.append(after)
        self.continue_stack.append(current)
        body_entry, body_falls = self.parse_body()
        self.break_stack.pop()
        self.continue_stack.pop()
        if open_edge:
            self.seal(current)
            self.edge(current, body_entry)
        self.skip_ws()
        if self.peek_ident() == "while":
            self.eat_ident()
            cond = self.block()
            self.begin(cond)
            for block in body_falls:
                self.edge(block, cond)
            self.skip_balanced("(", ")")
            self.seal(cond)
            self.edge(cond, body_entry)
            self.edge(cond, after)
            self.skip_semi()
        self.begin(after)
        return after, open_edge

    def _parse_switch(self, current: str, open_edge: bool) -> tuple[str, bool]:
        self.eat_ident()
        self.skip_balanced("(", ")")
        self.seal(current)
        self.skip_ws()
        if self.i >= self.n or self.text[self.i] != "{":
            self.bump(self.i)
            return current, open_edge
        self.i += 1
        after = self.block()
        self.break_stack.append(after)
        prev: str | None = None
        prev_open = False
        while self.i < self.n and not self.failed:
            before = self.i
            self.skip_ws()
            if self.i >= self.n or self.text[self.i] == "}":
                break
            name = self.peek_ident()
            if name in ("case", "default"):
                self.skip_case()
                case_block = self.block()
                self.begin(case_block)
                if open_edge:
                    self.edge(current, case_block)
                if prev_open and prev:
                    self.edge(prev, case_block)
                prev, prev_open = self._until_case(case_block)
                continue
            prev, prev_open = self.parse_statement(self.block(), True)
            self.bump(before)
        if self.i < self.n and self.text[self.i] == "}":
            self.i += 1
        self.break_stack.pop()
        if prev_open and prev:
            self.edge(prev, after)
        self.begin(after)
        return after, open_edge

    def _until_case(self, current: str) -> tuple[str, bool]:
        open_edge = True
        while self.i < self.n and not self.failed:
            before = self.i
            self.skip_ws()
            if self.i >= self.n or self.text[self.i] == "}":
                break
            name = self.peek_ident()
            if name in ("case", "default"):
                break
            current, open_edge = self.parse_statement(current, open_edge)
            self.bump(before)
        return current, open_edge


def _fallback_cfg(text: str) -> dict[str, Any]:
    prepared = _prepare(text)
    start = prepared.find("{")
    if start < 0:
        start = 0
    return {
        "fallback": True,
        "blocks": [{"id": "b0", "start": start, "end": len(prepared)}],
        "nexts": [("entry", "b0"), ("b0", "exit")],
        "prepared": prepared,
    }


def _build_cfg(text: str) -> dict[str, Any]:
    prepared = _prepare(text)
    if prepared.count("{") != prepared.count("}"):
        result = _fallback_cfg(text)
        result["prepared"] = prepared
        return result
    parser = _Parser(prepared)
    try:
        ok = parser.parse_function()
    except Exception:
        ok = False
    if not ok or parser.failed or parser.stuck > 40 or not parser.blocks:
        result = _fallback_cfg(text)
        result["prepared"] = prepared
        return result
    return {
        "fallback": False,
        "blocks": parser.blocks,
        "nexts": parser.nexts,
        "prepared": prepared,
    }


def _assign_calls(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    sites = _call_sites(cfg["prepared"])
    blocks = [item for item in cfg["blocks"] if item.get("start") is not None and item.get("end") is not None]
    for block in blocks:
        block["calls"] = []
    for site in sites:
        owners = [
            block for block in blocks
            if block["start"] <= site["start"] < block["end"]
        ]
        if owners:
            owner = min(owners, key=lambda block: block["end"] - block["start"])
        else:
            prev = [block for block in blocks if block["start"] <= site["start"]]
            owner = prev[-1] if prev else (blocks[0] if blocks else None)
        if owner is not None:
            owner.setdefault("calls", []).append(site)
    return sites


def _arg_end(text: str, start: int) -> int:
    paren = text.find("(", start)
    if paren < 0:
        return start
    depth = 0
    index = paren
    while index < len(text):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return max(start, len(text) - 1)


_ARG_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ARG_VALUE = re.compile(
    r"^(?:True|False|None|true|false|null|nullptr|[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)$"
)
_ARG_LIMIT = 8


def _short_args(args: Any) -> list[str]:
    """只留短关键字参数。字符串、数字和长表达式丢掉。"""
    found: list[str] = []
    seen: set[str] = set()
    for raw in args or []:
        text = str(raw).strip()
        if "=" not in text:
            continue
        name, value = text.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not _ARG_NAME.fullmatch(name) or len(value) > 40 or not _ARG_VALUE.fullmatch(value):
            continue
        token = f"{name}={value}"
        if token in seen:
            continue
        seen.add(token)
        found.append(token)
    found.sort()
    return found[:_ARG_LIMIT]


def _call_changed(prepared: str, raw: str, site: dict[str, Any], changed_lines: set[str]) -> bool:
    start = int(site.get("start") or 0)
    end = _arg_end(prepared, start)
    if prepared.count("\n") != raw.count("\n"):
        end = start
    lines = raw.split("\n")
    first = _line_at(prepared, start)
    last = _line_at(prepared, end)
    for line_no in range(first, last + 1):
        if 1 <= line_no <= len(lines) and lines[line_no - 1].strip() in changed_lines:
            return True
    return False


def _lookup_defs(pairs: list[dict[str, Any]]) -> dict[tuple[str, str, str, int], dict[str, Any]]:
    found: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for pair in pairs:
        key = (
            pair.get("sha") or "",
            pair.get("path") or "",
            pair.get("function_name") or "",
            (pair.get("positive") or {}).get("start_line") or 0,
        )
        found[key] = pair
    return found


def _defs_for(pair: dict[str, Any] | None, name: str) -> list[dict[str, Any]]:
    if not pair:
        return []
    return [item for item in (pair.get("definitions") or []) if item.get("name") == name]


class _QuietCatalog:
    """状态图不再把同名调用标成申请或释放。"""

    apis: list[Any] = []

    def kind(self, recv: str, name: str) -> str:
        del recv, name
        return ""


_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CALL_RE = re.compile(
    r"(?:([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\("
)
_EQ_RE = re.compile(r"(?<![=!<>:])=(?!=)")
_HEADER_RE = re.compile(r"^(?:if|elif|while)\b")


def _blank_line(line: str) -> str:
    out: list[str] = []
    quote = ""
    index = 0
    while index < len(line):
        if quote:
            if line.startswith(quote, index):
                out.append(" " * len(quote))
                index += len(quote)
                quote = ""
                continue
            out.append(" ")
            index += 1
            continue
        if line[index] == "#":
            out.append(" " * (len(line) - index))
            break
        if line[index] in ("'", '"'):
            quote = line[index]
            out.append(" ")
            index += 1
            continue
        out.append(line[index])
        index += 1
    return "".join(out)


def _idents(text: str) -> list[str]:
    return _IDENT_RE.findall(text)


def _overlay_state(
    functions: list[dict[str, Any]],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    names: StateNames,
) -> None:
    """在已有控制流上补关卡、写入、读取。边用 calls，训练时才留得下。"""
    if not names.active:
        return
    blocks: dict[int, list[dict[str, Any]]] = {}
    for node in nodes:
        if node.get("type") == "block":
            blocks.setdefault(int(node.get("function_index") or 0), []).append(node)
    seen_edge = {(edge.get("from"), edge.get("to"), edge.get("type")) for edge in edges}

    def link(src: str, dst: str) -> None:
        key = (src, dst, "calls")
        if not src or not dst or src == dst or key in seen_edge:
            return
        seen_edge.add(key)
        edges.append({"from": src, "to": dst, "type": "calls"})

    for findex, func in enumerate(functions):
        raw = func["item"].get("text") or ""
        fname = func.get("fname") or func["item"].get("function_name") or ""
        changed_lines = set(func.get("changed_lines") or [])
        lines = raw.split("\n")
        parsed: list[tuple[int, int, str, str]] = []
        for offset, raw_line in enumerate(lines, start=1):
            code = _blank_line(raw_line)
            if not code.strip():
                continue
            parsed.append((offset, len(code) - len(code.lstrip()), raw_line.strip(), code))
        if not parsed:
            continue
        own = blocks.get(findex) or []

        def block_of(line_no: int) -> str:
            matches = [
                block for block in own
                if int(block.get("start_line") or 1) <= line_no <= int(block.get("end_line") or line_no)
            ]
            if not matches:
                return own[0]["id"] if own else ""
            chosen = min(matches, key=lambda block: (int(block["end_line"]) - int(block["start_line"]), block["id"]))
            return str(chosen["id"])

        made: dict[tuple[int, str, str], str] = {}
        counter = 0

        def add_node(line_no: int, kind: str, node_name: str, raw_line: str, args: list[str]) -> str:
            nonlocal counter
            key = (line_no, kind, node_name)
            if key in made:
                return made[key]
            counter += 1
            cid = f"f{findex}_s{counter}"
            made[key] = cid
            nodes.append({
                "id": cid,
                "type": "call",
                "function": fname,
                "function_index": findex,
                "name": node_name,
                "sensitive": True,
                "changed": raw_line in changed_lines,
                "kind": kind,
                "resolved": True,
                "line": line_no,
                "args": args[:8],
            })
            link(block_of(line_no), cid)
            return cid

        def known_args(text: str, skip: str) -> list[str]:
            found: list[str] = []
            seen: set[str] = set()
            for ident in _idents(text):
                label = ""
                if ident in names.states:
                    label = ident
                elif ident in names.masks:
                    label = names.masks[ident]
                elif names.call_guard(ident):
                    label = names.call_guard(ident)
                if not label or label == skip or label in seen:
                    continue
                seen.add(label)
                found.append(label)
            found.sort()
            return found

        suite_guards: list[tuple[str, int, int]] = []
        for index, (line_no, indent, raw_line, code) in enumerate(parsed):
            header = code.lstrip()
            if not _HEADER_RE.match(header):
                continue
            mask_names = []
            for ident in _idents(header):
                if ident in names.masks and names.masks[ident] not in mask_names:
                    mask_names.append(names.masks[ident])
            if not mask_names:
                continue
            end = line_no
            for nxt_no, nxt_indent, _nxt_raw, nxt_code in parsed[index + 1:]:
                if nxt_code.strip() and nxt_indent <= indent:
                    break
                end = nxt_no
            for mask in mask_names:
                gid = add_node(line_no, "guard", mask, raw_line, known_args(header, mask))
                suite_guards.append((gid, line_no, end))

        for line_no, _indent, raw_line, code in parsed:
            for match in _CALL_RE.finditer(code):
                guard = names.call_guard(match.group(2) or "")
                if not guard:
                    continue
                paren = code.find("(", match.start())
                arg_text = code[paren:] if paren >= 0 else ""
                add_node(line_no, "guard", guard, raw_line, known_args(arg_text, guard))
            eq = _EQ_RE.search(code)
            if eq:
                left, right = code[:eq.start()], code[eq.end():]
                wrote: set[str] = set()
                for ident in _idents(left):
                    if ident not in names.states or ident in wrote:
                        continue
                    wrote.add(ident)
                    add_node(line_no, "write", ident, raw_line, [])
                read: set[str] = set()
                for ident in _idents(right):
                    if ident not in names.states or ident in wrote or ident in read:
                        continue
                    read.add(ident)
                    add_node(line_no, "read", ident, raw_line, [])
                for ident in _idents(left):
                    mask = names.masks.get(ident) or ""
                    if mask:
                        add_node(line_no, "guard", mask, raw_line, known_args(right, mask))
            else:
                seen_read: set[str] = set()
                for ident in _idents(code):
                    if ident not in names.states or ident in seen_read:
                        continue
                    seen_read.add(ident)
                    add_node(line_no, "read", ident, raw_line, [])

        function_guard = names.function_guard(fname)
        function_id = ""
        if function_guard:
            def_line = next((item for item in parsed if item[2].startswith("def ")), parsed[0])
            function_id = add_node(def_line[0], "guard", function_guard, def_line[2], [])

        by_line: dict[int, list[str]] = {}
        for (line_no, kind, _node_name), cid in made.items():
            if kind in ("write", "read"):
                by_line.setdefault(line_no, []).append(cid)
        if function_id:
            for cids in by_line.values():
                for cid in cids:
                    link(function_id, cid)
        for gid, start, end in suite_guards:
            for line_no, cids in by_line.items():
                if start <= line_no <= end:
                    for cid in cids:
                        link(gid, cid)
        for line_no, _indent, _raw_line, _code in parsed:
            guards_here = [
                cid for (guard_line, kind, _node_name), cid in made.items()
                if guard_line == line_no and kind == "guard" and cid != function_id
            ]
            for gid in guards_here:
                for cid in by_line.get(line_no, []):
                    link(gid, cid)


def build_state_view(
    text: str,
    function_name: str,
    names: StateNames,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """给打分用。和训练图一样的关卡、写入、读取。"""
    cfg = _build_cfg(text)
    nodes: list[dict[str, Any]] = [
        {"id": "f0_entry", "type": "entry", "function": function_name, "function_index": 0},
        {"id": "f0_exit", "type": "exit", "function": function_name, "function_index": 0},
    ]
    kept = {"f0_entry", "f0_exit"}
    for block in cfg.get("blocks") or []:
        bid = f"f0_{block['id']}"
        if bid in kept:
            continue
        start = int(block.get("start") or 0)
        end = int(block.get("end") or start)
        nodes.append({
            "id": bid,
            "type": "block",
            "function": function_name,
            "function_index": 0,
            "start_line": _line_at(text, start),
            "end_line": _line_at(text, max(start, end - 1)),
        })
        kept.add(bid)
    edges: list[dict[str, Any]] = []
    idmap = {block["id"]: f"f0_{block['id']}" for block in cfg.get("blocks") or []}
    idmap["entry"] = "f0_entry"
    idmap["exit"] = "f0_exit"
    seen: set[tuple[str, str]] = set()
    for src, dst in cfg.get("nexts") or []:
        left = idmap.get(src)
        right = idmap.get(dst)
        if not left or not right or left not in kept or right not in kept or (left, right) in seen:
            continue
        seen.add((left, right))
        edges.append({"from": left, "to": right, "type": "next"})
    _overlay_state(
        [{
            "item": {"text": text, "function_name": function_name},
            "fname": function_name,
            "changed_lines": set(),
        }],
        nodes,
        edges,
        names,
    )
    for node in nodes:
        node.pop("function", None)
        node.pop("function_index", None)
        node.pop("line", None)
        node.pop("resolved", None)
        node.pop("changed", None)
        node.pop("start_line", None)
        node.pop("end_line", None)
    return nodes, edges, bool(cfg.get("fallback"))


def _build_side(
    group: dict[str, Any],
    side: str,
    *,
    catalog: Any,
    skip: set[str],
    defs: dict[tuple[str, str, str, int], dict[str, Any]],
    max_paths: int,
    max_path_nodes: int,
    state_names: StateNames | None = None,
) -> dict[str, Any]:
    label = "yes" if side == "positive" else "no"
    draw_catalog = catalog
    if state_names is not None and state_names.active:
        draw_catalog = _QuietCatalog()
    functions = []
    diff_by_index: list[dict[str, Any]] = list(group.get("difference") or [])
    member_index = 0
    missing_context = False
    for item in group.get(side) or []:
        if item.get("role") == "context" and side == "negative" and not item.get("text"):
            missing_context = True
            continue
        if not (item.get("text") or "").strip():
            if item.get("role") == "context":
                missing_context = True
            continue
        diff = {"added": [], "removed": []}
        member = None
        if item.get("role") == "member" and member_index < len(group.get("members") or []):
            member = group["members"][member_index]
            if member_index < len(diff_by_index):
                diff = diff_by_index[member_index]
            member_index += 1
        link_name = (member or {}).get("function_name") or item.get("function_name") or ""
        pair = None
        if member is not None:
            pair = defs.get((
                group.get("sha") or "",
                member.get("path") or item.get("path") or "",
                link_name,
                ((member.get("positive_lines") or [0])[0]) or 0,
            ))
        functions.append({
            "item": item,
            "diff": diff,
            "pair": pair,
            "fname": link_name,
            "link_name": link_name,
            "cfg": _build_cfg(item.get("text") or ""),
        })
        _assign_calls(functions[-1]["cfg"])

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    unresolved: list[str] = []
    fallback = False
    call_index: dict[tuple[int, int], str] = {}

    for findex, func in enumerate(functions):
        item = func["item"]
        fname = item.get("function_name") or ""
        raw = item.get("text") or ""
        cfg = func["cfg"]
        fallback = fallback or bool(cfg.get("fallback"))
        nodes.append({"id": f"f{findex}_entry", "type": "entry", "function": fname, "function_index": findex})
        nodes.append({"id": f"f{findex}_exit", "type": "exit", "function": fname, "function_index": findex})
        if any(src == "unresolved" or dst == "unresolved" for src, dst in cfg["nexts"]):
            nodes.append({
                "id": f"f{findex}_unresolved",
                "type": "unresolved_jump",
                "function": fname,
                "function_index": findex,
            })
        diff_added = {line.strip() for line in (func["diff"].get("added") or []) if line.strip()}
        diff_removed = {line.strip() for line in (func["diff"].get("removed") or []) if line.strip()}
        changed_lines = diff_added if side == "positive" else diff_removed
        func["changed_lines"] = changed_lines
        pair = func["pair"]
        unresolved_names = set((pair or {}).get("unresolved_names") or [])
        seen_span: set[tuple[str, int]] = set()
        for block in cfg["blocks"]:
            bid = f"f{findex}_{block['id']}"
            start_line = _line_at(raw, block["start"] or 0)
            end_line = _line_at(raw, max((block["start"] or 0), (block["end"] or 1) - 1))
            nodes.append({
                "id": bid,
                "type": "block",
                "function": fname,
                "function_index": findex,
                "start_line": start_line,
                "end_line": end_line,
            })
            for site in block.get("calls") or []:
                key = (findex, site["start"])
                if key in seen_span:
                    continue
                seen_span.add(key)
                cid = f"f{findex}_c{len(call_index)}"
                call_index[key] = cid
                name = site["name"]
                recv = site.get("recv") or ""
                line = _line_at(raw, site["start"])
                kind = draw_catalog.kind(recv, name)
                sensitive = bool(kind)
                changed = _call_changed(cfg["prepared"], raw, site, changed_lines)
                resolved = name not in unresolved_names
                ref = _resource(cfg["prepared"], site, skip)
                lhs = _lhs_before(cfg["prepared"], site["start"]) if kind == "create" else None
                resource = ""
                if kind == "create" and lhs and not lhs[2]:
                    resource = lhs[1]
                elif kind == "release" and ref:
                    resource = ref[1]
                node = {
                    "id": cid,
                    "type": "call",
                    "function": fname,
                    "function_index": findex,
                    "name": name,
                    "sensitive": sensitive,
                    "changed": changed,
                    "kind": kind,
                    "resolved": resolved,
                    "line": line,
                    "args": _short_args(site.get("args")),
                }
                if resource and resource not in skip:
                    node["resource"] = resource
                if lhs:
                    node["lhs_root"] = lhs[0]
                if ref:
                    node["arg_root"] = ref[0]
                nodes.append(node)
                edges.append({"from": bid, "to": cid, "type": "calls"})
                if not resolved and name not in unresolved:
                    unresolved.append(name)
                _expand_call(
                    node, pair, cid, fname, findex, draw_catalog,
                    nodes, edges, unresolved,
                )
        idmap = {block["id"]: f"f{findex}_{block['id']}" for block in cfg["blocks"]}
        idmap["entry"] = f"f{findex}_entry"
        idmap["exit"] = f"f{findex}_exit"
        idmap["unresolved"] = f"f{findex}_unresolved"
        seen_edge: set[tuple[str, str]] = set()
        for src, dst in cfg["nexts"]:
            a = idmap.get(src)
            b = idmap.get(dst)
            if not a or not b or (a, b) in seen_edge:
                continue
            seen_edge.add((a, b))
            edges.append({"from": a, "to": b, "type": "next"})

    if state_names is not None:
        _overlay_state(functions, nodes, edges, state_names)
    _add_release_edges(nodes, edges)
    _add_cross_edges(group, functions, nodes, edges, skip)
    paths, truncated = _paths(nodes, edges, max_paths=max_paths, max_nodes=max_path_nodes)
    return {
        "label": label,
        "nodes": nodes,
        "edges": edges,
        "paths": paths,
        "cfg_fallback": fallback,
        "unresolved_calls": unresolved,
        "paths_truncated": truncated,
        "context_before_missing": missing_context or bool(group.get("context_before_missing") and side == "negative"),
    }


def _expand_call(
    node: dict[str, Any],
    pair: dict[str, Any] | None,
    cid: str,
    fname: str,
    findex: int,
    catalog: Any,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    unresolved: list[str],
) -> None:
    if node.get("kind"):
        return
    name = node.get("name") or ""
    matches = _defs_for(pair, name)
    if len(matches) != 1:
        return
    body = matches[0].get("text") or ""
    apis = []
    for api in catalog.apis:
        if api.type_qualifier or not api.qualifier:
            token = api.method
        else:
            token = f"{api.qualifier}.{api.method}"
        if re.search(rf"(?<![\w.]){re.escape(token)}\b", body):
            apis.append(api)
    for offset, api in enumerate(apis):
        xid = f"{cid}_x{offset}"
        nodes.append({
            "id": xid,
            "type": "call",
            "function": fname,
            "name": api.method,
            "sensitive": True,
            "changed": node.get("changed", False),
            "kind": "release" if api.release else "create",
            "resolved": True,
            "expanded_from": name,
            "line": node.get("line"),
            "args": [],
        })
        edges.append({"from": cid, "to": xid, "type": "expands"})
        node["sensitive"] = True


def _add_release_edges(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> None:
    by_func: dict[str, list[dict[str, Any]]] = {}
    for node in nodes:
        if node.get("type") == "call" and not node.get("expanded_from"):
            by_func.setdefault(node.get("function") or "", []).append(node)
    for calls in by_func.values():
        calls.sort(key=lambda item: (item.get("line") or 0, item["id"]))
        pending: dict[str, list[str]] = {}
        for call in calls:
            kind = call.get("kind")
            if kind == "create":
                resource = call.get("resource") or ""
                if resource:
                    pending.setdefault(resource, []).append(call["id"])
            elif kind == "release":
                resource = call.get("resource") or ""
                if resource and pending.get(resource):
                    src = pending[resource].pop()
                    edges.append({"from": src, "to": call["id"], "type": "releases"})


def _touches(call: dict[str, Any], evidence: str, prepared: str) -> bool:
    if not evidence or ":" in evidence:
        return False
    if call.get("resource") == evidence or call.get("lhs_root") == evidence or call.get("arg_root") == evidence:
        return True
    if not prepared:
        return False
    window_name = call.get("name") or ""
    if window_name and re.search(rf"\b{re.escape(evidence)}\b", prepared):
        resource = call.get("resource") or ""
        if resource and re.search(
            rf"\b{re.escape(evidence)}\b.{{0,180}}\b{re.escape(resource)}\b|\b{re.escape(resource)}\b.{{0,180}}\b{re.escape(evidence)}\b",
            prepared,
            re.S,
        ):
            return True
    return False


def _add_cross_edges(
    group: dict[str, Any],
    functions: list[dict[str, Any]],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    skip: set[str],
) -> None:
    del skip
    by_name: dict[str, list[int]] = {}
    for index, func in enumerate(functions):
        name = func.get("link_name") or func["item"].get("function_name") or ""
        by_name.setdefault(name, []).append(index)
    calls_by_index: dict[int, list[dict[str, Any]]] = {}
    for node in nodes:
        if node.get("type") == "call" and not node.get("expanded_from"):
            calls_by_index.setdefault(node.get("function_index"), []).append(node)

    def entry_of(index: int) -> str:
        return f"f{index}_entry"

    def link_nodes(src: str, dst: str, kind: str, evidence: str) -> None:
        if src and dst and src != dst:
            edges.append({"from": src, "to": dst, "type": kind, "evidence": evidence})

    for link in group.get("links") or []:
        left = by_name.get(link.get("a") or "", [])
        right = by_name.get(link.get("b") or "", [])
        evidence = link.get("evidence") or ""
        reason = link.get("reason") or ""
        for i in left:
            for j in right:
                if i == j:
                    continue
                if reason == "call":
                    for call in calls_by_index.get(i, []):
                        if call.get("name") == evidence:
                            link_nodes(call["id"], entry_of(j), "calls", evidence)
                elif reason == "global":
                    left_calls = [call for call in calls_by_index.get(i, []) if _touches(call, evidence, functions[i]["cfg"]["prepared"])]
                    right_calls = [call for call in calls_by_index.get(j, []) if _touches(call, evidence, functions[j]["cfg"]["prepared"])]
                    if left_calls and right_calls:
                        for call in left_calls[:3]:
                            for other in right_calls[:3]:
                                link_nodes(call["id"], other["id"], "via_global", evidence)
                    elif left_calls:
                        for call in left_calls[:3]:
                            link_nodes(call["id"], entry_of(j), "via_global", evidence)
                    elif right_calls:
                        for call in right_calls[:3]:
                            link_nodes(entry_of(i), call["id"], "via_global", evidence)
                    else:
                        link_nodes(entry_of(i), entry_of(j), "via_global", evidence)
                else:
                    field = evidence.split(":")[-1]
                    left_calls = [call for call in calls_by_index.get(i, []) if call.get("resource") == field or call.get("arg_root") == field or call.get("lhs_root") == field]
                    right_calls = [call for call in calls_by_index.get(j, []) if call.get("resource") == field or call.get("arg_root") == field or call.get("lhs_root") == field]
                    if left_calls and right_calls:
                        for call in left_calls[:3]:
                            for other in right_calls[:3]:
                                link_nodes(call["id"], other["id"], "via_field", evidence)
                    else:
                        link_nodes(entry_of(i), entry_of(j), "via_field", evidence)


def _paths(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    *,
    max_paths: int,
    max_nodes: int,
) -> tuple[list[dict[str, Any]], bool]:
    from collections import deque

    by_id = {node["id"]: node for node in nodes}
    calls_of: dict[str, list[str]] = {}
    adj: dict[str, list[str]] = {}
    cross: dict[str, list[str]] = {}
    for edge in edges:
        src = edge["from"]
        dst = edge["to"]
        kind = edge["type"]
        if kind == "calls" and by_id.get(dst, {}).get("type") == "call" and by_id.get(src, {}).get("type") == "block":
            calls_of.setdefault(src, []).append(dst)
            continue
        if kind == "next":
            adj.setdefault(src, []).append(dst)
        else:
            cross.setdefault(src, []).append(dst)
    call_block: dict[str, str] = {}
    for block, calls in calls_of.items():
        calls.sort(key=lambda cid: ((by_id[cid].get("line") or 0), cid))
        for cid in calls:
            call_block[cid] = block

    found: list[dict[str, Any]] = []
    state = {"truncated": False}

    def marked(node_id: str) -> bool:
        node = by_id.get(node_id) or {}
        return bool(node.get("sensitive") or node.get("changed"))

    def bfs(start: str, goal: str, banned: set[str]) -> list[str] | None:
        if start == goal:
            return [start]
        queue: deque[list[str]] = deque([[start]])
        seen = {start}
        while queue:
            path = queue.popleft()
            for nxt in adj.get(path[-1], []):
                if nxt in seen or nxt in banned:
                    continue
                nxt_path = path + [nxt]
                if nxt == goal:
                    return nxt_path
                seen.add(nxt)
                queue.append(nxt_path)
        return None

    def reach_exit(path: list[str], exit_id: str) -> list[str]:
        if not path or path[-1] == exit_id:
            return path
        on_path = set(path)
        for node in [path[-1], *reversed(path[:-1])]:
            for nxt in adj.get(node, []):
                if nxt in on_path:
                    continue
                rest = bfs(nxt, exit_id, on_path)
                if rest:
                    return path + rest
        return path

    def materialize(block_path: list[str], focus: str | None) -> dict[str, Any]:
        out: list[str] = []
        for bid in block_path:
            node = by_id.get(bid) or {}
            if node.get("type") in ("entry", "exit", "unresolved_jump"):
                out.append(bid)
            for cid in calls_of.get(bid, []):
                if not (marked(cid) or cid == focus):
                    continue
                out.append(cid)
                for nxt in cross.get(cid, []):
                    if (by_id.get(nxt) or {}).get("expanded_from"):
                        out.append(nxt)
        if len(out) > max_nodes:
            state["truncated"] = True
            must = {
                nid for nid in out
                if (by_id[nid].get("type") in ("entry", "exit", "unresolved_jump"))
                or by_id[nid].get("sensitive")
                or nid == focus
            }
            room = max_nodes - len(must)
            chosen = set(must)
            for nid in out:
                if nid in chosen or room <= 0:
                    continue
                chosen.add(nid)
                room -= 1
            out = [nid for nid in out if nid in chosen]
        hit = []
        for nid in out:
            node = by_id[nid]
            if node.get("type") == "call" and marked(nid):
                hit.append(node.get("name") or nid)
        return {"nodes": out, "marked": list(dict.fromkeys(hit))}

    def add_local(cid: str) -> dict[str, Any] | None:
        block = call_block.get(cid)
        node = by_id.get(cid) or {}
        if node.get("expanded_from"):
            return None
        if not block:
            return None
        index = node.get("function_index")
        if index is None:
            return None
        entry = f"f{index}_entry"
        exit_id = f"f{index}_exit"
        prefix = bfs(entry, block, set())
        if not prefix:
            return None
        full = reach_exit(prefix, exit_id)
        if full[-1] != exit_id:
            unresolved = f"f{index}_unresolved"
            alt = reach_exit(prefix, unresolved)
            if alt and (by_id.get(alt[-1]) or {}).get("type") == "unresolved_jump":
                full = alt
        item = materialize(full, cid)
        if item["marked"]:
            found.append(item)
        return item

    def add_cross(cid: str, local: dict[str, Any]) -> None:
        for nxt in cross.get(cid, []):
            target = by_id.get(nxt) or {}
            if target.get("expanded_from"):
                continue
            local_nodes = [nid for nid in local["nodes"] if (by_id.get(nid) or {}).get("type") != "exit"]
            remote_nodes: list[str] = []
            if target.get("type") == "entry":
                index = target.get("function_index")
                tail = bfs(nxt, f"f{index}_exit", set()) if index is not None else None
                if tail:
                    remote_nodes = materialize(tail, None)["nodes"]
            elif target.get("type") == "call":
                tblock = call_block.get(nxt)
                index = target.get("function_index")
                if tblock is not None and index is not None:
                    prefix = bfs(tblock, tblock, set()) or [tblock]
                    tail = reach_exit(prefix, f"f{index}_exit")
                    remote_nodes = materialize(tail, nxt)["nodes"]
                else:
                    remote_nodes = [nxt]
            if not remote_nodes:
                continue
            merged = local_nodes + [nid for nid in remote_nodes if nid not in local_nodes]
            if len(merged) > max_nodes:
                state["truncated"] = True
                merged = merged[:max_nodes]
            hit = []
            for nid in merged:
                node = by_id.get(nid) or {}
                if node.get("type") == "call" and marked(nid):
                    hit.append(node.get("name") or nid)
            if hit:
                found.append({"nodes": merged, "marked": list(dict.fromkeys(hit))})

    sensitive = [
        node["id"] for node in nodes
        if node.get("type") == "call" and node.get("sensitive") and not node.get("expanded_from")
    ]
    changed = [
        node["id"] for node in nodes
        if node.get("type") == "call" and node.get("changed") and not node.get("sensitive") and not node.get("expanded_from")
    ]
    for cid in sensitive:
        local = add_local(cid)
        if local:
            add_cross(cid, local)
    for cid in changed:
        if len(found) >= max_paths:
            state["truncated"] = True
            break
        local = add_local(cid)
        if local:
            add_cross(cid, local)

    unique = []
    seen_paths: set[tuple[str, ...]] = set()
    for item in found:
        key = tuple(item["nodes"])
        if key in seen_paths or not item["nodes"]:
            continue
        seen_paths.add(key)
        unique.append(item)

    def rank(item: dict[str, Any]) -> tuple[int, int, int]:
        last = by_id.get(item["nodes"][-1], {}) if item["nodes"] else {}
        has_sensitive = any((by_id.get(nid) or {}).get("sensitive") for nid in item["nodes"])
        return (0 if has_sensitive else 1, 0 if last.get("type") == "exit" else 1, -len(item["nodes"]))

    unique.sort(key=rank)
    if len(unique) > max_paths:
        state["truncated"] = True
        unique = unique[:max_paths]
    return unique, state["truncated"]


def _count(side: dict[str, Any], field: str, value: Any = None) -> int:
    if field == "sensitive":
        return sum(1 for node in side["nodes"] if node.get("sensitive"))
    if field == "changed":
        return sum(1 for node in side["nodes"] if node.get("changed"))
    return 0


def _report_row(record: dict[str, Any]) -> dict[str, Any]:
    yes = record["yes"]
    no = record["no"]
    return {
        "group_id": record["group_id"],
        "repository": record["repository"],
        "sha": record["sha"],
        "kind": record["kind"],
        "function_count": record["function_count"],
        "split_from": record.get("split_from") or "",
        "functions": record["functions"],
        "yes_nodes": len(yes["nodes"]),
        "yes_edges": len(yes["edges"]),
        "yes_sensitive": _count(yes, "sensitive"),
        "yes_changed": _count(yes, "changed"),
        "yes_paths": len(yes["paths"]),
        "yes_fallback": yes["cfg_fallback"],
        "yes_unresolved": yes["unresolved_calls"],
        "yes_truncated": yes["paths_truncated"],
        "no_nodes": len(no["nodes"]),
        "no_edges": len(no["edges"]),
        "no_sensitive": _count(no, "sensitive"),
        "no_changed": _count(no, "changed"),
        "no_paths": len(no["paths"]),
        "no_fallback": no["cfg_fallback"],
        "no_unresolved": no["unresolved_calls"],
        "no_truncated": no["paths_truncated"],
        "context_before_missing": bool(no.get("context_before_missing")),
    }


def run_node_23(**kwargs: Any) -> dict[str, Any]:
    node_cfg = get_node_config("node_22")
    own = get_node_config("node_23")
    cfg = dict(node_cfg)
    cfg.update(own or {})
    cfg.update({key: value for key, value in kwargs.items() if value is not None})
    skip = _names(cfg, "skip_names", _SKIP_DEFAULT)
    catalog = _load_catalog(RULES_PATH)
    state_names = load_state_names(RULES_PATH)
    max_paths = int(cfg.get("max_paths") or 32)
    max_path_nodes = int(cfg.get("max_path_nodes") or 40)

    groups = [row for row in _load_jsonl(GROUPS_PATH) if not row.get("summary")]
    pairs = _load_jsonl(PAIRS_PATH)
    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 按一处误用画图")
    print(f"{'=' * 60}")
    if state_names.active:
        print(
            "状态图。关卡 "
            + ", ".join(sorted(state_names.guards))
            + "。状态 "
            + ", ".join(sorted(state_names.states))
        )
    else:
        print(f"调用图。敏感调用 {len(catalog.apis)} 个，创建 {catalog.creates}，释放 {catalog.releases}")
    if not groups:
        print(f"❌ 没有输入: {GROUPS_PATH}")
        return {"success": False, "error": f"没有输入: {GROUPS_PATH}", "input": 0, "groups": 0}

    defs = _lookup_defs(pairs)
    pieces: list[dict[str, Any]] = []
    split_count = 0
    for group in groups:
        parts = _split_group(group, catalog, skip)
        if len(parts) > 1:
            split_count += 1
        pieces.extend(parts)

    graphs = []
    report = []
    for group in pieces:
        yes = _build_side(
            group, "positive", catalog=catalog, skip=skip,
            defs=defs, max_paths=max_paths, max_path_nodes=max_path_nodes,
            state_names=state_names,
        )
        no = _build_side(
            group, "negative", catalog=catalog, skip=skip,
            defs=defs, max_paths=max_paths, max_path_nodes=max_path_nodes,
            state_names=state_names,
        )
        record = {
            "group_id": group.get("group_id"),
            "repository": group.get("repository") or "",
            "sha": group.get("sha") or "",
            "topic": group.get("topic") or "",
            "kind": group.get("kind") or "",
            "function_count": group.get("function_count") or len(group.get("members") or []),
            "split_from": group.get("split_from") or "",
            "functions": [item.get("function_name") or "" for item in (group.get("members") or [])],
            "yes": yes,
            "no": no,
        }
        graphs.append(record)
        report.append(_report_row(record))

    fallback = sum(1 for row in report if row["yes_fallback"] or row["no_fallback"])
    with_path = sum(1 for row in report if row["yes_paths"] or row["no_paths"])
    unresolved = sum(1 for row in report if row["yes_unresolved"] or row["no_unresolved"])
    summary = {
        "summary": True,
        "input_groups": len(groups),
        "groups": len(pieces),
        "split": split_count,
        "graphs": len(pieces) * 2,
        "with_marked_path": with_path,
        "fallback_groups": fallback,
        "unresolved_groups": unresolved,
    }
    report.append(summary)
    _write_jsonl(GRAPHS_PATH, graphs)
    _write_jsonl(REPORT_PATH, report)
    print(
        f"读入 {len(groups)} | 拆开 {split_count} | 误用 {len(pieces)} | 图 {len(pieces) * 2} | "
        f"有路径 {with_path} | 退回顺序 {fallback} | 有未展开 {unresolved}"
    )
    for row in report:
        if row.get("summary"):
            continue
        if row.get("split_from"):
            print(f"  拆开 {row['split_from']} -> {row['group_id']} {', '.join(row['functions'][:4])}")
    print(f"写出 {GRAPHS_PATH}")
    print(f"写出 {REPORT_PATH}")
    return {
        "success": True,
        "input": len(groups),
        "groups": len(pieces),
        "split": split_count,
        "graphs": len(pieces) * 2,
        "with_marked_path": with_path,
        "fallback_groups": fallback,
        "unresolved_groups": unresolved,
        "graphs_file": GRAPHS_PATH,
        "report_file": REPORT_PATH,
    }
