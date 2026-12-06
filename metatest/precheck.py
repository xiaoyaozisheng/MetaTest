"""启动自检（startup precheck）：把「功能测试 + 自动化 + 接口测试」打成一条命令。

三种使用方式共用同一份判定逻辑：

* ``metatest precheck``：命令行/CI，阻塞执行并给出退出码（0 通过 / 3 失败）；
* ``metatest ui`` / ``MetaTest.exe``：启动时默认在后台跑一遍，结果写到
  ``~/.metatest/precheck_last.json``，控制台顶部横幅与 ``/api/precheck`` 读取它；
* ``scripts/startup_check.py``：可双击、可挂 Windows 计划任务/登录启动。

分组不是另写一套测试，而是把仓库里既有的 pytest 套件按关注点切开：

============  ==========================================================  ==========================
分组           覆盖                                                        来源
============  ==========================================================  ==========================
功能测试       配置解析、变异算子、判定/评分、报告、命令适配器、插件         test_platform / test_regressions
自动化测试     调度引擎、缓存与增量、质量分析、自检、测试映射、策略链       test_platform / test_testmap / test_ecosystem
接口测试       HTTP API 契约、安全边界、任务链路、SSE、解释器绑定           test_web
============  ==========================================================  ==========================

打包成 exe、机器上又找不到含 pytest 的解释器时，降级为「内置 17 个已知答案基准
+ 对自身 HTTP 接口探活」，保证启动自检在纯 exe 环境里依然有覆盖。
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from metatest import __version__

STATE_DIR = Path.home() / ".metatest"
REPORT_PATH = STATE_DIR / "precheck_last.json"
HISTORY_PATH = STATE_DIR / "precheck_history.jsonl"
RUNNING_PATH = STATE_DIR / "precheck_running.json"
LOG_PATH = STATE_DIR / "precheck.log"

DEFAULT_TIMEOUT = 900  # 单组超时（秒）；全量三组在这台机器约 2 分钟

# 每组可含多段（同一文件的不同 -k 选择无法共存，故分段执行后汇总）
GROUPS = (
    {
        "key": "functional",
        "title": "功能测试",
        "desc": "配置/算子/判定/报告/适配器/插件/验证 + 启动自检自身",
        "segments": [
            {
                "files": ["tests/test_platform.py", "tests/test_regressions.py"],
                "expr": ("Config or Classify or Mutator or Junit or Reports or "
                         "CommandAdapter or Plugins or Equivalence or CacheAtomicWrite or "
                         "CacheKey or UnifiedReport or "
                         "BaselineDiagnostics or InitLanguageDetection or "
                         "CacheIncrementalSave or CompileFailErrorCached or JunitDirParse or "
                         "ReportQualityDict or RunPositionalDirAndLock"),
            },
            {"files": ["tests/test_precheck.py"], "expr": None},
            {"files": ["tests/test_verification.py"], "expr": None},
            {"files": ["tests/test_doctor.py"], "expr": None},
            {"files": ["tests/test_java_adapter.py", "tests/test_sandbox.py",
                       "tests/test_unified_report.py", "tests/test_plugin_hardening.py",
                       "tests/test_plugin_security.py", "tests/test_repo_hygiene.py"],
             "expr": None},
        ],
    },
    {
        "key": "automation",
        "title": "自动化测试",
        "desc": "调度引擎/缓存/增量/质量/自检/映射/策略链",
        "segments": [
            {
                "files": ["tests/test_platform.py", "tests/test_testmap.py",
                          "tests/test_ecosystem.py"],
                "expr": ("Engine or Incremental or Quality or SelftestRunner or CLIExitCodes or "
                         "RuleMutator or StrategyChain or FlakyIsolation or TestMap"),
            },
        ],
    },
    {
        "key": "api",
        "title": "接口测试",
        "desc": "HTTP API 契约/安全边界/任务链路/SSE/解释器",
        "segments": [
            {"files": ["tests/test_web.py"], "expr": None},
        ],
    },
)


def group_files(group: dict) -> list:
    """该组涉及的全部测试文件（去重保序）。"""
    files = []
    for segment in group.get("segments", []):
        for name in segment["files"]:
            if name not in files:
                files.append(name)
    return files

_SUMMARY_RE = re.compile(
    r"(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed|deselected)\b"
)
_INTERP_CACHE: dict = {}


# ---------------------------------------------------------------------------
# 环境探测
# ---------------------------------------------------------------------------


def find_tests_root() -> Path | None:
    """定位含 ``tests/test_platform.py`` 的仓库根目录。

    顺序：源码包所在仓库 → exe 所在目录及其上两级（dist/MetaTest.exe → 仓库根）
    → 当前工作目录。找不到就说明是「纯 exe 分发」，走内置基准。
    """
    candidates = [Path(__file__).resolve().parent.parent]
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates += [exe_dir, exe_dir.parent, exe_dir.parent.parent]
    candidates += [Path.cwd(), Path.cwd().parent]
    seen = set()
    for root in candidates:
        try:
            key = str(root.resolve())
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        if (root / "tests" / "test_platform.py").is_file():
            return root
    return None


def _probe_interpreter(exe: str) -> bool:
    """能同时 import pytest 与 yaml 才算可用（测试用 yaml 读配置）。"""
    if exe in _INTERP_CACHE:
        return _INTERP_CACHE[exe]
    try:
        result = subprocess.run(
            [exe, "-c", "import pytest, yaml"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            env=_child_env(),
        )
        ok = result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    _INTERP_CACHE[exe] = ok
    return ok


def find_pytest_interpreter() -> str | None:
    from metatest.adapters.python_adapter import interpreter_candidates

    for exe in interpreter_candidates():
        if _probe_interpreter(exe):
            return exe
    return None


def _child_env() -> dict:
    env = os.environ.copy()
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "NO_COLOR": "1",
        # 防止子进程再触发一次启动自检（接口探活会启动一个控制台）
        "METATEST_PRECHECK": "0",
    })
    return env


def select_groups(keys: str | list | None = None) -> list:
    if not keys:
        return [dict(g) for g in GROUPS]
    wanted = [k.strip() for k in (keys.split(",") if isinstance(keys, str) else keys) if k.strip()]
    chosen = [dict(g) for g in GROUPS if g["key"] in wanted]
    unknown = [k for k in wanted if k not in {g["key"] for g in GROUPS}]
    if unknown:
        raise ValueError(f"未知分组: {', '.join(unknown)}（可选: {', '.join(g['key'] for g in GROUPS)}）")
    return chosen


# ---------------------------------------------------------------------------
# pytest 输出解析
# ---------------------------------------------------------------------------


def parse_pytest_summary(output: str) -> dict:
    """从 pytest 尾部输出里取回通过/失败/跳过数量。"""
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    for line in reversed(lines[-12:]):
        found = _SUMMARY_RE.findall(line)
        if not found:
            continue
        for num, word in found:
            key = "error" if word.startswith("error") else word
            if key in counts:
                counts[key] += int(num)
        if counts["passed"] or counts["failed"] or counts["error"] or counts["skipped"]:
            if " in " in line or "warning" in line or "=" in line:
                break
    return counts


def _last_meaningful_line(output: str) -> str:
    for line in reversed((output or "").splitlines()):
        text = line.strip().strip("=").strip()
        if text and not text.startswith(("(", "!")):
            return text[:200]
    return ""


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------


def _run_segment(segment: dict, root: Path, exe: str, timeout: float,
                 deadline: float) -> dict:
    started = time.monotonic()
    tmp = tempfile.mkdtemp(prefix="metatest-precheck-")
    argv = [
        exe, "-m", "pytest", "-q", "--no-header",
        "-p", "no:cacheprovider",
        f"--basetemp={tmp}",
        *segment["files"],
    ]
    if segment.get("expr"):
        argv += ["-k", segment["expr"]]
    command = " ".join(argv)
    budget = max(1.0, min(timeout, deadline - time.monotonic()))
    popen_kwargs = {}
    if sys.platform != "win32":
        # 自成进程组，超时时才能整组杀（否则 killpg 会连自己一起杀）
        popen_kwargs["start_new_session"] = True
    timed_out = False
    try:
        proc = subprocess.Popen(
            argv, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=_child_env(), text=True, encoding="utf-8", errors="replace",
            **popen_kwargs,
        )
    except OSError as e:
        exit_code = -2
        output = f"无法启动 pytest: {e}"
        duration = round(time.monotonic() - started, 2)
        return {
            "status": "error", "exit_code": exit_code, "passed": 0, "failed": 0,
            "skipped": 0, "total": 0, "duration_sec": duration,
            "reason": output, "command": command, "output_tail": output,
        }

    try:
        output, _ = proc.communicate(timeout=budget)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        from metatest.proc import kill_process_tree

        kill_process_tree(proc.pid)
        try:
            output, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            output, _ = proc.communicate()
        output = (output or "") + "\n运行超时（已终止进程树）"
        exit_code = -1

    duration = round(time.monotonic() - started, 2)
    counts = parse_pytest_summary(output)
    total = sum(counts.values())

    if timed_out:
        status, reason = "error", f"超时（>{int(budget)}s）"
    elif exit_code == 0:
        status, reason = "passed", ""
    elif exit_code == 5 or (total == 0 and exit_code == 0):
        status, reason = "skipped", "未收集到用例"
    elif counts["failed"] or counts["error"] or exit_code == 1:
        status, reason = "failed", _last_meaningful_line(output)
    else:
        status, reason = "error", _last_meaningful_line(output) or f"退出码 {exit_code}"

    return {
        "status": status,
        "exit_code": exit_code,
        "passed": counts["passed"],
        "failed": counts["failed"] + counts["error"],
        "skipped": counts["skipped"],
        "total": total,
        "duration_sec": duration,
        "reason": reason,
        "command": command,
        "output_tail": "\n".join((output or "").strip().splitlines()[-30:]),
    }


def _run_group(group: dict, root: Path, exe: str, timeout: float) -> dict:
    """按段执行并汇总成一条分组结果。"""
    started = time.monotonic()
    deadline = started + timeout
    segments = group.get("segments") or [{"files": group.get("files", []),
                                          "expr": group.get("expr")}]
    results = []
    for segment in segments:
        results.append(_run_segment(segment, root, exe, timeout, deadline))
        if results[-1]["status"] == "error" and "超时" in results[-1]["reason"]:
            break  # 整组预算耗尽，不再起下一段

    statuses = [r["status"] for r in results]
    if "failed" in statuses:
        status = "failed"
    elif "error" in statuses:
        status = "error"
    elif statuses and all(s == "skipped" for s in statuses):
        status = "skipped"
    else:
        status = "passed"

    reason = next((r["reason"] for r in results if r["reason"]), "")
    tails = [r["output_tail"] for r in results if r["output_tail"]]
    return {
        "key": group["key"],
        "title": group["title"],
        "desc": group["desc"],
        "status": status,
        "exit_code": next((r["exit_code"] for r in results
                           if r["status"] in ("failed", "error")), 0),
        "passed": sum(r["passed"] for r in results),
        "failed": sum(r["failed"] for r in results),
        "skipped": sum(r["skipped"] for r in results),
        "total": sum(r["total"] for r in results),
        "duration_sec": round(time.monotonic() - started, 2),
        "reason": reason,
        "command": " ; ".join(r["command"] for r in results),
        "output_tail": "\n".join(tails)[-4000:],
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http_json(url: str, timeout: float = 5.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _api_probe_group(progress=None) -> dict:
    """纯 exe 环境下的接口测试：拉起自身控制台，探活关键 API 后关闭。"""
    started = time.monotonic()
    port = _free_port()
    if getattr(sys, "frozen", False):
        argv = [sys.executable, "--no-browser", "--port", str(port)]
    else:
        argv = [sys.executable, "-m", "metatest.web", "--no-browser", "--port", str(port)]
    proc = None
    checks, failures = [], []
    try:
        proc = subprocess.Popen(
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_child_env(),
        )
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 25
        meta = None
        while time.monotonic() < deadline:
            try:
                meta = _http_json(base + "/api/meta", timeout=2)
                break
            except (urllib.error.URLError, OSError, ValueError):
                time.sleep(0.3)
        if meta is None:
            failures.append("控制台 25s 内未就绪")
        else:
            checks.append("/api/meta")
            if not meta.get("version"):
                failures.append("/api/meta 缺少 version")
            if not meta.get("operators"):
                failures.append("/api/meta 缺少 operators")
            for path in ("/api/browse", "/api/selftest/cases"):
                try:
                    payload = _http_json(base + path)
                    checks.append(path)
                    if path == "/api/selftest/cases" and not payload.get("cases"):
                        failures.append("内置基准为空")
                except (urllib.error.URLError, OSError, ValueError) as e:
                    failures.append(f"{path} 失败: {e}")
            if progress:
                progress(f"[precheck] 接口探活: {'、'.join(checks)}")
    finally:
        if proc is not None and proc.poll() is None:
            from metatest.proc import kill_process_tree

            kill_process_tree(proc.pid)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()

    duration = round(time.monotonic() - started, 2)
    status = "failed" if failures else "passed"
    return {
        "key": "api",
        "title": "接口测试",
        "desc": "打包环境自探活：/api/meta、/api/browse、/api/selftest/cases",
        "status": status,
        "exit_code": 0 if not failures else 1,
        "passed": len(checks) - len(failures) if failures else len(checks),
        "failed": len(failures),
        "skipped": 0,
        "total": len(checks),
        "duration_sec": duration,
        "reason": "；".join(failures),
        "command": " ".join(argv),
        "output_tail": "；".join(failures) if failures else f"探活通过: {'、'.join(checks)}",
    }


def _builtin_groups(progress=None, timeout: float = DEFAULT_TIMEOUT) -> list:
    started = time.monotonic()
    from metatest.selftest.runner import discover_cases, run_selftest

    cases = discover_cases()
    results = run_selftest(cases, progress=progress or (lambda m: None))
    passed = sum(1 for r in results if r.passed)
    skipped = sum(1 for r in results if r.skipped)
    failed = sum(1 for r in results if not r.passed and not r.skipped)
    failures = [r.case_id for r in results if not r.passed and not r.skipped]
    duration = round(time.monotonic() - started, 2)
    builtin = {
        "key": "builtin",
        "title": "内置基准自检",
        "desc": "17 个已知答案基准（必失败/必通过/跳过/超时/弱断言/flaky/必杀死/必存活）",
        "status": "failed" if failed else ("passed" if passed else "skipped"),
        "exit_code": 0 if not failed else 1,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "total": len(results),
        "duration_sec": duration,
        "reason": ("失败: " + "、".join(failures)) if failures else "",
        "command": "metatest selftest（内置）",
        "output_tail": "\n".join(
            f"{'PASS' if r.passed else ('SKIP' if r.skipped else 'FAIL')}  {r.case_id}"
            for r in results
        ),
    }
    groups = [builtin]
    groups.append(_api_probe_group(progress))
    return groups


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z") or time.strftime("%Y-%m-%dT%H:%M:%S")


def build_summary(report: dict) -> str:
    totals = report["totals"]
    groups = report["groups"]
    if report["status"] == "passed":
        extra = f" · {totals['skipped']} 跳过" if totals["skipped"] else ""
        return (f"启动自检通过：{totals['passed']} 用例通过{extra} · "
                f"{totals['duration_sec']}s（{len(groups)} 组）")
    if report["status"] == "skipped":
        return "启动自检未执行：未收集到用例"
    failed_groups = [g["title"] for g in groups if g["status"] in ("failed", "error")]
    if totals["failed"]:
        return (f"启动自检失败：{totals['failed']} 用例失败 / {totals['passed']} 通过"
                f"（{'、'.join(failed_groups) or '未知分组'}）")
    return f"启动自检异常：{'、'.join(failed_groups) or '见明细'}"


def summarize(groups: list, mode: str, root: Path | None, python: str | None,
              duration: float, started_at: str) -> dict:
    totals = {
        "passed": sum(g["passed"] for g in groups),
        "failed": sum(g["failed"] for g in groups),
        "skipped": sum(g["skipped"] for g in groups),
        "total": sum(g["total"] for g in groups),
        "duration_sec": round(duration, 2),
    }
    if any(g["status"] in ("failed", "error") for g in groups):
        status = "failed"
    elif groups and all(g["status"] == "skipped" for g in groups):
        status = "skipped"
    elif not groups:
        status = "skipped"
    else:
        status = "passed"
    report = {
        "schema": 1,
        "version": __version__,
        "mode": mode,
        "status": status,
        "started_at": started_at,
        "finished_at": _now(),
        "duration_sec": round(duration, 2),
        "python": python,
        "tests_root": str(root) if root else None,
        "groups": groups,
        "totals": totals,
    }
    report["summary_line"] = build_summary(report)
    return report


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)


def write_report(report: dict) -> None:
    _write_json(REPORT_PATH, report)
    try:
        HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        with HISTORY_PATH.open("a", encoding="utf-8") as fh:
            slim = {k: report[k] for k in ("status", "mode", "started_at", "finished_at",
                                          "duration_sec", "totals", "summary_line")}
            fh.write(json.dumps(slim, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_last() -> dict | None:
    try:
        return json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def mark_running(payload: dict) -> None:
    _write_json(RUNNING_PATH, payload)


def clear_running() -> None:
    try:
        RUNNING_PATH.unlink()
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    """安全的进程存活判断。

    注意 Windows 上 ``os.kill(pid, 0)`` 不是「探活」而是 TerminateProcess，
    会真的把进程杀掉；这里用 OpenProcess + GetExitCodeProcess 代替。
    """
    if not pid or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True  # 无法判断时不误清标记
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def running_state() -> dict | None:
    """读取「正在运行」标记；进程已消失或超过 2 小时视为过期。"""
    try:
        data = json.loads(RUNNING_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    started = data.get("started_ts") or 0
    if time.time() - float(started) > 7200:
        clear_running()
        return None
    pid = data.get("pid")
    if pid and not _pid_alive(int(pid)):
        clear_running()
        return None
    return data


# ---------------------------------------------------------------------------
# 对外主函数
# ---------------------------------------------------------------------------


def run_precheck(groups: str | list | None = None, timeout: float = DEFAULT_TIMEOUT,
                 progress=None, write: bool = True, log: bool = True) -> dict:
    """执行启动自检并返回报告（同 ``precheck_last.json`` 结构）。"""
    progress = progress or (lambda msg: None)
    started_at = _now()
    started = time.monotonic()
    selected = select_groups(groups)
    root = find_tests_root()
    exe = find_pytest_interpreter() if root else None

    if write:
        mark_running({
            "pid": os.getpid(),
            "started_ts": time.time(),
            "started_at": started_at,
            "groups": [g["key"] for g in selected],
            "mode": "pytest" if (root and exe) else "builtin",
        })

    lines: list = []

    def emit(message: str) -> None:
        lines.append(message)
        progress(message)

    try:
        if root and exe:
            mode = "pytest"
            emit(f"[precheck] 启动自检（pytest）：{', '.join(g['title'] for g in selected)}"
                 f" · 解释器 {exe} · 仓库 {root}")
            group_results = []
            for index, group in enumerate(selected, 1):
                emit(f"[precheck] [{index}/{len(selected)}] {group['title']} 运行中…")
                result = _run_group(group, root, exe, timeout)
                group_results.append(result)
                icon = {"passed": "✓", "failed": "✗", "skipped": "-", "error": "!"}[result["status"]]
                detail = (f"{result['passed']} passed"
                          + (f" · {result['failed']} failed" if result["failed"] else "")
                          + (f" · {result['skipped']} skipped" if result["skipped"] else ""))
                emit(f"[precheck] [{index}/{len(selected)}] {group['title']} {icon} "
                     f"{detail}（{result['duration_sec']}s）"
                     + (f" ← {result['reason']}" if result["reason"] else ""))
        else:
            mode = "builtin"
            reason = "未找到 pytest 套件" if not root else "没有装了 pytest 的解释器"
            emit(f"[precheck] {reason}，降级为内置基准自检 + 接口探活")
            group_results = _builtin_groups(progress=emit, timeout=timeout)

        duration = time.monotonic() - started
        report = summarize(group_results, mode, root, exe, duration, started_at)
        emit(f"[precheck] {report['summary_line']}")
        if write:
            write_report(report)
            if log:
                try:
                    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
                    LOG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
                except OSError:
                    pass
        return report
    finally:
        if write:
            clear_running()


def exit_code_for(report: dict) -> int:
    from metatest.exitcodes import EXIT_OK, EXIT_PLATFORM, EXIT_SELFTEST

    if report["status"] == "passed":
        return EXIT_OK
    if report["status"] == "skipped":
        return EXIT_PLATFORM
    return EXIT_SELFTEST
