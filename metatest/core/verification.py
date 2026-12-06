"""黑盒 / 白盒验证编排器（metatest verify，薄编排层）。

复用现有框架：沙箱（core.sandbox）、适配器协议（adapters）、JUnit 解析
（junit）、覆盖率（core.coverage）、变异引擎（core.engine）。不改动
metatest run 的引擎、变异算子、适配器协议与现有报告 schema。

执行语义（docs/verification.md「锁定语义」）：
* black + runs=N：N 轮完整执行用例集（sandbox_per_run 默认每轮独立沙箱）；
* white / both + runs=N：同 N 轮 + 覆盖率 + 变异只跑一轮（不随 runs 重复）；
* 覆盖率与黑盒使用同一份用例快照（case_snapshot），dataset 不做随机重采样；
* test_cmd 自带 --cov/-coverage 等标记时，复用黑盒轮次沙箱中的产物，
  extra_execution=false，不重复执行；否则 Python 注入 --cov 额外执行一次；
* 退出码优先级：存在 platform_error → 2；否则门禁失败 → 1；否则 0。
"""

from __future__ import annotations

import copy
import time
from pathlib import Path
from typing import Callable, Optional

from metatest.adapters.base import BaseAdapter
from metatest.config import ProjectConfig
from metatest.core.sandbox import Sandbox
from metatest.junit import parse_junit
from metatest.models import (
    MutantStatus,
    RunOutcome,
    VerifyCase,
    VerifyRound,
    VerificationResult,
)

VERIFY_DIR = ".metatest/verify"
LOGS_DIR = f"{VERIFY_DIR}/logs"

# JUnit 用例状态 → 失败原因编码
_CASE_REASON_CODES = {
    "failed": "test_failed",
    "error": "test_error",
    "timeout": "timeout",
    "platform_error": "platform_error",
}

# 伪用例（无 JUnit 明细时）整体 outcome → 用例状态
_OUTCOME_TO_STATUS = {
    RunOutcome.PASS.value: "passed",
    RunOutcome.PASS_WITH_SKIPS.value: "passed",
    RunOutcome.FAIL.value: "failed",
    RunOutcome.TIMEOUT.value: "timeout",
    RunOutcome.ALL_SKIPPED.value: "skipped",
    RunOutcome.ERROR.value: "platform_error",
}

_MESSAGE_LIMIT = 300


class CasePlan:
    """解析后的用例快照：黑盒 N 轮、覆盖率执行与变异共用同一份。"""

    def __init__(self, test_ids=None, case_env=None, snapshot=None):
        self.test_ids = test_ids          # list[str] | None（None = 全量套件）
        self.case_env = case_env or {}    # 注入给测试进程的环境变量
        self.snapshot = snapshot or {}    # 写入报告的 case_snapshot


# ---------------------------------------------------------------------------
# 用例来源解析
# ---------------------------------------------------------------------------


def resolve_cases(project_root: Path, config: ProjectConfig, progress=None) -> CasePlan:
    """把 verification.cases 配置解析为用例快照。

    文件缺失/格式非法抛 ConfigError（CLI 层转退出码 2，错误信息含字段路径）。
    """
    from metatest.errors import ConfigError

    opts = config.verification.cases
    root = Path(project_root)

    if opts.source == "suite":
        return CasePlan(snapshot={"source": "suite", "scope": "full_suite",
                                  "resampled": False})

    if opts.source in ("dir", "file"):
        for rel in opts.paths:
            if not (root / rel).exists():
                raise ConfigError(f"verification.cases.paths 中的路径不存在: {rel}")
        return CasePlan(
            test_ids=list(opts.paths),
            snapshot={"source": opts.source,
                      "paths": list(opts.paths), "resampled": False},
        )

    if opts.source == "list":
        p = root / opts.ids_file
        if not p.exists():
            raise ConfigError(f"verification.cases.ids_file 不存在: {opts.ids_file}")
        ids = _read_id_list(p)
        if not ids:
            raise ConfigError(
                f"verification.cases.ids_file 没有解析到任何用例 ID: {opts.ids_file}"
            )
        return CasePlan(
            test_ids=ids,
            snapshot={"source": "list", "ids_file": opts.ids_file,
                      "count": len(ids), "resampled": False},
        )

    if opts.source == "dataset":
        p = root / opts.dataset
        if not p.exists():
            raise ConfigError(f"verification.cases.dataset 文件不存在: {opts.dataset}")
        records = _read_dataset(p)
        if not isinstance(records, list):
            raise ConfigError(
                f"verification.cases.dataset 必须是 YAML/JSON 列表（顶层为列表）: {opts.dataset}"
            )
        ids = [str(r["id"]) for r in records
               if isinstance(r, dict) and r.get("id") is not None]
        env = {
            "METATEST_CASE_FILE": str(p.resolve()),
            "METATEST_CASE_IDS": ",".join(ids),
        }
        if opts.seed is not None:
            env["METATEST_CASE_SEED"] = str(opts.seed)
        return CasePlan(
            case_env=env,
            snapshot={"source": "dataset", "file": opts.dataset,
                      "count": len(records), "resampled": False,
                      "seed": opts.seed,
                      "note": "平台不解释 dataset 字段语义，消费方式见 docs/verification.md"},
        )

    raise ConfigError(f"verification.cases.source 不支持: {opts.source!r}")


def _read_id_list(path: Path) -> list:
    """用例 ID 清单：纯文本每行一个（# 注释），或 YAML/JSON 字符串列表。"""
    text = path.read_text(encoding="utf-8")
    stripped = [ln.strip() for ln in text.splitlines()]
    if any(ln and not (ln.startswith("#") or ln.startswith("-") or ln.startswith("["))
           for ln in stripped):
        return [ln for ln in stripped if ln and not ln.startswith("#")]
    try:
        import yaml

        data = yaml.safe_load(text)
    except Exception:
        return []
    if isinstance(data, list):
        return [str(x) for x in data if str(x).strip()]
    return []


def _read_dataset(path: Path):
    """dataset 文件：YAML 或 JSON 列表。语法错误抛 ValueError。"""
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 用例轮次执行（黑盒 N 轮）
# ---------------------------------------------------------------------------


def run_case_rounds(project_root, config: ProjectConfig, adapter: BaseAdapter,
                    plan: CasePlan, runs: int, out, logs_dir: Path,
                    capture_artifacts: Optional[Callable] = None) -> tuple:
    """执行 N 轮黑盒用例集，返回 (rounds, cases, captured_artifact)。

    capture_artifacts：test_cmd 自带覆盖率标记时，在每轮沙箱清理前尝试取
    覆盖率产物（首個成功即止），保证 extra_execution=false 不重复执行。
    sandbox_per_run=False 时复用同一沙箱目录（black+runs 大时减少拷贝开销）。
    """
    root = Path(project_root)
    rounds: list = []
    cases: dict = {}
    captured = None

    sandbox = None
    try:
        if not config.verification.sandbox_per_run:
            sandbox = Sandbox.create(root, config.sandbox.copy_exclude)
            out(f"[verify] 复用沙箱目录（sandbox_per_run=false）: {sandbox.path}")
        for i in range(1, runs + 1):
            sb = sandbox or Sandbox.create(root, config.sandbox.copy_exclude)
            try:
                round_, per_case = _run_one_round(sb, config, adapter, plan, i, out, logs_dir)
                if capture_artifacts is not None and captured is None:
                    captured = capture_artifacts(sb.path)
            finally:
                if sandbox is None:
                    sb.cleanup()
            rounds.append(round_)
            for status_entry in per_case:
                _accumulate(cases, status_entry)
    finally:
        if sandbox is not None:
            sandbox.cleanup()
    return rounds, list(cases.values()), captured


def _run_one_round(sb: Sandbox, config, adapter, plan, index: int, out, logs_dir: Path):
    """执行一轮并返回 (VerifyRound, [单用例状态记录])。"""
    start = time.monotonic()
    run = adapter.run_tests(sb.path, config.timeout_sec, test_ids=plan.test_ids)
    duration = time.monotonic() - start

    junit_cases = []
    junit_error = ""
    if run.junit_path:
        try:
            summary = parse_junit(Path(sb.path) / run.junit_path)
            junit_cases = [(c.test_id, c.status, c.message) for c in summary.cases]
        except (ValueError, OSError) as e:
            junit_error = str(e)

    outcome = run.outcome.value
    if outcome == RunOutcome.ERROR.value or (
            config.test_result_format == "junit_xml" and not junit_cases):
        outcome = "platform_error"
        if config.test_result_format == "junit_xml" and not junit_cases and not junit_error:
            junit_error = (
                f"JUnit XML 未产出（期望路径 {run.junit_path or '未配置'}）。"
                "请在 test_cmd 中加 --junitxml=<路径>，或设置 "
                "test_result_format: exit_code（黑盒将降级为套件级统计）"
            )

    round_ = VerifyRound(
        index=index,
        outcome=outcome,
        exit_code=run.exit_code,
        duration_sec=duration,
        tests=run.tests,
        failures=run.failures,
        errors=run.errors,
        skipped=run.skipped,
        has_junit=bool(junit_cases),
        purpose="verify",
    )

    # 单用例状态：有 JUnit 明细时逐用例；否则套件级伪用例 "suite"
    per_case = []
    if junit_cases:
        for case_id, status, message in junit_cases:
            per_case.append({"case_id": case_id, "status": status, "run": index,
                             "message": message, "duration": duration})
        if outcome == "platform_error" and junit_error:
            per_case.append({"case_id": "__suite__", "status": "platform_error",
                             "run": index, "message": junit_error, "duration": duration})
    else:
        status = _OUTCOME_TO_STATUS.get(outcome, "platform_error")
        message = junit_error or (run.output_tail or "")[-_MESSAGE_LIMIT:]
        per_case.append({"case_id": "suite", "status": status, "run": index,
                         "message": message or f"outcome={outcome}", "duration": duration})

    round_.log_file = _write_round_log(logs_dir, round_, run, per_case, junit_error)
    out(f"[verify {index}] {round_.outcome} "
        f"(tests={round_.tests} failures={round_.failures} errors={round_.errors} "
        f"skipped={round_.skipped}, {duration:.1f}s)")
    return round_, per_case


def _accumulate(cases: dict, entry: dict) -> None:
    """把一轮的单用例状态聚合进 VerifyCase。"""
    case_id = entry["case_id"]
    status = entry["status"]
    vc = cases.get(case_id)
    if vc is None:
        vc = cases[case_id] = VerifyCase(case_id=case_id)
    vc.runs += 1
    vc.duration_sec += entry.get("duration", 0.0)
    if status == "passed":
        vc.passed += 1
        return
    if status == "skipped":
        vc.skipped += 1
        return
    mapping = {"failed": "failed", "error": "errored", "timeout": "timeout",
               "platform_error": "platform_error"}
    attr = mapping.get(status, "failed")
    setattr(vc, attr, getattr(vc, attr) + 1)
    code = _CASE_REASON_CODES.get(status, "test_failed")
    vc.reasons.append({
        "run": entry["run"],
        "code": code,
        "message": (entry.get("message") or "")[:_MESSAGE_LIMIT],
    })


def _write_round_log(logs_dir: Path, round_: VerifyRound, run, per_case, junit_error) -> str:
    """每轮日志落盘，返回相对 verify 目录的文件名。"""
    name = f"run-{round_.index}.log"
    lines = [
        f"== run {round_.index} purpose={round_.purpose} outcome={round_.outcome} "
        f"exit={round_.exit_code} duration={round_.duration_sec:.2f}s",
        f"[junit] has={round_.has_junit} tests={round_.tests} failures={round_.failures} "
        f"errors={round_.errors} skipped={round_.skipped}",
    ]
    if junit_error:
        lines.append(f"[junit-error] {junit_error}")
    for e in per_case:
        if e["status"] not in ("passed", "skipped"):
            lines.append(f"[failing] {e['case_id']} ({e['status']}): {e['message']}")
    tail = (run.output_tail or "").strip()
    if tail:
        lines.append("== output tail ==")
        lines.append(tail)
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        return ""
    return f"logs/{name}"


# ---------------------------------------------------------------------------
# 覆盖率与变异
# ---------------------------------------------------------------------------


def run_coverage(project_root, config: ProjectConfig, adapter: BaseAdapter,
                 plan: CasePlan, out) -> dict:
    """覆盖率采集（非 own-flags 路径）：与黑盒同一用例快照。"""
    from metatest.core.coverage import collect_coverage

    doc = collect_coverage(
        project_root, config, adapter, progress=out,
        case_env=plan.case_env, test_ids=plan.test_ids,
        case_snapshot=plan.snapshot,
    )
    if doc.get("available"):
        extra = "（额外执行一次）" if doc.get("extra_execution") else "（复用既有产物）"
        out(f"[coverage] 行覆盖率 {doc.get('line_rate')} · 分支覆盖率 {doc.get('branch_rate')}"
            f" · 来源={doc.get('source')} {extra}")
    else:
        out(f"[coverage] 覆盖率 N/A：{doc.get('reason')}")
    return doc


def finish_own_flags_coverage(doc: Optional[dict], plan: CasePlan, config: ProjectConfig,
                              out) -> dict:
    """把轮次内捕获的覆盖率产物包装为标准文档（extra_execution=false）。"""
    from metatest.core.coverage import _unavailable, filter_coverage_doc

    meta = {"source": "own_flags", "extra_execution": False,
            "case_snapshot": plan.snapshot}
    if doc is None:
        return _unavailable(
            meta,
            "test_cmd 自带覆盖率标记但轮次沙箱中未找到产物 coverage.xml / lcov.info；"
            "可在 verification.white_box.coverage.xml/lcov 指定产物路径",
        )
    out("[coverage] 复用黑盒轮次产物（extra_execution=false，不重复执行）")
    result = {**doc, **meta}
    globs = list(config.verification.target.code or [])
    if globs:
        result = filter_coverage_doc(result, globs)
    return result


def run_mutation(project_root, config: ProjectConfig, adapter: BaseAdapter,
                 plan: CasePlan, out) -> dict | None:
    """变异校验（v1 只跑一轮，不随 verification.runs 重复）。

    与黑盒同一套用例集：suite/dataset 全量（dataset 经环境变量注入）；
    list/dir/file 在 Python/pytest 下把 node id 追加到 test_cmd，
    其他语言回退全量并告警。target.code 同时限定变异范围。
    每个变异体独立沙箱，超时沿用 project.timeout_sec。
    """
    from metatest.core.engine import MutationEngine

    if config.language != "python" and plan.test_ids:
        out("[mutation] 当前语言暂不支持按用例集筛选变异执行，回退全量套件")

    cfg2 = copy.deepcopy(config)
    if plan.test_ids and config.language == "python":
        quoted = " ".join(f'"{t}"' for t in plan.test_ids)
        cfg2.test_cmd = f"{cfg2.test_cmd} {quoted}"
    if plan.case_env:
        cfg2.env = {**cfg2.env, **plan.case_env}
    if config.verification.target.code:
        cfg2.mutation.include_globs = list(config.verification.target.code)
    if config.verification.mutation.operators:
        cfg2.mutation.operators = list(config.verification.mutation.operators)
        cfg2.mutation.exclude_operators = []

    adapter2 = type(adapter)(Path(project_root), cfg2)
    try:
        specs = adapter2.generate_mutants(cfg2.effective_operators())
    except Exception as e:  # 变异生成失败不阻断整体验证结论
        out(f"[mutation] 变异体生成失败：{e}")
        return {"enabled": True, "runs": 1, "total": 0, "killed": 0, "survived": 0,
                "timeout": 0, "error": 0, "equivalent": 0, "score": None,
                "score_percent": None, "note": f"变异体生成失败：{e}",
                "target": list(config.verification.target.code) or None}
    mutants = [s.to_mutant() for s in specs]
    out(f"[mutation] 生成变异体 {len(mutants)} 个（只跑一轮，每变异体独立沙箱，"
        f"超时沿用 project.timeout_sec={config.timeout_sec}s）")
    engine = MutationEngine(cfg2, Path(project_root), adapter2, progress=out)
    analysis = engine.run(mutants, no_cache=True)

    score = analysis.score
    survived_list = [
        f"{m.path}:{m.lineno}:{m.operator}"
        for m in analysis.mutants if m.status == MutantStatus.SURVIVED
    ]
    return {
        "enabled": True,
        "runs": 1,
        "total": len(analysis.mutants),
        "killed": analysis.killed,
        "survived": analysis.survived,
        "timeout": analysis.timeout,
        "error": analysis.error,
        "equivalent": analysis.equivalent,
        "score": round(score, 4) if score is not None else None,
        "score_percent": analysis.score_percent(),
        "survived_list": survived_list,
        "target": list(config.verification.target.code) or None,
    }


# ---------------------------------------------------------------------------
# 门禁与总入口
# ---------------------------------------------------------------------------


def evaluate_verify_gate(config: ProjectConfig, result: VerificationResult) -> dict:
    """门禁：默认看用例失败率 + 覆盖率；变异存活默认只展示（fail_on_survived 显式 true 才进门禁）。

    覆盖率 N/A：默认跳过覆盖率门禁并告警；require_coverage=true 时算门禁失败
    （coverage_unavailable），不算 platform_error。
    """
    failures = []
    gate = config.verification.gate
    opts = config.verification

    failed_cases = sum(
        1 for c in result.cases
        if c.failed or c.errored or c.timeout or c.platform_error
    )
    if failed_cases > gate.max_failures:
        failures.append({
            "code": "case_failures",
            "message": f"失败用例 {failed_cases} 个，超过上限 {gate.max_failures}",
        })
    pass_rate = result.pass_rate()
    if pass_rate is not None and pass_rate < gate.min_pass_rate:
        failures.append({
            "code": "pass_rate",
            "message": f"通过率 {pass_rate:.1f}% 低于门禁 {gate.min_pass_rate}%",
        })

    coverage_gate_skipped = False
    in_white_mode = opts.mode in ("white", "both")
    if in_white_mode and opts.coverage.enabled:
        cov = result.coverage
        if cov and cov.get("available"):
            for key, attr, code in (
                ("min_line", "line_rate", "coverage_below_threshold"),
                ("min_branch", "branch_rate", "branch_coverage_below_threshold"),
            ):
                threshold = getattr(opts.coverage, key)
                if threshold is None:
                    continue
                rate = cov.get(attr)
                if rate is None or rate * 100.0 < threshold:
                    label = "行" if key == "min_line" else "分支"
                    shown = "N/A" if rate is None else f"{rate * 100:.1f}%"
                    failures.append({
                        "code": code,
                        "message": f"{label}覆盖率 {shown} 低于门禁 {threshold}%",
                    })
        elif opts.coverage.require_coverage:
            reason = (cov or {}).get("reason", "覆盖率未采集")
            failures.append({
                "code": "coverage_unavailable",
                "message": f"require_coverage=true 且覆盖率 N/A：{reason}",
            })
        else:
            coverage_gate_skipped = True

    if gate.fail_on_survived and result.mutation and result.mutation.get("survived", 0) > 0:
        failures.append({
            "code": "mutant_survived",
            "message": f"存在 {result.mutation['survived']} 个存活变异"
                       f"（fail_on_survived=true）",
        })

    return {
        "passed": not failures,
        "failures": failures,
        "coverage_gate_skipped": coverage_gate_skipped,
        "max_failures": gate.max_failures,
        "min_pass_rate": gate.min_pass_rate,
        "require_coverage": opts.coverage.require_coverage,
        "fail_on_survived": gate.fail_on_survived,
    }


def run_verification(project_root, config: ProjectConfig, adapter: BaseAdapter,
                     out, mode: str | None = None, runs: int | None = None,
                     no_mutation: bool = False) -> VerificationResult:
    """metatest verify 总入口。返回完整 VerificationResult（含门禁）。"""
    start = time.monotonic()
    root = Path(project_root)
    opts = config.verification
    mode = mode or opts.mode
    runs = runs if runs is not None else opts.runs
    do_white = mode in ("white", "both")

    result = VerificationResult(
        project_name=config.name,
        mode=mode,
        runs=runs,
        language=config.language,
        test_cmd=config.test_cmd,
    )

    plan = resolve_cases(root, config, out)
    result.case_snapshot = plan.snapshot
    out(f"[verify] 模式 {mode} · runs {runs} · 用例来源 {plan.snapshot.get('source')}")

    # dataset 注入：把 METATEST_CASE_FILE 等并入轮次执行的环境变量
    # （克隆配置 + 新建适配器实例，不改适配器协议、不影响调用方持有的对象）
    if plan.case_env:
        config = copy.deepcopy(config)
        config.env = {**config.env, **plan.case_env}
        adapter = type(adapter)(root, config)

    logs_dir = root / VERIFY_DIR / "logs"
    result.logs_dir = VERIFY_DIR

    # 黑盒 N 轮（white/both 的 N 轮与黑盒共用，both 不重复执行两遍）
    from metatest.core.coverage import _parse_sandbox_artifacts, has_coverage_flags

    own_flags = False
    capture_hook = None
    if do_white and opts.coverage.enabled:
        marker = has_coverage_flags(config.test_cmd)
        explicit_artifacts = bool(opts.coverage.xml or opts.coverage.lcov
                                  or opts.coverage.command)
        if marker and not explicit_artifacts:
            own_flags = True
            capture_hook = (lambda p: _parse_sandbox_artifacts(Path(p), opts.coverage))
            out(f"[coverage] test_cmd 自带覆盖率标记 {marker!r}：复用黑盒轮次产物，"
                "不额外执行")

    rounds, cases, captured = run_case_rounds(
        root, config, adapter, plan, runs, out, logs_dir, capture_artifacts=capture_hook)
    result.rounds = rounds
    result.cases = cases

    # 白盒：覆盖率（与黑盒同一用例快照）
    if do_white and opts.coverage.enabled:
        if own_flags:
            result.coverage = finish_own_flags_coverage(captured, plan, config, out)
        else:
            result.coverage = run_coverage(root, config, adapter, plan, out)
    elif do_white:
        out("[coverage] verification.white_box.coverage.enabled=false，跳过覆盖率")

    # 白盒：变异只跑一轮
    if do_white and opts.mutation.enabled and not no_mutation:
        result.mutation = run_mutation(root, config, adapter, plan, out)
    elif do_white and not opts.mutation.enabled:
        out("[mutation] verification.white_box.mutation.enabled=false，跳过变异")

    # 门禁与退出码优先级（锁定语义）：platform_error → 2；门禁失败 → 1；否则 0
    result.gate = evaluate_verify_gate(config, result)
    result.duration_sec = time.monotonic() - start
    return result


def exit_code_for(result: VerificationResult) -> int:
    """退出码优先级写死：platform_error → 2；门禁失败 → 1；否则 0。"""
    from metatest.exitcodes import EXIT_GATE, EXIT_OK, EXIT_PLATFORM

    if result.platform_errors > 0:
        return EXIT_PLATFORM
    if not result.gate.get("passed", True):
        return EXIT_GATE
    return EXIT_OK
