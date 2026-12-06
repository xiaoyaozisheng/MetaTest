"""metatest doctor：运行时环境诊断。

precheck 检查配置合法性，doctor 检查"配置之外"的卡点：解释器/编译器、
pytest-cov、JUnit XML 产出、覆盖率产物链路、缓存健康度。每项给出
OK / WARN / FAIL 与修复命令；--strict 时任一 FAIL → 退出码 2（平台/环境错误，
环境问题不是质量结论；WARN 不失败）。

只读探测为主。--probe-run 显式 opt-in 时在一次性沙箱里实跑一次基线测试，
验证 JUnit / 覆盖率产物链路：probe 使用最小环境白名单（不继承会话中的
敏感变量），沙箱用后即删，不在工作区留下产物。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from metatest.config import ProjectConfig
from metatest.junit import extract_junit_path, parse_junit
from metatest.proc import run_command

OK, WARN, FAIL = "OK", "WARN", "FAIL"

# probe-run 执行用户测试命令时的最小环境白名单。
# 有意不继承完整 os.environ：会话里可能带着令牌/密钥，诊断不应把它们
# 泄漏进被测项目的测试进程。缺 PATH/SYSTEMROOT 等进程基本起不来，故白名单保留。
_PROBE_ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR",
    "TEMP", "TMP", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA",
    "LANG", "LC_ALL", "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE",
)

_PROBE_JUNIT_NAME = "junit-probe.xml"


@dataclass
class Check:
    id: str
    title: str
    level: str
    detail: str = ""
    fix: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title, "level": self.level,
            "detail": self.detail, "fix": self.fix,
        }


def _probe(cmd: str, cwd=None, timeout: float = 30.0) -> tuple:
    """探测命令是否可执行；返回 (exit_code==0, 合并输出末行)。"""
    try:
        proc = run_command(cmd, cwd=cwd or tempfile.gettempdir(), timeout=timeout)
        lines = [ln.strip() for ln in (proc.output or "").splitlines() if ln.strip()]
        return proc.exit_code == 0, (lines[-1][:120] if lines else "")
    except Exception as e:  # 探测本身不应崩
        return False, str(e)[:120]


def _clean_env() -> dict:
    return {k: v for k, v in os.environ.items() if k in _PROBE_ENV_ALLOWLIST}


def _is_whitebox(cfg: ProjectConfig) -> bool:
    """verify 是否会真正采集覆盖率（pytest-cov 视为必需项的上下文）。

    注意 coverage.enabled 默认 True，但 black 模式下不采集——只有
    white/both 且 enabled 才算。"""
    mode = getattr(cfg.verification, "mode", "black")
    cov_enabled = getattr(getattr(cfg.verification, "coverage", None), "enabled", False)
    return mode in ("white", "both") and bool(cov_enabled)


def _python_exe(cfg: ProjectConfig, project_root: Path) -> str | None:
    """项目配置口径的解释器：用户绑定 > 能 import pytest 的候选。"""
    from metatest.adapters.python_adapter import test_interpreter

    return test_interpreter(project_root)


def run_doctor(config_path, project_root=None, probe_run: bool = False,
               allow_commands: bool = False, out=None) -> tuple:
    """执行全部诊断。返回 (checks, cfg)；cfg=None 表示配置加载失败。"""
    from metatest.config import load_config
    from metatest.errors import ConfigError

    checks: list = []

    # 1. 配置加载 + 信任状态
    try:
        cfg = load_config(config_path, project_root=project_root)
        root = cfg.resolve_root()
        checks.append(Check("config.load", "配置加载", OK, f"{cfg.config_path}（{cfg.language}）"))
        from metatest.config import commands_allowed

        if commands_allowed(cfg, allow_commands):
            checks.append(Check("config.trust", "命令信任状态", OK, "配置中的命令已获信任"))
        else:
            checks.append(Check(
                "config.trust", "命令信任状态", WARN,
                "metatest.yaml 中的命令默认不执行（信任不来自仓库内容）",
                fix="metatest allow  # 或 METATEST_ALLOW_COMMANDS=1",
            ))
    except ConfigError as e:
        checks.append(Check("config.load", "配置加载", FAIL, str(e)))
        return checks, None

    # 2. 语言工具链（只查配置语言，避免噪音）
    checks.extend(_toolchain_checks(cfg, root))

    # 3. JUnit 产出 + 覆盖率链路（静态判断；probe-run 后升级为实测）
    probe_result = None
    if probe_run:
        if not commands_allowed(cfg, allow_commands):
            checks.append(Check(
                "probe.run", "实测运行（--probe-run）", WARN,
                "配置未获信任，跳过实测",
                fix="metatest allow 后重试 --probe-run",
            ))
        else:
            probe_result = _probe_run(cfg, root, checks)
    checks.extend(_junit_checks(cfg, probe_result))
    checks.extend(_coverage_checks(cfg, root, probe_result, probe_run))

    # 4. 缓存健康度
    checks.append(_cache_check(cfg, root))
    return checks, cfg


def _toolchain_checks(cfg: ProjectConfig, root: Path) -> list:
    checks = []
    if cfg.language == "python":
        exe = _python_exe(cfg, root)
        if not exe:
            checks.append(Check(
                "toolchain.python", "Python 解释器", FAIL,
                "找不到能 import pytest 的解释器（多 Python 环境常见）",
                fix="用 metatest interp bind <解释器路径> 为本项目绑定解释器",
            ))
            return checks
        quoted = f'"{exe}"' if " " in exe else exe
        ok, ver = _probe(f'{quoted} -c "import pytest; print(pytest.__version__)"')
        if ok:
            checks.append(Check("toolchain.python", "Python 解释器", OK, f"{exe}（pytest {ver}）"))
        else:
            checks.append(Check(
                "toolchain.python", "Python 解释器", FAIL,
                f"{exe} 无法 import pytest：{ver}",
                fix=f'{quoted} -m pip install pytest',
            ))
        # pytest-cov：级别按上下文——verify 白盒必需 → FAIL；否则 WARN
        ok, ver = _probe(f'{quoted} -c "import pytest_cov; print(pytest_cov.__version__)"')
        level = FAIL if _is_whitebox(cfg) else WARN
        if ok:
            checks.append(Check("toolchain.pytest_cov", "pytest-cov", OK, f"v{ver}"))
        else:
            checks.append(Check(
                "toolchain.pytest_cov", "pytest-cov", level,
                "未安装" + ("（verify 白盒覆盖率必需）" if level == FAIL else "（verify 白盒覆盖率将 N/A）"),
                fix=f'{quoted} -m pip install pytest-cov  # 用项目配置的解释器，避免装错环境',
            ))
    elif cfg.language == "java":
        ok, ver = _probe("javac -version")  # javac 版本打印到 stderr，run_command 合并捕获
        if ok:
            checks.append(Check("toolchain.javac", "javac", OK, ver))
        else:
            checks.append(Check("toolchain.javac", "javac", FAIL, "javac 不可用或不在 PATH",
                                fix="安装 JDK 并确认 javac 在 PATH 中"))
        ok, ver = _probe("java -version")
        checks.append(Check("toolchain.java", "java", OK if ok else FAIL, ver or "不可用"))
    elif cfg.language == "c":
        ok, ver = _probe("gcc --version")
        if ok:
            checks.append(Check("toolchain.gcc", "gcc", OK, ver))
        else:
            checks.append(Check("toolchain.gcc", "gcc", FAIL, "gcc 不可用或不在 PATH",
                                fix="安装 MinGW/gcc 并确认在 PATH 中（Windows 也可配 MSVC 的 cl）"))
    return checks


def _junit_checks(cfg: ProjectConfig, probe_result) -> list:
    checks = []
    if getattr(cfg, "test_result_format", "junit_xml") == "exit_code":
        checks.append(Check(
            "junit.format", "测试结果格式", WARN,
            "test_result_format=exit_code：无用例级 pass/fail，黑盒降级为套件级统计",
            fix="test_cmd 产出 JUnit XML 并配 test_result_format: junit_xml",
        ))
        return checks
    configured = extract_junit_path(cfg.test_cmd, "")
    if configured:
        checks.append(Check("junit.output", "JUnit 输出配置", OK, f"test_cmd 已配置输出: {configured}"))
    else:
        # 不建议盲目强拼 --junitxml（可能与用户已有参数冲突）：只提示，probe 后才升级 FAIL
        level = FAIL if (probe_result and probe_result.get("junit_ok") is False) else WARN
        detail = ("实测未产出/解析失败" if level == FAIL else
                  "test_cmd 未检测到 JUnit 输出参数（--junitxml= 等）")
        checks.append(Check(
            "junit.output", "JUnit 输出配置", level, detail,
            fix="test_cmd 加 --junitxml=<路径>（或改用 CTest/JUnit 输出）",
        ))
    if probe_result and probe_result.get("junit_ok") is False and configured:
        checks.append(Check(
            "junit.probe", "JUnit 实测", FAIL,
            f"实测后 {configured} 不存在或解析失败（exit={probe_result.get('exit_code')}）",
            fix="确认输出路径相对项目根、测试命令能正常执行",
        ))
    return checks


def _coverage_checks(cfg: ProjectConfig, root: Path, probe_result, probe_run: bool) -> list:
    from metatest.core.coverage import DEFAULT_COVERAGE_XML, DEFAULT_LCOV

    cov = getattr(cfg.verification, "coverage", None)
    if cov is None or not getattr(cov, "enabled", False):
        return [Check("coverage.config", "覆盖率配置", OK, "verify 覆盖率未启用，跳过")]
    if getattr(cov, "command", None):
        return [Check("coverage.config", "覆盖率配置", OK, f"coverage.command 已配置: {cov.command}")]
    xml = cov.xml or DEFAULT_COVERAGE_XML
    lcov = cov.lcov or DEFAULT_LCOV
    for rel in (xml, lcov):
        if (root / rel).exists():
            return [Check("coverage.config", "覆盖率配置", OK, f"已配置产物路径且存在: {rel}")]
    if probe_result is not None:
        if probe_result.get("coverage_artifact"):
            return [Check("coverage.chain", "覆盖率产物链路", OK,
                          f"实测产出 {probe_result['coverage_artifact']}")]
        return [Check(
            "coverage.chain", "覆盖率产物链路", FAIL,
            "实测运行后仍无 coverage.xml / lcov.info",
            fix="配置 verification.white_box.coverage.command（如 pytest --cov=src --cov-report=xml）",
        )]
    return [Check(
        "coverage.chain", "覆盖率产物链路", WARN,
        "coverage.command 未配置且项目根下无现成产物（路径按项目根解析）",
        fix="配置 coverage.command，或用 --probe-run 实测产物链路",
    )]


def _probe_run(cfg: ProjectConfig, root: Path, checks: list) -> dict:
    """一次性沙箱实测基线：最小环境白名单 + 临时沙箱 + 用后即删。"""
    from metatest.core.sandbox import Sandbox

    result = {"exit_code": None, "junit_ok": None, "coverage_artifact": None}
    cmd = cfg.test_cmd
    if cfg.language == "python":
        from metatest.adapters.python_adapter import resolve_python_command

        cmd = resolve_python_command(cmd, project_root=root)
        if not extract_junit_path(cmd, ""):
            # 探测注入（仅本次诊断使用，不改用户配置；已配置输出时不覆盖）
            cmd = f"{cmd} --junitxml={_PROBE_JUNIT_NAME}"
    checks.append(Check("probe.run", "实测运行（--probe-run）", OK, f"{cmd}"))
    try:
        with Sandbox.create(root, cfg.sandbox.copy_exclude, keep=False) as sb:
            proc = run_command(cmd, cwd=sb.path, timeout=cfg.timeout_sec,
                               env_extra=_clean_env())
            result["exit_code"] = proc.exit_code
            # JUnit：配置路径优先，探测注入名兜底
            configured = extract_junit_path(cfg.test_cmd, "")
            for rel in ([configured, _PROBE_JUNIT_NAME] if configured else [_PROBE_JUNIT_NAME]):
                if rel and (sb.path / rel).exists():
                    try:
                        parse_junit(sb.path / rel)
                        result["junit_ok"] = True
                        result["junit_used"] = rel
                        break
                    except Exception:
                        result["junit_ok"] = False
            if result["junit_ok"] is None:
                result["junit_ok"] = False
            # 覆盖率产物探测
            from metatest.core.coverage import DEFAULT_COVERAGE_XML, DEFAULT_LCOV

            cov = cfg.verification.coverage
            for rel in (cov.xml or DEFAULT_COVERAGE_XML, cov.lcov or DEFAULT_LCOV):
                if (sb.path / rel).exists():
                    result["coverage_artifact"] = rel
                    break
    except Exception as e:
        result["junit_ok"] = False
        result["error"] = str(e)[:200]
    return result


def _cache_check(cfg: ProjectConfig, root: Path) -> Check:
    cache_json = root / cfg.cache.dir / "cache.json"
    if not cache_json.exists():
        return Check("cache.health", "缓存健康度", OK, "无缓存文件（首次运行）")
    try:
        data = json.loads(cache_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Check("cache.health", "缓存健康度", WARN, "cache.json 解析失败（可能被并发写坏）",
                     fix="metatest doctor --clear-cache")
    from metatest.core.cache import _CACHE_VERSION

    if data.get("version") != _CACHE_VERSION:
        return Check("cache.health", "缓存健康度", WARN,
                     f"缓存版本不兼容（文件 v{data.get('version')} ≠ 当前 v{_CACHE_VERSION}）",
                     fix="metatest doctor --clear-cache")
    n = len(data.get("entries", {}))
    size_kb = cache_json.stat().st_size / 1024
    return Check("cache.health", "缓存健康度", OK, f"{n} 条判定 · {size_kb:.0f} KB")


def clear_cache(cfg: ProjectConfig, root: Path) -> str:
    """删除缓存文件；返回说明文本。"""
    cache_json = root / cfg.cache.dir / "cache.json"
    progress = root / cfg.cache.dir / "progress.json"
    removed = []
    for p in (cache_json, progress):
        if p.exists():
            p.unlink()
            removed.append(p.name)
    return "已删除: " + "、".join(removed) if removed else "无缓存文件可删"


def summarize(checks: list) -> tuple:
    n_fail = sum(1 for c in checks if c.level == FAIL)
    n_warn = sum(1 for c in checks if c.level == WARN)
    return n_fail, n_warn
