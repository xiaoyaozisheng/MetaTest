"""验证功能的覆盖率采集（metatest verify 白盒部分，尽力而为）。

设计约束（docs/verification.md「锁定语义」）：

* test_cmd 自带 --cov / -coverage / coverage run 等覆盖率标记时，复用该轮产物，
  ``extra_execution=False``，不重复执行；
* 否则 Python/pytest 项目注入 ``--cov=... --cov-branch --cov-report=xml`` 额外执行
  **一次**（报告标注 ``extra_execution=True``，不声称零额外执行）；
* 用户已配置 ``coverage.command`` / ``coverage.xml`` / ``coverage.lcov`` 时优先使用；
* 覆盖率必须与黑盒使用同一份用例快照（固定 IDs 或同一 dataset 文件），
  ``case_snapshot`` 原样带入并在产物中标注；
* 无法采集时返回 ``{"available": False, "reason": ...}``，由门禁决定行为
  （默认跳过覆盖率门禁并告警）。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

# 检测顺序敏感：--coverage / --with-coverage 必须先于 -coverage 与 --cov（子串包含关系）
COVERAGE_MARKERS = ("--coverage", "--with-coverage", "-coverage", "--cov", "coverage run")

DEFAULT_COVERAGE_XML = "coverage.xml"
DEFAULT_LCOV = "lcov.info"


def has_coverage_flags(test_cmd: str) -> str | None:
    """test_cmd 是否自带覆盖率采集标记。命中返回首个标记，否则 None。"""
    low = (test_cmd or "").lower()
    for marker in COVERAGE_MARKERS:
        if marker in low:
            return marker
    return None


# ---------------------------------------------------------------------------
# 产物解析：cobertura XML / lcov.info
# ---------------------------------------------------------------------------


def _file_entry() -> dict:
    return {"line_rate": None, "branch_rate": None, "lines_total": 0, "lines_covered": 0}


def _empty_doc() -> dict:
    return {"available": True, "line_rate": None, "branch_rate": None, "files": {}}


def parse_cobertura(path) -> dict:
    """解析 cobertura 格式 coverage.xml → 标准覆盖率文档。

    结构：{line_rate, branch_rate, files: {rel_path: {line_rate, branch_rate,
    lines_total, lines_covered}}}。比率均为 0-1。
    """
    doc = _empty_doc()
    root = ET.parse(str(path)).getroot()

    for cls in root.iter("class"):
        filename = cls.get("filename")
        if not filename:
            continue
        rel = Path(filename).as_posix()
        entry = doc["files"].setdefault(rel, _file_entry())
        lr = _attr_float(cls.get("line-rate"))
        br = _attr_float(cls.get("branch-rate"))
        if lr is not None:
            entry["line_rate"] = lr
        if br is not None and entry["branch_rate"] is None:
            entry["branch_rate"] = br
        for line in cls.iter("line"):
            entry["lines_total"] += 1
            try:
                if int(line.get("hits", "0")) > 0:
                    entry["lines_covered"] += 1
            except ValueError:
                continue

    doc["line_rate"] = _attr_float(root.get("line-rate"))
    doc["branch_rate"] = _attr_float(root.get("branch-rate"))
    _fill_aggregates(doc)
    return doc


def parse_lcov(path) -> dict:
    """解析 lcov.info / gcov lcov 格式 → 标准覆盖率文档。"""
    doc = _empty_doc()
    rel = None
    entry = None
    lf = lh = brf = brh = 0
    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("SF:"):
            rel = _lcov_rel(line[3:])
            entry = doc["files"].setdefault(rel, _file_entry())
            lf = lh = brf = brh = 0
        elif entry is None:
            continue
        elif line.startswith("LF:"):
            lf = _int_token(line.split(":", 1)[1])
        elif line.startswith("LH:"):
            lh = _int_token(line.split(":", 1)[1])
        elif line.startswith("BRF:"):
            brf = _int_token(line.split(":", 1)[1])
        elif line.startswith("BRH:"):
            brh = _int_token(line.split(":", 1)[1])
        elif line == "end_of_record":
            if lf:
                entry["lines_total"] = lf
                entry["lines_covered"] = lh
                entry["line_rate"] = lh / lf
            if brf:
                entry["branch_rate"] = brh / brf
            rel = entry = None
    _fill_aggregates(doc)
    return doc


def _lcov_rel(sf_path: str) -> str:
    """lcov 的 SF 常是绝对路径；仅对绝对路径尽力转相对，相对路径原样保留。"""
    p = sf_path.replace("\\", "/")
    if not (p.startswith("/") or (len(p) > 2 and p[1] == ":")):
        return p
    for marker in ("/src/", "/lib/", "/app/"):
        idx = p.find(marker)
        if idx >= 0:
            return p[idx + 1:]
    return p.rsplit("/", 1)[-1]


def _attr_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int_token(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _fill_aggregates(doc: dict) -> None:
    """顶层比率缺失时按文件行数加权聚合。"""
    files = doc["files"]
    if doc["line_rate"] is None and files:
        total = sum(f["lines_total"] or 1 for f in files.values())
        covered = sum(f["lines_covered"] for f in files.values())
        doc["line_rate"] = covered / total if total else None
    if doc["branch_rate"] is None and files:
        rates = [f["branch_rate"] for f in files.values() if f["branch_rate"] is not None]
        doc["branch_rate"] = sum(rates) / len(rates) if rates else None


# ---------------------------------------------------------------------------
# 采集入口
# ---------------------------------------------------------------------------


def collect_coverage(project_root, config, adapter, progress=None, timeout: float | None = None,
                     case_env: dict | None = None, test_ids=None, case_snapshot=None) -> dict:
    """白盒覆盖率采集入口。返回标准覆盖率文档（available=False 表示 N/A 及原因）。

    优先级：既有 xml/lcov 产物 → coverage.command → Python 注入额外执行。
    """
    progress = progress or (lambda msg: None)
    timeout = timeout or config.timeout_sec
    opts = config.verification.coverage
    root = Path(project_root)

    meta = {
        "source": "none",
        "extra_execution": False,
        "case_snapshot": case_snapshot,
        "target_globs": list(config.verification.target.code or []),
    }

    # 1. 既有产物：不执行任何命令
    for kind, rel in (("xml", opts.xml), ("lcov", opts.lcov)):
        if rel:
            p = root / rel
            if not p.exists():
                return _unavailable(meta, f"覆盖率产物不存在: {rel}")
            try:
                doc = parse_cobertura(p) if kind == "xml" else parse_lcov(p)
            except (OSError, ET.ParseError, ValueError) as e:
                return _unavailable(meta, f"覆盖率产物解析失败 {rel}: {e}")
            meta["source"] = f"existing_{kind}"
            return _finalize(doc, meta)

    # adapter.coverage_xml 兜底（与质量分析共用同一约定）
    adapter_xml = (config.adapter or {}).get("coverage_xml")
    if adapter_xml:
        p = root / adapter_xml
        if p.exists():
            try:
                doc = parse_cobertura(p)
                meta["source"] = "existing_xml"
                return _finalize(doc, meta)
            except (OSError, ET.ParseError, ValueError):
                pass

    # 2. 用户自备覆盖率命令（在沙箱中执行一次）
    if opts.command:
        from metatest.core.sandbox import Sandbox
        from metatest.proc import run_command

        with Sandbox.create(root, config.sandbox.copy_exclude) as sb:
            progress(f"[coverage] 执行覆盖率命令（额外执行一次）: {opts.command}")
            proc = run_command(opts.command, cwd=sb.path, timeout=timeout,
                               env_extra={"PYTHONDONTWRITEBYTECODE": "1",
                                          **(case_env or {}), **config.env})
            doc = _parse_sandbox_artifacts(sb.path, opts, root)
            if doc is None:
                return _unavailable(
                    meta,
                    f"覆盖率命令已执行（exit={proc.exit_code}）但未找到产物 "
                    f"{DEFAULT_COVERAGE_XML} / {DEFAULT_LCOV}",
                )
            meta["source"] = "command"
            meta["extra_execution"] = True
            return _finalize(doc, meta)

    # 3. Python/pytest：注入 --cov 额外执行一次
    if config.language == "python" and "pytest" in config.test_cmd:
        if _has_pytest_cov():
            return _collect_python(root, config, adapter, progress, timeout,
                                   case_env or {}, test_ids, meta)
        return _unavailable(
            meta,
            "未安装 pytest-cov（pip install pytest-cov），无法采集覆盖率；"
            "可配置 verification.white_box.coverage.command 或 xml/lcov 产物路径",
        )

    return _unavailable(
        meta,
        f"语言 {config.language!r} 无内置覆盖率采集：请配置 "
        "verification.white_box.coverage.command 或 xml/lcov 产物路径",
    )


def _unavailable(meta: dict, reason: str) -> dict:
    doc = {"available": False, "reason": reason}
    doc.update({k: v for k, v in meta.items() if k != "case_snapshot"})
    doc["case_snapshot"] = meta.get("case_snapshot")
    return doc


def cov_paths_for(targets, source_roots) -> list:
    """--cov 参数列表：目录/glob 目标直接用；.py 文件取其父目录。

    pytest-cov 的 --cov 只接受目录或模块名，单文件路径（src/calc.py）会
    "No data to report"；文件级精度由 filter_coverage_doc 解析后过滤保证。
    """
    paths = []
    for t in targets or []:
        norm = str(t).replace("\\", "/")
        if norm.lower().endswith(".py"):
            parent = norm.rsplit("/", 1)[0] if "/" in norm else "."
            if parent not in (".", "") and parent not in paths:
                paths.append(parent)
        elif norm not in paths:
            paths.append(norm)
    return paths or list(source_roots or [])


def _match_target(rel: str, globs) -> bool:
    """target.code 与产物文件名的匹配。

    cobertura/lcov 的文件名可能是模块相对名（pytest-cov 对 sys.path 下的模块
    只报 `calc.py` 而不是 `src/calc.py`），因此除 glob 外允许路径后缀对齐。
    """
    from metatest.globutil import match as glob_match

    rel = rel.replace("\\", "/")
    for g in globs:
        g = str(g).replace("\\", "/")
        if glob_match(rel, g):
            return True
        if "*" not in g and "?" not in g:
            # 精确路径目标：rel 是目标的尾段（模块相对名）也算命中
            if rel == g or g.endswith("/" + rel) or rel.endswith("/" + g):
                return True
    return False


def filter_coverage_doc(doc: dict, globs) -> dict:
    """按 target.code 过滤文件级覆盖率并重算总体比率（行/分支）。"""
    files = doc.get("files") or {}
    kept = {k: v for k, v in files.items() if _match_target(k, globs)}
    if files and not kept:
        return doc  # 过滤后为空：目标与产物不匹配，保留原样由门禁/解读兜底
    doc["files"] = kept
    doc["line_rate"] = None
    doc["branch_rate"] = None
    _fill_aggregates(doc)
    return doc


def _finalize(doc: dict, meta: dict) -> dict:
    doc["source"] = meta["source"]
    doc["extra_execution"] = meta["extra_execution"]
    doc["case_snapshot"] = meta.get("case_snapshot")
    globs = meta.get("target_globs")
    if globs and doc.get("available"):
        doc = filter_coverage_doc(doc, globs)
    return doc


def _parse_sandbox_artifacts(sb_path: Path, opts) -> dict | None:
    for rel, parser in ((opts.xml or DEFAULT_COVERAGE_XML, parse_cobertura),
                        (opts.lcov or DEFAULT_LCOV, parse_lcov)):
        p = Path(sb_path) / rel
        if p.exists():
            try:
                return parser(p)
            except (OSError, ET.ParseError, ValueError):
                continue
    return None


def _has_pytest_cov() -> bool:
    import importlib.util

    return importlib.util.find_spec("pytest_cov") is not None


def _collect_python(root: Path, config, adapter, progress, timeout: float,
                    case_env: dict, test_ids, meta: dict) -> dict:
    """Python/pytest：克隆 test_cmd 注入 --cov，与黑盒同一用例快照执行一次。"""
    from metatest.adapters.python_adapter import resolve_python_command
    from metatest.core.sandbox import Sandbox
    from metatest.proc import run_command

    cov_paths = cov_paths_for(config.verification.target.code, config.source_roots)
    cov_args = " ".join(f"--cov={p}" for p in cov_paths)
    cmd = resolve_python_command(config.test_cmd, project_root=root)
    cmd = f"{cmd} {cov_args} --cov-branch --cov-report=xml:{DEFAULT_COVERAGE_XML}"
    if test_ids:
        quoted = " ".join(f'"{t}"' for t in test_ids)
        cmd = f"{cmd} {quoted}"
    env = {"PYTHONDONTWRITEBYTECODE": "1", **config.env, **case_env}

    with Sandbox.create(root, config.sandbox.copy_exclude) as sb:
        progress(f"[coverage] 额外覆盖率执行（同一用例快照）: {cmd}")
        proc = run_command(cmd, cwd=sb.path, timeout=timeout, env_extra=env)
        doc = _parse_sandbox_artifacts(sb.path, config.verification.coverage)
    if doc is None:
        return _unavailable(
            meta,
            f"覆盖率执行未产出 {DEFAULT_COVERAGE_XML}（exit={proc.exit_code}），"
            "请确认 pytest-cov 可用",
        )
    meta["source"] = "injected"
    meta["extra_execution"] = True
    return _finalize(doc, meta)
