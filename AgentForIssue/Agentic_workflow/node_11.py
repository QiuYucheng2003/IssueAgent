# Node 11：对 node 8 落地目录做静态抽取（不判泄漏、不跑程序、不读 node 9）。
# 只认 node 6 规则里的符号：入口 = 含有 key_apis 真代码的那个函数。
# hit_hints 加厚给 Node 9：函数原文 + 创建点 + 同函数/跨函数 Delete。

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

try:
    from config_loader import get_base_dir, get_config, get_node_config
except ImportError:
    from Agentic_workflow.config_loader import get_base_dir, get_config, get_node_config

try:
    from nodes import (
        _activate_search_scope,
        _list_node7_mode_candidate_files,
        _load_node7_search_scope,
        _node11_extract_path_from_candidates_file,
        _node11_extract_prefix,
        _node7_candidates_stem,
        _normalize_node7_search_scope,
        _pattern_index_from_candidates_stem,
        _search_scope_label,
        index_jdk_local_candidates,
    )
except ImportError:
    from Agentic_workflow.nodes import (
        _activate_search_scope,
        _list_node7_mode_candidate_files,
        _load_node7_search_scope,
        _node11_extract_path_from_candidates_file,
        _node11_extract_prefix,
        _node7_candidates_stem,
        _normalize_node7_search_scope,
        _pattern_index_from_candidates_stem,
        _search_scope_label,
        index_jdk_local_candidates,
    )

BASE_DIR = get_base_dir()
NODE_8_SOURCE_DIR = os.path.join(BASE_DIR, "node_8_source_code")

_SKIP_DIR_NAMES = {".git", "__pycache__"}
_MAX_FILE_BYTES = 2 * 1024 * 1024
_C_FAMILY = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"}
_JDK_HEADER_EXTS = {".h", ".hh", ".hpp", ".hxx"}
_BRACE_EXTS = {".java", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".js", ".ts", ".kt", ".go"}
_CONTROL_NAMES = {"if", "for", "while", "switch", "catch", "else", "do", "try", "synchronized"}

_NATIVE_METHOD_RE = re.compile(
    r"(?:(?:public|protected|private|static|final|synchronized|native|strictfp)\s+)+native\s+"
    r"(?:[\w.<>,\[\]?]+\s+)+([A-Za-z_]\w*)\s*\(([^)]*)\)",
)
_CLASS_RE = re.compile(
    r"\b(?:public|protected|private|static|final|abstract|\s)*class\s+([A-Za-z_]\w*)"
)
_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
_LOAD_LIBRARY_RE = re.compile(
    r'(?:System\.loadLibrary|System\.load)\s*\(\s*"([^"]+)"\s*\)'
)
_BRACE_FUNC_RE = re.compile(
    r"(?:^|\n)[^\n]*?\b([A-Za-z_]\w*)\s*\(([^;{]*)\)\s*(?:throws\s+[^{]+)?(?:const\s*)?\{",
)
_PY_DEF_RE = re.compile(r"(?m)^([ \t]*)def\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*:")


def _node7_rules_path() -> str:
    cfg = get_node_config("node_7") or {}
    token = str(cfg.get("rules_file") or "").strip() or "node_6_rules.json"
    return token if os.path.isabs(token) else os.path.join(BASE_DIR, token)


def _resolve_hit_file(line_dir: str, row: dict) -> str:
    lsp = str(row.get("local_source_path") or "").strip()
    if lsp and os.path.isfile(lsp):
        return lsp
    file_path = str(row.get("file_path") or "").strip().lstrip("./")
    if line_dir and file_path:
        nested = os.path.join(line_dir, *file_path.replace("\\", "/").split("/"))
        if os.path.isfile(nested):
            return nested
        flat = os.path.join(line_dir, os.path.basename(file_path))
        if os.path.isfile(flat):
            return flat
    return lsp


def _source_exts() -> set[str]:
    exts = set(_C_FAMILY)
    table = get_config().get("language_extensions") or {}
    for val in table.values():
        ext = str(val or "").strip().lower()
        if ext:
            if not ext.startswith("."):
                ext = "." + ext
            exts.add(ext)
    return exts


def _word_re(name: str) -> re.Pattern:
    return re.compile(r"\b" + re.escape(name) + r"\b")


def _last_ident(raw: str) -> str:
    return str(raw or "").strip().split(".")[-1].strip()


def _is_short_method(name: str) -> bool:
    return bool(name) and name[0].islower() and len(name) < 8 and name.isidentifier()


def _compile_needles(raw_apis: list, *, instance_call: bool = False) -> list[tuple[str, str, re.Pattern]]:
    """(rule_api, last_name, pattern)。短小写方法名不用裸词：Type.method，必要时再加 .method(。"""
    out: list[tuple[str, str, re.Pattern]] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_apis or []:
        text = str(raw or "").strip()
        if not text:
            continue
        name = _last_ident(text)
        if not name:
            continue
        parts = [p for p in text.split(".") if p]
        pats: list[re.Pattern] = []
        if _is_short_method(name) and len(parts) >= 2:
            prefix = re.escape(parts[-2])
            meth = re.escape(name)
            pats.append(re.compile(prefix + r"\s*\.\s*" + meth + r"\b"))
            if instance_call:
                pats.append(re.compile(r"\.\s*" + meth + r"\s*\("))
        else:
            pats.append(_word_re(name))
        for pat in pats:
            key = (text, pat.pattern)
            if key in seen:
                continue
            seen.add(key)
            out.append((text, name, pat))
    return out


def _kind_for(name: str, raw: str, target_names: set[str], cleanup_names: set[str]) -> str:
    last = _last_ident(raw) or name
    if last in cleanup_names or raw in cleanup_names:
        return "cleanup"
    if last in target_names or raw in target_names:
        return "target"
    return "other"


def _jni_mangle(package: str, class_name: str, method: str) -> str:
    def mangle(part: str) -> str:
        return part.replace("_", "_1")

    bits = [mangle(p) for p in (package or "").split(".") if p]
    bits.append(mangle(class_name or ""))
    bits.append(mangle(method or ""))
    return "Java_" + "_".join(x for x in bits if x)


def _line_no_of(text: str, index: int) -> int:
    return text[:index].count("\n") + 1


def _index_of_line(text: str, line_no: int) -> int:
    if line_no <= 1:
        return 0
    seen = 1
    for i, ch in enumerate(text):
        if ch == "\n":
            seen += 1
            if seen == line_no:
                return i + 1
    return len(text)


def _relpath(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return path.replace("\\", "/")


def _iter_source_files(root: str) -> list[str]:
    exts = _source_exts()
    files: list[str] = []
    if not root or not os.path.isdir(root):
        return files
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIR_NAMES and not d.startswith(".")]
        for name in filenames:
            if name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext not in exts:
                continue
            full = os.path.join(dirpath, name)
            try:
                if os.path.getsize(full) > _MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            files.append(full)
    files.sort()
    return files


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _parse_java_param_types(params: str) -> list[str]:
    out: list[str] = []
    for part in (params or "").split(","):
        token = part.strip()
        if not token:
            continue
        bits = token.replace("...", "").split()
        if not bits:
            continue
        if len(bits) == 1:
            out.append(bits[0])
        else:
            out.append(" ".join(bits[:-1]))
    return out


def _extract_java_native_and_libs(text: str, rel_file: str) -> tuple[list[dict], list[str]]:
    package = ""
    m_pkg = _PACKAGE_RE.search(text)
    if m_pkg:
        package = m_pkg.group(1)
    class_spans: list[tuple[int, str]] = [(m.start(), m.group(1)) for m in _CLASS_RE.finditer(text)]

    def class_at(pos: int) -> str:
        name = ""
        for start, cname in class_spans:
            if start <= pos:
                name = cname
            else:
                break
        return name

    natives: list[dict] = []
    for m in _NATIVE_METHOD_RE.finditer(text):
        method = m.group(1)
        params = m.group(2)
        class_name = class_at(m.start())
        natives.append(
            {
                "class_name": f"{package}.{class_name}" if package and class_name else class_name,
                "method_name": method,
                "is_static": "static" in m.group(0),
                "java_file": rel_file,
                "line": _line_no_of(text, m.start()),
                "param_types": _parse_java_param_types(params),
                "jni_symbol": _jni_mangle(package, class_name, method),
            }
        )
    libs: list[str] = []
    seen = set()
    for m in _LOAD_LIBRARY_RE.finditer(text):
        name = m.group(1)
        if name not in seen:
            seen.add(name)
            libs.append(name)
    return natives, libs


def _matching_brace(text: str, open_idx: int) -> int:
    depth = 0
    i = open_idx
    n = len(text)
    in_str = False
    in_char = False
    in_line = False
    in_block = False
    esc = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_line:
            if ch == "\n":
                in_line = False
            i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                i += 2
                continue
            i += 1
            continue
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if in_char:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == "'":
                in_char = False
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            i += 2
            continue
        if ch == '"':
            in_str = True
            i += 1
            continue
        if ch == "'":
            in_char = True
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _func_rec(name: str, inner0: int, inner1: int, params: str, decl0: int, decl1: int) -> dict:
    return {
        "name": name,
        "inner0": inner0,
        "inner1": inner1,
        "params": params,
        "decl0": decl0,
        "decl1": decl1,
    }


def _brace_functions(text: str) -> list[dict]:
    """函数记录：inner 是花括号内，decl 含签名到闭合 }。"""
    funcs: list[dict] = []
    for m in _BRACE_FUNC_RE.finditer(text):
        name = m.group(1)
        if name in _CONTROL_NAMES:
            continue
        brace = m.end() - 1
        if brace < 0 or text[brace] != "{":
            continue
        end = _matching_brace(text, brace)
        if end < 0:
            continue
        decl0 = m.start()
        if decl0 < len(text) and text[decl0] == "\n":
            decl0 += 1
        funcs.append(_func_rec(name, brace + 1, end, m.group(2) or "", decl0, end + 1))
    return funcs


def _py_functions(text: str) -> list[dict]:
    funcs: list[dict] = []
    matches = list(_PY_DEF_RE.finditer(text))
    for i, m in enumerate(matches):
        name = m.group(2)
        params = m.group(3) or ""
        inner0 = m.end()
        if i + 1 < len(matches):
            inner1 = matches[i + 1].start()
        else:
            inner1 = len(text)
        funcs.append(_func_rec(name, inner0, inner1, params, m.start(), inner1))
    return funcs


def _in_loop(body: str, local_index: int) -> bool:
    prefix = body[:local_index]
    return bool(re.search(r"\b(for|while)\s*\(", prefix) or re.search(r"\bfor\s+\w+\s+in\b", prefix))


def _has_cleanup(body: str, cleanup_pats: list[re.Pattern]) -> bool:
    return any(p.search(body) for p in cleanup_pats)


def _node11_limits() -> tuple[int, int]:
    cfg = get_node_config("node_11") or {}
    max_body = int(cfg.get("max_body_chars") or 32000)
    max_else = int(cfg.get("max_cleanup_else") or 40)
    return max(4000, max_body), max(1, max_else)


def _clip_body(body: str, limit: int) -> tuple[str, bool]:
    if limit <= 0 or len(body) <= limit:
        return body, False
    keep = max(1000, limit // 2)
    return body[:keep] + "\n/* ... truncated ... */\n" + body[-keep:], True


def _line_from_body(body: str, start_line: int, line: int) -> str:
    if not body or start_line < 1 or line < 1:
        return ""
    idx = line - start_line
    lines = body.splitlines()
    if 0 <= idx < len(lines):
        return lines[idx].strip()[:240]
    return ""


def _api_item(site: dict) -> dict:
    return {
        "api": str(site.get("name") or site.get("api") or ""),
        "line": int(site.get("line") or 0),
    }


def _cleanup_else_rank(fname: str) -> int:
    n = (fname or "").lower()
    if "unload" in n:
        return 0
    if any(
        x in n
        for x in (
            "dealloc",
            "destroy",
            "release",
            "cleanup",
            "dispose",
            "finalize",
            "unpin",
            "free",
        )
    ):
        return 1
    return 2


def _line_comment_col_clike(line: str) -> Optional[int]:
    in_str = False
    esc = False
    i = 0
    while i < len(line) - 1:
        ch = line[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "/" and line[i + 1] == "/":
                return i
        i += 1
    return None


def _is_api_decl_line(line: str, name: str) -> bool:
    """JNIEnv 函数指针字段、纯声明，不当作可调用代码。"""
    last = _last_ident(name)
    if not last:
        return False
    if re.search(r"\(\s*(?:\w+\s+)*\*\s*" + re.escape(last) + r"\s*\)", line):
        return True
    if re.search(r"\*\s*" + re.escape(last) + r"\s*\)", line):
        return True
    return False


def _double_quote_spans(line: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(line):
        if line[i] == '"':
            j = i + 1
            esc = False
            while j < len(line):
                if esc:
                    esc = False
                elif line[j] == "\\":
                    esc = True
                elif line[j] == '"':
                    spans.append((i, j + 1))
                    i = j
                    break
                j += 1
        i += 1
    return spans


def _scan_clike_line_hits(
    text: str,
    needles: list[tuple[str, str, re.Pattern]],
    target_names: set[str],
    cleanup_names: set[str],
    rel_file: str,
) -> list[dict]:
    """code / string / comment。"""
    sites: list[dict] = []
    in_block = False
    for i, original in enumerate(text.splitlines(), start=1):
        line = original
        if in_block:
            end = line.find("*/")
            if end < 0:
                for raw, name, pat in needles:
                    if pat.search(line):
                        sites.append(_site(raw, name, rel_file, i, "comment", target_names, cleanup_names))
                continue
            prefix = line[: end + 2]
            for raw, name, pat in needles:
                if pat.search(prefix):
                    sites.append(_site(raw, name, rel_file, i, "comment", target_names, cleanup_names))
            line = line[end + 2 :]
            in_block = False
        start_comment = line.find("/*")
        while start_comment >= 0:
            end = line.find("*/", start_comment + 2)
            if end < 0:
                in_block = True
                tail = line[start_comment:]
                for raw, name, pat in needles:
                    if pat.search(tail):
                        sites.append(_site(raw, name, rel_file, i, "comment", target_names, cleanup_names))
                line = line[:start_comment]
                break
            chunk = line[start_comment : end + 2]
            for raw, name, pat in needles:
                if pat.search(chunk):
                    sites.append(_site(raw, name, rel_file, i, "comment", target_names, cleanup_names))
            line = line[:start_comment] + " " * (end + 2 - start_comment) + line[end + 2 :]
            start_comment = line.find("/*")

        comment_col = _line_comment_col_clike(line)
        if comment_col is not None:
            for raw, name, pat in needles:
                if pat.search(line[comment_col:]):
                    sites.append(_site(raw, name, rel_file, i, "comment", target_names, cleanup_names))
            line = line[:comment_col]
        string_spans = _double_quote_spans(line)
        for raw, name, pat in needles:
            for m in pat.finditer(line):
                col = m.start()
                if any(a <= col < b for a, b in string_spans):
                    src = "string"
                elif _is_api_decl_line(line, name):
                    continue
                else:
                    src = "code"
                sites.append(_site(raw, name, rel_file, i, src, target_names, cleanup_names))
    return sites


def _scan_python_line_hits(
    text: str,
    needles: list[tuple[str, str, re.Pattern]],
    target_names: set[str],
    cleanup_names: set[str],
    rel_file: str,
) -> list[dict]:
    sites: list[dict] = []
    for i, line in enumerate(text.splitlines(), start=1):
        hash_col = None
        in_str = False
        q = ""
        esc = False
        j = 0
        while j < len(line):
            ch = line[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == q:
                    in_str = False
            else:
                if ch in "\"'":
                    in_str = True
                    q = ch
                elif ch == "#":
                    hash_col = j
                    break
            j += 1
        work = line if hash_col is None else line[:hash_col]
        if hash_col is not None:
            for raw, name, pat in needles:
                if pat.search(line[hash_col:]):
                    sites.append(_site(raw, name, rel_file, i, "comment", target_names, cleanup_names))
        spans = _double_quote_spans(work)
        for raw, name, pat in needles:
            for m in pat.finditer(work):
                col = m.start()
                src = "string" if any(a <= col < b for a, b in spans) else "code"
                sites.append(_site(raw, name, rel_file, i, src, target_names, cleanup_names))
    return sites


def _site(
    raw: str,
    name: str,
    rel_file: str,
    line: int,
    source: str,
    target_names: set[str],
    cleanup_names: set[str],
) -> dict:
    return {
        "api": raw,
        "name": name,
        "kind": _kind_for(name, raw, target_names, cleanup_names),
        "source": source,
        "file": rel_file,
        "function": "",
        "line": line,
        "in_loop": False,
        "delete_in_same_function": False,
    }


def _dedupe_sites(sites: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for s in sites:
        key = (s.get("source"), s.get("file"), s.get("line"), s.get("name"), s.get("function"))
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


def _attach_functions(
    text: str,
    sites: list[dict],
    funcs: list[dict],
    cleanup_pats: list[re.Pattern],
    rel_file: str,
    func_index: dict[tuple[str, str, int], dict],
) -> None:
    max_body, _ = _node11_limits()
    for s in sites:
        pos = _index_of_line(text, int(s.get("line") or 1))
        inner: Optional[dict] = None
        for cand in funcs:
            d0 = int(cand["decl0"])
            d1 = int(cand["decl1"])
            if d0 <= pos < d1 and (inner is None or d0 >= int(inner["decl0"])):
                inner = cand
        if inner is None:
            continue
        fname = str(inner["name"])
        inner0 = int(inner["inner0"])
        inner1 = int(inner["inner1"])
        inner_body = text[inner0:inner1]
        local = pos - inner0
        s["function"] = fname
        s["param_types"] = _parse_java_param_types(inner.get("params") or "")
        s["in_loop"] = _in_loop(inner_body, local) if local >= 0 else False
        s["delete_in_same_function"] = _has_cleanup(inner_body, cleanup_pats)
        decl0 = int(inner["decl0"])
        decl1 = int(inner["decl1"])
        start_line = _line_no_of(text, decl0)
        end_pos = max(decl0, decl1 - 1)
        end_line = _line_no_of(text, end_pos)
        s["func_start_line"] = start_line
        s["func_end_line"] = end_line
        key = (rel_file, fname, start_line)
        if key not in func_index:
            raw = text[decl0:decl1]
            body, truncated = _clip_body(raw, max_body)
            func_index[key] = {
                "start_line": start_line,
                "end_line": end_line,
                "body": body,
                "body_truncated": truncated,
            }


def _is_wrapper_function(fname: str, hits: list[dict]) -> bool:
    """JNIEnv::FindClass 这种头文件转发，入口名就是 API 名。"""
    last_names = {_last_ident(h.get("name") or h.get("api") or "") for h in hits}
    return bool(fname) and fname in last_names and last_names <= {fname}


def _build_hit_hints(
    sites: list[dict], func_index: dict[tuple[str, str, int], dict]
) -> list[dict]:
    _, max_else = _node11_limits()
    grouped: dict[tuple[str, str, int], list[dict]] = {}
    for s in sites:
        if s.get("source") != "code" or s.get("kind") != "target":
            continue
        fname = (s.get("function") or "").strip()
        if not fname:
            continue
        start_line = int(s.get("func_start_line") or 0)
        key = (s.get("file") or "", fname, start_line)
        grouped.setdefault(key, []).append(s)
    hints = []
    for (file, fname, hint_start), hits in grouped.items():
        if _is_wrapper_function(fname, hits):
            continue
        suggest_loop = any(h.get("in_loop") or not h.get("delete_in_same_function") for h in hits)
        reasons = []
        for h in hits[:3]:
            bit = str(h.get("name") or "")
            if h.get("in_loop"):
                bit += " in loop"
            if not h.get("delete_in_same_function"):
                bit += ", no cleanup in same function"
            reasons.append(bit)
        param_types = []
        for h in hits:
            pts = h.get("param_types") or []
            if pts:
                param_types = pts
                break
        is_java = str(file).endswith(".java")
        span = func_index.get((file, fname, hint_start)) or {}
        creates: list[dict] = []
        seen_create: set[tuple[str, int]] = set()
        for h in hits:
            item = _api_item(h)
            ck = (item["api"], item["line"])
            if ck in seen_create or not item["api"]:
                continue
            seen_create.add(ck)
            creates.append(item)
        cleanup_here: list[dict] = []
        seen_here: set[tuple[str, int]] = set()
        for s in sites:
            if s.get("source") != "code" or s.get("kind") != "cleanup":
                continue
            if (
                (s.get("file") or "") != file
                or (s.get("function") or "") != fname
                or int(s.get("func_start_line") or 0) != hint_start
            ):
                continue
            item = _api_item(s)
            hk = (item["api"], item["line"])
            if hk in seen_here or not item["api"]:
                continue
            seen_here.add(hk)
            cleanup_here.append(item)
        else_rows: list[dict] = []
        seen_else: set[tuple[str, str, int, str]] = set()
        for s in sites:
            if s.get("source") != "code" or s.get("kind") != "cleanup":
                continue
            ofile = str(s.get("file") or "")
            oname = str(s.get("function") or "").strip()
            if not oname:
                continue
            if (
                ofile == file
                and oname == fname
                and int(s.get("func_start_line") or 0) == hint_start
            ):
                continue
            if _is_wrapper_function(oname, [s]):
                continue
            item = _api_item(s)
            ek = (ofile, oname, item["line"], item["api"])
            if ek in seen_else or not item["api"]:
                continue
            seen_else.add(ek)
            other = func_index.get(
                (ofile, oname, int(s.get("func_start_line") or 0))
            ) or {}
            else_rows.append(
                {
                    "function": oname,
                    "file": ofile,
                    "api": item["api"],
                    "line": item["line"],
                    "snippet": _line_from_body(
                        str(other.get("body") or ""),
                        int(other.get("start_line") or 0),
                        item["line"],
                    ),
                }
            )
        else_rows.sort(
            key=lambda r: (
                _cleanup_else_rank(str(r.get("function") or "")),
                str(r.get("file") or ""),
                int(r.get("line") or 0),
            )
        )
        cleanup_else = else_rows[:max_else]
        start_line = int(span.get("start_line") or 0)
        end_line = int(span.get("end_line") or 0)
        if not start_line:
            start_line = min((int(h.get("line") or 0) for h in hits), default=0)
        if not end_line:
            end_line = max((int(h.get("line") or 0) for h in hits), default=0)
        hints.append(
            {
                "entry": fname,
                "file": file,
                "java_method": fname if is_java else "",
                "param_types": param_types,
                "suggest_loop": bool(suggest_loop),
                "reason": "; ".join(reasons),
                "start_line": start_line,
                "end_line": end_line,
                "body": str(span.get("body") or ""),
                "body_truncated": bool(span.get("body_truncated")),
                "creates": creates,
                "cleanup_here": cleanup_here,
                "cleanup_else": cleanup_else,
            }
        )
    hints.sort(key=lambda h: (h.get("file") or "", h.get("entry") or ""))
    return hints


def _extract_status(sites: list[dict], hints: list[dict]) -> str:
    if hints:
        return "ok"
    sources = {s.get("source") for s in sites}
    has_target_code = any(s.get("source") == "code" and s.get("kind") == "target" for s in sites)
    if has_target_code:
        return "empty"
    if "string" in sources:
        return "string_only"
    if "comment" in sources:
        return "mention_only"
    return "empty"


def _load_rules() -> list[dict]:
    path = _node7_rules_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return []


def _rule_for_row(row: dict, rules: list[dict], pattern_index: int) -> dict:
    name = str(row.get("misuse_pattern_name") or "").strip()
    if name:
        for rule in rules:
            if str(rule.get("misuse_pattern_name") or "").strip() == name:
                return rule
    idx = int(row.get("pattern_index") or pattern_index or 0)
    if 1 <= idx <= len(rules):
        return rules[idx - 1]
    return rules[0] if rules else {}


def _jdk_hit_scan_files(row: dict) -> list[str]:
    """JDK 模式只扫命中源文件，外加同目录头文件。不递归，不扫同目录其它 .c/.cpp。"""
    hit = str(row.get("local_source_path") or "").strip()
    if not hit or not os.path.isfile(hit):
        return []
    files = [hit]
    parent = os.path.dirname(hit)
    try:
        names = os.listdir(parent)
    except OSError:
        names = []
    for name in sorted(names):
        if name.startswith("."):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext not in _JDK_HEADER_EXTS:
            continue
        full = os.path.join(parent, name)
        if os.path.isfile(full) and full not in files:
            files.append(full)
    return files


def _extract_one_dir(
    line_dir: str,
    rule: dict,
    only_files: list[str] | None = None,
) -> dict:
    key_apis = list(rule.get("key_apis") or [])
    vuln = list(rule.get("vulnerable_methods") or [])
    exclude = list(rule.get("search_exclude_keywords") or [])
    target_names = {_last_ident(x) for x in key_apis if _last_ident(x)}
    target_names |= {str(x).strip() for x in key_apis if str(x).strip()}
    cleanup_names = {_last_ident(x) for x in exclude if _last_ident(x)}
    cleanup_names |= {str(x).strip() for x in exclude if str(x).strip()}

    exclude_raw = {str(x).strip() for x in exclude if str(x).strip()}
    scan_targets = [x for x in (key_apis + vuln) if str(x).strip() not in exclude_raw]
    needles = _compile_needles(scan_targets, instance_call=True)
    needles += _compile_needles(exclude, instance_call=False)
    cleanup_pats = [pat for _raw, _name, pat in _compile_needles(exclude, instance_call=True)]

    files = list(only_files) if only_files is not None else _iter_source_files(line_dir)
    natives: list[dict] = []
    libraries: list[str] = []
    ref_sites: list[dict] = []
    func_index: dict[tuple[str, str, int], dict] = {}
    scan_files = [_relpath(p, line_dir) for p in files]

    for path in files:
        rel = _relpath(path, line_dir)
        ext = os.path.splitext(path)[1].lower()
        text = _read_text(path)
        if not text:
            continue
        if ext == ".java":
            nat, libs = _extract_java_native_and_libs(text, rel)
            natives.extend(nat)
            for lib in libs:
                if lib not in libraries:
                    libraries.append(lib)
        if ext == ".py":
            hits = _scan_python_line_hits(text, needles, target_names, cleanup_names, rel)
            funcs = _py_functions(text)
        else:
            hits = _scan_clike_line_hits(text, needles, target_names, cleanup_names, rel)
            funcs = _brace_functions(text) if ext in _BRACE_EXTS or ext in _C_FAMILY else []
        _attach_functions(text, hits, funcs, cleanup_pats, rel, func_index)
        ref_sites.extend(hits)

    ref_sites = _dedupe_sites(ref_sites)
    code_funcs = {s.get("function") or "" for s in ref_sites if s.get("source") == "code" and s.get("function")}
    links = []
    for nat in natives:
        symbol = nat.get("jni_symbol") or ""
        method = nat.get("method_name") or ""
        matched = False
        c_function = ""
        if symbol and symbol in code_funcs:
            matched = True
            c_function = symbol
        else:
            for fname in code_funcs:
                if fname.startswith("Java_") and method and fname.endswith("_" + method):
                    matched = True
                    c_function = fname
                    break
        links.append(
            {
                "java_method": f"{nat.get('class_name', '')}.{nat.get('method_name', '')}".strip("."),
                "c_function": c_function,
                "jni_symbol": symbol,
                "matched": matched,
            }
        )
    hints = _build_hit_hints(ref_sites, func_index)
    return {
        "scan_files": scan_files,
        "extract_status": _extract_status(ref_sites, hints),
        "libraries": libraries,
        "native_methods": natives,
        "ref_sites": ref_sites,
        "links": links,
        "hit_hints": hints,
    }


def _extract_out_path(candidates_file: str) -> str:
    return _node11_extract_path_from_candidates_file(candidates_file)


def run_node_11(**kwargs) -> Dict[str, Any]:
    """静态抽取：按规则符号找所在函数，写出 node_11_modeN 或 node_11_android_modeN。"""
    kwargs = dict(kwargs)
    modes = kwargs.pop("modes", None)
    mode_filter = {int(x) for x in modes} if modes else set()
    search_scope = kwargs.pop("search_scope", None)
    if search_scope is not None:
        scope, stem = _activate_search_scope(search_scope)
    else:
        stem = _node7_candidates_stem()
        scope = _normalize_node7_search_scope(
            _load_node7_search_scope().get("search_scope")
        )

    print(f"\n{'=' * 60}")
    print("🔍 Extract_Node | 按规则抽取 API 所在函数")
    print(f"{'=' * 60}")

    if scope == "jdk_local":
        indexed = index_jdk_local_candidates()
        if not indexed.get("success"):
            return indexed
        for item in indexed.get("per_mode") or []:
            print(
                f"   - mode{item.get('pattern_index')} {item.get('pattern_name', '')}: "
                f"{item.get('candidates', 0)}"
            )

    cand_files = _list_node7_mode_candidate_files(stem)
    if not cand_files:
        return {"success": False, "error": f"未找到 {stem}_mode*_candidates.jsonl"}

    extract_prefix = _node11_extract_prefix(stem)
    rules = _load_rules()
    print(f"📋 搜索范围: {_search_scope_label(scope)}")
    print(f"📋 候选前缀: {stem}")
    print(f"📋 抽取产出: {extract_prefix}_modeN_extract.jsonl")
    print(f"📋 候选文件: {len(cand_files)}  规则: {len(rules)}")

    outputs: list[str] = []
    total = 0
    by_status: dict[str, int] = {}
    hint_count = 0

    for cand_file in cand_files:
        mode_stem = os.path.splitext(os.path.basename(cand_file))[0]
        pattern_index = _pattern_index_from_candidates_stem(mode_stem)
        if mode_filter and pattern_index not in mode_filter:
            continue
        out_path = _extract_out_path(cand_file)
        rows: list[dict] = []
        with open(cand_file, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    try:
                        rows.append(json.loads(line.strip()))
                    except json.JSONDecodeError:
                        continue

        print(f"\n🎯 {mode_stem} | {len(rows)} 条")
        extracted: list[dict] = []
        for line_no, row in enumerate(rows, start=1):
            total += 1
            rule = _rule_for_row(row, rules, pattern_index)
            line_dir = (row.get("local_source_dir") or "").strip()
            if not line_dir:
                line_dir = os.path.join(NODE_8_SOURCE_DIR, mode_stem, str(line_no))
            hit = _resolve_hit_file(line_dir, row)
            print(f"   [{line_no}/{len(rows)}] {row.get('repository', '')}")
            if scope == "jdk_local":
                only_files = _jdk_hit_scan_files(row)
                if only_files:
                    payload = _extract_one_dir(os.path.dirname(only_files[0]), rule, only_files)
                else:
                    payload = {
                        "scan_files": [],
                        "extract_status": "empty",
                        "libraries": [],
                        "native_methods": [],
                        "ref_sites": [],
                        "links": [],
                        "hit_hints": [],
                    }
            elif os.path.isdir(line_dir):
                payload = _extract_one_dir(line_dir, rule)
            else:
                payload = {
                    "scan_files": [],
                    "extract_status": "empty",
                    "libraries": [],
                    "native_methods": [],
                    "ref_sites": [],
                    "links": [],
                    "hit_hints": [],
                }
            record = {
                "candidate_id": f"{mode_stem}#{line_no}",
                "line_no": line_no,
                "repository": row.get("repository", ""),
                "file_path": row.get("file_path", ""),
                "local_source_dir": line_dir,
                "local_source_path": hit or row.get("local_source_path") or "",
                "misuse_pattern_name": row.get("misuse_pattern_name")
                or rule.get("misuse_pattern_name")
                or "",
                **payload,
            }
            extracted.append(record)
            st = record["extract_status"]
            by_status[st] = by_status.get(st, 0) + 1
            hints = record.get("hit_hints") or []
            hint_count += len(hints)
            n_body = sum(1 for h in hints if str(h.get("body") or "").strip())
            n_else = sum(1 for h in hints if h.get("cleanup_else"))
            print(
                f"      status={st} sites={len(record['ref_sites'])} "
                f"hints={len(hints)} body={n_body} cleanup_else={n_else}"
            )

        with open(out_path, "w", encoding="utf-8") as f:
            for rec in extracted:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        outputs.append(out_path)
        print(f"💾 已写出 -> {out_path}")

    print(f"\n{'=' * 60}")
    print("📊 Extract_Node 汇总")
    print(f"   候选: {total}")
    print(f"   hit_hints: {hint_count}")
    for key, val in sorted(by_status.items()):
        print(f"   - {key}: {val}")
    n_body = n_here = n_else = n_trunc = 0
    for path in outputs:
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    for h in rec.get("hit_hints") or []:
                        if str(h.get("body") or "").strip():
                            n_body += 1
                        if h.get("cleanup_here"):
                            n_here += 1
                        if h.get("cleanup_else"):
                            n_else += 1
                        if h.get("body_truncated"):
                            n_trunc += 1
        except (OSError, json.JSONDecodeError):
            continue
    print(f"   有函数原文: {n_body}/{hint_count}")
    print(f"   同函数有 Delete: {n_here}/{hint_count}")
    print(f"   跨函数有 Delete: {n_else}/{hint_count}")
    if n_trunc:
        print(f"   函数原文被截断: {n_trunc}")
    print(f"{'=' * 60}")
    return {
        "success": True,
        "total": total,
        "hint_count": hint_count,
        "by_status": by_status,
        "output_files": outputs,
        "search_scope": scope,
        "candidates_stem": stem,
        "extract_prefix": extract_prefix,
    }
