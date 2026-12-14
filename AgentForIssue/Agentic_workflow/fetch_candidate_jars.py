#!/usr/bin/env python3
"""从 node_7 候选 jsonl 克隆 GitHub 仓库，尽量编译出 jar，放到当前课题目录的 Jar/。

用法:
  python Agentic_workflow/fetch_candidate_jars.py --dry-run
  python Agentic_workflow/fetch_candidate_jars.py --only ToBeTopCoder/web_bookstore
  python Agentic_workflow/fetch_candidate_jars.py --include-large

产出:
  Agentic_workflow/Jar/{owner}/{repo}/*.jar
  Agentic_workflow/Jar/{owner}/{repo}/status.json
  Agentic_workflow/Jar/build_status.jsonl

源码克隆在 Jar/_src/{owner}/{repo}，不和产物混放。
要改 star 阈值、超时、读哪些 jsonl：改文件顶部「只改下面这几项」。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent

# ---------- 只改下面这几项 ----------
star_threshold = 8000          # star 超过这个数就跳过；0 = 不过滤
clone_timeout = 600            # git clone 超时（秒）
build_timeout = 1200           # Maven/Gradle 超时（秒）
javac_timeout = 300            # 无 Maven/Gradle 时 javac 兜底超时（秒）
drop_src = False               # True：编成功后删除 Jar/_src
include_large = False          # True：忽略 star_threshold，巨型仓库也编

def _results_dir() -> Path:
    from config_loader import get_results_dir

    return Path(get_results_dir())


def default_candidates() -> List[Path]:
    base = _results_dir()
    return [
        base / "node_7_mode1_candidates.jsonl",
        base / "node_7_mode2_candidates.jsonl",
        base / "node_7_mode3_candidates.jsonl",
    ]
SKIP_JAR_SUFFIXES = (
    "-sources.jar",
    "-javadoc.jar",
    "-tests.jar",
    "-test-sources.jar",
    "-test-javadoc.jar",
)
PROVIDED_MAVEN_JARS = (
    "javax/servlet/javax.servlet-api/4.0.1/javax.servlet-api-4.0.1.jar",
    "javax/servlet/jsp/javax.servlet.jsp-api/2.3.3/javax.servlet.jsp-api-2.3.3.jar",
)
# ------------------------------------

BLOB_SHA_RE = re.compile(r"/blob/([0-9a-fA-F]{7,40})/")

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _github_token() -> str:
    env = os.environ.get("GITHUB_TOKEN", "").strip()
    if env:
        return env
    try:
        from config_loader import get_github_token

        return get_github_token()
    except Exception:
        return ""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _redact(text: str) -> str:
    token = _github_token()
    if token and token in text:
        return text.replace(token, "***")
    return text


@dataclass
class CandidateRepo:
    repository: str
    stars: int = 0
    commit_sha: str = ""
    sources: List[str] = field(default_factory=list)
    file_paths: List[str] = field(default_factory=list)

    @property
    def owner(self) -> str:
        return self.repository.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.repository.split("/", 1)[-1]

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repository}"


@dataclass
class BuildResult:
    repository: str
    url: str
    folder: str
    status: str
    stars: int = 0
    commit: str = ""
    build_tool: str = ""
    jar_count: int = 0
    jars: List[str] = field(default_factory=list)
    error: str = ""
    elapsed_seconds: float = 0.0


def load_repos(paths: Sequence[Path]) -> List[CandidateRepo]:
    by_repo: dict[str, CandidateRepo] = {}
    for path in paths:
        if not path.is_file():
            print(f"跳过不存在的候选文件: {path}")
            continue
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                repo = str(row.get("repository") or "").strip()
                if not repo or "/" not in repo:
                    continue
                item = by_repo.get(repo)
                if item is None:
                    item = CandidateRepo(
                        repository=repo,
                        stars=int(row.get("repository_stars") or 0),
                    )
                    by_repo[repo] = item
                src = path.name
                if src not in item.sources:
                    item.sources.append(src)
                fp = str(row.get("file_path") or "").strip()
                if fp and fp not in item.file_paths:
                    item.file_paths.append(fp)
                sha = ""
                m = BLOB_SHA_RE.search(str(row.get("file_url") or ""))
                if m:
                    sha = m.group(1)
                if sha and (not item.commit_sha or len(sha) > len(item.commit_sha)):
                    item.commit_sha = sha
                stars = int(row.get("repository_stars") or 0)
                if stars > item.stars:
                    item.stars = stars
    return list(by_repo.values())


def run_cmd(
    cmd: Sequence[str],
    cwd: Optional[Path] = None,
    timeout: int = 600,
    env: Optional[dict] = None,
) -> Tuple[int, str]:
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            env=env,
            text=True,
        )
        return proc.returncode, proc.stdout or ""
    except subprocess.TimeoutExpired as ex:
        out = ex.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return 124, (out + f"\nTIMEOUT after {timeout}s: {_redact(' '.join(cmd))}").strip()
    except FileNotFoundError:
        return 127, f"command not found: {cmd[0]}"


def which(name: str) -> Optional[str]:
    return shutil.which(name)


def clone_url(repository: str) -> str:
    token = _github_token()
    if token:
        return f"https://x-access-token:{token}@github.com/{repository}.git"
    return f"https://github.com/{repository}.git"


def ensure_clone(repo: CandidateRepo, src_dir: Path, timeout: int) -> Tuple[bool, str]:
    src_dir.parent.mkdir(parents=True, exist_ok=True)
    git_dir = src_dir / ".git"
    if git_dir.is_dir():
        code, out = run_cmd(["git", "rev-parse", "--is-inside-work-tree"], cwd=src_dir, timeout=30)
        if code == 0:
            return True, "reuse"
        shutil.rmtree(src_dir, ignore_errors=True)
    if src_dir.exists():
        shutil.rmtree(src_dir, ignore_errors=True)
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    code, out = run_cmd(
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--single-branch",
            clone_url(repo.repository),
            str(src_dir),
        ],
        timeout=timeout,
        env=env,
    )
    if code != 0:
        return False, _redact(out[-4000:] if out else f"git clone failed ({code})")
    if repo.commit_sha:
        code, fetch_out = run_cmd(
            ["git", "fetch", "--depth", "1", "origin", repo.commit_sha],
            cwd=src_dir,
            timeout=timeout,
            env=env,
        )
        if code != 0:
            code, fetch_out = run_cmd(
                ["git", "fetch", "--depth", "50", "origin", repo.commit_sha],
                cwd=src_dir,
                timeout=timeout,
                env=env,
            )
        if code == 0:
            run_cmd(["git", "checkout", "--force", repo.commit_sha], cwd=src_dir, timeout=120, env=env)
        else:
            print(f"  未能检出 {repo.commit_sha[:12]}，沿用默认分支")
    return True, "cloned"


def current_commit(src_dir: Path) -> str:
    code, out = run_cmd(["git", "rev-parse", "HEAD"], cwd=src_dir, timeout=30)
    return out.strip() if code == 0 else ""


def find_build_root(src_dir: Path) -> Tuple[Path, str]:
    if (src_dir / "pom.xml").is_file():
        return src_dir, "maven"
    gradle_files = (
        "settings.gradle",
        "settings.gradle.kts",
        "build.gradle",
        "build.gradle.kts",
    )
    if any((src_dir / name).is_file() for name in gradle_files):
        return src_dir, "gradle"
    preferred = ("java", "backend", "core", "server", "api")
    for name in preferred:
        sub = src_dir / name
        if (sub / "pom.xml").is_file():
            return sub, "maven"
        if any((sub / g).is_file() for g in gradle_files):
            return sub, "gradle"
    for pom in src_dir.glob("*/pom.xml"):
        return pom.parent, "maven"
    for settings in list(src_dir.glob("*/settings.gradle")) + list(
        src_dir.glob("*/settings.gradle.kts")
    ):
        return settings.parent, "gradle"
    if (src_dir / "build.xml").is_file() or list(src_dir.glob("*/build.xml")):
        return src_dir, "ant"
    return src_dir, "none"


def is_analysis_jar(path: Path) -> bool:
    name = path.name.lower()
    if not name.endswith(".jar"):
        return False
    if name.startswith("original-"):
        return False
    return not any(name.endswith(suf) for suf in SKIP_JAR_SUFFIXES)


def iter_built_jars(root: Path) -> List[Path]:
    found: List[Path] = []
    skip_dirs = {".git", "node_modules", ".idea", ".gradle", "gradle"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".")]
        base = Path(dirpath)
        parent_name = base.name
        grand = base.parent.name if base.parent != base else ""
        interesting = parent_name == "target" or (
            parent_name == "libs" and grand == "build"
        )
        if not interesting:
            continue
        for fn in filenames:
            p = base / fn
            if is_analysis_jar(p):
                found.append(p)
    return found


def dest_jar_name(build_root: Path, jar_path: Path) -> str:
    try:
        rel = jar_path.relative_to(build_root)
    except ValueError:
        return jar_path.name
    parts = [p for p in rel.parts[:-1] if p not in ("target", "build", "libs")]
    if not parts:
        return jar_path.name
    return "__".join(parts + [jar_path.name])


def copy_jars(jars: Iterable[Path], build_root: Path, dest_dir: Path) -> List[str]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    for jar in jars:
        name = dest_jar_name(build_root, jar)
        target = dest_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(jar, target)
        copied.append(name)
    return copied


def jar_from_classes(classes_dir: Path, dest_jar: Path) -> bool:
    java_bin = which("jar")
    dest_jar.parent.mkdir(parents=True, exist_ok=True)
    if java_bin:
        code, _ = run_cmd(
            [java_bin, "cf", str(dest_jar), "-C", str(classes_dir), "."],
            timeout=180,
        )
        return code == 0 and dest_jar.is_file()
    with zipfile.ZipFile(dest_jar, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in classes_dir.rglob("*"):
            if path.is_file():
                zf.write(path, path.relative_to(classes_dir).as_posix())
    return dest_jar.is_file()


def pack_class_dirs(build_root: Path, dest_dir: Path) -> List[str]:
    copied: List[str] = []
    for classes in build_root.rglob("classes"):
        if classes.parent.name != "target" or not classes.is_dir():
            continue
        if not any(classes.rglob("*.class")):
            continue
        module = classes.parent.parent
        try:
            rel = module.relative_to(build_root)
            stem = "root" if str(rel) == "." else "__".join(rel.parts)
        except ValueError:
            stem = module.name
        name = f"{stem}-classes.jar"
        if jar_from_classes(classes, dest_dir / name):
            copied.append(name)
    return copied


def collect_lib_jars(src_dir: Path) -> List[Path]:
    libs: List[Path] = []
    for pattern in ("**/WEB-INF/lib/*.jar", "**/lib/*.jar"):
        libs.extend(src_dir.glob(pattern))
    unique: List[Path] = []
    seen = set()
    for p in libs:
        key = str(p.resolve())
        if key in seen or not is_analysis_jar(p):
            continue
        seen.add(key)
        unique.append(p)
    return unique


def download_file(url: str, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    curl = which("curl")
    if curl:
        code, out = run_cmd([curl, "-fsSL", "-o", str(tmp), url], timeout=120)
        if code == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(dest)
            return True
    wget = which("wget")
    if wget:
        code, out = run_cmd([wget, "-q", "-O", str(tmp), url], timeout=120)
        if code == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(dest)
            return True
    try:
        import ssl
        import urllib.request

        try:
            urllib.request.urlretrieve(url, tmp)
        except ssl.SSLError:
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(url, context=ctx, timeout=60) as resp, tmp.open("wb") as fh:
                fh.write(resp.read())
        if tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(dest)
            return True
    except Exception as ex:
        print(f"  下载失败 {dest.name}: {ex}")
    tmp.unlink(missing_ok=True)
    return False


def ensure_provided_jars(cache_dir: Path) -> List[Path]:
    """旧 Java Web 工程常把 servlet-api 当作容器提供，WEB-INF/lib 里没有。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    jars: List[Path] = []
    for rel in PROVIDED_MAVEN_JARS:
        dest = cache_dir / Path(rel).name
        if not dest.is_file():
            url = "https://repo1.maven.org/maven2/" + rel
            print(f"  下载 provided: {dest.name}")
            if not download_file(url, dest):
                continue
        if dest.is_file():
            jars.append(dest)
    return jars


def javac_command(javac: str, out_dir: Path, classpath: str, sources: Sequence[str]) -> List[str]:
    cmd = [
        javac,
        "-encoding",
        "UTF-8",
        "-source",
        "8",
        "-target",
        "8",
        "-Xlint:none",
        "-d",
        str(out_dir),
    ]
    if classpath:
        cmd.extend(["-cp", classpath])
    cmd.extend(sources)
    return cmd


def javac_fallback(src_dir: Path, dest_dir: Path, provided_dir: Path, timeout: int) -> List[str]:
    javac = which("javac")
    if not javac:
        return []
    java_files = [
        p
        for p in src_dir.rglob("*.java")
        if ".git" not in p.parts and "node_modules" not in p.parts
    ]
    if not java_files:
        return []
    out_dir = dest_dir / "_javac_out"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    libs = collect_lib_jars(src_dir) + ensure_provided_jars(provided_dir)
    classpath = os.pathsep.join(str(p) for p in libs)
    sources_file = dest_dir / "_sources.txt"
    sources_file.write_text("\n".join(str(p) for p in java_files), encoding="utf-8")
    cmd = javac_command(javac, out_dir, classpath, ["@" + str(sources_file)])
    code, out = run_cmd(cmd, timeout=timeout)
    sources_file.unlink(missing_ok=True)
    if code != 0:
        print("  整包 javac 未完全成功，改为逐文件编译")
        per_timeout = max(20, min(60, timeout // max(1, len(java_files))))
        ok_files = 0
        for src in java_files:
            c2, _ = run_cmd(
                javac_command(javac, out_dir, classpath, [str(src)]),
                timeout=per_timeout,
            )
            if c2 == 0:
                ok_files += 1
        print(f"  逐文件编译成功 {ok_files}/{len(java_files)}")
    if not any(out_dir.rglob("*.class")):
        shutil.rmtree(out_dir, ignore_errors=True)
        print(f"  javac 兜底失败: {_redact(out[-1500:] if out else '')}")
        return []
    name = f"{src_dir.name}-compiled.jar"
    ok = jar_from_classes(out_dir, dest_dir / name)
    shutil.rmtree(out_dir, ignore_errors=True)
    return [name] if ok else []


def build_maven(build_root: Path, timeout: int) -> Tuple[bool, str]:
    mvn = which("mvn")
    if not mvn:
        return False, "mvn not found"
    code, out = run_cmd(
        [
            mvn,
            "-B",
            "-q",
            "-DskipTests",
            "-Dmaven.test.skip=true",
            "package",
        ],
        cwd=build_root,
        timeout=timeout,
    )
    if code == 0:
        return True, "package"
    code2, out2 = run_cmd(
        [mvn, "-B", "-q", "-DskipTests", "-Dmaven.test.skip=true", "compile"],
        cwd=build_root,
        timeout=timeout,
    )
    if code2 == 0:
        return True, "compile"
    return False, _redact((out2 or out)[-4000:])


def build_gradle(build_root: Path, timeout: int) -> Tuple[bool, str]:
    wrapper = build_root / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if wrapper.is_file():
        os.chmod(wrapper, wrapper.stat().st_mode | 0o111)
        cmd = [str(wrapper)]
    else:
        gradle = which("gradle")
        if not gradle:
            return False, "gradle/gradlew not found"
        cmd = [gradle]
    code, out = run_cmd(
        cmd + ["assemble", "-x", "test", "--no-daemon"],
        cwd=build_root,
        timeout=timeout,
    )
    if code == 0:
        return True, "assemble"
    code2, out2 = run_cmd(
        cmd + ["classes", "-x", "test", "--no-daemon"],
        cwd=build_root,
        timeout=timeout,
    )
    if code2 == 0:
        return True, "classes"
    return False, _redact((out2 or out)[-4000:])


def write_status(dest_dir: Path, result: BuildResult) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    payload = asdict(result)
    (dest_dir / "status.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def process_repo(
    repo: CandidateRepo,
    jar_root: Path,
    clone_timeout: int,
    build_timeout: int,
    keep_src: bool,
) -> BuildResult:
    dest_dir = jar_root / repo.owner / repo.name
    src_dir = jar_root / "_src" / repo.owner / repo.name
    started = datetime.now(timezone.utc)
    result = BuildResult(
        repository=repo.repository,
        url=repo.url,
        folder=str(dest_dir),
        status="pending",
        stars=repo.stars,
        commit=repo.commit_sha,
    )
    print(f"\n== {repo.repository}  ({repo.stars} stars)")
    print(f"   {repo.url}")
    ok, msg = ensure_clone(repo, src_dir, clone_timeout)
    if not ok:
        result.status = "clone_failed"
        result.error = msg
        result.elapsed_seconds = (datetime.now(timezone.utc) - started).total_seconds()
        write_status(dest_dir, result)
        print(f"   clone 失败")
        return result
    result.commit = current_commit(src_dir) or repo.commit_sha
    build_root, tool = find_build_root(src_dir)
    result.build_tool = tool
    print(f"   构建系统: {tool}  ({build_root.relative_to(src_dir) if build_root != src_dir else '.'})")

    built_ok = False
    build_err = ""
    if tool == "maven":
        built_ok, detail = build_maven(build_root, build_timeout)
        if not built_ok:
            build_err = detail
        else:
            result.build_tool = f"maven:{detail}"
    elif tool == "gradle":
        built_ok, detail = build_gradle(build_root, build_timeout)
        if not built_ok:
            build_err = detail
        else:
            result.build_tool = f"gradle:{detail}"
    elif tool == "ant":
        result.status = "unsupported_build"
        result.error = "仅发现 Ant，未自动构建（容易缺环境）"
    else:
        result.build_tool = "none"

    dest_dir.mkdir(parents=True, exist_ok=True)
    for old in dest_dir.glob("*.jar"):
        old.unlink()
    copied: List[str] = []
    if tool in ("maven", "gradle"):
        copied = copy_jars(iter_built_jars(build_root), build_root, dest_dir)
        if not copied:
            copied = pack_class_dirs(build_root, dest_dir)
    if not copied:
        copied = javac_fallback(
            src_dir,
            dest_dir,
            jar_root / "_provided",
            min(build_timeout, javac_timeout),
        )
        if copied and result.build_tool in ("none", "ant"):
            result.build_tool = "javac"

    result.jars = copied
    result.jar_count = len(copied)
    if copied:
        result.status = "ok" if built_ok or result.build_tool == "javac" else "partial"
        if not built_ok and build_err:
            result.error = build_err[-1500:]
    elif result.status == "pending":
        result.status = "build_failed" if tool in ("maven", "gradle") else "no_artifacts"
        result.error = build_err or "未找到可打包的 class/jar"
    result.elapsed_seconds = (datetime.now(timezone.utc) - started).total_seconds()
    write_status(dest_dir, result)
    print(f"   状态: {result.status}  jars={result.jar_count}  {result.elapsed_seconds:.0f}s")
    if not keep_src and result.status in ("ok", "partial"):
        shutil.rmtree(src_dir, ignore_errors=True)
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="克隆 node_7 候选仓库并尽量打成 jar，输出到当前课题目录的 Jar/"
    )
    parser.add_argument(
        "--candidates",
        nargs="*",
        default=[str(p) for p in default_candidates()],
        help="候选 jsonl，默认当前课题目录里的 mode1/2/3",
    )
    parser.add_argument(
        "--out",
        default=str(_results_dir() / "Jar"),
        help="jar 输出根目录，默认当前课题目录下的 Jar",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        help="只处理指定 repository，可重复，例如 ToBeTopCoder/web_bookstore",
    )
    parser.add_argument(
        "--skip-stars-above",
        type=int,
        default=star_threshold,
        help="跳过 star 数超过该阈值的仓库；0 表示不按 star 跳过",
    )
    parser.add_argument(
        "--include-large",
        action="store_true",
        default=include_large,
        help="不过滤巨型仓库（等价于 --skip-stars-above 0）",
    )
    parser.add_argument("--clone-timeout", type=int, default=clone_timeout)
    parser.add_argument("--build-timeout", type=int, default=build_timeout)
    parser.add_argument(
        "--drop-src",
        action="store_true",
        default=drop_src,
        help="构建成功后删除 Jar/_src 里的克隆（默认保留以便排查）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只列出将处理的仓库，不克隆")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    paths = [Path(p).expanduser() for p in args.candidates]
    paths = [p if p.is_absolute() else (Path.cwd() / p).resolve() for p in paths]
    repos = load_repos(paths)
    if args.only:
        wanted = {item.strip() for item in args.only if item.strip()}
        repos = [r for r in repos if r.repository in wanted]
        missing = wanted - {r.repository for r in repos}
        if missing:
            print("候选 jsonl 中没有: " + ", ".join(sorted(missing)))
    skip_above = 0 if args.include_large else args.skip_stars_above
    skipped: List[CandidateRepo] = []
    todo: List[CandidateRepo] = []
    for repo in repos:
        if skip_above and repo.stars > skip_above:
            skipped.append(repo)
        else:
            todo.append(repo)
    todo.sort(key=lambda r: (r.stars, r.repository))

    print(f"候选文件: {len(paths)}  去重仓库: {len(repos)}  将构建: {len(todo)}  跳过巨型: {len(skipped)}")
    if skipped:
        print("默认跳过（加 --include-large 才构建）:")
        for repo in skipped:
            print(f"  - {repo.repository}  ({repo.stars} stars)")
    if args.dry_run:
        print("将构建:")
        for repo in todo:
            print(f"  - {repo.repository}  ({repo.stars} stars)  -> Jar/{repo.owner}/{repo.name}/")
        return 0

    jar_root = Path(args.out).expanduser()
    if not jar_root.is_absolute():
        jar_root = (Path.cwd() / jar_root).resolve()
    jar_root.mkdir(parents=True, exist_ok=True)

    results: List[BuildResult] = []
    for repo in todo:
        try:
            results.append(
                process_repo(
                    repo,
                    jar_root=jar_root,
                    clone_timeout=args.clone_timeout,
                    build_timeout=args.build_timeout,
                    keep_src=not args.drop_src,
                )
            )
        except KeyboardInterrupt:
            print("\n已中断")
            break
        except Exception as ex:
            dest_dir = jar_root / repo.owner / repo.name
            fail = BuildResult(
                repository=repo.repository,
                url=repo.url,
                folder=str(dest_dir),
                status="error",
                stars=repo.stars,
                error=str(ex),
            )
            write_status(dest_dir, fail)
            results.append(fail)
            print(f"   异常: {ex}")

    summary_path = jar_root / "build_status.jsonl"
    with summary_path.open("w", encoding="utf-8") as fh:
        for item in results:
            fh.write(json.dumps(asdict(item), ensure_ascii=False) + "\n")

    ok = sum(1 for r in results if r.status in ("ok", "partial") and r.jar_count)
    print(f"\n完成: {ok}/{len(results)} 个仓库产出了 jar")
    print(f"汇总: {summary_path}")
    return 0 if ok or not results else 1


if __name__ == "__main__":
    raise SystemExit(main())
