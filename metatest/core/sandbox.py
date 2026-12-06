"""执行沙箱（PRD FR-05 / 非功能-隔离）：每个变异体在独立工作目录中执行。

默认排除 .git、构建产物、缓存目录等，避免污染主工作区；同时跳过被运行中进程
独占锁定的数据文件（H2/SQLite 等），单个文件复制失败也不会中断整轮评估。
"""

from __future__ import annotations

import fnmatch
import logging
import os
import shutil
import tempfile
from pathlib import Path

logger = logging.getLogger("metatest")

SANDBOX_IGNORES = (
    ".git", ".hg", ".svn", "__pycache__", ".metatest", ".pytest_cache",
    "node_modules", "build", "dist", "venv", ".venv", "out", "target",
    "*.pyc", "*.pyo", "*.exe", "*.o", "*.obj", "*.dll", "*.so", "*.a", "*.lib",
    ".idea", ".vscode", "*.egg-info", ".mypy_cache", ".ruff_cache",
    # JVM 构建缓存：含 Gradle/Kotlin 守护进程状态，复制既慢又可能被独占锁定
    ".gradle", ".kotlin",
    # 运行时数据库/锁文件：后端进程常驻时被独占（Windows WinError 33），
    # 且对跑测试无意义
    "*.mv.db", "*.trace.db", "*.lock.db", "*.h2.db",
    "*-wal", "*-shm", "*.sqlite-journal",
)

# 同一批被占用文件在并发评估中会被反复命中，只提示一次
_WARNED_SKIPS: set = set()


def _ignore_matcher(patterns):
    """按文件名匹配（与 shutil.ignore_patterns 语义一致），支持通配符。"""
    def ignored(name: str) -> bool:
        return any(fnmatch.fnmatch(name, p) for p in patterns)

    return ignored


def _link_kept(project_root: Path, dst: Path, keep) -> list:
    """keep 中的名字不参与 ignore；目录用 junction/symlink 链接而非复制。

    动机（2026-12 某 JS monorepo 项目实测）：JS 项目的 node_modules 动辄数百 MB，
    每个变异体全量拷贝不可行；但不带依赖沙箱里 vitest.config 的
    `import from "vitest/config"` 会 ERR_MODULE_NOT_FOUND。链接是零拷贝解：
    变异发生在沙箱内的源码上，依赖经链接只读引用，rmtree 清理时只删链接
    本身（已实测不穿透）。
    """
    linked = []
    for name in keep or ():
        if not isinstance(name, str) or not name or os.sep in name or "/" in name:
            continue  # 只支持顶层名字，避免链接语义歧义
        src = project_root / name
        dst_path = dst / name
        if not src.exists() or dst_path.exists():
            continue
        try:
            if src.is_dir():
                if os.name == "nt":
                    import _winapi

                    _winapi.CreateJunction(str(src), str(dst_path))
                else:
                    os.symlink(str(src), str(dst_path), target_is_directory=True)
            else:
                shutil.copy2(src, dst_path)
            linked.append(name)
        except OSError as exc:
            logger.warning("沙箱链接 %s 失败（%s），该依赖不在沙箱内可用", name, exc)
    return linked


def _copy_entry(src: Path, dst: Path) -> None:
    if src.is_symlink():
        try:
            os.symlink(os.readlink(src), dst)
            return
        except (OSError, NotImplementedError):
            pass  # 无权限创建符号链接时退回复制内容
    shutil.copy2(src, dst)


def _copy_tree(src: Path, dst: Path, ignored) -> list:
    """复制目录树；单个文件失败只记录，不中断整轮评估。

    返回被跳过的相对路径列表（正斜杠分隔）。
    """
    skipped = []
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        base = Path(dirpath)
        rel = base.relative_to(src)
        dirnames[:] = [d for d in dirnames if not ignored(d)]
        target_dir = dst / rel
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.warning("沙箱创建目录失败，跳过其内容 %s: %s", rel or ".", e)
            dirnames[:] = []
            continue
        for name in filenames:
            if ignored(name):
                continue
            try:
                _copy_entry(base / name, target_dir / name)
            except OSError as e:
                # WinError 33 / PermissionError：多为运行中进程独占文件
                skipped.append((rel / name).as_posix())
                logger.debug("沙箱跳过文件 %s: %s", name, e)
    return skipped


class Sandbox:
    """一次性工作目录副本。"""

    def __init__(self, path: Path, skipped=(), linked=()):
        self.path = path
        self.skipped = list(skipped)
        self._linked = list(linked)

    @classmethod
    def create(cls, project_root, extra_excludes=(), keep=()) -> "Sandbox":
        project_root = Path(project_root)
        if not project_root.is_dir():
            # 显式报错：否则空复制会让后续测试以「0 用例」的形式静默失败
            raise FileNotFoundError(f"项目根目录不存在或不是目录: {project_root}")
        ignored = _ignore_matcher(list(SANDBOX_IGNORES) + [str(e) for e in extra_excludes])
        dst = Path(tempfile.mkdtemp(prefix="metast_"))
        skipped = _copy_tree(project_root, dst, ignored)
        linked = _link_kept(project_root, dst, keep)
        if skipped:
            key = frozenset(skipped)
            if key not in _WARNED_SKIPS:
                _WARNED_SKIPS.add(key)
                preview = "、".join(skipped[:3]) + ("…" if len(skipped) > 3 else "")
                logger.warning(
                    "沙箱复制跳过 %d 个被占用/无权限的文件（如 %s），不影响其余评估",
                    len(skipped), preview,
                )
        return cls(dst, skipped, linked)

    @property
    def linked(self) -> list:
        return getattr(self, "_linked", [])

    def cleanup(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cleanup()
        return False
