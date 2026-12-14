# Node 21：从 Node 19 留下的改动块抽出正例和反例。
# 一条样本是一个函数。正例是改后文件里的完整函数。
# 反例把该文件的完整 patch.diff 退回，再切同一个函数。丢掉的块也一起退。
# 不调模型，不改 Node 19 / Node 20 的文件，不把反例写回源码目录。
# 切法按文件后缀分档，跟课题无关。后缀用这一行自带的 sample_extensions。
# .py / .pyi 按缩进切。Java、C、C++、Go 这些花括号后缀沿用原来的切法。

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
INPUT_PATH = os.path.join(BASE_DIR, "node_19_kept.jsonl")
PAIRS_PATH = os.path.join(BASE_DIR, "node_21_pairs.jsonl")
REPORT_PATH = os.path.join(BASE_DIR, "node_21_report.jsonl")

_CODE_EXTS = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl", ".inc"}
_IMPL_EXTS = (".c", ".cc", ".cpp", ".cxx")
_HEADER_EXTS = {".h", ".hh", ".hpp", ".hxx"}
_INDENT_EXTS = {".py", ".pyi"}
_BRACE_EXTS = _CODE_EXTS | {
    ".java", ".kt", ".kts", ".js", ".jsx", ".ts", ".tsx",
    ".go", ".rs", ".php", ".swift",
}
_DEF_RE = re.compile(r"^(?:async[ \t]+)?def[ \t]+([A-Za-z_][A-Za-z0-9_]*)\b")
_MAX_RELATED = 12
_MAX_DEF_LINES = 250
_SKIP_MACROS = {"NULL", "TRUE", "FALSE", "EOF", "NDEBUG"}
_CONTROL = {"if", "for", "while", "switch", "catch", "else", "do", "try"}
_TYPE_WORDS = {"namespace", "class", "struct", "union", "enum"}
_QUALS = {
    "static", "inline", "extern", "virtual", "explicit", "friend", "constexpr",
    "const", "volatile", "mutable", "unsigned", "signed", "typename", "template",
    "public", "private", "protected", "register",
}
_DECL_SKIP = _QUALS | _CONTROL | _TYPE_WORDS | {
    "int", "long", "short", "char", "void", "bool", "auto", "double", "float",
    "return", "case", "break", "continue", "goto", "new", "delete", "this",
    "true", "false", "nullptr", "sizeof", "typedef", "using", "operator",
    "throw", "and", "or", "not", "xor", "defined",
}
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_DIFF_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_INCLUDE_RE = re.compile(r'^\s*#\s*include\s+(?:"([^"]+)"|<([^>]+)>)', re.MULTILINE)
_DEFINE_RE = re.compile(
    r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_][A-Za-z0-9_]*)\b[^\n]*(?:\\\n[^\n]*)*",
    re.MULTILINE,
)
_USING_RE = re.compile(
    r"^[ \t]*using[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*([^;]+);",
    re.MULTILINE,
)
_TYPEDEF_RE = re.compile(r"^[ \t]*typedef\b[^;]*;", re.MULTILINE)
_CALL_METHOD_RE = re.compile(r"(?:->|\.)\s*([A-Za-z_][A-Za-z0-9_]*)")
_MACRO_RE = re.compile(r"\b([A-Z][A-Z0-9_]{2,})\b")
_CAMEL_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*[a-z][A-Za-z0-9_]*)\b")


class Block:
    def __init__(self, kind: str, name: str, start: int, end: int) -> None:
        self.kind = kind
        self.name = name
        self.start = start
        self.end = end


class DiffHunk:
    def __init__(self, header: str, old_start: int, old_count: int, new_start: int, new_count: int) -> None:
        self.header = header
        self.old_start = old_start
        self.old_count = old_count
        self.new_start = new_start
        self.new_count = new_count
        self.parts: list[tuple[str, str]] = []

    def added_lines(self) -> list[str]:
        return [text for kind, text in self.parts if kind == "+"]

    def removed_lines(self) -> list[str]:
        return [text for kind, text in self.parts if kind == "-"]

    def anchor_lines(self) -> list[int]:
        """改动落在改后文件的哪些行。纯删除则用留下的上下文行。"""
        adds: list[int] = []
        context: list[int] = []
        line = self.new_start
        for kind, _text in self.parts:
            if kind == "+":
                adds.append(line)
                line += 1
            elif kind == " ":
                context.append(line)
                line += 1
        if adds:
            return adds
        if context:
            return context
        return [self.new_start] if self.new_start else []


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


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read().replace("\r\n", "\n").replace("\r", "\n")


def _local_root(row: dict[str, Any]) -> str:
    local = str(row.get("local_dir") or "").strip()
    if local:
        return local
    return os.path.join(BASE_DIR, "node_4_source_code", row.get("sha") or "")


def _rel(path: str) -> str:
    return (path or "").replace("\\", "/").lstrip("/")


def _slice(lines: list[str], start: int, end: int) -> str:
    if start < 1 or end < start or start > len(lines):
        return ""
    end = min(end, len(lines))
    return "\n".join(lines[start - 1:end])


def _suffix_ok(suffix: str) -> bool:
    text = suffix.strip()
    if ":" in text:
        text = text.split(":", 1)[0].strip()
    text = re.sub(r"\b(noexcept|throw)\s*\([^)]*\)", " ", text)
    text = re.sub(r"\b(const|volatile|override|final|noexcept|mutable|try)\b", " ", text)
    text = re.sub(r"->\s*[\w:<>,\s\*&]*", " ", text)
    text = text.replace("&", " ").replace("*", " ")
    return text.strip() == ""


def _name_before(header: str, paren_at: int) -> str:
    i = paren_at - 1
    while i >= 0 and header[i].isspace():
        i -= 1
    if i >= 0 and header[i] == ">":
        depth = 1
        i -= 1
        while i >= 0 and depth:
            if header[i] == ">":
                depth += 1
            elif header[i] == "<":
                depth -= 1
            i -= 1
        while i >= 0 and header[i].isspace():
            i -= 1
    end = i
    while i >= 0 and (header[i].isalnum() or header[i] == "_"):
        i -= 1
    name = header[i + 1:end + 1]
    if not name or name in _CONTROL or name in _TYPE_WORDS:
        return ""
    probe = i
    while probe >= 0 and header[probe].isspace():
        probe -= 1
    if header[:probe + 1].rstrip().endswith("operator"):
        name = "operator " + name
    if i >= 0 and header[i] == "~":
        name = "~" + name
        i -= 1
    quals: list[str] = []
    while True:
        while i >= 0 and header[i].isspace():
            i -= 1
        if i >= 1 and header[i - 1:i + 1] == "::":
            i -= 2
            while i >= 0 and header[i].isspace():
                i -= 1
            end2 = i
            while i >= 0 and (header[i].isalnum() or header[i] == "_"):
                i -= 1
            part = header[i + 1:end2 + 1]
            if not part:
                break
            quals.append(part)
            continue
        break
    if quals:
        name = "::".join(reversed(quals)) + "::" + name
    return name


def _initializer_colon(header: str) -> int | None:
    """参数列表结束后的构造函数冒号。:: 不是。"""
    depth = 0
    seen_paren = False
    index = 0
    while index < len(header):
        char = header[index]
        if char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
            if depth == 0:
                seen_paren = True
        elif char == ":" and depth == 0 and seen_paren:
            prev = header[index - 1] if index else ""
            nxt = header[index + 1] if index + 1 < len(header) else ""
            if prev != ":" and nxt != ":":
                return index
        index += 1
    return None


def _paren_groups(header: str) -> list[tuple[int, int]]:
    """括号深度为 0 的每一对括号。最后一对才是参数列表。"""
    groups: list[tuple[int, int]] = []
    depth = 0
    start = None
    for index, char in enumerate(header):
        if char == "(":
            if depth == 0:
                start = index
            depth += 1
        elif char == ")" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                groups.append((start, index))
                start = None
    return groups


def _function_name(header: str) -> str:
    depth = 0
    angle = 0
    for char in header:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif char == "<" and depth == 0:
            angle += 1
        elif char == ">" and depth == 0 and angle:
            angle -= 1
        elif char in "?=" and depth == 0 and angle == 0:
            return ""
    groups = _paren_groups(header)
    if not groups:
        return ""
    colon = _initializer_colon(header)
    if colon is not None:
        groups = [group for group in groups if group[1] < colon]
        if not groups:
            return ""
    open_at, close_at = groups[-1]
    suffix_source = header if colon is None else header[:colon]
    if not _suffix_ok(suffix_source[close_at + 1:]):
        return ""
    before = header[:open_at].rstrip()
    if before.endswith(")") and len(groups) >= 2:
        inner_open, inner_close = groups[-2]
        idents = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", header[inner_open + 1:inner_close])
        idents = [name for name in idents if name not in _DECL_SKIP]
        if idents:
            return idents[-1]
    return _name_before(header, open_at)


def _classify(header: str) -> tuple[str, str]:
    compact = re.sub(r"\s+", " ", header).strip()
    if not compact:
        return "other", ""
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", compact)
    if not words:
        return "other", ""
    index = 0
    while index < len(words) and words[index] in _QUALS:
        index += 1
    first = words[index] if index < len(words) else words[0]
    if first in _CONTROL:
        return "control", ""
    if first in _TYPE_WORDS and "(" not in compact:
        rest = words[index + 1:]
        name = ""
        if rest[:1] == ["class"] and len(rest) > 1:
            name = rest[1]
        elif rest:
            name = rest[0]
        if name in _TYPE_WORDS:
            name = ""
        return "type", name
    if first == "extern" and "(" not in compact:
        return "other", ""
    if compact.startswith("[") or re.search(r"\]\s*\(", compact):
        return "lambda", "lambda"
    name = _function_name(compact)
    if not name:
        return "other", ""
    return "function", name


def _followed_by_definition(text: str, index: int) -> bool:
    """右括号后面如果还是参数、函数体或限定符，这段就不能当成一句调用丢掉。"""
    n = len(text)
    words = ("const", "volatile", "override", "final", "noexcept", "mutable", "try")
    while index < n:
        char = text[index]
        if char in " \t\r\n":
            index += 1
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index)
            if newline < 0:
                return False
            index = newline + 1
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                return False
            index = end + 2
            continue
        if char in "{:(&*":
            return True
        if text.startswith("->", index):
            return True
        for word in words:
            after = index + len(word)
            if text.startswith(word, index) and (after >= n or not text[after].isalnum() and text[after] != "_"):
                return True
        return False
    return False


def _is_init_brace(header: str) -> bool:
    """构造函数初始化列表里的花括号，不是函数体。"""
    if not re.search(r"\)\s*:", header):
        return False
    return bool(re.search(r"[A-Za-z0-9_]\s*$", header))


def scan_blocks(text: str) -> list[Block]:
    """按花括号圈出函数。if / for / class / namespace 不算函数。"""
    blocks: list[Block] = []
    stack: list[dict[str, Any]] = []
    statement: list[str] = []
    statement_start = 1
    paren = 0
    line = 1
    in_line = False
    in_block = False
    in_string = False
    string_quote = ""
    raw_delim: str | None = None
    escape = False
    in_preproc = False
    preproc_cont = False
    opaque = 0
    i = 0
    n = len(text)

    def at_line_start() -> bool:
        j = i - 1
        while j >= 0 and text[j] != "\n":
            if text[j] not in " \t":
                return False
            j -= 1
        return True

    while i < n:
        char = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if char == "\n":
            if not (in_line or in_block or in_string or in_preproc or opaque):
                if statement and statement[-1] != " ":
                    statement.append(" ")
            if in_line:
                in_line = False
            if in_preproc and not preproc_cont:
                in_preproc = False
            preproc_cont = False
            line += 1
            i += 1
            continue
        if in_preproc:
            if char == "\\" and nxt == "\n":
                preproc_cont = True
            i += 1
            continue
        if in_line:
            i += 1
            continue
        if in_block:
            if char == "*" and nxt == "/":
                in_block = False
                i += 2
            else:
                i += 1
            continue
        if in_string:
            if raw_delim is not None:
                ending = ")" + raw_delim + '"'
                if text.startswith(ending, i):
                    in_string = False
                    raw_delim = None
                    i += len(ending)
                    continue
                i += 1
                continue
            if escape:
                escape = False
                i += 1
                continue
            if char == "\\":
                escape = True
                i += 1
                continue
            if char == string_quote:
                in_string = False
            i += 1
            continue
        if char == "#" and at_line_start():
            in_preproc = True
            i += 1
            continue
        if char == "/" and nxt == "/":
            in_line = True
            i += 2
            continue
        if char == "/" and nxt == "*":
            in_block = True
            i += 2
            continue
        if char == '"' or char == "'":
            if char == '"' and i >= 1 and text[i - 1] == "R":
                k = i + 1
                delim: list[str] = []
                while k < n and text[k] not in "(\n":
                    delim.append(text[k])
                    k += 1
                if k < n and text[k] == "(":
                    raw_delim = "".join(delim)
                    in_string = True
                    string_quote = '"'
                    i = k + 1
                    continue
            in_string = True
            string_quote = char
            escape = False
            i += 1
            continue
        if opaque:
            if char == "{":
                opaque += 1
            elif char == "}":
                opaque -= 1
            i += 1
            continue
        if char == "(":
            paren += 1
        elif char == ")":
            paren = max(0, paren - 1)
            if not statement:
                statement_start = line
            statement.append(char)
            if (
                paren == 0
                and not _followed_by_definition(text, i + 1)
                and _initializer_colon("".join(statement)) is None
            ):
                statement = []
                statement_start = line + 1
            i += 1
            continue
        elif char == "{" and paren == 0:
            header = "".join(statement)
            kind, name = _classify(header)
            if kind == "other" and _is_init_brace(header):
                opaque = 1
                i += 1
                continue
            stack.append({
                "kind": kind,
                "name": name,
                "start": statement_start if header.strip() else line,
            })
            statement = []
            statement_start = line
            i += 1
            continue
        elif char == "}" and paren == 0:
            if stack:
                top = stack.pop()
                blocks.append(Block(top["kind"], top["name"], top["start"], line))
            statement = []
            statement_start = line + 1
            i += 1
            continue
        elif char == ";" and paren == 0:
            statement = []
            statement_start = line + 1
            i += 1
            continue
        if char not in " \t":
            if not statement:
                statement_start = line
            statement.append(char)
        elif statement and statement[-1] != " ":
            statement.append(" ")
        i += 1
    return blocks


def _suffix(path: str) -> str:
    return os.path.splitext(path or "")[1].lower()


def _sample_exts(row: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    for item in row.get("sample_extensions") or []:
        text = str(item or "").strip().lower()
        if not text:
            continue
        if not text.startswith("."):
            text = "." + text
        found.add(text)
    return found


def _slicer(path: str) -> str:
    ext = _suffix(path)
    if ext in _INDENT_EXTS:
        return "indent"
    if ext in _BRACE_EXTS:
        return "brace"
    return ""


def _blank_python(line: str, quote: str | None) -> tuple[str, str | None]:
    """抹掉字符串和注释，避免把字符串里的 def 当成函数。"""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        if quote:
            if line.startswith(quote, i):
                out.append(" " * len(quote))
                i += len(quote)
                quote = None
                continue
            if quote in ("'", '"') and line[i] == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            out.append(" ")
            i += 1
            continue
        if line.startswith('"""', i) or line.startswith("'''", i):
            quote = line[i:i + 3]
            out.append("   ")
            i += 3
            continue
        if line[i] in ("'", '"'):
            quote = line[i]
            out.append(" ")
            i += 1
            continue
        if line[i] == "#":
            out.append(" " * (n - i))
            break
        out.append(line[i])
        i += 1
    return "".join(out), quote


def _python_view(text: str) -> tuple[list[str], list[str | None]]:
    raw_lines = text.split("\n")
    if text.endswith("\n"):
        raw_lines = raw_lines[:-1]
    codes: list[str] = []
    quote_at_start: list[str | None] = []
    quote: str | None = None
    for line in raw_lines:
        quote_at_start.append(quote)
        code, quote = _blank_python(line, quote)
        codes.append(code)
    return codes, quote_at_start


def _indent_of(code: str) -> int:
    return len(code) - len(code.lstrip())


def _paren_delta(code: str) -> int:
    return (
        code.count("(") + code.count("[") + code.count("{")
        - code.count(")") - code.count("]") - code.count("}")
    )


def _is_paren_tail(code: str) -> bool:
    stripped = code.lstrip()
    return bool(stripped) and not (stripped[0].isalnum() or stripped[0] == "_")


def _decorator_start(codes: list[str], quote_at_start: list[str | None], def_idx: int, indent: int) -> int:
    k = def_idx - 1
    while k >= 0:
        if quote_at_start[k]:
            break
        code = codes[k]
        if not code.strip():
            k -= 1
            continue
        indent_here = _indent_of(code)
        is_decorator = indent_here == indent and code.lstrip().startswith("@")
        if is_decorator or indent_here > indent or (indent_here == indent and _is_paren_tail(code)):
            k -= 1
            continue
        break
    for index in range(k + 1, def_idx):
        code = codes[index]
        if quote_at_start[index] or not code.strip():
            continue
        if _indent_of(code) == indent and code.lstrip().startswith("@"):
            return index
        return def_idx
    return def_idx


def _function_end(codes: list[str], quote_at_start: list[str | None], def_idx: int, indent: int) -> int:
    end = def_idx
    paren = _paren_delta(codes[def_idx])
    index = def_idx + 1
    while index < len(codes):
        code = codes[index]
        if quote_at_start[index] or paren > 0:
            if code.strip() or quote_at_start[index]:
                end = index
            paren += _paren_delta(code)
            index += 1
            continue
        if not code.strip():
            index += 1
            continue
        if _indent_of(code) > indent:
            end = index
            paren += _paren_delta(code)
            index += 1
            continue
        break
    return end


def _scan_python(text: str) -> list[Block]:
    codes, quote_at_start = _python_view(text)
    functions: list[Block] = []
    for index, code in enumerate(codes):
        if quote_at_start[index] or not code.strip():
            continue
        match = _DEF_RE.match(code.lstrip())
        if not match:
            continue
        indent = _indent_of(code)
        start = _decorator_start(codes, quote_at_start, index, indent) + 1
        end = _function_end(codes, quote_at_start, index, indent) + 1
        functions.append(Block("function", match.group(1), start, end))

    covered: set[int] = set()
    for block in functions:
        covered.update(range(block.start, block.end + 1))

    modules: list[Block] = []
    index = 0
    total = len(codes)
    while index < total:
        line_no = index + 1
        code = codes[index]
        if line_no in covered or quote_at_start[index] or not code.strip():
            index += 1
            continue
        indent = _indent_of(code)
        start = line_no
        end = line_no
        paren = _paren_delta(code)
        index += 1
        while index < total:
            line_no = index + 1
            if line_no in covered:
                break
            code = codes[index]
            if quote_at_start[index] or paren > 0:
                if code.strip():
                    end = line_no
                paren += _paren_delta(code)
                index += 1
                continue
            if not code.strip():
                probe = index + 1
                while probe < total and probe + 1 not in covered and not codes[probe].strip():
                    probe += 1
                if probe < total and probe + 1 not in covered and _indent_of(codes[probe]) > indent:
                    index += 1
                    continue
                break
            if _indent_of(code) > indent:
                end = line_no
                paren += _paren_delta(code)
                index += 1
                continue
            break
        modules.append(Block("function", "<module>", start, end))
    return functions + modules


def _scan_file(path: str, text: str) -> list[Block]:
    if _slicer(path) == "indent":
        return _scan_python(text)
    return scan_blocks(text)


def _enclosing(blocks: list[Block], line: int) -> Block | None:
    funcs = [block for block in blocks if block.kind == "function" and block.start <= line <= block.end]
    if funcs:
        funcs.sort(key=lambda block: (block.end - block.start, -block.start))
        return funcs[0]
    lambs = [block for block in blocks if block.kind == "lambda" and block.start <= line <= block.end]
    if lambs:
        lambs.sort(key=lambda block: (block.end - block.start, -block.start))
        return lambs[0]
    return None


def parse_patch(text: str) -> dict[str, list[DiffHunk]]:
    files: dict[str, list[DiffHunk]] = {}
    current: list[DiffHunk] | None = None
    hunk: DiffHunk | None = None
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw.startswith("diff --git "):
            match = _DIFF_RE.match(raw)
            current = []
            hunk = None
            if match:
                old_path = _rel(match.group(1))
                new_path = _rel(match.group(2))
                files[new_path] = current
                if old_path and old_path != new_path and old_path != "dev/null":
                    files.setdefault(old_path, current)
            continue
        if current is None:
            continue
        if raw.startswith("@@"):
            match = _HUNK_RE.match(raw)
            if not match:
                hunk = None
                continue
            old_count = int(match.group(2) or "1")
            new_count = int(match.group(4) or "1")
            hunk = DiffHunk(raw, int(match.group(1)), old_count, int(match.group(3)), new_count)
            current.append(hunk)
            continue
        if hunk is None:
            continue
        if raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            hunk.parts.append(("+", raw[1:]))
        elif raw.startswith("-"):
            hunk.parts.append(("-", raw[1:]))
        elif raw.startswith(" "):
            hunk.parts.append((" ", raw[1:]))
    return files


def _hunk_sides(hunk: DiffHunk) -> tuple[list[str], list[str], list[int]]:
    expected: list[str] = []
    old: list[str] = []
    added_at: list[int] = []
    for kind, text in hunk.parts:
        if kind == "+":
            added_at.append(len(expected))
            expected.append(text)
        elif kind == "-":
            old.append(text)
        else:
            expected.append(text)
            old.append(text)
    return expected, old, added_at


def reverse_file(after_text: str, hunks: list[DiffHunk]) -> tuple[str, dict[int, int], str]:
    """把改后文件退回改前。返回改前文本、改后行号到改前行号、失败原因。"""
    after_lines = after_text.split("\n")
    if after_lines and after_lines[-1] == "" and after_text.endswith("\n"):
        after_lines = after_lines[:-1]
    before: list[str] = []
    mapping: dict[int, int] = {}
    cursor = 0
    ordered = sorted(hunks, key=lambda item: (item.new_start, item.old_start))
    for hunk in ordered:
        expected, old, _added = _hunk_sides(hunk)
        new_start = hunk.new_start
        if hunk.new_count == 0 and new_start == 0:
            new_start = cursor + 1
        if new_start < 1:
            return "", {}, "补丁行号无效"
        start0 = new_start - 1
        if start0 < cursor or start0 > len(after_lines):
            return "", {}, f"补丁行号重叠或越界 {hunk.header}"
        for index in range(cursor, start0):
            before.append(after_lines[index])
            mapping[index + 1] = len(before)
        if len(expected) != hunk.new_count or len(old) != hunk.old_count:
            return "", {}, f"补丁行数对不上 {hunk.header}"
        got = after_lines[start0:start0 + len(expected)]
        if got != expected:
            return "", {}, f"补丁和本地文件对不上 {hunk.header}"
        after_line = new_start
        for kind, text in hunk.parts:
            if kind == "+":
                after_line += 1
            elif kind == "-":
                before.append(text)
            else:
                before.append(text)
                mapping[after_line] = len(before)
                after_line += 1
        cursor = start0 + len(expected)
    for index in range(cursor, len(after_lines)):
        before.append(after_lines[index])
        mapping[index + 1] = len(before)
    return "\n".join(before), mapping, ""


def _numbers_key(header: str) -> str:
    match = _HUNK_RE.match(header)
    if not match:
        return header
    return f"{match.group(1)}:{match.group(2) or '1'}:{match.group(3)}:{match.group(4) or '1'}"


def _match_patch_hunk(record: dict[str, Any], patch_hunks: list[DiffHunk], used: set[int]) -> int | None:
    header = str(record.get("hunk_header") or "")
    key = _numbers_key(header)
    for index, hunk in enumerate(patch_hunks):
        if index in used:
            continue
        if hunk.header == header or _numbers_key(hunk.header) == key:
            return index
    return None


def _decl_name(lines: list[str], anchors: list[int]) -> str:
    for line_no in anchors:
        if line_no < 1 or line_no > len(lines):
            continue
        chunk = " ".join(lines[line_no - 1:min(len(lines), line_no + 2)])
        name = _function_name(chunk + " {")
        if name:
            return name.split("::")[-1]
        match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*\([^;]*\)\s*;", chunk)
        if match and match.group(1) not in _DECL_SKIP:
            return match.group(1)
    return ""


def _simple_name(name: str) -> str:
    return name.split("::")[-1].lstrip("~")


def _list_files(root: str) -> set[str]:
    found: set[str] = set()
    if not os.path.isdir(root):
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for name in filenames:
            if name == "patch.diff":
                continue
            full = os.path.join(dirpath, name)
            found.add(os.path.relpath(full, root).replace("\\", "/"))
    return found


def _join_rel(base_dir: str, include: str) -> str:
    parts = [part for part in _rel(base_dir).split("/") if part and part != "."]
    for part in _rel(include).split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return ""
            parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)


def _common_prefix(left: str, right: str) -> int:
    count = 0
    for a, b in zip(_rel(left).split("/"), _rel(right).split("/")):
        if a != b:
            break
        count += 1
    return count


def _resolve_local(include: str, includer: str, local_files: set[str]) -> str:
    relative = _join_rel(os.path.dirname(_rel(includer)), include)
    if relative and relative in local_files:
        return relative
    base = os.path.basename(include)
    if not base:
        return ""
    exact = [path for path in local_files if path.endswith("/" + include) or path == include]
    if exact:
        exact.sort(key=lambda path: _common_prefix(path, includer), reverse=True)
        return exact[0]
    same = [path for path in local_files if os.path.basename(path) == base]
    if len(same) == 1:
        return same[0]
    return ""


def _includes(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _INCLUDE_RE.finditer(text):
        include = _rel(match.group(1) or match.group(2) or "")
        if include and include not in seen:
            seen.add(include)
            found.append(include)
    return found


def _sibling_impls(header: str, local_files: set[str]) -> list[str]:
    if os.path.splitext(header)[1].lower() not in _HEADER_EXTS:
        return []
    stem = os.path.splitext(os.path.basename(header))[0]
    parent = os.path.dirname(header)
    found: list[str] = []
    for ext in _IMPL_EXTS:
        direct = f"{parent}/{stem}{ext}" if parent else stem + ext
        if direct in local_files:
            found.append(direct)
    if found:
        return found
    named = [
        path for path in local_files
        if os.path.splitext(os.path.basename(path))[0] == stem
        and os.path.splitext(path)[1].lower() in _IMPL_EXTS
    ]
    named.sort(key=lambda path: _common_prefix(path, header), reverse=True)
    return named[:1]


def _index_definitions(path: str, text: str) -> dict[str, dict[str, Any]]:
    defs: dict[str, dict[str, Any]] = {}
    for match in _DEFINE_RE.finditer(text):
        defs.setdefault(match.group(1), {
            "name": match.group(1),
            "kind": "define",
            "path": path,
            "text": match.group(0).strip(),
        })
    for match in _USING_RE.finditer(text):
        defs.setdefault(match.group(1), {
            "name": match.group(1),
            "kind": "using",
            "path": path,
            "text": match.group(0).strip(),
            "target": match.group(2).strip(),
        })
    for match in _TYPEDEF_RE.finditer(text):
        idents = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(0)[len("typedef"):])
        if not idents:
            continue
        name = idents[-1]
        if name in _DECL_SKIP:
            continue
        defs.setdefault(name, {
            "name": name,
            "kind": "typedef",
            "path": path,
            "text": match.group(0).strip(),
        })
    lines = text.split("\n")
    for block in scan_blocks(text):
        if block.kind != "type" or not block.name or block.name in defs:
            continue
        body = _slice(lines, block.start, block.end)
        body_lines = body.split("\n")
        truncated = len(body_lines) > _MAX_DEF_LINES
        if truncated:
            body = "\n".join(body_lines[:_MAX_DEF_LINES])
        defs[block.name] = {
            "name": block.name,
            "kind": "type",
            "path": path,
            "text": body,
            "truncated": truncated,
        }
    return defs


def _file_scope_names(text: str, blocks: list[Block]) -> set[str]:
    covered: set[int] = set()
    for block in blocks:
        if block.kind == "function":
            covered.update(range(block.start, block.end + 1))
    names: set[str] = set()
    for line_no, raw in enumerate(text.split("\n"), 1):
        if line_no in covered:
            continue
        line = raw.split("//", 1)[0].strip()
        if not line or line.startswith("#") or "(" in line or "{" in line:
            continue
        line = line.split("}")[0]
        if ";" not in line and "=" not in line:
            continue
        pieces = [line]
        if ";" in line:
            pieces = [part for part in line.split(";") if part.strip()]
        for piece in pieces:
            parts = [part.strip() for part in piece.split(",")]
            for part in parts:
                chunk = part.split("=")[0]
                idents = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", chunk)
                if not idents:
                    continue
                name = idents[-1]
                if name not in _DECL_SKIP and len(name) >= 3:
                    names.add(name)
    return names


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//.*?$", " ", text, flags=re.M)
    return text


def _candidate_names(function_text: str, function_name: str) -> tuple[set[str], set[str]]:
    code = _strip_comments(function_text)
    methods = set(_CALL_METHOD_RE.findall(code))
    macros = set(_MACRO_RE.findall(code)) - _SKIP_MACROS - methods
    camels = set(_CAMEL_RE.findall(code)) - methods
    own = _simple_name(function_name)
    camels.discard(own)
    macros.discard(own)
    return macros, camels


def _target_name(expr: str) -> str:
    match = re.search(r"[A-Za-z_][A-Za-z0-9_]*", expr or "")
    if not match:
        return ""
    name = match.group(0)
    if name in _DECL_SKIP or name in {"std"}:
        return ""
    return name


def _span(block: Block) -> dict[str, Any]:
    return {"start_line": block.start, "end_line": block.end}


def _attach_text(lines: list[str], block: Block) -> dict[str, Any]:
    return {
        "text": _slice(lines, block.start, block.end),
        "start_line": block.start,
        "end_line": block.end,
    }


def _enrich(
    pair: dict[str, Any],
    *,
    after_text: str,
    before_text: str,
    after_blocks: list[Block],
    before_blocks: list[Block],
    after_lines: list[str],
    before_lines: list[str],
    root: str,
    local_files: set[str],
    def_cache: dict[str, dict[str, dict[str, Any]]],
    slicer: str,
) -> None:
    if slicer != "brace":
        pair["globals"] = []
        pair["related_functions"] = []
        pair["related_truncated"] = False
        pair["includes_after"] = []
        pair["includes_before"] = []
        pair["definitions"] = []
        pair["unresolved_names"] = []
        return
    path = pair["path"]
    positive = pair["positive"]["text"]
    macros, camels = _candidate_names(positive, pair["function_name"])
    globals_found = sorted(
        name for name in _file_scope_names(after_text, after_blocks)
        if re.search(rf"\b{re.escape(name)}\b", positive) and name != _simple_name(pair["function_name"])
    )
    pair["globals"] = globals_found
    related: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    sample_key = (pair["positive"]["start_line"], pair["positive"]["end_line"])
    truncated = False
    for name in globals_found:
        pattern = re.compile(rf"\b{re.escape(name)}\b")
        assign = re.compile(rf"\b{re.escape(name)}\s*=")
        hits = []
        for block in after_blocks:
            if block.kind != "function":
                continue
            key = (block.start, block.end)
            if key == sample_key or key in seen:
                continue
            body = _slice(after_lines, block.start, block.end)
            if pattern.search(body):
                hits.append((bool(assign.search(body)), block, body))
        if len(hits) > 8:
            hits = [item for item in hits if item[0]]
            truncated = True
        hits.sort(key=lambda item: (not item[0], item[1].start))
        for _assigned, block, body in hits:
            if len(related) >= _MAX_RELATED:
                truncated = True
                break
            key = (block.start, block.end)
            seen.add(key)
            before_block = None
            for candidate in before_blocks:
                if candidate.kind == "function" and _simple_name(candidate.name) == _simple_name(block.name):
                    if before_block is None or abs(candidate.start - block.start) < abs(before_block.start - block.start):
                        before_block = candidate
            item = {
                "name": block.name,
                "positive": _attach_text(after_lines, block),
                "negative": _attach_text(before_lines, before_block) if before_block else None,
            }
            related.append(item)
        if len(related) >= _MAX_RELATED:
            break
    pair["related_functions"] = related
    pair["related_truncated"] = truncated

    includes_after = _includes(after_text)
    includes_before = _includes(before_text)
    pair["includes_after"] = includes_after
    pair["includes_before"] = includes_before

    def load_index(rel_path: str) -> dict[str, dict[str, Any]]:
        if rel_path in def_cache:
            return def_cache[rel_path]
        full = os.path.join(root, *rel_path.split("/"))
        if not os.path.isfile(full):
            def_cache[rel_path] = {}
            return def_cache[rel_path]
        def_cache[rel_path] = _index_definitions(rel_path, _read_text(full))
        return def_cache[rel_path]

    search_paths = [path]
    for include in includes_after:
        resolved = _resolve_local(include, path, local_files)
        if resolved and resolved not in search_paths:
            ext = os.path.splitext(resolved)[1].lower()
            if ext in _CODE_EXTS:
                search_paths.append(resolved)
    definitions: list[dict[str, Any]] = []
    unresolved: list[str] = []
    seen_defs: set[tuple[str, str]] = set()
    started: set[str] = set()

    def add_def(name: str, record: dict[str, Any]) -> None:
        key = (name, record.get("path") or "")
        if key in seen_defs:
            return
        seen_defs.add(key)
        item = {
            "name": name,
            "kind": record.get("kind") or "",
            "path": record.get("path") or "",
            "text": record.get("text") or "",
        }
        if record.get("truncated"):
            item["truncated"] = True
        definitions.append(item)
        if record.get("kind") == "using":
            target = _target_name(str(record.get("target") or ""))
            if target and target != name:
                _lookup(target, hop=True)

    def _lookup(name: str, hop: bool = False) -> bool:
        if name in started:
            return True
        started.add(name)
        for rel_path in search_paths:
            record = load_index(rel_path).get(name)
            if not record:
                continue
            add_def(name, record)
            return True
        if not hop:
            unresolved.append(name)
        return False

    for name in sorted(macros | camels):
        _lookup(name)
    pair["definitions"] = definitions
    pair["unresolved_names"] = unresolved


def _hunk_payload(record: dict[str, Any], patch: DiffHunk | None) -> dict[str, Any]:
    item = {
        "hunk_index": record.get("hunk_index"),
        "hunk_header": record.get("hunk_header") or "",
        "reason": record.get("reason") or "",
    }
    if patch is not None:
        item["added"] = patch.added_lines()
        item["removed"] = patch.removed_lines()
    return item


def _report(
    rows: list[dict[str, Any]],
    *,
    repository: str,
    sha: str,
    path: str,
    function_name: str,
    status: str,
    reason: str,
    hunks: list[dict[str, Any]],
    start_line: int = 0,
    end_line: int = 0,
) -> None:
    rows.append({
        "repository": repository,
        "sha": sha,
        "path": path,
        "function_name": function_name,
        "status": status,
        "reason": reason,
        "hunk_indexes": [item.get("hunk_index") for item in hunks],
        "start_line": start_line,
        "end_line": end_line,
    })


def extract_commit(row: dict[str, Any], *, large_lines: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    repository = str(row.get("repository") or "")
    sha = str(row.get("sha") or "")
    topic = str(row.get("topic") or "")
    root = _local_root(row)
    sample_exts = _sample_exts(row)
    records = [item for item in (row.get("hunks") or []) if isinstance(item, dict)]
    pairs: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    if not records:
        return pairs, report
    patch_path = os.path.join(root, "patch.diff")
    if not os.path.isfile(patch_path):
        _report(report, repository=repository, sha=sha, path="", function_name="", status="dropped", reason="没有 patch.diff", hunks=records)
        return pairs, report
    patch_files = parse_patch(_read_text(patch_path))
    local_files = _list_files(root)
    by_file: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_file.setdefault(_rel(str(record.get("file") or "")), []).append(record)

    def_cache: dict[str, dict[str, dict[str, Any]]] = {}
    pending_decls: list[dict[str, Any]] = []

    for path, file_records in by_file.items():
        patch_hunks = patch_files.get(path) or []
        used: set[int] = set()
        matched: list[tuple[dict[str, Any], DiffHunk | None]] = []
        missing_match = False
        for record_index, record in enumerate(file_records):
            index = _match_patch_hunk(record, patch_hunks, used)
            if index is None and len(file_records) == len(patch_hunks) and record_index not in used:
                index = record_index
            if index is None:
                missing_match = True
                matched.append((record, None))
                continue
            used.add(index)
            matched.append((record, patch_hunks[index]))
        full = os.path.join(root, *path.split("/")) if path else ""
        if not path or not os.path.isfile(full):
            _report(
                report, repository=repository, sha=sha, path=path, function_name="",
                status="dropped", reason="改后文件不在本地", hunks=file_records,
            )
            continue
        ext = _suffix(path)
        if sample_exts and ext not in sample_exts:
            _report(
                report, repository=repository, sha=sha, path=path, function_name="",
                status="dropped", reason="不是这次的样本后缀", hunks=file_records,
            )
            continue
        slicer = _slicer(path)
        if not slicer:
            _report(
                report, repository=repository, sha=sha, path=path, function_name="",
                status="dropped", reason="这个后缀还不会切函数", hunks=file_records,
            )
            continue
        if missing_match or not patch_hunks:
            _report(
                report, repository=repository, sha=sha, path=path, function_name="",
                status="dropped", reason="补丁里对不上这些改动块", hunks=file_records,
            )
            continue
        after_text = _read_text(full)
        before_text, mapping, error = reverse_file(after_text, patch_hunks)
        if error:
            _report(
                report, repository=repository, sha=sha, path=path, function_name="",
                status="dropped", reason=error, hunks=file_records,
            )
            continue
        after_lines = after_text.split("\n")
        before_lines = before_text.split("\n")
        if after_lines and after_lines[-1] == "" and after_text.endswith("\n"):
            after_lines = after_lines[:-1]
        if before_lines and before_lines[-1] == "" and before_text.endswith("\n"):
            before_lines = before_lines[:-1]
        after_blocks = _scan_file(path, after_text)
        before_blocks = _scan_file(path, before_text)
        groups: dict[tuple[int, int], dict[str, Any]] = {}
        for record, patch in matched:
            anchors = patch.anchor_lines() if patch else []
            found: list[Block] = []
            seen_span: set[tuple[int, int]] = set()
            for line_no in anchors:
                block = _enclosing(after_blocks, line_no)
                if block is None:
                    continue
                key = (block.start, block.end)
                if key in seen_span:
                    continue
                seen_span.add(key)
                found.append(block)
            # 纯删除的上下文可能挨到前一个函数，只留给盖住最多行的那个。
            if patch is not None and not patch.added_lines() and len(found) > 1:
                found = [max(found, key=lambda item: sum(1 for line_no in anchors if item.start <= line_no <= item.end))]
            if not found:
                if slicer == "brace" and record.get("keep"):
                    pending_decls.append({
                        "path": path,
                        "record": record,
                        "patch": patch,
                        "name": _decl_name(after_lines, anchors),
                    })
                elif record.get("keep"):
                    _report(
                        report, repository=repository, sha=sha, path=path, function_name="",
                        status="dropped", reason="改动不在函数或模块语句里", hunks=[record],
                    )
                continue
            for block in found:
                bucket = groups.setdefault((block.start, block.end), {
                    "block": block,
                    "kept": [],
                    "dropped": [],
                })
                if record.get("keep"):
                    bucket["kept"].append((record, patch))
                else:
                    bucket["dropped"].append((record, patch))

        for bucket in groups.values():
            if not bucket["kept"]:
                continue
            block = bucket["block"]
            positive = _slice(after_lines, block.start, block.end)
            mapped = [mapping[line] for line in range(block.start, block.end + 1) if line in mapping]
            if not mapped:
                _report(
                    report, repository=repository, sha=sha, path=path, function_name=block.name,
                    status="dropped", reason="函数是这次新加的", hunks=[item[0] for item in bucket["kept"]],
                    start_line=block.start, end_line=block.end,
                )
                continue
            target = mapped[len(mapped) // 2]
            before_block = _enclosing(before_blocks, target)
            if before_block is None:
                _report(
                    report, repository=repository, sha=sha, path=path, function_name=block.name,
                    status="dropped", reason="改前对不上这个函数", hunks=[item[0] for item in bucket["kept"]],
                    start_line=block.start, end_line=block.end,
                )
                continue
            inside = sum(1 for line in mapped if before_block.start <= line <= before_block.end)
            if inside < max(1, len(mapped) // 2):
                _report(
                    report, repository=repository, sha=sha, path=path, function_name=block.name,
                    status="dropped", reason="改前对不上这个函数", hunks=[item[0] for item in bucket["kept"]],
                    start_line=block.start, end_line=block.end,
                )
                continue
            negative = _slice(before_lines, before_block.start, before_block.end)
            if positive.lstrip().startswith(",") or negative.lstrip().startswith(","):
                _report(
                    report, repository=repository, sha=sha, path=path, function_name=block.name,
                    status="dropped", reason="函数圈错了", hunks=[item[0] for item in bucket["kept"]],
                    start_line=block.start, end_line=block.end,
                )
                continue
            if not positive.strip() or not negative.strip():
                _report(
                    report, repository=repository, sha=sha, path=path, function_name=block.name,
                    status="dropped", reason="函数体是空的", hunks=[item[0] for item in bucket["kept"]],
                    start_line=block.start, end_line=block.end,
                )
                continue
            if positive == negative:
                _report(
                    report, repository=repository, sha=sha, path=path, function_name=block.name,
                    status="dropped", reason="前后全文一样，函数圈错了", hunks=[item[0] for item in bucket["kept"]],
                    start_line=block.start, end_line=block.end,
                )
                continue
            pair = {
                "repository": repository,
                "sha": sha,
                "topic": topic,
                "path": path,
                "function_name": block.name,
                "before_function_name": before_block.name,
                "positive": {"text": positive, "start_line": block.start, "end_line": block.end},
                "negative": {"text": negative, "start_line": before_block.start, "end_line": before_block.end},
                "kept_hunks": [_hunk_payload(record, patch) for record, patch in bucket["kept"]],
                "dropped_hunks": [_hunk_payload(record, patch) for record, patch in bucket["dropped"]],
                "span_lines": block.end - block.start + 1,
                "large_function": (block.end - block.start + 1) >= large_lines,
                "header_hunks": [],
            }
            _enrich(
                pair,
                after_text=after_text,
                before_text=before_text,
                after_blocks=after_blocks,
                before_blocks=before_blocks,
                after_lines=after_lines,
                before_lines=before_lines,
                root=root,
                local_files=local_files,
                def_cache=def_cache,
                slicer=slicer,
            )
            pairs.append(pair)
            _report(
                report, repository=repository, sha=sha, path=path, function_name=block.name,
                status="kept", reason="", hunks=[item[0] for item in bucket["kept"]],
                start_line=block.start, end_line=block.end,
            )

    for decl in pending_decls:
        name = decl["name"]
        impls = _sibling_impls(decl["path"], local_files)
        host = None
        if name and impls:
            candidates = [
                pair for pair in pairs
                if pair["path"] in impls and _simple_name(pair["function_name"]) == name
            ]
            if len(candidates) == 1:
                host = candidates[0]
        if host is None:
            _report(
                report, repository=repository, sha=sha, path=decl["path"], function_name=name,
                status="dropped", reason="只有声明，没有函数体", hunks=[decl["record"]],
            )
            continue
        host["header_hunks"].append({
            "path": decl["path"],
            **_hunk_payload(decl["record"], decl["patch"]),
        })
        _report(
            report, repository=repository, sha=sha, path=decl["path"], function_name=name,
            status="merged", reason=f"并进 {host['path']} 的 {host['function_name']}",
            hunks=[decl["record"]],
        )
    return pairs, report


def run_node_21(**kwargs: Any) -> dict[str, Any]:
    node_cfg = get_node_config("node_21")
    large_lines = int(kwargs.get("large_function_lines") or node_cfg.get("large_function_lines") or 400)
    rows = _load_jsonl(INPUT_PATH)
    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 抽取正例和反例")
    print(f"{'=' * 60}")
    if not rows:
        print(f"❌ 没有输入: {INPUT_PATH}")
        return {"success": False, "error": f"没有输入: {INPUT_PATH}", "input": 0, "pairs": 0}

    pairs: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    for index, row in enumerate(rows, 1):
        got, logged = extract_commit(row, large_lines=large_lines)
        pairs.extend(got)
        report.extend(logged)
        kept = sum(1 for item in logged if item["status"] == "kept")
        dropped = sum(1 for item in logged if item["status"] == "dropped")
        print(f"  [{index}/{len(rows)}] {row.get('repository')} {str(row.get('sha') or '')[:8]}  正反例 {kept}  丢掉 {dropped}")

    _write_jsonl(PAIRS_PATH, pairs)
    _write_jsonl(REPORT_PATH, report)
    reasons: dict[str, int] = {}
    for item in report:
        if item["status"] == "dropped":
            reasons[item["reason"]] = reasons.get(item["reason"], 0) + 1
    print(
        f"提交 {len(rows)} | 正反例 {len(pairs)} | "
        f"留下 {sum(1 for item in report if item['status'] == 'kept')} | "
        f"丢掉 {sum(1 for item in report if item['status'] == 'dropped')} | "
        f"并进函数体 {sum(1 for item in report if item['status'] == 'merged')}"
    )
    print(f"写出 {PAIRS_PATH}")
    print(f"写出 {REPORT_PATH}")
    return {
        "success": True,
        "input": len(rows),
        "pairs": len(pairs),
        "kept": sum(1 for item in report if item["status"] == "kept"),
        "dropped": sum(1 for item in report if item["status"] == "dropped"),
        "merged": sum(1 for item in report if item["status"] == "merged"),
        "reasons": reasons,
        "pairs_file": PAIRS_PATH,
        "report_file": REPORT_PATH,
    }
