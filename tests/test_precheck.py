"""启动自检（precheck）的单元测试：解析、分组、报告落盘、降级路径。

不在这里跑真实 pytest 套件（那会嵌套整套测试、非常慢）——
真实链路用 `metatest precheck` / `scripts/startup_check.py` 验证。
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from metatest import precheck  # noqa: E402


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    """把报告/历史/运行标记全部重定向到临时目录，避免污染用户目录。"""
    monkeypatch.setattr(precheck, "STATE_DIR", tmp_path)
    monkeypatch.setattr(precheck, "REPORT_PATH", tmp_path / "precheck_last.json")
    monkeypatch.setattr(precheck, "HISTORY_PATH", tmp_path / "precheck_history.jsonl")
    monkeypatch.setattr(precheck, "RUNNING_PATH", tmp_path / "precheck_running.json")
    monkeypatch.setattr(precheck, "LOG_PATH", tmp_path / "precheck.log")
    return tmp_path


def fake_group(key="functional", status="passed", passed=10, failed=0, skipped=0, reason=""):
    return {
        "key": key, "title": key, "desc": "", "status": status,
        "exit_code": 0 if status == "passed" else 1,
        "passed": passed, "failed": failed, "skipped": skipped,
        "total": passed + failed + skipped, "duration_sec": 1.5,
        "reason": reason, "command": "pytest", "output_tail": "",
    }


class TestParseSummary:
    @pytest.mark.parametrize("line,expected", [
        ("115 passed, 3 skipped in 62.31s", {"passed": 115, "skipped": 3}),
        ("1 failed, 114 passed in 9.1s", {"passed": 114, "failed": 1}),
        ("2 errors in 0.4s", {"error": 2}),
        ("no tests ran in 0.01s", {}),
    ])
    def test_counts(self, line, expected):
        counts = precheck.parse_pytest_summary(f"header\n{line}\n")
        for key, value in expected.items():
            assert counts[key] == value
        if not expected:
            assert sum(counts.values()) == 0

    def test_ignores_warning_lines(self):
        output = "collected 3 items\n3 passed, 1 warning in 0.2s\n"
        assert precheck.parse_pytest_summary(output)["passed"] == 3


class TestGroups:
    def test_select_all(self):
        assert [g["key"] for g in precheck.select_groups()] == ["functional", "automation", "api"]

    def test_select_subset(self):
        assert [g["key"] for g in precheck.select_groups("api,functional")] == ["functional", "api"]

    def test_unknown_group(self):
        with pytest.raises(ValueError):
            precheck.select_groups("api,nope")

    def test_groups_cover_repo_suite(self):
        """三组覆盖仓库全部测试文件，防止新增测试被启动自检漏掉。"""
        all_files = {f for g in precheck.GROUPS for f in precheck.group_files(g)}
        for test_file in (ROOT / "tests").glob("test_*.py"):
            assert f"tests/{test_file.name}" in all_files, f"{test_file.name} 未纳入自检分组"
        assert precheck.find_tests_root() == ROOT


class TestRunPrecheck:
    def test_pytest_mode_writes_report(self, isolated_state, monkeypatch):
        monkeypatch.setattr(precheck, "find_tests_root", lambda: ROOT)
        monkeypatch.setattr(precheck, "find_pytest_interpreter", lambda: "python")
        monkeypatch.setattr(precheck, "_run_group",
                            lambda group, root, exe, timeout: fake_group(group["key"]))

        report = precheck.run_precheck(progress=lambda m: None)
        assert report["status"] == "passed"
        assert report["mode"] == "pytest"
        assert report["totals"]["passed"] == 30
        assert "启动自检通过" in report["summary_line"]
        assert precheck.exit_code_for(report) == 0

        saved = json.loads((isolated_state / "precheck_last.json").read_text(encoding="utf-8"))
        assert saved["status"] == "passed"
        assert len(saved["groups"]) == 3
        assert not (isolated_state / "precheck_running.json").exists()
        history = (isolated_state / "precheck_history.jsonl").read_text(encoding="utf-8").strip()
        assert json.loads(history)["status"] == "passed"

    def test_failure_exit_code(self, isolated_state, monkeypatch):
        monkeypatch.setattr(precheck, "find_tests_root", lambda: ROOT)
        monkeypatch.setattr(precheck, "find_pytest_interpreter", lambda: "python")

        def runner(group, root, exe, timeout):
            if group["key"] == "api":
                return fake_group("api", "failed", passed=20, failed=4, reason="4 failed")
            return fake_group(group["key"])

        monkeypatch.setattr(precheck, "_run_group", runner)
        report = precheck.run_precheck(progress=lambda m: None)
        assert report["status"] == "failed"
        assert report["totals"]["failed"] == 4
        assert "启动自检失败" in report["summary_line"]
        assert precheck.exit_code_for(report) == 3

    def test_subset_groups(self, isolated_state, monkeypatch):
        monkeypatch.setattr(precheck, "find_tests_root", lambda: ROOT)
        monkeypatch.setattr(precheck, "find_pytest_interpreter", lambda: "python")
        monkeypatch.setattr(precheck, "_run_group",
                            lambda group, root, exe, timeout: fake_group(group["key"]))
        report = precheck.run_precheck(groups="api", progress=lambda m: None)
        assert [g["key"] for g in report["groups"]] == ["api"]

    def test_builtin_fallback(self, isolated_state, monkeypatch):
        monkeypatch.setattr(precheck, "find_tests_root", lambda: None)
        monkeypatch.setattr(precheck, "_builtin_groups",
                            lambda progress=None, timeout=0: [
                                fake_group("builtin", passed=17),
                                fake_group("api", passed=3),
                            ])
        report = precheck.run_precheck(progress=lambda m: None)
        assert report["mode"] == "builtin"
        assert report["status"] == "passed"
        assert report["totals"]["passed"] == 20

    def test_no_write(self, isolated_state, monkeypatch):
        monkeypatch.setattr(precheck, "find_tests_root", lambda: ROOT)
        monkeypatch.setattr(precheck, "find_pytest_interpreter", lambda: "python")
        monkeypatch.setattr(precheck, "_run_group",
                            lambda group, root, exe, timeout: fake_group(group["key"]))
        precheck.run_precheck(write=False, progress=lambda m: None)
        assert not (isolated_state / "precheck_last.json").exists()


class TestRunningMarker:
    def test_roundtrip(self, isolated_state):
        precheck.mark_running({"pid": os.getpid(), "started_ts": time.time(), "groups": ["api"]})
        state = precheck.running_state()
        assert state and state["groups"] == ["api"]
        precheck.clear_running()
        assert precheck.running_state() is None

    def test_stale_marker_ignored(self, isolated_state):
        precheck.mark_running({"pid": 0, "started_ts": time.time() - 7201})
        assert precheck.running_state() is None
        assert not (isolated_state / "precheck_running.json").exists()

    def test_dead_pid_clears_marker(self, isolated_state):
        # Windows 上绝不能用 os.kill(pid, 0) 探活（那会真的杀进程）
        precheck.mark_running({"pid": 999999, "started_ts": time.time()})
        assert precheck.running_state() is None

    def test_pid_alive(self):
        assert precheck._pid_alive(os.getpid())
        assert not precheck._pid_alive(0)
        assert not precheck._pid_alive(999999)


def test_find_tests_root_from_repo():
    assert (precheck.find_tests_root() / "tests" / "test_platform.py").is_file()
