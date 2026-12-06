"""公开仓库敏感信息扫描（发布前门禁，零第三方依赖）。

回答一个问题：**这个仓库现在可不可以公开？** 只扫「已跟踪文件」（``git ls-files``），
因为那才是真正会进入公开仓库的内容。

检查项（FAIL 阻断发布，WARN 只提示）：

==============  ======  ===========================================================
规则             级别    说明
==============  ======  ===========================================================
personal-path    FAIL    本机绝对路径：``C:/Users/<用户名>/...``、``/home/<用户名>/``、
                         ``/Users/<用户名>/``（CI/文档常见的 runner、user 等占位名放行）
secret           FAIL    常见密钥格式：sk-、ghp_/gho_/ghs_、github_pat_、AKIA、
                         xox[baprs]-、AIza、PEM 私钥头、``password: "..."``
internal-name    FAIL    内部项目/客户代号；名单来自环境变量 METATEST_SENSITIVE_NAMES
                         （逗号分隔）或仓库根 ``.sensitive-names``（一行一个，gitignore）
tracked-junk     FAIL    误跟踪的产物：node_modules/、target/、dist/、__pycache__/、
                         .metatest/、.workbuddy/、*.pyc、*.log、.env*
big-file         WARN    单个已跟踪文件 > 1 MiB
==============  ======  ===========================================================

``TEXT_SCAN_ALLOWLIST`` 里的文件（扫描器自身与其测试）故意含假样例，只跳过文本规则，
产物与超大文件检查照旧。

用法：
    python scripts/scan_sensitive.py            # 扫仓库（已跟踪文件），有 FAIL 退出码 1
    python scripts/scan_sensitive.py --staged   # 只扫暂存区内容（pre-commit 钩子用）
    python scripts/scan_sensitive.py --json     # 机器可读
    python scripts/scan_sensitive.py --all      # 连未跟踪文件一起扫（自查用）

CI 里直接 ``python scripts/scan_sensitive.py`` 即可，无需安装任何东西。
退出码：0 通过、1 有阻断项、**2 未能判定**（git 不可用等）。2 不是通过，CI 里同样
算失败——门禁宁可红，也不做「假装绿」的静默降级。
``--staged`` 读的是 ``git ls-files -s`` 里的 blob，不是磁盘文件——暂存后又改回干净
内容也骗不过它，这是 pre-commit 场景必须的行为。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# 占位/公共账号，出现在示例或 CI 里属正常
_ALLOWED_USERS = {
    "public", "runner", "user", "username", "you", "yourname", "example",
    "shared", "me", "someone", "your-user", "test", "app",
}

PERSONAL_PATH_PATTERNS = (
    re.compile(r"[A-Za-z]:[\\/]{1,2}Users[\\/]{1,2}([^\\/\s\"'<>|]+)"),
    # 负向后视：避免把 Windows 盘符路径里的 /Users/ 片段重复计一次
    re.compile(r"(?<![\w:/.])/home/([A-Za-z0-9_.-]+)/"),
    re.compile(r"(?<![\w:/.])/Users/([A-Za-z0-9_.-]+)/"),
)

SECRET_PATTERNS = (
    ("openai-style key", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("github token", re.compile(r"\b(?:ghp|gho|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("github fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("aws access key", re.compile(r"\bAKIA[0-9A-Z]{12,}")),
    ("slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("inline password", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*"
        r"[\"'][^\"'\s]{8,}[\"']")),
)

JUNK_SUFFIXES = (".pyc", ".pyo", ".log", ".mv.db", ".trace.db", ".lock.db")
JUNK_PARTS = (
    "node_modules/", "/node_modules/", "target/", "dist/", "build/", "__pycache__/",
    ".pytest_cache/", ".metatest/", ".workbuddy/", ".idea/", ".vscode/",
    ".pytest_tmp/", "egg-info/",
)
JUNK_NAMES = (".env", ".env.local", ".env.production", "id_rsa", "id_ed25519")
BIG_FILE_BYTES = 1024 * 1024

#: 包内基准夹具的 `.metatest/` 是**发布物的一部分**，必须入库，不能按本地产物拦。
#: 与 .gitignore 里的 `!metatest/metatests/**/.metatest/` 例外成对出现：少了它，
#: `metatest selftest` 的 py_equivalent_manual 用例在干净克隆里必挂。
PACKAGE_FIXTURE_RE = re.compile(r"^metatest/metatests/[^/]+/\.metatest/[^/]+$")

#: 文本规则放行名单：这些文件**故意**包含假的路径/密钥样例（用来验证扫描器本身）。
#: 只跳过文本规则，产物与超大文件检查仍然生效；名单变更需在评审中说明理由。
TEXT_SCAN_ALLOWLIST = (
    "tests/test_repo_hygiene.py",
    "scripts/scan_sensitive.py",
)


def _allowed_user(name: str) -> bool:
    return name.lower() in _ALLOWED_USERS


#: 非 git 目录（解压出来的发布包、sdist）遍历时跳过的本地产物目录。
#: 这些目录在真仓库里由 .gitignore 负责，遍历时若当成「已跟踪」会全是假阻断。
_LOCAL_ONLY_DIRS = frozenset({
    ".git", ".hg", ".svn", "__pycache__", "node_modules", "dist", "build",
    ".pytest_cache", ".pytest_tmp", ".metatest", ".workbuddy", ".vscode", ".idea",
    ".venv", "venv", "env", "external", ".gradle", "htmlcov", ".mypy_cache",
    ".ruff_cache", ".trae-html-share-packages", "cloud-deploy-guide",
})


class ScanUnavailable(RuntimeError):
    """无法确定「已跟踪文件」集合（git 缺失/索引不可读）——拒绝给出结论。

    门禁最坏的失效方式是「静默降级」：git 用不了时不报错、改为遍历工作区，
    于是 .vscode/、egg-info/ 这些本地产物被当成已跟踪文件，仓库莫名变红；
    或者反过来，真正的敏感文件因为不在遍历结果里而被放过。两种都不可接受。
    """


def _is_local_only_dir(name: str) -> bool:
    return name in _LOCAL_ONLY_DIRS or name.endswith(".egg-info")


def _walk(root: Path) -> list[Path]:
    """非 git 目录的全量遍历（跳过本地产物目录）。"""
    out = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if any(_is_local_only_dir(part) for part in p.parent.parts):
            continue
        out.append(p)
    return out


def _iter_tracked(root: Path, include_untracked: bool = False) -> list[Path]:
    """``git ls-files`` 的输出即公开仓库内容；非 git 目录退化为全量遍历。

    ``include_untracked`` 用于发布前自查：连「未跟踪但没被忽略」的新文件一起扫，
    仍排除 .gitignore 命中的本地产物（它们在 .vscode/、egg-info 之类目录里）。

    是 git 仓库但 git 用不了（未安装、索引损坏、dubious ownership）时抛
    :class:`ScanUnavailable`，而不是悄悄遍历磁盘——见该异常类的说明。
    """
    try:
        args = ["git", "ls-files", "-z", "-c"]
        if include_untracked:
            args += ["-o", "--exclude-standard"]
        out = subprocess.run(args, cwd=str(root), capture_output=True, check=True).stdout
        rels = [p for p in out.decode("utf-8", "replace").split("\0") if p]
        return [root / r for r in rels]
    except (OSError, subprocess.CalledProcessError) as exc:
        if (root / ".git").exists():
            raise ScanUnavailable(
                f"git 不可用，无法列出已跟踪文件（{root}）：{exc}"
            ) from exc
        return _walk(root)


def internal_names(root: Path) -> list[str]:
    """内部代号名单：环境变量优先，其次仓库根 .sensitive-names（不入库）。"""
    raw = os.environ.get("METATEST_SENSITIVE_NAMES", "")
    names = [n.strip() for n in raw.split(",") if n.strip()]
    local = root / ".sensitive-names"
    if local.exists():
        try:
            names.extend(
                line.strip() for line in local.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.strip().startswith("#")
            )
        except OSError:
            pass
    return sorted(set(names))


def scan_text(path: str, text: str, names: list[str] | None = None) -> list[dict]:
    """对单份文本做规则匹配（纯函数，便于单测）。"""
    findings = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for pattern in PERSONAL_PATH_PATTERNS:
            for m in pattern.finditer(line):
                user = m.group(1).rstrip("\\/")
                if not _allowed_user(user):
                    findings.append({
                        "rule": "personal-path", "level": "FAIL", "path": path,
                        "line": lineno, "detail": f"本机路径含用户名 '{user}': {m.group(0)}",
                    })
        for label, pattern in SECRET_PATTERNS:
            m = pattern.search(line)
            if m:
                findings.append({
                    "rule": "secret", "level": "FAIL", "path": path,
                    "line": lineno, "detail": f"{label}（已截断）: {m.group(0)[:12]}…",
                })
        for name in names or []:
            if name and name in line:
                findings.append({
                    "rule": "internal-name", "level": "FAIL", "path": path,
                    "line": lineno, "detail": f"命中内部代号 '{name}'",
                })
    return findings


def _is_junk(rel: str) -> bool:
    """路径是否属于不应入库的构建/本地产物。

    包内夹具（``metatest/metatests/<case>/.metatest/*.yaml``）是例外：它们是
    随包发布的基准数据，不是运行产物。
    """
    if PACKAGE_FIXTURE_RE.match(rel):
        return False
    return (any(part in rel for part in JUNK_PARTS)
            or rel.endswith(JUNK_SUFFIXES)
            or rel.rsplit("/", 1)[-1] in JUNK_NAMES)


def scan_blob(rel: str, data: bytes, names: list[str] | None = None) -> list[dict]:
    """对一份文件内容做全部规则检查（纯函数，不依赖磁盘）。

    ``rel`` 用 POSIX 分隔符，路径类规则（产物、放行名单）都基于它判断。
    """
    findings = []
    if _is_junk(rel):
        findings.append({
            "rule": "tracked-junk", "level": "FAIL", "path": rel, "line": 0,
            "detail": "构建/本地产物不应入库（检查 .gitignore 与 git rm --cached）",
        })
    if len(data) > BIG_FILE_BYTES:
        findings.append({
            "rule": "big-file", "level": "WARN", "path": rel, "line": 0,
            "detail": f"{len(data) / 1024 / 1024:.1f} MiB，考虑移到 release 资产",
        })
    if rel in TEXT_SCAN_ALLOWLIST:
        return findings
    if b"\0" in data[:2048]:  # 二进制不做文本规则（压缩数据里偶发命中无意义）
        return findings
    findings.extend(scan_text(rel, data.decode("utf-8", "replace"), names))
    return findings


def scan_path(path: Path, root: Path, names: list[str] | None = None) -> list[dict]:
    rel = path.relative_to(root).as_posix()
    try:
        data = path.read_bytes()
    except OSError:
        return []
    return scan_blob(rel, data, names)


def scan(root: Path, include_untracked: bool = False) -> dict:
    files = _iter_tracked(root, include_untracked)
    names = internal_names(root)
    findings: list[dict] = []
    for p in files:
        if not p.exists():  # 工作副本已删除但索引未更新的情况
            continue
        findings.extend(scan_path(p, root, names))
    fails = [f for f in findings if f["level"] == "FAIL"]
    warns = [f for f in findings if f["level"] == "WARN"]
    return {
        "ok": not fails,
        "scanned": len(files),
        "files": files,
        "names": names,
        "fails": fails,
        "warns": warns,
        "findings": findings,
    }


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=str(root), capture_output=True, check=True,
    ).stdout


def _staged_blobs(root: Path) -> list[tuple[str, bytes]]:
    """取暂存区里即将提交的文件内容（blob），而非磁盘上的工作副本。

    只看新增/复制/修改/重命名（ACMR）；删除项无需扫描。submodule（160000）跳过。
    """
    changed = _git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    wanted = {p for p in changed.decode("utf-8", "replace").split("\0") if p}
    if not wanted:
        return []
    out = []
    for entry in _git(root, "ls-files", "-s", "-z").split(b"\0"):
        if not entry:
            continue
        meta, _, raw_path = entry.partition(b"\t")
        parts = meta.split()
        if len(parts) < 3:
            continue
        mode, oid, stage = parts[0], parts[1], parts[2]
        rel = raw_path.decode("utf-8", "replace")
        if rel not in wanted or stage != b"0" or mode == b"160000":
            continue
        out.append((rel, _git(root, "cat-file", "blob", oid.decode())))
    return out


def scan_staged(root: Path) -> dict:
    """只扫暂存区内容——pre-commit 钩子的入口。"""
    names = internal_names(root)
    blobs = _staged_blobs(root)
    findings: list[dict] = []
    for rel, data in blobs:
        findings.extend(scan_blob(rel, data, names))
    fails = [f for f in findings if f["level"] == "FAIL"]
    warns = [f for f in findings if f["level"] == "WARN"]
    return {
        "ok": not fails,
        "scanned": len(blobs),
        "files": [rel for rel, _ in blobs],
        "names": names,
        "fails": fails,
        "warns": warns,
        "findings": findings,
    }


def _ensure_utf8_stdio() -> None:
    """Windows/CI 管道默认 cp1252/cp936，中文报告会 UnicodeEncodeError 崩掉。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def main(argv=None) -> int:
    _ensure_utf8_stdio()
    ap = argparse.ArgumentParser(description="公开仓库敏感信息扫描")
    ap.add_argument("--root", default=".", help="仓库根（默认当前目录）")
    ap.add_argument("--all", action="store_true", help="连未跟踪文件一起扫（自查用）")
    ap.add_argument("--staged", action="store_true",
                    help="只扫暂存区内容（pre-commit 钩子用，读 index 而非工作区）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--limit", type=int, default=50, help="最多打印多少条")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    try:
        report = scan_staged(root) if args.staged else scan(root, include_untracked=args.all)
    except ScanUnavailable as e:
        print(f"[scan] 未能判定：{e}", file=sys.stderr)
        print("[scan] 门禁没有生效——这不是「通过」。请确认 git 已安装、仓库可读。",
              file=sys.stderr)
        return 2
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"[scan] 读取 git 索引失败：{e}", file=sys.stderr)
        return 2
    if args.json:
        payload = {k: v for k, v in report.items() if k != "files"}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    scope = "暂存区" if args.staged else ("含未跟踪" if args.all else "仅已跟踪")
    print(f"[scan] 根目录 {root}")
    print(f"[scan] 已扫描 {report['scanned']} 个文件（{scope}）"
          f" · 内部代号名单 {len(report['names'])} 项")
    for f in report["findings"][: args.limit]:
        loc = f"{f['path']}:{f['line']}" if f["line"] else f["path"]
        print(f"[{f['level']}] {f['rule']:14s} {loc}\n        {f['detail']}")
    if len(report["findings"]) > args.limit:
        print(f"... 另有 {len(report['findings']) - args.limit} 条未显示（--limit 调整）")
    if report["ok"]:
        print(f"[scan] 通过：无阻断项，{len(report['warns'])} 条提示")
        return 0
    print(f"[scan] 未通过：{len(report['fails'])} 条阻断项、{len(report['warns'])} 条提示")
    return 1


if __name__ == "__main__":
    sys.exit(main())
