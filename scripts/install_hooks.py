"""启用仓库自带的 git 钩子（``.githooks/``）。

只需跑一次；之后每次 ``git commit`` 都会先扫暂存区内容，拦住本机路径、密钥、
内部代号与误跟踪的构建产物。换机器或重新克隆后要再跑一次。

    python scripts/install_hooks.py            # 启用
    python scripts/install_hooks.py --uninstall # 恢复默认（.git/hooks）

Windows 下同样适用：Git for Windows 用自带 sh 执行钩子，不依赖 WSL。
"""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
from pathlib import Path


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True)


def repo_root() -> Path | None:
    proc = git("rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


def make_executable(path: Path) -> None:
    """补可执行位；Windows 上无实际作用，但不报错。"""
    try:
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass


def _ensure_utf8_stdio() -> None:
    """Windows 控制台默认 cp936/cp1252，中文提示会 UnicodeEncodeError 崩掉。"""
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
    ap = argparse.ArgumentParser(description="启用 MetaTest pre-commit 钩子")
    ap.add_argument("--uninstall", action="store_true", help="取消 core.hooksPath 设置")
    args = ap.parse_args(argv)

    root = repo_root()
    if root is None:
        print("请在 git 仓库内运行（当前目录不是仓库）", file=sys.stderr)
        return 1

    if args.uninstall:
        proc = git("config", "--unset", "core.hooksPath")
        if proc.returncode == 0:
            print("已取消 core.hooksPath，git 恢复使用 .git/hooks")
        else:
            print("core.hooksPath 未设置，无需取消")
        return 0

    hooks_dir = root / ".githooks"
    pre_commit = hooks_dir / "pre-commit"
    if not pre_commit.is_file():
        print(f"未找到 {pre_commit}，仓库不完整？", file=sys.stderr)
        return 1

    for hook in sorted(hooks_dir.iterdir()):
        if hook.is_file() and not hook.name.endswith((".md", ".txt")):
            make_executable(hook)

    proc = git("config", "core.hooksPath", ".githooks")
    if proc.returncode != 0:
        print(f"设置 core.hooksPath 失败：{proc.stderr.strip()}", file=sys.stderr)
        return 1

    print(f"已启用：core.hooksPath = .githooks（{os.path.relpath(pre_commit)}）")
    print("每次 git commit 前会扫描暂存区；跳过用 git commit --no-verify")
    return 0


if __name__ == "__main__":
    sys.exit(main())
