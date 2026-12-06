"""适配器注册表（PRD FR-02）：内置 + 插件扩展。

语言探测评分（`metatest init` 用；确定性规则，无 AI 参与）：

* 每个适配器 `detect()` 返回 0-100 的证据分，只有最高分参与决策；
* 低于 `DETECT_SCORE_MIN` 视为「没有证据」——不猜。典型反例：仓库根目录散落
  几个历史验证脚本（`round5_test.py` 之类）只能拿到 20 分，不足以判定整个仓库
  是 Python 项目；
* 达到 `DETECT_SCORE_STRONG` 直接采纳；否则要求领先第二名 `DETECT_MARGIN` 分，
  避免「两票接近」时武断选一个；
* 根目录拿不出结论时下探一层子目录，识别 monorepo 子工程（`backend/`、
  `frontend/`），由调用方提示「去子工程目录执行 init」，而不是在仓库根目录
  编一份指向不存在目录的配置。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from metatest.adapters.base import BaseAdapter
from metatest.adapters.c_adapter import CAdapter
from metatest.adapters.command_adapter import CommandAdapter
from metatest.adapters.java_adapter import JavaAdapter
from metatest.adapters.python_adapter import PythonAdapter
from metatest.errors import AdapterError

ADAPTER_REGISTRY: dict = {
    "python": PythonAdapter,
    "c": CAdapter,
    "java": JavaAdapter,
    "command": CommandAdapter,
}

#: 低于该分数的命中不算证据（单个根级 `*.py` 仅 20 分）
DETECT_SCORE_MIN = 40
#: 达到该分数直接采纳，不再看第二名
DETECT_SCORE_STRONG = 60
#: 未达 STRONG 时，第一名必须领先第二名这么多分才判定有效
DETECT_MARGIN = 20

#: 下探子工程时跳过的目录（构建产物 / 依赖缓存，不是子工程）
_SUBPROJECT_SKIP = {
    "node_modules", "venv", ".venv", "env", "dist", "build", "out",
    "target", "bin", "obj", "__pycache__", "coverage", "vendor",
    "third_party", "release", "archive", "docs", "scripts", "examples",
}

#: 无对应变异适配器、但值得提示的技术栈标记
_UNSUPPORTED_MARKERS = (
    ("package.json", "JS/TS"),
    ("tsconfig.json", "JS/TS"),
    ("go.mod", "Go"),
    ("Cargo.toml", "Rust"),
)

#: 根目录级 JS/TS 标记：存在时压过「存在 src/ 或 tests/」这类语言无关的弱布局信号
_JS_TS_ROOT_MARKERS = ("package.json", "tsconfig.json", "jsconfig.json", "deno.json")
#: 其它语言的强标记——存在时根目录不算纯 JS/TS（真多语言仓库交还打分逻辑）
_OTHER_LANG_ROOT_MARKERS = (
    "pyproject.toml", "setup.py", "pom.xml", "build.gradle",
    "build.gradle.kts", "CMakeLists.txt",
)


def _root_is_js_ts(root: Path) -> bool:
    """根目录是否应按 JS/TS 仓库对待（2026-12 某 JS monorepo 项目实测驱动）。

    某 JS monorepo 项目（npm workspaces + 根级 tests/）在旧逻辑下：python 靠「存在 tests/」
    拿 40 分、c 靠 node_modules 深处的 .c 文件拿 30 分，10 分之差触发"歧义"拒绝，
    且提示语让 JS 项目去 --language java。根目录有 package.json 时，
    src/tests 布局信号不应再代表 Python/C。
    """
    if not any((root / m).exists() for m in _JS_TS_ROOT_MARKERS):
        return False
    if any((root / m).exists() for m in _OTHER_LANG_ROOT_MARKERS):
        return False
    return not list(root.glob("*.py"))


def _workspace_dirs(root: Path) -> list:
    """npm/pnpm workspaces 声明的子包目录（含 package.json 的两层结构）。

    npm workspaces 的真实形态是 packages/db、apps/web——通用扫描只下一层
    会全部漏掉，从 package.json 的 workspaces 字段精确解析。
    """
    import json

    globs = []
    pkg = root / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8-sig"))
            ws = data.get("workspaces") or []
            globs.extend(ws if isinstance(ws, list) else [])
        except (OSError, ValueError):
            pass
    pnpm = root / "pnpm-workspace.yaml"
    if pnpm.exists():
        try:
            import yaml

            data = yaml.safe_load(pnpm.read_text(encoding="utf-8")) or {}
            pkgs = data.get("packages") or []
            globs.extend(pkgs if isinstance(pkgs, list) else [])
        except Exception:
            pass
    dirs = []
    for g in globs:
        if not isinstance(g, str):
            continue
        try:
            for p in sorted(root.glob(g)):
                if p.is_dir() and (p / "package.json").exists():
                    dirs.append(p)
        except OSError:
            continue
    return dirs


@dataclass(frozen=True)
class LanguageDetection:
    """一次语言探测的完整证据（供 CLI 解释「为什么这么判」）。"""

    language: str
    score: int
    #: high（>= STRONG）/ medium（过阈值且领先）/ low（过阈值但歧义）/ none（无证据）
    confidence: str = "none"
    #: ((adapter, score), ...) 按分数降序
    candidates: tuple = field(default_factory=tuple)
    #: ((dir_name, language, score), ...) 下探到的子工程
    subprojects: tuple = field(default_factory=tuple)
    #: ((dir_name, tech), ...) 有该技术栈标记但没有可用适配器的子目录
    unsupported: tuple = field(default_factory=tuple)

    @property
    def conclusive(self) -> bool:
        """是否足以自动生成配置（none / low 不算）。"""
        return self.confidence in ("high", "medium")

    def evidence_text(self) -> str:
        """`python:20、java:0` 形式，便于用户核对。"""
        items = [f"{name}:{score}" for name, score in self.candidates if score > 0]
        return "、".join(items) or "无"


def register_adapter(name: str, cls) -> None:
    """注册第三方适配器（供插件调用，PRD FR-10）。"""
    if not (isinstance(cls, type) and issubclass(cls, BaseAdapter)):
        raise AdapterError(f"适配器 {name!r} 注册失败：必须是 BaseAdapter 子类")
    ADAPTER_REGISTRY[name] = cls


def get_adapter_class(name: str):
    cls = ADAPTER_REGISTRY.get(name)
    if cls is None:
        known = ", ".join(sorted(ADAPTER_REGISTRY))
        raise AdapterError(f"未知适配器/语言: {name!r}（可用: {known}）")
    return cls


def create_adapter(config, project_root) -> BaseAdapter:
    cls = get_adapter_class(config.language)
    return cls(Path(project_root), config)


def _score_candidates(root: Path) -> list:
    """对所有内置适配器打分并按分数降序返回（command 不参与探测）。"""
    ranked = []
    for name, cls in ADAPTER_REGISTRY.items():
        if name == "command":
            # CommandAdapter.detect 只在配置已声明 language 时命中，探测阶段恒为 0
            continue
        try:
            score = int(cls.detect(root) or 0)
        except Exception:  # 适配器探测失败不应影响整体判定
            score = 0
        ranked.append((name, max(0, min(100, score))))
    ranked.sort(key=lambda kv: (-kv[1], kv[0]))
    return ranked


def _scan_subprojects(root: Path):
    """下探找子工程与无适配器的技术栈。

    三路来源（某 JS monorepo 项目 实测驱动，npm workspaces 是两层结构，通用一层扫描全漏）：
    1. package.json 的 workspaces 字段 / pnpm-workspace.yaml —— 精确；
    2. 通用一层扫描（目录自带强标记）；
    3. 顶层目录无标记但其直接子目录有 package.json —— 二层 peek。
    """
    found, unsupported = [], []
    seen: set = set()

    def classify(p: Path):
        """返回 (rel_name, kind)：kind ∈ found/unsupported/None。"""
        rel = p.relative_to(root).as_posix()
        if rel in seen:
            return None
        seen.add(rel)
        name, score = _score_candidates(p)[0]
        # package.json / tsconfig 优先于弱布局信号：Vue 项目也有 src/，python 适配器
        # 仅凭「存在 src/」就能拿 40 分，会给出「去 frontend 建 python 配置」的错建议
        if score < DETECT_SCORE_STRONG and (p / "package.json").exists():
            unsupported.append((rel, "JS/TS"))
            return "unsupported"
        if score >= DETECT_SCORE_MIN:
            found.append((rel, name, score))
            return "found"
        for marker, tech in _UNSUPPORTED_MARKERS:
            if (p / marker).exists():
                unsupported.append((rel, tech))
                return "unsupported"
        return None

    for p in _workspace_dirs(root):
        classify(p)

    try:
        entries = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        entries = []
    for sub in entries[:64]:
        if sub.name.startswith(".") or sub.name in _SUBPROJECT_SKIP:
            continue
        kind = classify(sub)
        if kind is not None:
            continue
        # 二层 peek：apps/web、packages/db 这类没有顶层 package.json 的工作区目录
        if _workspace_dirs(sub) or _js_ts_children(sub):
            for child in _workspace_dirs(sub) or _js_ts_children(sub):
                classify(child)
    return tuple(found), tuple(unsupported)


def _js_ts_children(parent: Path) -> list:
    """parent 的直接子目录中有 package.json 的（二层 peek 用）。"""
    try:
        return [p for p in sorted(parent.iterdir())
                if p.is_dir() and p.name not in _SUBPROJECT_SKIP
                and not p.name.startswith(".") and (p / "package.json").exists()]
    except OSError:
        return []


def detect_language_detail(project_root, *, scan_subprojects: bool = True) -> LanguageDetection:
    """探测语言并返回完整证据。

    根目录无结论、或结论为 JS/TS（无原生适配器、需列出接入路径）时下探子工程。
    """
    root = Path(project_root)
    if _root_is_js_ts(root):
        detection = LanguageDetection(
            language="js_ts", score=100, confidence="high",
            candidates=(("js_ts", 100),),
        )
        if scan_subprojects:
            subprojects, unsupported = _scan_subprojects(root)
            detection = LanguageDetection(
                language="js_ts", score=100, confidence="high",
                candidates=(("js_ts", 100),),
                subprojects=subprojects, unsupported=unsupported,
            )
        return detection

    ranked = _score_candidates(root)
    best_name, best_score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0

    subprojects, unsupported = (), ()
    if best_score < DETECT_SCORE_MIN:
        language, confidence = "command", "none"
    elif best_score >= DETECT_SCORE_STRONG:
        language, confidence = best_name, "high"
    elif best_score - runner_up >= DETECT_MARGIN:
        language, confidence = best_name, "medium"
    else:
        language, confidence = best_name, "low"

    if scan_subprojects and confidence in ("none", "low"):
        subprojects, unsupported = _scan_subprojects(root)

    return LanguageDetection(
        language=language,
        score=best_score,
        confidence=confidence,
        candidates=tuple(ranked),
        subprojects=subprojects,
        unsupported=unsupported,
    )


def detect_language(project_root) -> str:
    """自动探测项目语言（保留字符串接口；详细证据见 detect_language_detail）。"""
    return detect_language_detail(project_root, scan_subprojects=False).language
