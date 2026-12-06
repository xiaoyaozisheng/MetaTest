"""MetaTest CLI（PRD FR-09：CLI 退出码 0/1/2/3）。"""

from __future__ import annotations

import argparse
import atexit
import json
import logging
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

from metatest import __version__
from metatest.adapters import (
    ADAPTER_REGISTRY,
    DETECT_SCORE_MIN,
    create_adapter,
    detect_language_detail,
)
from metatest.config import (
    CONFIG_FILE_NAME,
    OPERATORS,
    commands_allowed,
    load_config,
    normalize_operators,
)
from metatest.errors import ConfigError, MetaTestError
from metatest.exitcodes import EXIT_GATE, EXIT_OK, EXIT_PLATFORM, EXIT_SELFTEST
from metatest.report import write_reports
from metatest.models import quality_from_dict
from metatest.report.json_report import analysis_from_dict

log = logging.getLogger("metatest")


# ---------------------------------------------------------------------------
# 输出工具
# ---------------------------------------------------------------------------


class Output:
    """CLI 输出：终端打印 + 可选 sink（Web 控制台用它收集实时日志）。"""

    def __init__(self, quiet: bool = False, sink=None):
        self.quiet = quiet
        self.sink = sink

    def __call__(self, msg: str) -> None:
        if not self.quiet:
            print(msg, flush=True)
        if self.sink:
            self.sink(msg)

    def important(self, msg: str) -> None:
        print(msg, flush=True)
        if self.sink:
            self.sink(msg)


# ---------------------------------------------------------------------------
# 质量门禁（PRD FR-09 退出码语义）
# ---------------------------------------------------------------------------


def evaluate_gate(cfg, analysis: AnalysisResult, quality) -> tuple:
    """返回 (gate_info, failures)；failures 非空 → 退出码 1。"""
    failures = []
    threshold = cfg.quality_gate.min_mutation_score
    score = analysis.score_percent()
    if threshold is not None:
        if score is None:
            failures.append(f"变异得分无法计算（无可计分变异体），门禁阈值 {threshold}%")
        elif score < threshold:
            failures.append(f"变异得分 {score}% 低于门禁阈值 {threshold}%")
    if cfg.quality_gate.fail_on_survived and analysis.survived > 0:
        failures.append(f"存在 {analysis.survived} 个漏测变异（fail_on_survived）")
    if quality is not None:
        if cfg.quality_gate.max_flaky is not None and len(quality.flaky_tests) > cfg.quality_gate.max_flaky:
            failures.append(f"flaky 测试 {len(quality.flaky_tests)} 个，超过上限 {cfg.quality_gate.max_flaky}")
        if cfg.quality_gate.max_weak_assertions is not None and \
                len(quality.weak_assertions) > cfg.quality_gate.max_weak_assertions:
            failures.append(
                f"弱断言测试 {len(quality.weak_assertions)} 个，超过上限 {cfg.quality_gate.max_weak_assertions}"
            )
    gate_info = {
        "threshold": threshold,
        "score": score,
        "passed": not failures,
        "failures": failures,
    }
    return gate_info, failures


# ---------------------------------------------------------------------------
# metatest run
# ---------------------------------------------------------------------------


def _pid_alive(pid) -> bool:
    """跨平台检查进程是否存活。注意 Windows 上 os.kill(pid, 0) 会 TerminateProcess，不可用。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    import errno

    try:
        os.kill(pid, 0)
    except OSError as e:
        return e.errno == errno.EPERM
    return True


class _RunLock:
    """并发保护：同一项目同时只允许一个 metatest run。

    背景（2026-12 某 Java+Vue 全栈项目实测）：287 体评估跑到一半，若再从控制台或
    第二个终端发起 run，会重复执行全部变异体并互相覆盖报告/缓存。锁文件带 pid，
    进程死亡自动识别为残留；atexit 保证正常退出即清理。
    """

    def __init__(self, root: Path):
        self.path = root / ".metatest" / "run.lock"

    def acquire(self, out: Output, force: bool = False) -> bool:
        if self.path.exists():
            info = {}
            try:
                info = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            pid = info.get("pid")
            if _pid_alive(pid) and not force:
                out.important(
                    f"安全保护：该项目已有一个 metatest run 在运行（pid {pid}，"
                    f"自 {info.get('started_at', '?')} 起）。并发运行会重复执行全部变异体并互相覆盖报告。")
                out.important("  确认没有实例在跑（如上次被强杀留下残留锁）可覆盖：metatest run --force")
                return False
            if not _pid_alive(pid):
                out(f"[run] 清理残留锁（pid {pid} 已不存在）")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({
                "pid": os.getpid(),
                "started_at": datetime.now().isoformat(timespec="seconds"),
            }, ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            out(f"[run] 无法写运行锁 {self.path}: {e}（继续执行）")
        return True

    def release(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def cmd_run(args, out: Output) -> int:
    if not _apply_dir_arg(args, out, "run"):
        return EXIT_PLATFORM
    cfg = load_config(args.config, project_root=args.project_root)
    root = cfg.resolve_root()
    lock = _RunLock(root)
    if not lock.acquire(out, force=getattr(args, "force", False)):
        return EXIT_PLATFORM
    atexit.register(lock.release)
    if args.parallel:
        cfg.parallelism = args.parallel
    if args.timeout:
        cfg.timeout_sec = args.timeout
    if args.test_selection:
        cfg.mutation.test_selection = True
    if args.strategy:
        cfg.mutation.strategy = args.strategy
    if not commands_allowed(cfg, args.allow_commands):
        out.important(
            "安全保护：metatest.yaml 中的命令默认不执行（信任不来自仓库内容，攻击者无法随仓库提交）。\n"
            f"  确认 {cfg.config_path} 中的 build_cmd/test_cmd 可信后：\n"
            "    metatest allow                     # 登记信任（配置被改动后需重新确认）\n"
            "    metatest run --allow-commands      # 或本次一次性放行\n"
            "    METATEST_ALLOW_COMMANDS=1          # 或 CI 中显式允许\n"
            "  详见 docs/configuration.md 安全章节。"
        )
        return EXIT_PLATFORM

    from metatest.plugins import load_plugins

    load_plugins(cfg, extra_dirs=args.plugin_dir or [])

    adapter = create_adapter(cfg, root)
    adapter.prepare()

    # 算子选择（CLI 覆盖配置）
    operators = normalize_operators(args.operators.split(",")) if args.operators else cfg.effective_operators()
    if args.exclude_operators:
        excluded = set(normalize_operators(args.exclude_operators))
        operators = [o for o in operators if o not in excluded]
    out(f"[init] 项目 {cfg.name}（{cfg.language}）· 算子 {len(operators)} 个 · 并行 {cfg.parallelism}")

    specs = adapter.generate_mutants(operators)
    mutants = [s.to_mutant() for s in specs]
    out(f"[init] 生成变异体 {len(mutants)} 个")
    if adapter.mutator_info:
        chain_txt = " -> ".join(n for n, _d, _s in adapter.mutator_info.get("chain", []))
        out(f"[init] 变异策略: {adapter.mutator_info.get('strategy')}（链: {chain_txt}）")

    # 增量模式
    targets, source = None, ""
    if args.incremental or cfg.mutation.incremental:
        from metatest.core.incremental import changed_targets

        targets = changed_targets(root, args.diff_ref,
                                  args.changed_files.split(",") if args.changed_files else None)
        source = f"git diff {args.diff_ref}" if args.diff_ref else ("changed-files" if args.changed_files else "git diff HEAD")
        out(f"[incremental] 改动文件 {len(targets)} 个")

    from metatest.core.engine import MutationEngine

    engine = MutationEngine(cfg, root, adapter, progress=out)
    try:
        analysis = engine.run(
            mutants,
            incremental_targets=targets,
            incremental_source=source,
            no_cache=args.no_cache,
            equivalents_file=args.equivalents,
        )
    except MetaTestError as e:
        out.important(f"[error] {e}")
        return EXIT_PLATFORM

    # 基线失败 → 平台无法评估（退出码 2）
    from metatest.models import RunOutcome

    if analysis.baseline is None or analysis.baseline.outcome in (
        RunOutcome.FAIL, RunOutcome.ERROR, RunOutcome.TIMEOUT, RunOutcome.ALL_SKIPPED
    ):
        out.important("[error] 基线测试未通过，变异评估中止（先修复测试/环境）。")
        return EXIT_PLATFORM

    # 测试质量分析（PRD FR-07）
    quality = None
    if not args.no_quality:
        from metatest.core.quality import build_quality_report

        quality = build_quality_report(
            cfg, root, adapter=adapter, analysis=analysis,
            run_flaky=(cfg.flaky.enabled or args.flaky),
            progress=out,
        )

    # 质量门禁
    gate_info, failures = evaluate_gate(cfg, analysis, quality)

    # 报告（PRD FR-09）
    output_dir = Path(args.output_dir) if args.output_dir else root / cfg.report.output_dir
    formats = tuple(args.formats.split(",")) if args.formats else cfg.report.formats
    paths = write_reports(analysis, output_dir, config=cfg, quality=quality,
                          project_root=root, gate=gate_info, formats=formats)

    # 摘要
    score = analysis.score_percent()
    out.important("=" * 62)
    out.important(
        f"变异体 {len(analysis.mutants)} | killed {analysis.killed} | survived {analysis.survived} "
        f"| timeout {analysis.timeout} | equivalent {analysis.equivalent} | error {analysis.error}"
    )
    if score is None:
        out.important("变异得分: N/A（无可计分变异体）")
    else:
        verdict = "达标" if gate_info["passed"] else "未达标"
        out.important(f"变异得分: {score:.1f}%" + (f"（门禁阈值 {gate_info['threshold']:.0f}% → {verdict}）" if gate_info["threshold"] is not None else ""))
    engine_scores = analysis.engine_scores()
    if len(engine_scores) > 1:
        for eng, g in engine_scores.items():
            tag = "AST/AST级" if eng in ("ast", "tree_sitter") else "词法级回退（可信度注意）"
            s_txt = f"{g['score']:.1f}%" if g["score"] is not None else "N/A"
            out.important(f"  引擎 [{eng}·{tag}]: {g['total']} 个，得分 {s_txt}")
    if analysis.incremental:
        inc = analysis.incremental
        out.important(f"增量模式: {inc.get('kept', 0)}/{inc.get('total', 0)} 个变异体与改动相关")
    if analysis.test_selection:
        ts = analysis.test_selection
        out.important(f"测试关联筛选: {ts['tests']} 个测试建图（{ts['build_sec']}s），零覆盖变异体免执行")
    if failures:
        for f in failures:
            out.important(f"  ✗ {f}")
    for p in sorted(paths.values()):
        out.important(f"报告: {p}")
    out.important("=" * 62)
    return EXIT_GATE if failures else EXIT_OK


# ---------------------------------------------------------------------------
# metatest verify（黑盒 / 白盒验证）
# ---------------------------------------------------------------------------


def _apply_verify_overrides(cfg, args, out: Output) -> None:
    """CLI 选项覆盖配置（锁定语义：--mode/--runs/--no-mutation 等优先）。"""
    v = cfg.verification
    if args.mode:
        v.mode = args.mode
    if args.runs:
        v.runs = max(1, args.runs)
    if args.no_mutation:
        v.mutation.enabled = False
    if args.reuse_sandbox:
        v.sandbox_per_run = False
    if args.min_line is not None:
        v.coverage.min_line = args.min_line
    if args.min_branch is not None:
        v.coverage.min_branch = args.min_branch
    if args.require_coverage:
        v.coverage.require_coverage = True
    if args.target:
        v.target.code = [t.strip() for t in args.target.split(",") if t.strip()]
    if args.runtime:
        v.target.runtime = args.runtime
    if args.cases:
        _apply_cases_override(cfg, args.cases, out)


def _apply_cases_override(cfg, cases: str, out: Output) -> None:
    """--cases 智能映射：目录→dir；.yaml/.yml/.json→dataset；其余文件→list。

    需要更细的控制（如同时多个目录）时请用 metatest.yaml 的 verification.cases。
    """
    from metatest.config import VERIFY_CASE_SOURCES

    v = cfg.verification
    p = Path(cases)
    root = cfg.resolve_root()
    probe = p if p.is_absolute() else root / p
    if not p.suffix:
        source = "dir"
    elif p.suffix.lower() in (".yaml", ".yml", ".json"):
        source = "dataset"
    else:
        source = "list"
    if source not in VERIFY_CASE_SOURCES:  # pragma: no cover
        return
    v.cases.source = source
    if source in ("dir", "file"):
        v.cases.paths = [cases]
    elif source == "list":
        v.cases.ids_file = cases
    else:
        v.cases.dataset = cases
    out(f"[verify] 用例来源覆盖: --cases {cases} → source={source}")


def cmd_verify(args, out: Output) -> int:
    from metatest.core.verification import exit_code_for, run_verification
    from metatest.report.verify_report import terminal_summary, write_verify_reports

    # 位置目录参数：metatest verify backend ≙ --config backend/metatest.yaml --project-root backend
    if not _apply_dir_arg(args, out, "verify"):
        return EXIT_PLATFORM
    cfg = load_config(args.config, project_root=args.project_root)
    root = cfg.resolve_root()
    lock = _RunLock(root)
    if not lock.acquire(out, force=getattr(args, "force", False)):
        return EXIT_PLATFORM
    atexit.register(lock.release)
    _apply_verify_overrides(cfg, args, out)
    if not commands_allowed(cfg, args.allow_commands):
        out.important(
            "安全保护：metatest.yaml 中的命令默认不执行（信任不来自仓库内容）。\n"
            f"  确认 {cfg.config_path} 中的 build_cmd/test_cmd 可信后：\n"
            "    metatest allow                      # 登记信任\n"
            "    metatest verify --allow-commands    # 或本次一次性放行\n"
            "    METATEST_ALLOW_COMMANDS=1           # 或 CI 中显式允许"
        )
        return EXIT_PLATFORM

    from metatest.plugins import load_plugins

    load_plugins(cfg, extra_dirs=args.plugin_dir or [])

    adapter = create_adapter(cfg, root)
    adapter.prepare()

    out(f"[init] 项目 {cfg.name}（{cfg.language}）· verify 模式 {cfg.verification.mode}")
    try:
        result = run_verification(root, cfg, adapter, out=out,
                                  mode=cfg.verification.mode, runs=cfg.verification.runs,
                                  no_mutation=args.no_mutation)
    except MetaTestError as e:
        out.important(f"[error] {e}")
        return EXIT_PLATFORM

    # 报告（独立 schema metatest/verify@1，不影响 metatest run 的 results.json）
    output_dir = Path(args.output_dir) if args.output_dir else root / ".metatest" / "verify"
    formats = tuple(args.formats.split(",")) if args.formats else ("json", "html")

    # 基线对比（--baseline）：锁定口径为先读后写——auto 读的 verify.json
    # 必须是上一次的结果，因此在本次 write_verify_reports 之前加载。
    # 基线缺失/格式不符 → WARN 跳过，退出码不变（即使带 --fail-on-regression）。
    if getattr(args, "baseline", None):
        from metatest.core.baseline_diff import compare, load_baseline, regression_failures
        from metatest.report.verify_report import verification_to_dict

        bpath = output_dir / "verify.json" if args.baseline == "auto" else Path(args.baseline)
        base_doc, warn = load_baseline(bpath)
        if base_doc is None:
            out(f"[baseline] WARN: {warn} —— 跳过对比，退出码不变")
        else:
            cur_doc = verification_to_dict(result)
            comp = compare(base_doc, cur_doc, baseline_path=str(bpath))
            result.baseline_comparison = comp
            out(f"[baseline] 已对比基线: {bpath}"
                f"（{comp['baseline'].get('generated_at', '?')} · mode {comp['baseline'].get('mode', '?')}）")
            if args.fail_on_regression:
                fails = regression_failures(comp, args.regression_threshold)
                if fails:
                    result.gate["passed"] = False
                    result.gate.setdefault("failures", []).extend(fails)

    paths = write_verify_reports(result, output_dir, formats=formats)

    for line in terminal_summary(result):
        out.important(line)
    for p in sorted(paths.values()):
        out.important(f"报告: {p}")
    return exit_code_for(result)


# ---------------------------------------------------------------------------
# metatest doctor
# ---------------------------------------------------------------------------


def cmd_doctor(args, out: Output) -> int:
    from metatest.core.doctor import clear_cache, run_doctor, summarize

    if not _apply_dir_arg(args, out, "doctor"):
        return EXIT_PLATFORM
    checks, cfg = run_doctor(
        args.config, project_root=args.project_root,
        probe_run=args.probe_run, allow_commands=args.allow_commands,
    )

    if args.clear_cache and cfg is not None:
        out.important(clear_cache(cfg, cfg.resolve_root()))
        # 清缓存后重跑缓存健康度检查，让输出反映清理后的状态
        from metatest.core.doctor import _cache_check

        checks = [c for c in checks if c.id != "cache.health"]
        checks.append(_cache_check(cfg, cfg.resolve_root()))

    for c in checks:
        out(f"[{c.level:4s}] {c.title}: {c.detail}".rstrip())
        if c.fix:
            out(f"        修复: {c.fix}")
    n_fail, n_warn = summarize(checks)
    out.important(f"诊断完成：{len(checks)} 项检查 · FAIL {n_fail} · WARN {n_warn}")

    if args.json:
        payload = {
            "schema": "metatest/doctor@1",
            "checks": [c.as_dict() for c in checks],
            "fail": n_fail,
            "warn": n_warn,
        }
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        out(f"诊断 JSON: {args.json}")

    if args.strict and n_fail > 0:
        return EXIT_PLATFORM  # --strict：环境 FAIL → 退出码 2（环境问题≠质量结论，与"环境缺失"语义一致）；WARN 不失败
    return EXIT_OK


# ---------------------------------------------------------------------------
# metatest selftest
# ---------------------------------------------------------------------------


def cmd_selftest(args, out: Output) -> int:
    from metatest.selftest.runner import discover_cases, run_selftest

    cases = discover_cases(args.baseline_dir)
    if args.list:
        out(f"自检基准项目（{len(cases)} 个）：")
        for c in cases:
            out(f"  {c.case_id:28s} [{c.kind}] {c.description}")
        return EXIT_OK
    if not cases:
        out.important(f"未找到基准项目目录: {args.baseline_dir or '(内置)'}")
        return EXIT_PLATFORM
    case_filter = set(args.case) if args.case else None
    results = run_selftest(cases, progress=out, case_filter=case_filter)

    passed = sum(1 for r in results if r.passed and not r.skipped)
    skipped = sum(1 for r in results if r.skipped)
    failed = sum(1 for r in results if not r.passed and not r.skipped)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(
            json.dumps({
                "summary": {"passed": passed, "failed": failed, "skipped": skipped},
                "results": [r.as_dict() for r in results],
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        out(f"自检 JSON: {args.json}")

    out.important("=" * 62)
    out.important(f"元测试自检: 通过 {passed} · 失败 {failed} · 跳过(环境缺失) {skipped}")
    for r in results:
        if not r.passed and not r.skipped:
            out.important(f"  ✗ {r.case_id}: expected={r.expected} actual={r.actual} {r.message}")
    rate = (passed / (passed + failed) * 100) if (passed + failed) else 0
    out.important(f"自检通过率: {rate:.0f}%（已执行用例，跳过用例不计入）")
    out.important("=" * 62)
    return EXIT_SELFTEST if failed else EXIT_OK


# ---------------------------------------------------------------------------
# metatest flaky / quality / report / plugins / ci / init
# ---------------------------------------------------------------------------


def _apply_dir_arg(args, out: Output, cmd: str) -> bool:
    """位置目录参数：metatest <cmd> backend ≙ --config backend/metatest.yaml --project-root backend。

    2026-12 某 Java+Vue 全栈项目实测：run/verify 有了位置目录后，用户对 flaky/quality
    会自然敲同样的形态；且 --project-root 单独给 quality 用时配置解析仍锚定 CWD，
    报「配置文件不存在」——必须把 config 一并指向目录。
    """
    if getattr(args, "dir", None) and not args.config:
        d = Path(args.dir)
        if not d.is_dir():
            out.important(f"[{cmd}] 目录不存在: {d}")
            return False
        args.config = d / CONFIG_FILE_NAME
        if not args.project_root:
            args.project_root = d
    return True


def _load_for_quality(args, out):
    if not _apply_dir_arg(args, out, "quality"):
        return None, None
    cfg = load_config(args.config, project_root=args.project_root)
    if not commands_allowed(cfg, False):
        raise ConfigError("不可信配置：使用 metatest init 生成配置或设置 METATEST_ALLOW_COMMANDS=1")
    from metatest.plugins import load_plugins

    load_plugins(cfg, extra_dirs=args.plugin_dir or [])
    adapter = create_adapter(cfg, cfg.resolve_root())
    adapter.prepare()
    return cfg, adapter


def cmd_flaky(args, out: Output) -> int:
    from metatest.core.quality import detect_flaky

    cfg, adapter = _load_for_quality(args, out)
    if cfg is None:
        return EXIT_PLATFORM
    runs = args.runs or cfg.flaky.runs
    out(f"[flaky] 重复运行 {runs} 次: {cfg.test_cmd}")
    flaky = detect_flaky(cfg, cfg.resolve_root(), adapter, runs=runs, progress=out,
                         isolate=args.isolate or cfg.flaky.isolate)
    out.important("=" * 62)
    if flaky:
        out.important(f"检测到 {len(flaky)} 个 flaky 测试：")
        for f in flaky:
            out.important(f"  ✗ {f.test_id}  通过 {f.passed}/{f.runs} 失败 {f.failed} 不稳定率 {f.unstable_rate:.0%}")
        return EXIT_GATE
    out.important(f"未检测到 flaky 测试（每个测试 {runs} 次运行结果一致）。")
    return EXIT_OK


def cmd_quality(args, out: Output) -> int:
    from metatest.core.quality import build_quality_report

    cfg, adapter = _load_for_quality(args, out)
    if cfg is None:
        return EXIT_PLATFORM
    quality = build_quality_report(
        cfg, cfg.resolve_root(), adapter=adapter, analysis=None,
        run_flaky=args.flaky or cfg.flaky.enabled, progress=out,
    )
    out.important("=" * 62)
    out.important(f"flaky 测试: {len(quality.flaky_tests)} | 弱断言: {len(quality.weak_assertions)} "
                  f"| 重复测试: {len(quality.duplicate_tests)} 组 | 覆盖率结合: 需要 run 的 results.json")
    for w in quality.weak_assertions:
        out.important(f"  ✗ 弱断言 {w.file}:{w.lineno} {w.test} [{w.reason}]")
    for a, b, c, d in quality.duplicate_tests:
        out.important(f"  ✗ 重复 {a}::{b} ↔ {c}::{d}")
    for f in quality.flaky_tests:
        out.important(f"  ✗ flaky {f.test_id}（{f.unstable_rate:.0%}）")
    for s in quality.suggestions:
        out(f"  💡 {s}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(quality.as_dict(), ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        out(f"质量报告 JSON: {args.json}")
    if args.strict and quality.has_findings():
        return EXIT_GATE
    return EXIT_OK


def cmd_report(args, out: Output) -> int:
    doc = json.loads(Path(args.results).read_text(encoding="utf-8"))
    analysis = analysis_from_dict(doc)
    quality = quality_from_dict(doc.get("quality"))
    gate = doc.get("gate") if isinstance(doc.get("gate"), dict) else None
    out_path = Path(args.out)
    if out_path.suffix.lower() in (".html", ".xml"):
        # --out 是文件路径：直接写该文件
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if args.format == "html":
            from metatest.report.html_report import write_html_report

            paths = {"html": write_html_report(analysis, out_path, quality=quality, gate=gate,
                                               project_root=args.project_root)}
        else:
            from metatest.report.junit_report import write_junit_report

            paths = {"junit_xml": write_junit_report(analysis, out_path)}
    else:
        paths = write_reports(analysis, out_path, quality=quality, gate=gate,
                              formats=[args.format], project_root=args.project_root)
    for p in sorted(paths.values()):
        out(f"报告已生成: {p}")
    return EXIT_OK


def cmd_plugins(args, out: Output) -> int:
    from metatest.mutators.base import custom_c_operators, custom_python_operators
    from metatest.mutators import registered_strategies
    from metatest.report import custom_report_formats

    if args.plugins_cmd == "template":
        src = Path(__file__).resolve().parent.parent / "plugins" / "templates" / "example_operator_plugin.py"
        dest = Path(args.dest or "example_operator_plugin.py")
        shutil.copy(src, dest)
        out(f"插件模板已复制: {dest}\n使用: metatest run --plugin-dir {dest.parent}（算子名 zero_constant）")
        return EXIT_OK

    out("内置适配器: " + ", ".join(sorted(ADAPTER_REGISTRY)))
    out(f"内置变异算子（{len(OPERATORS)} 个）:")
    for name, desc in OPERATORS.items():
        out(f"  {name:20s} {desc}")
    cfg_path = Path("metatest.yaml")
    if cfg_path.exists():
        from metatest.plugins import load_plugins

        cfg = load_config(cfg_path)
        trusted = commands_allowed(cfg, False)
        if not trusted and (cfg.plugins.get("dirs") or []):
            out.important(
                "配置里的 plugins.dirs 未加载：当前配置不可信，仓库内容无法自我授权执行代码。\n"
                "  确认插件来源后：metatest allow（或 METATEST_ALLOW_COMMANDS=1）"
            )
        loaded = load_plugins(cfg, allow_config_dirs=trusted)
        out(f"已加载插件: {loaded or '（无）'}")
    customs = custom_python_operators()
    if customs:
        out(f"插件算子（Python）: {', '.join(sorted(customs))}")
    customs_c = custom_c_operators()
    if customs_c:
        out(f"插件算子（C）: {', '.join(sorted(customs_c))}")
    strategies = registered_strategies()
    if strategies:
        out(f"插件变异策略: {', '.join(sorted(strategies))}")
    formats = custom_report_formats()
    if formats:
        out(f"插件报告格式: {', '.join(sorted(formats))}")
    return EXIT_OK


def cmd_ci(args, out: Output) -> int:
    from metatest.cli.ci_templates import template_for

    text = template_for(args.ci)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        out(f"CI 模板已写入: {args.out}")
    else:
        print(text)
    return EXIT_OK


def _infer_python_layout(target: Path) -> dict:
    """启发式推断 Python 项目布局（确定性规则，非 AI 语义理解）。"""
    skip = {"venv", ".venv", "build", "dist", "node_modules", ".metatest", "examples", "docs"}
    test_roots = []
    for d in sorted(p for p in target.iterdir() if p.is_dir() and p.name not in skip
                    and not p.name.startswith(".")):
        py_files = list(d.glob("test_*.py")) + list(d.glob("*_test.py"))
        if py_files:
            test_roots.append(d.name)
    # 常见显式测试目录（即使暂无测试文件也采纳）
    for cand in ("tests", "test"):
        if (target / cand).exists() and cand not in test_roots:
            test_roots.insert(0, cand)
    source_roots = []
    if (target / "src").is_dir():
        source_roots = ["src"]
    else:
        for d in sorted(p for p in target.iterdir() if p.is_dir()
                        and p.name not in skip and not p.name.startswith(".")):
            if d.name in test_roots:
                continue
            if list(d.glob("__init__.py")) or list(d.glob("*.py")):
                source_roots.append(d.name)
    # 推断不出就返回空列表（由 cmd_init 校验并拒绝写盘），不再回落到 "src"：
    # 否则会生成一份指向不存在目录的配置，run 时才在沙箱里失败。
    return {
        "test_roots": test_roots,
        "source_roots": source_roots,
        "test_cmd": "python -m pytest -q",
        "inferred": bool(test_roots or source_roots),
    }


def _infer_c_layout(target: Path) -> dict:
    skip = {"build", "out", "cmake-build-debug", ".metatest"}
    c_dirs, test_dirs = [], []
    for d in sorted(p for p in target.iterdir() if p.is_dir() and p.name not in skip
                    and not p.name.startswith(".")):
        c_files = list(d.glob("*.c")) + list(d.glob("*.h"))
        tests = [f for f in c_files if "test" in f.name.lower()]
        if tests:
            test_dirs.append(d.name)
        elif c_files:
            c_dirs.append(d.name)
    if (target / "src").is_dir():
        c_dirs = ["src"]
    # 同 python：推断为空时保留空列表，交给 cmd_init 校验，不伪造 "src"
    return {
        "test_roots": test_dirs,
        "source_roots": c_dirs,
        "inferred": bool(c_dirs or test_dirs),
    }


def _apply_inference(text: str, inferred: dict,
                     test_cmd_default: str = "python -m pytest -q") -> str:
    """把推断结果写进模板文本（保留模板注释结构）。"""
    import re

    src_list = "[" + ", ".join(f'"{r}"' for r in inferred["source_roots"]) + "]"
    test_list = "[" + ", ".join(f'"{r}"' for r in inferred["test_roots"]) + "]"
    text = re.sub(r'source_roots: \[[^\]]*\]', f'source_roots: {src_list}', text)
    text = re.sub(r'test_roots: \[[^\]]*\]', f'test_roots: {test_list}', text)
    if inferred.get("test_cmd"):
        pattern = rf'test_cmd: "{re.escape(test_cmd_default)}"[^\n]*'
        text = re.sub(pattern, lambda _m: f'test_cmd: "{inferred["test_cmd"]}"', text)
    return text


def _infer_java_layout(target: Path) -> dict:
    """推断 Java 项目布局与构建工具（确定性规则）。"""
    has_maven = any((target / f).exists() for f in ("pom.xml", "mvnw", "mvnw.cmd"))
    has_gradle = any((target / f).exists() for f in (
        "build.gradle", "build.gradle.kts", "settings.gradle",
        "settings.gradle.kts", "gradlew", "gradlew.bat",
    ))
    build_tool = "gradle" if has_gradle and not has_maven else "maven"

    source_roots = []
    if (target / "src" / "main" / "java").is_dir():
        source_roots = ["src/main/java"]
    elif (target / "src").is_dir():
        source_roots = ["src"]
    test_roots = []
    if (target / "src" / "test" / "java").is_dir():
        test_roots = ["src/test/java"]
    elif (target / "src" / "test").is_dir():
        test_roots = ["src/test"]

    if build_tool == "maven":
        test_cmd, junit_path = "mvn -q test", "target/surefire-reports"
    else:
        test_cmd, junit_path = "gradle test --console=plain", "build/test-results/test"
    return {
        "source_roots": source_roots or ["src/main/java"],
        "test_roots": test_roots or ["src/test/java"],
        "build_tool": build_tool,
        "test_cmd": test_cmd,
        "junit_path": junit_path,
        "inferred": bool(has_maven or has_gradle or source_roots or test_roots),
    }


_ROOTS_LINE = re.compile(r"^\s*(source_roots|test_roots):\s*\[([^\]]*)\]", re.M)


def _declared_roots(text: str) -> dict:
    """从生成的 yaml 文本里取出 source_roots / test_roots（避免为一处校验引入 yaml 依赖）。"""
    found = {"source_roots": [], "test_roots": []}
    for match in _ROOTS_LINE.finditer(text):
        found[match.group(1)] = [v for v in re.findall(r'"([^"]*)"', match.group(2)) if v]
    return found


def _validate_config_roots(text: str, target: Path, language: str) -> dict:
    """校验生成的配置是否指向真实存在的目录。

    返回 {"empty_source": bool, "missing_source": [...], "missing_test": [...]}。
    源码目录缺失/为空是致命问题（没有东西可变异），测试目录缺失只告警
    （基线会以「0 用例」失败，原因很清楚）。command 适配器零变异体，
    source_roots 本就为空，不参与该校验。
    """
    declared = _declared_roots(text)
    result = {"empty_source": False,
              "missing_source": [], "missing_test": []}
    if language == "command":
        return result
    source_roots = declared["source_roots"]
    if not source_roots:
        result["empty_source"] = True
    for root in source_roots:
        if not (target / root).is_dir():
            result["missing_source"].append(root)
    for root in declared["test_roots"]:
        if not (target / root).is_dir():
            result["missing_test"].append(root)
    return result


def _report_unconclusive(detection, target: Path, out: Output) -> None:
    """探测拿不出结论时，把证据摆出来并给出可执行建议（不写盘）。

    两个分支文案必须分开（2026-12 某 JS monorepo 项目实测：40 分触发的是"领先不足"，
    旧文案却说"低于阈值 40"，数值自相矛盾误导用户）。
    """
    if detection.confidence == "none":
        out.important(
            f"[init] 无法确定项目语言：{target} 的探测证据不足"
            f"（最高 {detection.score} 分，低于阈值 {DETECT_SCORE_MIN}）。")
        out.important(f"  候选分值：{detection.evidence_text()}")
        out.important("  评分说明：根目录零散的 *.py 每个项目只算 20 分，不足以认定整个仓库是 "
                      "Python 项目；pom.xml/build.gradle/src/main/java 等构建标记才是强证据。")
    else:  # low：过了阈值但领先不足，判定歧义
        ranked = list(detection.candidates)
        first = f"{ranked[0][0]}:{ranked[0][1]}" if ranked else "无"
        second = f"{ranked[1][0]}:{ranked[1][1]}" if len(ranked) > 1 else "无"
        out.important(
            f"[init] 无法确定项目语言：{target} 的证据存在歧义"
            f"（第一 {first} 领先第二 {second} 不足 {DETECT_MARGIN} 分）。")
        out.important(f"  候选分值：{detection.evidence_text()}")
        out.important("  评分说明：注意「存在 src/ 或 tests/」是语言无关的弱布局信号；"
                      "根目录的 package.json/tsconfig.json 会被识别为 JS/TS 仓库并给出接入路径。")
    if detection.subprojects:
        out.important("  发现子工程（这个根目录更像 monorepo，请在子工程目录单独 init）：")
        for name, language, score in detection.subprojects:
            out.important(f"    - {name}/ → {language}（{score} 分）"
                          f"    metatest init {name} --language {language}")
    if detection.unsupported:
        techs = "、".join(f"{name}/（{tech}）" for name, tech in detection.unsupported[:8])
        out.important(f"  暂不支持变异的技术栈：{techs}——MetaTest 目前只有 "
                      "python/c/java/command 适配器；JS/TS 可用 command 适配器接入"
                      "（docs/adapters.md 规则化变异一节）")
    out.important("  未写入 metatest.yaml。可用 --language <python|c|java|command> 显式指定"
                  "（JS/TS 仓库请直接手写 command 配置，见上一条提示）")


def cmd_init(args, out: Output) -> int:
    from metatest.cli.init_templates import template_for

    target = Path(args.dir or ".")
    if not target.is_dir():
        out.important(f"目标目录不存在: {target}")
        return EXIT_PLATFORM
    cfg_path = target / CONFIG_FILE_NAME
    if cfg_path.exists() and not args.force:
        out.important(f"已存在 {cfg_path}（--force 覆盖）")
        return EXIT_PLATFORM

    if args.language:
        language = args.language
        out(f"[init] 使用显式指定语言: {language}")
    else:
        detection = detect_language_detail(target)
        language = detection.language
        if language == "js_ts":
            # JS/TS 仓库：没有原生变异适配器，生成配置只会误导；
            # 给出 command 适配器 + 规则化变异的接入路径（2026-12 某 JS monorepo 项目实测）
            out.important("[init] 检测到 JS/TS 仓库（根目录 package.json/tsconfig.json）。"
                          "MetaTest 暂无 JS/TS 原生变异适配器，不自动生成配置。")
            if detection.unsupported:
                names = "、".join(name for name, _tech in detection.unsupported[:8])
                out.important(f"  工作区子包：{names}")
            out.important("  接入路径：用 command 适配器 + 规则化变异 —— 手写 metatest.yaml"
                          "（language: command、test_cmd 带 --reporter=junit、"
                          "mutation.rule_files 指向 JS 符号交换规则、sandbox.keep: [node_modules]）")
            out.important("  完整参考：docs/adapters.md 的「JS + vitest」一节，"
                          "或 examples/java_demo/frontend（可直接照抄的端到端示例）")
            return EXIT_PLATFORM
        if not detection.conclusive:
            _report_unconclusive(detection, target, out)
            return EXIT_PLATFORM
        level = "高" if detection.confidence == "high" else "中"
        out(f"[init] 探测语言: {language}（{detection.score} 分，{level}置信；"
            f"候选 {detection.evidence_text()}）")

    text = template_for(language, target.resolve().name)
    notes = []
    if language == "python":
        inferred = _infer_python_layout(target)
        if inferred["inferred"]:
            text = _apply_inference(text, inferred)
            out(f"[init] 推断布局: source_roots={inferred['source_roots']} "
                f"test_roots={inferred['test_roots']}（确定性规则，可手动修正）")
        else:
            notes.append("未识别出 Python 源码/测试目录，模板默认值保持原样，需人工确认")
    elif language == "c":
        inferred = _infer_c_layout(target)
        if inferred["inferred"]:
            text = _apply_inference(text, inferred)
            out(f"[init] 推断布局: source_roots={inferred['source_roots']} "
                f"test_roots={inferred['test_roots']}（构建命令仍需按工具链确认）")
        else:
            notes.append("未识别出 C 源码/测试目录，模板默认值保持原样，需人工确认")
    elif language == "java":
        inferred = _infer_java_layout(target)
        if inferred["inferred"]:
            text = _apply_inference(text, inferred, test_cmd_default="mvn -q test")
            text = re.sub(r"build_tool: \w+", f"build_tool: {inferred['build_tool']}", text)
            text = re.sub(r'junit_path: "[^"]*"',
                          lambda _m: f'junit_path: "{inferred["junit_path"]}"', text)
            out(f"[init] 推断布局: build_tool={inferred['build_tool']} "
                f"source_roots={inferred['source_roots']} test_roots={inferred['test_roots']}")
        else:
            notes.append("未发现 pom.xml/build.gradle，按 Maven 默认模板生成，需人工确认 "
                         "build_tool 与目录结构")

    # 写盘前校验：配置指向不存在的目录等于埋一个「run 时才炸」的坑
    problems = _validate_config_roots(text, target, language)
    fatal = []
    if problems["empty_source"]:
        fatal.append("source_roots 为空（推断不出源码目录）")
    if problems["missing_source"]:
        fatal.append("source_roots 指向不存在的目录: "
                     + ", ".join(problems["missing_source"]))
    if fatal:
        for line in fatal:
            out.important(f"[init] 配置校验失败：{line}")
        for note in notes:
            out.important(f"[init] {note}")
        notes = []  # 已解释过的提示不再重复
        out.important(f"  目标目录: {target.resolve()}")
        if args.force:
            out.important("[init] --force：忽略校验，按当前模板写入（路径需你自行修正）")
        else:
            out.important("  未写入 metatest.yaml。可以：")
            out.important("    1. 在真正的项目根目录执行（多模块仓库请在子工程目录 init）")
            out.important("    2. 用 --language 明确语言，再手动校正 source_roots")
            out.important("    3. 确认仍要按模板生成：加 --force（后果自负）")
            return EXIT_PLATFORM
    elif problems["missing_test"]:
        out.important(f"[init] 警告：test_roots 指向不存在的目录: "
                      f"{', '.join(problems['missing_test'])}——基线会收集不到用例")
    for note in notes:
        out(f"[init] {note}")

    cfg_path.write_text(text, encoding="utf-8")
    from metatest.config import grant_trust

    grant_trust(cfg_path, target)
    out(f"已生成 {cfg_path}（语言: {language}）")
    out("信任已登记到用户级存储（~/.metatest/trusted.json，绑定配置内容指纹）——")
    out("  配置被改动后需 metatest allow 重新确认；仓库内无法自我授权。")
    out("下一步：")
    out(f"  1. 检查 {CONFIG_FILE_NAME}：确认 test_cmd / source_roots / test_roots")
    out(f"  2. metatest run            # 全量变异评估")
    out(f"  3. metatest run --incremental --diff-ref main   # PR 增量门禁")
    out(f"  4. metatest selftest       # 平台自检")
    return EXIT_OK


def cmd_allow(args, out: Output) -> int:
    """显式信任一个配置（写入用户级存储，绑定内容指纹）。"""
    from metatest.config import grant_trust, load_config

    path = Path(args.config or CONFIG_FILE_NAME)
    if not path.exists():
        out.important(f"配置不存在: {path}")
        return EXIT_PLATFORM
    cfg = load_config(path)
    grant_trust(path, args.project_root)
    out.important(f"已登记信任: {path.resolve()}")
    out.important(f"  将允许执行: build_cmd={cfg.build_cmd!r} test_cmd={cfg.test_cmd!r}")
    out.important("  配置内容被改动后信任自动失效（绑定内容指纹）。撤销: metatest deny")
    return EXIT_OK


def cmd_deny(args, out: Output) -> int:
    from metatest.config import load_config, revoke_trust

    path = Path(args.config or CONFIG_FILE_NAME)
    if revoke_trust(path, args.project_root):
        out(f"已撤销信任: {path.resolve()}")
        return EXIT_OK
    out(f"该配置未登记信任: {path.resolve()}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# metatest python（解释器探测与绑定）
# ---------------------------------------------------------------------------


def cmd_python(args, out: Output) -> int:
    from metatest.adapters.python_adapter import available_interpreters
    from metatest.interp_store import assign, clear, get_assigned

    root = Path(args.project_root or (Path(args.config).parent if args.config else Path.cwd()))
    if args.set:
        try:
            assign(root, args.set)
        except FileNotFoundError as e:
            out.important(f"[python] {e}")
            return EXIT_PLATFORM
        out.important(f"已为项目绑定解释器: {Path(args.set).resolve()}（项目 {root.resolve()}）")
        return EXIT_OK
    if args.clear:
        removed = clear(root)
        out.important("已恢复自动探测" if removed else "该项目没有绑定解释器")
        return EXIT_OK

    assigned = get_assigned(root)
    out.important(f"项目: {root.resolve()}")
    out.important(f"当前使用: {assigned or '（自动探测）'}")
    rows = available_interpreters(root)
    if not rows:
        out.important("未发现任何 python 解释器")
        return EXIT_PLATFORM
    out.important("候选解释器（pytest 可用性已实测）：")
    for row in rows:
        tags = []
        if row["assigned"]:
            tags.append("已绑定")
        if row["self"]:
            tags.append("MetaTest 自身")
        tag = f"  [{' / '.join(tags)}]" if tags else ""
        out(f"  {'✓' if row['pytest'] else '✗'} {row['path']}{tag}")
    out("绑定: metatest python --set <解释器路径>   恢复自动: metatest python --clear")
    return EXIT_OK


# ---------------------------------------------------------------------------
# metatest precheck（启动自检：功能 + 自动化 + 接口）
# ---------------------------------------------------------------------------


def cmd_precheck(args, out: Output) -> int:
    from metatest import precheck

    if args.list:
        out.important("可用分组：")
        for g in precheck.GROUPS:
            out(f"  {g['key']:<11} {g['title']}  —  {g['desc']}")
        out("用法: metatest precheck [--groups functional,automation,api]")
        return EXIT_OK

    try:
        selected = precheck.select_groups(args.groups)
    except ValueError as e:
        out.important(f"[precheck] {e}")
        return EXIT_PLATFORM

    if args.json:
        out.quiet = True
    report = precheck.run_precheck(
        groups=[g["key"] for g in selected],
        timeout=args.timeout,
        progress=out,
        write=not args.no_write,
    )

    if report["status"] != "passed":
        for group in report["groups"]:
            if group["status"] in ("failed", "error") and group["output_tail"]:
                out.important("")
                out.important(f"--- {group['title']} 输出（尾部）---")
                out.important(group["output_tail"])
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return precheck.exit_code_for(report)


# ---------------------------------------------------------------------------
# metatest ui（本地 Web 控制台）
# ---------------------------------------------------------------------------


def cmd_ui(args, out: Output) -> int:
    precheck = "off" if args.no_precheck else args.precheck
    if getattr(args, "desktop", False):
        from metatest.web.desktop import launch

        return launch(host=args.host, port=args.port, project=args.project,
                      precheck=precheck, precheck_groups=args.precheck_groups)

    from metatest.web.launcher import _free_port, init_console
    from metatest.web.server import serve

    init_console()
    port = args.port or _free_port(args.host)
    return serve(
        host=args.host,
        port=port,
        open_browser=not args.no_browser,
        project=args.project,
        out=out.important,
        precheck=precheck,
        precheck_groups=args.precheck_groups,
    )


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="metatest",
        description="MetaTest — 测试有效性评估与元测试平台（变异测试 + 测试质量分析 + 元测试自检）",
    )
    parser.add_argument("--version", action="version", version=f"metatest {__version__}")
    parser.add_argument("--verbose", action="store_true", help="调试日志")
    parser.add_argument("--quiet", action="store_true", help="精简输出")
    # 子命令级全局选项（SUPPRESS：未传时不覆盖根级值，两处皆可用）
    qv = argparse.ArgumentParser(add_help=False)
    qv.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS, help="调试日志")
    qv.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS, help="精简输出")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--config", default=None, help="metatest.yaml 路径（默认当前目录）")
        p.add_argument("--project-root", default=None, help="项目根目录（默认配置文件所在目录）")
        p.add_argument("--plugin-dir", action="append", default=[], help="插件目录（可多次）")

    p = sub.add_parser("run", parents=[qv], help="运行变异测试并生成报告（默认命令）")
    common(p)
    p.add_argument("dir", nargs="?", default=None,
                   help="项目目录（含 metatest.yaml）；等价于 --config <dir>/metatest.yaml --project-root <dir>。"
                        "init 提示「去子工程目录」后可直接 metatest run backend")
    p.add_argument("--force", action="store_true",
                   help="忽略 run.lock 并发锁（确认没有其它实例在同一项目上运行时使用）")
    p.add_argument("--incremental", action="store_true", help="增量：只评估改动相关变异体")
    p.add_argument("--diff-ref", default=None, help="git diff 基准（默认 HEAD=未提交改动）")
    p.add_argument("--changed-files", default=None, help="逗号分隔的改动文件列表（无 git 场景）")
    p.add_argument("--operators", default=None, help="逗号分隔算子白名单（覆盖配置）")
    p.add_argument("--exclude-operators", default=None, help="逗号分隔算子黑名单")
    p.add_argument("--strategy", default=None,
                   help="变异策略（覆盖配置）: auto / ast / tree_sitter / fallback / "
                        "java_rule / llvm_ir")
    p.add_argument("--parallel", type=int, default=None, help="并行度（覆盖配置）")
    p.add_argument("--timeout", type=float, default=None, help="单变异体超时秒数（覆盖配置）")
    p.add_argument("--no-cache", action="store_true", help="禁用结果缓存")
    p.add_argument("--test-selection", action="store_true",
                   help="测试关联筛选：只运行覆盖变异行的测试（Python/pytest；零覆盖直接判 survived）")
    p.add_argument("--flaky", action="store_true", help="强制运行 flaky 检测")
    p.add_argument("--no-quality", action="store_true", help="跳过质量分析（弱断言/重复/flaky）")
    p.add_argument("--output-dir", default=None, help="报告输出目录（覆盖配置）")
    p.add_argument("--formats", default=None, help="报告格式，逗号分隔: html,json,junit_xml")
    p.add_argument("--allow-commands", action="store_true", help="允许执行配置中的命令（安全边界）")
    p.add_argument("--equivalents", default=None, help="等价变异标记文件（默认 .metatest/equivalents.yaml）")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("verify", parents=[qv],
                       help="黑盒/白盒验证：运行用例集，输出成功/失败/覆盖率/变异得分（metatest verify --help）")
    common(p)
    p.add_argument("dir", nargs="?", default=None,
                   help="项目目录（含 metatest.yaml）；等价于 --config <dir>/metatest.yaml --project-root <dir>")
    p.add_argument("--mode", default=None, choices=["black", "white", "both"],
                   help="验证模式（覆盖配置）: black=外部行为验证 / white=覆盖率+变异 / both=共享 N 轮执行")
    p.add_argument("--runs", type=int, default=None, help="每模式重复执行轮数（覆盖配置，默认 1）")
    p.add_argument("--cases", default=None,
                   help="用例来源覆盖: 目录→dir / .yaml|.json→dataset / 其他文件→list（每行一个用例 ID）；"
                        "不传则用配置 verification.cases（默认 suite 全量）")
    p.add_argument("--target", default=None, help="测试对象（源码 glob，逗号分隔）同时限定覆盖率与变异范围")
    p.add_argument("--runtime", default=None, help="被测服务地址/命令（注入 METATEST_TARGET 环境变量）")
    p.add_argument("--no-mutation", action="store_true", help="跳过变异校验（白盒仅采集覆盖率）")
    p.add_argument("--min-line", type=float, default=None, help="行覆盖率门禁阈值 0-100（覆盖配置）")
    p.add_argument("--min-branch", type=float, default=None, help="分支覆盖率门禁阈值 0-100（覆盖配置）")
    p.add_argument("--require-coverage", action="store_true",
                   help="覆盖率 N/A 时判门禁失败（默认跳过覆盖率门禁并告警）")
    p.add_argument("--reuse-sandbox", action="store_true",
                   help="N 轮复用同一沙箱目录（默认 sandbox_per_run=true 每轮独立）")
    p.add_argument("--output-dir", default=None, help="报告输出目录（默认 .metatest/verify）")
    p.add_argument("--formats", default=None, help="报告格式，逗号分隔: json,html")
    p.add_argument("--baseline", default=None,
                   help="基线 verify.json 路径，或 auto（读输出目录中上一次结果，先读后写）")
    p.add_argument("--fail-on-regression", action="store_true",
                   help="回归门禁：新增失败用例或变异得分下降超阈值 → 退出码 1"
                        "（覆盖率下降/耗时变化默认只报告不门禁）")
    p.add_argument("--regression-threshold", type=float, default=0.0,
                   help="变异得分回归阈值（百分点，默认 0：任何下降都算，含 epsilon 防浮点噪声）")
    p.add_argument("--force", action="store_true", help="忽略 run.lock 并发锁")
    p.add_argument("--allow-commands", action="store_true", help="允许执行配置中的命令（安全边界）")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("doctor", parents=[qv],
                       help="运行时环境诊断：解释器/pytest-cov/JUnit 产出/覆盖率链路/缓存健康度")
    common(p)
    p.add_argument("dir", nargs="?", default=None,
                   help="项目目录（含 metatest.yaml）；等价于 --config <dir>/metatest.yaml --project-root <dir>")
    p.add_argument("--probe-run", action="store_true",
                   help="在一次性沙箱实测一次基线测试，验证 JUnit/覆盖率产物链路"
                        "（显式 opt-in；使用最小环境白名单，不继承会话敏感变量；沙箱用后即删）")
    p.add_argument("--strict", action="store_true",
                   help="任一 FAIL → 退出码 2（平台/环境错误，CI 前置检查；WARN 不失败）")
    p.add_argument("--clear-cache", action="store_true", help="删除缓存文件后继续诊断")
    p.add_argument("--json", default=None, help="诊断结果 JSON 输出路径")
    p.add_argument("--allow-commands", action="store_true", help="允许执行配置中的命令（--probe-run 需要）")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("selftest", parents=[qv], help="元测试自检：运行已知答案基准项目，验证平台判断正确性")
    p.add_argument("--list", action="store_true", help="列出基准项目")
    p.add_argument("--case", action="append", default=[], help="只运行指定 case（可多次）")
    p.add_argument("--baseline-dir", default=None, help="基准项目目录（默认内置库）")
    p.add_argument("--json", default=None, help="自检结果 JSON 输出路径")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("flaky", parents=[qv], help="flaky 检测：重复运行测试统计不稳定率")
    common(p)
    p.add_argument("dir", nargs="?", default=None,
                   help="项目目录（含 metatest.yaml）；等价于 --config <dir>/metatest.yaml --project-root <dir>")
    p.add_argument("--runs", type=int, default=None, help="重复运行次数（默认配置值 3）")
    p.add_argument("--isolate", action="store_true",
                   help="对 flaky 测试单独复跑分类（isolated_flaky / order_dependent）")
    p.set_defaults(func=cmd_flaky)

    p = sub.add_parser("quality", parents=[qv], help="测试质量分析：弱断言 / 重复测试 / flaky")
    common(p)
    p.add_argument("dir", nargs="?", default=None,
                   help="项目目录（含 metatest.yaml）；等价于 --config <dir>/metatest.yaml --project-root <dir>")
    p.add_argument("--flaky", action="store_true", help="包含 flaky 检测")
    p.add_argument("--json", default=None, help="输出 JSON 路径")
    p.add_argument("--strict", action="store_true", help="发现问题时退出码 1")
    p.set_defaults(func=cmd_quality)

    p = sub.add_parser("report", help="从 results.json 重新渲染报告")
    p.add_argument("--results", required=True, help="results.json 路径")
    p.add_argument("--format", default="html", choices=["html", "junit_xml"], help="输出格式")
    p.add_argument("--out", required=True, help="输出文件路径")
    p.add_argument("--project-root", default=None, help="项目根（用于代码上下文）")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("plugins", help="查看/生成插件")
    p.add_argument("plugins_cmd", nargs="?", default="list", choices=["list", "template"])
    p.add_argument("--dest", default=None, help="模板输出路径")
    p.set_defaults(func=cmd_plugins)

    p = sub.add_parser("ci", help="生成官方 CI 模板")
    p.add_argument("ci", choices=["github", "gitlab"], help="CI 平台")
    p.add_argument("--out", default=None, help="写入文件（默认打印）")
    p.set_defaults(func=cmd_ci)

    p = sub.add_parser("init", parents=[qv], help="生成 metatest.yaml（含布局推断与信任登记）")
    p.add_argument("dir", nargs="?", default=None, help="目标目录（默认当前目录）")
    p.add_argument("--language", default=None, choices=["python", "c", "java", "command", None],
                   help="项目语言（默认自动探测）")
    p.add_argument("--force", action="store_true", help="覆盖已有配置")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("allow", help="显式信任一个配置（写入用户级存储，绑定内容指纹）")
    p.add_argument("--config", default=None, help="metatest.yaml 路径")
    p.add_argument("--project-root", default=None, help="项目根目录")
    p.set_defaults(func=cmd_allow)

    p = sub.add_parser("deny", help="撤销一个配置的信任")
    p.add_argument("--config", default=None, help="metatest.yaml 路径")
    p.add_argument("--project-root", default=None, help="项目根目录")
    p.set_defaults(func=cmd_deny)

    p = sub.add_parser("python", parents=[qv], help="查看/绑定运行测试用的 python 解释器")
    p.add_argument("--config", default=None, help="metatest.yaml 路径（用于定位项目根）")
    p.add_argument("--project-root", default=None, help="项目根目录")
    p.add_argument("--set", default=None, help="绑定解释器路径")
    p.add_argument("--clear", action="store_true", help="恢复自动探测")
    p.set_defaults(func=cmd_python)

    p = sub.add_parser("precheck", parents=[qv],
                       help="启动自检：功能测试 + 自动化 + 接口测试")
    p.add_argument("--groups", default=None,
                   help="只跑指定分组（functional,automation,api，逗号分隔）")
    p.add_argument("--timeout", type=float, default=900, help="单组超时秒数（默认 900）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON 报告")
    p.add_argument("--no-write", action="store_true", help="不写 ~/.metatest 报告与历史")
    p.add_argument("--list", action="store_true", help="列出分组后退出")
    p.set_defaults(func=cmd_precheck)

    p = sub.add_parser("ui", parents=[qv], help="启动本地 Web 控制台（浏览器界面）")
    p.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    p.add_argument("--port", type=int, default=0, help="端口（默认自动选择）")
    p.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    p.add_argument("--project", default=None, help="启动后直接打开某个项目目录")
    p.add_argument("--precheck", default="background", choices=["background", "blocking", "off"],
                   help="启动自检模式：background 后台跑（默认）/ blocking 先跑完再开界面 / off 关闭")
    p.add_argument("--precheck-groups", default=None,
                   help="启动自检只跑部分分组（如 functional,api）")
    p.add_argument("--no-precheck", action="store_true", help="等同于 --precheck off")
    p.add_argument("--desktop", action="store_true",
                   help="以原生桌面窗口打开（需要 pywebview；不打开浏览器）")
    p.set_defaults(func=cmd_ui)

    return parser


def _ensure_utf8_stdio() -> None:
    """把标准流切到 UTF-8。

    Windows 的 cmd/管道默认是 cp1252（中文系统是 cp936），任何中文输出都会
    直接抛 ``UnicodeEncodeError`` 把进程带走——``metatest selftest --list``、
    ``metatest run`` 的进度行都中招。只改编码不改内容；流不可重配置
    （pytest 捕获、StringIO）时静默跳过。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 —— 编码修不好也不该拦住命令
            pass


def main(argv=None, sink=None) -> int:
    _ensure_utf8_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    # 无参数时默认 run（本地最常用）
    if not argv:
        argv = ["--help"]
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    out = Output(quiet=getattr(args, "quiet", False), sink=sink)
    # run 的 --quiet 透传
    if getattr(args, "cmd", None) == "run":
        out.quiet = args.quiet

    try:
        rc = args.func(args, out)
        return rc
    except ConfigError as e:
        out.important(f"[config] {e}")
        return EXIT_PLATFORM
    except MetaTestError as e:
        out.important(f"[error] {e}")
        return EXIT_PLATFORM
    except KeyboardInterrupt:
        out.important("\n[interrupt] 用户中断")
        return EXIT_PLATFORM


if __name__ == "__main__":
    sys.exit(main())
