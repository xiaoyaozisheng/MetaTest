"""metatest doctor（环境诊断）的测试套件。

覆盖：基础诊断各级别、JSON 输出、缓存损坏 WARN 与 --clear-cache、
pytest-cov 级别按上下文（black → WARN / white → FAIL，--strict 只对 FAIL
退出 1）、--probe-run 实测链路（显式 opt-in，JUnit 探测注入可实测通过）。
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE_CFG = (
    "project:\n"
    "  name: doctor-smoke\n"
    "  language: python\n"
    "  test_cmd: 'python -m pytest -q'\n"
    "  test_result_format: junit_xml\n"
    "  source_roots: ['src']\n"
    "  test_roots: ['tests']\n"
    "  timeout_sec: 60\n"
    "  flaky: {enabled: false}\n"
)

GOOD_TEST = "def test_ok():\n    assert True\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text(GOOD_TEST, encoding="utf-8")
    (tmp_path / "metatest.yaml").write_text(BASE_CFG, encoding="utf-8")
    monkeypatch.setenv("METATEST_TRUST_STORE", str(tmp_path / "truststore.json"))
    monkeypatch.delenv("METATEST_ALLOW_COMMANDS", raising=False)
    from metatest.config import grant_trust

    grant_trust(tmp_path / "metatest.yaml")
    return tmp_path


def run_doctor(project: Path, *argv):
    from metatest.cli.main import main

    logs = []
    code = main(["doctor", "--config", str(project / "metatest.yaml"),
                 "--project-root", str(project), *argv], sink=logs.append)
    return code, logs


class TestDoctorBasic:
    def test_levels_and_exit(self, project):
        code, logs = run_doctor(project)
        assert code == 0  # 默认诊断退出码恒 0
        assert any("配置加载" in l and "OK" in l for l in logs)
        assert any("Python 解释器" in l and "OK" in l for l in logs)
        # test_cmd 无 --junitxml → WARN（不盲目强拼；配置的是平台注入，静态检查只提示）
        assert any("JUnit" in l and "WARN" in l for l in logs)
        # coverage.enabled 默认 True 但未配置 command/产物 → WARN（未配置 ≠ FAIL）
        assert any("覆盖率产物链路" in l and "WARN" in l for l in logs)
        assert any("缓存健康度" in l and "OK" in l for l in logs)
        # 无 FAIL → --strict 也不失败（WARN 不失败）
        code2, _ = run_doctor(project, "--strict")
        assert code2 == 0

    def test_json_output(self, project, tmp_path):
        out = tmp_path / "doctor.json"
        code, _ = run_doctor(project, "--json", str(out))
        assert code == 0
        d = json.loads(out.read_text(encoding="utf-8"))
        assert d["schema"] == "metatest/doctor@1"
        ids = [c["id"] for c in d["checks"]]
        assert "config.load" in ids and "cache.health" in ids
        assert all(c["level"] in ("OK", "WARN", "FAIL") for c in d["checks"])

    def test_untrusted_warns_not_fails(self, project):
        from metatest.config import revoke_trust

        revoke_trust(project / "metatest.yaml", project_root=project)
        code, logs = run_doctor(project)
        assert code == 0
        assert any("命令信任状态" in l and "WARN" in l for l in logs)
        assert any("metatest allow" in l for l in logs)  # 修复提示


class TestCacheCheck:
    def _corrupt(self, project):
        (project / ".metatest").mkdir(exist_ok=True)
        (project / ".metatest" / "cache.json").write_text("{broken", encoding="utf-8")

    def test_corrupt_cache_warns(self, project):
        self._corrupt(project)
        code, logs = run_doctor(project)
        assert code == 0
        assert any("缓存健康度" in l and "WARN" in l for l in logs)
        assert any("--clear-cache" in l for l in logs)
        code2, _ = run_doctor(project, "--strict")
        assert code2 == 0  # WARN 不失败

    def test_clear_cache(self, project):
        self._corrupt(project)
        code, logs = run_doctor(project, "--clear-cache")
        assert code == 0
        assert not (project / ".metatest" / "cache.json").exists()
        assert any("已删除" in l or "缓存健康度" in l for l in logs)


class TestPytestCovContext:
    def _simulate_missing_cov(self, monkeypatch):
        from metatest.core import doctor as doc_mod

        real_probe = doc_mod._probe

        def fake_probe(cmd, cwd=None, timeout=30.0):
            if "pytest_cov" in cmd:
                return False, "No module named 'pytest_cov'"
            return real_probe(cmd, cwd=cwd, timeout=timeout)

        monkeypatch.setattr(doc_mod, "_probe", fake_probe)

    def test_black_mode_warns(self, project, monkeypatch):
        self._simulate_missing_cov(monkeypatch)
        code, logs = run_doctor(project)
        assert code == 0
        assert any("pytest-cov" in l and "WARN" in l for l in logs)

    def test_white_mode_fails_with_strict(self, project, monkeypatch):
        self._simulate_missing_cov(monkeypatch)
        (project / "metatest.yaml").write_text(
            BASE_CFG + "verification: {mode: white}\n", encoding="utf-8")
        from metatest.config import grant_trust

        grant_trust(project / "metatest.yaml")
        code, logs = run_doctor(project)
        assert any("pytest-cov" in l and "FAIL" in l for l in logs)
        code2, _ = run_doctor(project, "--strict")
        assert code2 == 2  # 环境 FAIL → 退出码 2（环境问题≠质量结论，与"环境缺失"语义一致）


class TestProbeRun:
    def test_probe_run_detects_junit(self, project):
        """显式 opt-in：沙箱实测 JUnit 链路（探测注入 junit-probe.xml）。"""
        code, logs = run_doctor(project, "--probe-run", "--allow-commands")
        assert code == 0
        assert any("实测运行" in l and "OK" in l for l in logs)
        # 实测通过后，JUnit 输出配置仍是 WARN（未配置），但不升级为 FAIL
        assert not any("JUnit 输出配置" in l and "FAIL" in l for l in logs)

    def test_probe_run_without_trust_skipped(self, project):
        from metatest.config import revoke_trust

        revoke_trust(project / "metatest.yaml", project_root=project)
        code, logs = run_doctor(project, "--probe-run")
        assert code == 0
        assert any("实测运行" in l and "WARN" in l and "跳过" in l for l in logs)
