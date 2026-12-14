# Node 20：给 Node 19 留下的文件补本仓库头文件和旁边的实现。
# 读 node_19_kept.jsonl 的 filtered_diff，不看丢掉的文件。
# 每个 sha 拉一次该提交的文件清单。系统头文件和第三方目录不下。
# 直接 include 的头文件下一层；里面定义了种子文件用过的宏或类，再跟一层，并补同名实现。
# 下到 node_4_source_code/{sha}/。已有的文件跳过。找不到的写进 node_20_report.jsonl。
# 不调模型，不改 Node 19 的文件。

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None  # type: ignore

try:
    from config_loader import (
        get_base_dir,
        get_github_config,
        get_github_timeout,
        get_github_token,
        get_node_config,
        get_requests_proxies,
    )
except ImportError:
    from Agentic_workflow.config_loader import (
        get_base_dir,
        get_github_config,
        get_github_timeout,
        get_github_token,
        get_node_config,
        get_requests_proxies,
    )

BASE_DIR = get_base_dir()
INPUT_PATH = os.path.join(BASE_DIR, "node_19_kept.jsonl")
REPORT_PATH = os.path.join(BASE_DIR, "node_20_report.jsonl")
TREE_CACHE_DIR = os.path.join(BASE_DIR, "node_20_tree_cache")
SOURCE_DIR = os.path.join(BASE_DIR, "node_4_source_code")

_CODE_EXTS = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl", ".inc"}
_IMPL_EXTS = (".c", ".cc", ".cpp", ".cxx")
_HEADER_EXTS = {".h", ".hh", ".hpp", ".hxx"}
_MAX_FILE_BYTES = 2 * 1024 * 1024

_SKIP_PATH_PARTS = (
    "/faiss/",
    "/quickjs/",
    "/third_party/",
    "/thirdparty/",
    "/3rdparty/",
    "/external/",
    "/extern/",
    "/googletest/",
    "/gtest/",
    "/node_modules/",
)

# 这些是语言、NDK、图形库的头，不是本仓库的包装。
_SYSTEM_BASENAMES = {
    "jni.h",
    "assert.h",
    "ctype.h",
    "errno.h",
    "float.h",
    "inttypes.h",
    "limits.h",
    "locale.h",
    "math.h",
    "setjmp.h",
    "signal.h",
    "stdarg.h",
    "stdbool.h",
    "stddef.h",
    "stdint.h",
    "stdio.h",
    "stdlib.h",
    "string.h",
    "time.h",
    "wchar.h",
    "wctype.h",
    "pthread.h",
    "unistd.h",
    "fcntl.h",
    "dirent.h",
    "dlfcn.h",
    "alloca.h",
    "algorithm",
    "array",
    "atomic",
    "bitset",
    "cassert",
    "cctype",
    "cerrno",
    "cmath",
    "cstddef",
    "cstdint",
    "cstdio",
    "cstdlib",
    "cstring",
    "ctime",
    "exception",
    "functional",
    "initializer_list",
    "iomanip",
    "ios",
    "iosfwd",
    "iostream",
    "istream",
    "iterator",
    "limits",
    "list",
    "map",
    "memory",
    "mutex",
    "new",
    "numeric",
    "optional",
    "ostream",
    "queue",
    "random",
    "set",
    "span",
    "sstream",
    "stack",
    "stdexcept",
    "string",
    "string_view",
    "thread",
    "tuple",
    "type_traits",
    "typeinfo",
    "unordered_map",
    "unordered_set",
    "utility",
    "variant",
    "vector",
    "filesystem",
    "chrono",
    "regex",
}
_SYSTEM_PREFIXES = (
    "sys/",
    "linux/",
    "asm/",
    "asm-generic/",
    "bits/",
    "android/",
    "gles",
    "gles2/",
    "gles3/",
    "egl/",
    "vulkan/",
    "openssl/",
    "mach/",
    "netinet/",
    "arpa/",
    "sles/",
)

_INCLUDE_RE = re.compile(r'^\s*#\s*include\s+(?:"([^"]+)"|<([^>]+)>)', re.MULTILINE)
_DEFINE_RE = re.compile(r"^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
_TYPE_RE = re.compile(r"\b(?:class|struct|union|enum(?:\s+class)?)\s+([A-Za-z_][A-Za-z0-9_]*)")
_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{3,})\s*\(")
_CAMEL_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]{2,})\b")
_DIFF_RE = re.compile(r"^diff --git a/(.+?) b/")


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


def _norm(path: str) -> str:
    path = (path or "").strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def seed_paths(filtered_diff: str) -> list[str]:
    """filtered_diff 里出现的文件，保持原顺序，去重。"""
    seen: set[str] = set()
    out: list[str] = []
    for line in (filtered_diff or "").splitlines():
        match = _DIFF_RE.match(line)
        if not match:
            continue
        path = _norm(match.group(1))
        if path and path not in seen:
            seen.add(path)
            out.append(path)
    return out


def join_rel(base_dir: str, include: str) -> str:
    parts: list[str] = [part for part in _norm(base_dir).split("/") if part]
    for part in _norm(include).split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return ""
            parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)


def is_system_include(include: str) -> bool:
    path = _norm(include)
    base = os.path.basename(path).lower()
    if base in _SYSTEM_BASENAMES or path.lower() in _SYSTEM_BASENAMES:
        return True
    lower = path.lower()
    return any(lower.startswith(prefix) for prefix in _SYSTEM_PREFIXES)


def skip_repo_path(path: str) -> bool:
    padded = f"/{_norm(path).lower()}/"
    return any(part in padded for part in _SKIP_PATH_PARTS)


def common_prefix_len(left: str, right: str) -> int:
    count = 0
    for a, b in zip(_norm(left).split("/"), _norm(right).split("/")):
        if a != b:
            break
        count += 1
    return count


def resolve_include(include: str, includer: str, path_set: set[str]) -> str:
    """先按相对路径对，对不上再用文件名，选离引用文件最近的。"""
    include = _norm(include)
    if not include or is_system_include(include):
        return ""
    relative = join_rel(os.path.dirname(_norm(includer)), include)
    if relative and relative in path_set and not skip_repo_path(relative):
        return relative
    name = os.path.basename(include)
    if not name or is_system_include(name):
        return ""
    candidates = [
        path
        for path in path_set
        if os.path.basename(path) == name and not skip_repo_path(path)
    ]
    if not candidates:
        return ""
    candidates.sort(key=lambda path: common_prefix_len(path, includer), reverse=True)
    return candidates[0]


def extract_includes(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _INCLUDE_RE.finditer(text or ""):
        include = match.group(1) or match.group(2) or ""
        include = _norm(include)
        if include and include not in seen:
            seen.add(include)
            found.append(include)
    return found


def used_names(text: str) -> set[str]:
    names = {item for item in _CALL_RE.findall(text or "")}
    names.update(_CAMEL_RE.findall(text or ""))
    return names


def defined_names(text: str) -> set[str]:
    names = {item for item in _DEFINE_RE.findall(text or "")}
    names.update(_TYPE_RE.findall(text or ""))
    return names


def sibling_paths(header: str, path_set: set[str]) -> list[str]:
    header = _norm(header)
    ext = os.path.splitext(header)[1].lower()
    if ext not in _HEADER_EXTS:
        return []
    stem = os.path.splitext(os.path.basename(header))[0]
    parent = os.path.dirname(header)
    found: list[str] = []
    for impl_ext in _IMPL_EXTS:
        filename = stem + impl_ext
        direct = f"{parent}/{filename}" if parent else filename
        if direct in path_set and not skip_repo_path(direct):
            found.append(direct)
            continue
        candidates = [
            path
            for path in path_set
            if os.path.basename(path) == filename and not skip_repo_path(path)
        ]
        if not candidates:
            continue
        candidates.sort(key=lambda path: common_prefix_len(path, header), reverse=True)
        found.append(candidates[0])
    return found


def _local_root(row: dict[str, Any]) -> str:
    local = str(row.get("local_dir") or "").strip()
    if local:
        return local
    return os.path.join(SOURCE_DIR, row.get("sha") or "")


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _api_base() -> str:
    return str(get_github_config().get("api_base") or "https://api.github.com").rstrip("/")


def _headers(accept: str) -> dict[str, str]:
    headers = {"Accept": accept}
    token = get_github_token()
    if token:
        headers["Authorization"] = f"token {token}"
    return headers


def _get(url: str, *, accept: str, params: dict[str, Any] | None, timeout: int) -> Any:
    if requests is None:
        raise RuntimeError("未安装 requests")
    proxies = get_requests_proxies()
    wait = int(get_github_config().get("rate_limit_wait") or 5)
    last_error = ""
    for attempt in range(3):
        try:
            response = requests.get(
                url,
                headers=_headers(accept),
                params=params,
                timeout=timeout,
                proxies=proxies,
            )
            if response.status_code == 403 and attempt < 2:
                print(f"    GitHub 403，等待 {wait}s")
                time.sleep(wait)
                continue
            return response
        except Exception as exc:
            last_error = str(exc)[:200]
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(last_error or "GitHub 请求失败")


def _tree_cache_path(sha: str) -> str:
    return os.path.join(TREE_CACHE_DIR, f"{sha}.json")


def load_tree(repository: str, sha: str, timeout: int) -> tuple[set[str], bool, str]:
    """返回 (blob 路径, 清单是否被截断, 错误)。"""
    cache_path = _tree_cache_path(sha)
    if os.path.isfile(cache_path):
        data = json.loads(_read_text(cache_path))
        return set(data.get("paths") or []), bool(data.get("truncated")), ""

    url = f"{_api_base()}/repos/{repository}/git/trees/{sha}"
    try:
        response = _get(
            url,
            accept="application/vnd.github+json",
            params={"recursive": "1"},
            timeout=timeout,
        )
    except RuntimeError as exc:
        return set(), False, str(exc)
    if response.status_code != 200:
        return set(), False, f"文件清单 {response.status_code}"
    payload = response.json()
    paths = [
        _norm(item.get("path") or "")
        for item in payload.get("tree") or []
        if item.get("type") == "blob" and _norm(item.get("path") or "")
    ]
    truncated = bool(payload.get("truncated"))
    os.makedirs(TREE_CACHE_DIR, exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump({"sha": sha, "truncated": truncated, "paths": paths}, f, ensure_ascii=False)
    return set(paths), truncated, ""


def ensure_file(
    repository: str,
    sha: str,
    repo_path: str,
    dest_dir: str,
    timeout: int,
    sleep: float,
) -> str:
    """文件已在本地则 cached。成功下载返回 downloaded。"""
    local = os.path.join(dest_dir, *repo_path.split("/"))
    if os.path.isfile(local) and os.path.getsize(local) > 0:
        return "cached"
    url = f"{_api_base()}/repos/{repository}/contents/{repo_path}"
    response = _get(
        url,
        accept="application/vnd.github.v3.raw",
        params={"ref": sha},
        timeout=timeout,
    )
    if response.status_code == 404:
        return "unresolved"
    if response.status_code != 200:
        return "error"
    if len(response.content) > _MAX_FILE_BYTES:
        return "too_big"
    os.makedirs(os.path.dirname(local), exist_ok=True)
    with open(local, "w", encoding="utf-8", errors="replace") as f:
        f.write(response.text)
    if sleep:
        time.sleep(sleep)
    return "downloaded"


def _record(
    rows: list[dict[str, Any]],
    *,
    repository: str,
    sha: str,
    seed_file: str,
    include: str,
    resolved_path: str,
    depth: int,
    status: str,
) -> None:
    rows.append(
        {
            "repository": repository,
            "sha": sha,
            "seed_file": seed_file,
            "include": include,
            "resolved_path": resolved_path,
            "depth": depth,
            "status": status,
        }
    )


def supplement_commit(
    row: dict[str, Any],
    *,
    timeout: int,
    sleep: float,
    max_depth: int,
    max_files: int,
) -> list[dict[str, Any]]:
    repository = str(row.get("repository") or "")
    sha = str(row.get("sha") or "")
    dest = _local_root(row)
    report: list[dict[str, Any]] = []
    seeds = seed_paths(str(row.get("filtered_diff") or ""))
    if not repository or not sha or not seeds:
        _record(
            report,
            repository=repository,
            sha=sha,
            seed_file="",
            include="",
            resolved_path="",
            depth=0,
            status="no_seed",
        )
        return report

    tree, truncated, error = load_tree(repository, sha, timeout)
    if sleep:
        time.sleep(sleep)
    if error:
        _record(
            report,
            repository=repository,
            sha=sha,
            seed_file="",
            include="",
            resolved_path="",
            depth=0,
            status="tree_error",
        )
        report[-1]["reason"] = error
        return report
    if truncated:
        print(f"    文件清单被截断 {repository} {sha[:8]}")

    downloaded = 0
    seen: set[tuple[str, str, int]] = set()
    queue: list[tuple[str, str, int, set[str], str]] = []
    for seed in seeds:
        local = os.path.join(dest, *seed.split("/"))
        if not os.path.isfile(local):
            _record(
                report,
                repository=repository,
                sha=sha,
                seed_file=seed,
                include="",
                resolved_path="",
                depth=0,
                status="seed_missing",
            )
            continue
        text = _read_text(local)
        names = used_names(text)
        for include in extract_includes(text):
            queue.append((include, seed, 1, names, seed))

    while queue:
        include, includer, depth, names, seed = queue.pop(0)
        key = (seed, include, depth)
        if key in seen:
            continue
        seen.add(key)
        if is_system_include(include):
            _record(
                report,
                repository=repository,
                sha=sha,
                seed_file=seed,
                include=include,
                resolved_path="",
                depth=depth,
                status="system",
            )
            continue
        resolved = resolve_include(include, includer, tree)
        if not resolved and truncated:
            relative = join_rel(os.path.dirname(_norm(includer)), include)
            if relative and not skip_repo_path(relative):
                resolved = relative
        if not resolved:
            _record(
                report,
                repository=repository,
                sha=sha,
                seed_file=seed,
                include=include,
                resolved_path="",
                depth=depth,
                status="unresolved",
            )
            continue
        if skip_repo_path(resolved):
            _record(
                report,
                repository=repository,
                sha=sha,
                seed_file=seed,
                include=include,
                resolved_path=resolved,
                depth=depth,
                status="third_party",
            )
            continue
        if downloaded >= max_files and not os.path.isfile(os.path.join(dest, *resolved.split("/"))):
            _record(
                report,
                repository=repository,
                sha=sha,
                seed_file=seed,
                include=include,
                resolved_path=resolved,
                depth=depth,
                status="budget",
            )
            continue
        try:
            status = ensure_file(repository, sha, resolved, dest, timeout, sleep)
        except RuntimeError as exc:
            status = "error"
            print(f"    下载失败 {resolved}：{exc}")
        if status == "downloaded":
            downloaded += 1
            print(f"    补上 {resolved}")
        _record(
            report,
            repository=repository,
            sha=sha,
            seed_file=seed,
            include=include,
            resolved_path=resolved,
            depth=depth,
            status=status,
        )
        if status not in {"downloaded", "cached"} or depth >= max_depth:
            continue
        local = os.path.join(dest, *resolved.split("/"))
        if not os.path.isfile(local):
            continue
        header_text = _read_text(local)
        if not (defined_names(header_text) & names):
            continue
        for nested in extract_includes(header_text):
            queue.append((nested, resolved, depth + 1, names, seed))
        for sibling in sibling_paths(resolved, tree):
            sib_key = (seed, sibling, depth + 1)
            if sib_key in seen:
                continue
            seen.add(sib_key)
            if downloaded >= max_files and not os.path.isfile(os.path.join(dest, *sibling.split("/"))):
                _record(
                    report,
                    repository=repository,
                    sha=sha,
                    seed_file=seed,
                    include=os.path.basename(sibling),
                    resolved_path=sibling,
                    depth=depth + 1,
                    status="budget",
                )
                continue
            try:
                sib_status = ensure_file(repository, sha, sibling, dest, timeout, sleep)
            except RuntimeError as exc:
                sib_status = "error"
                print(f"    下载失败 {sibling}：{exc}")
            if sib_status == "downloaded":
                downloaded += 1
                print(f"    补上 {sibling}")
            _record(
                report,
                repository=repository,
                sha=sha,
                seed_file=seed,
                include=os.path.basename(sibling),
                resolved_path=sibling,
                depth=depth + 1,
                status=sib_status,
            )
    return report


def run_node_20(**kwargs: Any) -> dict[str, Any]:
    input_path = kwargs.get("input_path") or INPUT_PATH
    report_path = kwargs.get("report_path") or REPORT_PATH
    node_cfg = get_node_config("node_20") or {}
    sleep = float(kwargs.get("sleep") if kwargs.get("sleep") is not None else node_cfg.get("sleep", 0.25))
    timeout = int(kwargs.get("timeout") or node_cfg.get("timeout") or get_github_timeout())
    max_depth = int(kwargs.get("max_depth") or node_cfg.get("max_depth") or 2)
    max_files = int(kwargs.get("max_files") or node_cfg.get("max_files") or 80)

    print(f"\n{'=' * 60}")
    print("启动 Dataset_Node | 补留下文件用到的头文件")
    print(f"{'=' * 60}")
    if not os.path.exists(input_path):
        message = f"未找到 {input_path}，请先运行菜单 19"
        print(message)
        return {"success": False, "error": message}
    if requests is None:
        print("未安装 requests")
        return {"success": False, "error": "未安装 requests"}

    rows = _load_jsonl(input_path)
    report: list[dict[str, Any]] = []
    counts = {
        "downloaded": 0,
        "cached": 0,
        "system": 0,
        "third_party": 0,
        "unresolved": 0,
        "error": 0,
        "budget": 0,
        "too_big": 0,
        "seed_missing": 0,
        "tree_error": 0,
    }
    for index, row in enumerate(rows, start=1):
        label = f"{row.get('repository')} {str(row.get('sha') or '')[:8]}"
        print(f"  [{index}/{len(rows)}] {label}")
        part = supplement_commit(
            row,
            timeout=timeout,
            sleep=sleep,
            max_depth=max_depth,
            max_files=max_files,
        )
        report.extend(part)
        _write_jsonl(report_path, report)
        part_counts: dict[str, int] = {}
        for item in part:
            status = str(item.get("status") or "")
            counts[status] = counts.get(status, 0) + 1
            part_counts[status] = part_counts.get(status, 0) + 1
        print(
            "    "
            + " ".join(f"{key} {value}" for key, value in part_counts.items() if value)
        )

    print(
        f"提交 {len(rows)} | 新补 {counts.get('downloaded', 0)} | "
        f"已有 {counts.get('cached', 0)} | 系统头文件 {counts.get('system', 0)} | "
        f"第三方 {counts.get('third_party', 0)} | 找不到 {counts.get('unresolved', 0)} | "
        f"失败 {counts.get('error', 0) + counts.get('tree_error', 0)}"
    )
    print(f"写出 {report_path}")
    failed = counts.get("error", 0) + counts.get("tree_error", 0)
    return {
        "success": failed == 0,
        "input": len(rows),
        "report_file": report_path,
        **counts,
        "error": f"{failed} 次下载或清单失败" if failed else "",
    }
