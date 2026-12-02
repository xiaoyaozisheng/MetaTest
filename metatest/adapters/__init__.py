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
    """下探一层子目录，找出得分够格的子工程与无适配器的技术栈。"""
    found, unsupported = [], []
    try:
        entries = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return (), ()
    for sub in entries[:64]:
        if sub.name.startswith(".") or sub.name in _SUBPROJECT_SKIP:
            continue
        name, score = _score_candidates(sub)[0]
        # package.json / tsconfig 优先于弱布局信号：Vue 项目也有 src/，python 适配器
        # 仅凭「存在 src/」就能拿 40 分，会给出「去 frontend 建 python 配置」的错建议
        if score < DETECT_SCORE_STRONG and (sub / "package.json").exists():
            unsupported.append((sub.name, "JS/TS"))
            continue
        if score >= DETECT_SCORE_MIN:
            found.append((sub.name, name, score))
            continue
        for marker, tech in _UNSUPPORTED_MARKERS:
            if (sub / marker).exists():
                unsupported.append((sub.name, tech))
                break
    return tuple(found), tuple(unsupported)


def detect_language_detail(project_root, *, scan_subprojects: bool = True) -> LanguageDetection:
    """探测语言并返回完整证据。

    根目录无结论时才下探子工程（避免正常项目多付一倍扫描成本）。
    """
    root = Path(project_root)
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
