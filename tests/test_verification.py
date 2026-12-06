"""metatest verify（黑盒/白盒验证）的测试套件。

覆盖：配置解析校验、覆盖率模块（标记检测/产物解析/文件过滤）、用例来源解析
（suite/dir/file/list/dataset）、黑盒 N 轮聚合与失败原因、白盒覆盖率（注入额外
执行 / own-flags 复用 / N/A 降级与 require_coverage）、变异（一轮、fail_on_survived）、
门禁与退出码优先级（platform_error → 2；门禁失败 → 1；否则 0）。
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from metatest.config import load_config  # noqa: E402
from metatest.errors import ConfigError  # noqa: E402

requires_cov = pytest.mark.skipif(
    importlib.util.find_spec("pytest_cov") is None,
    reason="需要 pytest-cov（pip install pytest-cov）才能采集覆盖率",
)


# ---------------------------------------------------------------------------
# fixtures 与工具
# ---------------------------------------------------------------------------

GOOD_SRC = {
    "src/calc.py": (
        "def add(a, b):\n"
        "    if a > b:\n"
        "        return a + b\n"
        "    return a + b\n"
    ),
    "tests/test_calc.py": (
        "from calc import add\n"
        "\n"
        "\n"
        "def test_add_ok():\n"
        "    assert add(2, 3) == 5\n"
        "\n"
        "\n"
        "def test_add_neg():\n"
        "    assert add(-1, 1) == 0\n"
    ),
    "conftest.py": (
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).parent / 'src'))\n"
    ),
    "cases.txt": "tests/test_calc.py::test_add_ok\ntests/test_calc.py::test_add_neg\n",
    "cases.yaml": (
        "- id: two_three\n"
        "  input: {a: 2, b: 3}\n"
        "  expect: 5\n"
        "- id: neg_one\n"
        "  input: {a: -1, b: 1}\n"
        "  expect: 0\n"
    ),
}

BAD_TEST = (
    "from calc import add\n"
    "\n"
    "\n"
    "def test_add_ok():\n"
    "    assert add(2, 3) == 5\n"
    "\n"
    "\n"
    "def test_add_bad():\n"
    "    assert add(2, 2) == 5  # 刻意失败\n"
)

BASE_CFG = (
    "project:\n"
    "  name: verify-smoke\n"
    "  language: python\n"
    "  test_cmd: 'python -m pytest -q'\n"
    "  test_result_format: junit_xml\n"
    "  source_roots: ['src']\n"
    "  test_roots: ['tests']\n"
    "  parallelism: 2\n"
    "  timeout_sec: 60\n"
    "  flaky: {enabled: false}\n"
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    """全通过的小项目 + 隔离的信任存储。"""
    for rel, content in GOOD_SRC.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    (tmp_path / "metatest.yaml").write_text(BASE_CFG, encoding="utf-8")
    monkeypatch.setenv("METATEST_TRUST_STORE", str(tmp_path / "truststore.json"))
    monkeypatch.delenv("METATEST_ALLOW_COMMANDS", raising=False)
    monkeypatch.delenv("METATEST_VERIFY_MODE", raising=False)
    monkeypatch.delenv("METATEST_VERIFY_RUNS", raising=False)
    from metatest.config import grant_trust

    grant_trust(tmp_path / "metatest.yaml")
    return tmp_path


def make_failing(project: Path) -> None:
    (project / "tests" / "test_calc.py").write_text(BAD_TEST, encoding="utf-8")


def make_untested(project: Path) -> None:
    (project / "src" / "extra.py").write_text(
        "def never_called(x):\n    return x * 2\n", encoding="utf-8")


def run_cli(project: Path, *argv):
    """进程内跑 metatest verify，返回 (退出码, 日志列表)。"""
    from metatest.cli.main import main

    logs = []
    code = main(["verify", "--config", str(project / "metatest.yaml"),
                 "--project-root", str(project), *argv], sink=logs.append)
    return code, logs


def read_verify_json(project: Path) -> dict:
    return json.loads(
        (project / ".metatest" / "verify" / "verify.json").read_text(encoding="utf-8"))


def write_cfg(project: Path, extra: str) -> None:
    (project / "metatest.yaml").write_text(BASE_CFG + extra, encoding="utf-8")


# ---------------------------------------------------------------------------
# 配置解析与校验（错误信息含字段路径）
# ---------------------------------------------------------------------------


class TestConfigParsing:
    def _load(self, tmp_path, extra):
        p = tmp_path / "metatest.yaml"
        p.write_text(BASE_CFG + extra, encoding="utf-8")
        return load_config(p, project_root=tmp_path)

    def test_defaults_without_block(self, tmp_path):
        v = self._load(tmp_path, "").verification
        assert v.mode == "black" and v.runs == 1 and v.cases.source == "suite"
        assert v.sandbox_per_run is True and v.gate.max_failures == 0
        assert v.gate.fail_on_survived is False and v.coverage.require_coverage is False

    def test_full_block(self, tmp_path):
        v = self._load(tmp_path, (
            "verification:\n"
            "  mode: both\n"
            "  runs: 3\n"
            "  sandbox_per_run: false\n"
            "  cases: {source: dataset, dataset: cases.yaml, seed: 42}\n"
            "  target: {code: ['src/calc.py'], runtime: 'http://127.0.0.1:9'}\n"
            "  white_box:\n"
            "    coverage: {min_line: 80, min_branch: 50, require_coverage: true}\n"
            "    mutation: {enabled: true, operators: [relational]}\n"
            "  gate: {max_failures: 2, min_pass_rate: 90, fail_on_survived: true}\n"
        )).verification
        assert v.mode == "both" and v.runs == 3 and v.sandbox_per_run is False
        assert v.cases.source == "dataset" and v.cases.seed == 42
        assert v.target.code == ["src/calc.py"]
        assert v.coverage.min_line == 80 and v.coverage.require_coverage is True
        assert v.mutation.operators == ["relational"]
        assert v.gate.fail_on_survived is True

    @pytest.mark.parametrize("extra,field", [
        ("verification: {mode: bogus}", "verification.mode"),
        ("verification: {runs: 0}", "verification.runs"),
        ("verification: {cases: {source: bogus}}", "verification.cases.source"),
        ("verification: {cases: {source: list}}", "verification.cases.ids_file"),
        ("verification: {cases: {source: dataset}}", "verification.cases.dataset"),
        ("verification: {cases: {source: dir}}", "verification.cases.paths"),
        ("verification: {white_box: {coverage: {min_line: 150}}}",
         "verification.white_box.coverage.min_line"),
        ("verification: {gate: {min_pass_rate: 120}}", "verification.gate.min_pass_rate"),
        ("verification: {gate: {max_failures: -1}}", "verification.gate.max_failures"),
    ])
    def test_invalid_values_report_field_path(self, tmp_path, extra, field):
        with pytest.raises(ConfigError) as exc:
            self._load(tmp_path, extra)
        assert field in str(exc.value)

    def test_env_overrides(self, tmp_path, monkeypatch):
        monkeypatch.setenv("METATEST_VERIFY_MODE", "both")
        monkeypatch.setenv("METATEST_VERIFY_RUNS", "4")
        v = self._load(tmp_path, "").verification
        assert v.mode == "both" and v.runs == 4

    def test_env_mode_invalid(self, tmp_path, monkeypatch):
        monkeypatch.setenv("METATEST_VERIFY_MODE", "sideways")
        with pytest.raises(ConfigError):
            self._load(tmp_path, "")


# ---------------------------------------------------------------------------
# 覆盖率模块
# ---------------------------------------------------------------------------


class TestCoverageModule:
    def test_marker_detection(self):
        from metatest.core.coverage import has_coverage_flags

        assert has_coverage_flags("pytest --cov=src") == "--cov"
        assert has_coverage_flags("pytest --coverage") == "--coverage"
        assert has_coverage_flags("gcc -coverage") == "-coverage"
        assert has_coverage_flags("coverage run -m pytest") == "coverage run"
        assert has_coverage_flags("nosetests --with-coverage") == "--with-coverage"
        assert has_coverage_flags("python -m pytest -q") is None
        assert has_coverage_flags("python -m unittest") is None

    def test_parse_cobertura(self, tmp_path):
        from metatest.core.coverage import parse_cobertura

        p = tmp_path / "coverage.xml"
        p.write_text(
            '<?xml version="1.0" ?>'
            '<coverage line-rate="0.75" branch-rate="0.5">'
            '<classes><class filename="src/calc.py" line-rate="0.8" branch-rate="0.5">'
            '<lines><line number="1" hits="1"/><line number="2" hits="1"/>'
            '<line number="3" hits="0"/><line number="4" hits="1"/>'
            '<line number="5" hits="0"/></lines>'
            "</class></classes></coverage>", encoding="utf-8")
        doc = parse_cobertura(p)
        f = doc["files"]["src/calc.py"]
        assert f["line_rate"] == 0.8 and f["lines_total"] == 5 and f["lines_covered"] == 3
        assert doc["line_rate"] == 0.75 and doc["branch_rate"] == 0.5

    def test_parse_lcov(self, tmp_path):
        from metatest.core.coverage import parse_lcov

        p = tmp_path / "lcov.info"
        p.write_text(
            "SF:src/calc.py\nLF:10\nLH:8\nBRF:6\nBRH:4\nend_of_record\n"
            "SF:/abs/root/src/main.py\nLF:4\nLH:2\nend_of_record\n", encoding="utf-8")
        doc = parse_lcov(p)
        assert abs(doc["files"]["src/calc.py"]["line_rate"] - 0.8) < 1e-9
        assert abs(doc["files"]["src/calc.py"]["branch_rate"] - 4 / 6) < 1e-9
        # 绝对路径尽力转相对
        assert "src/main.py" in doc["files"]

    def test_cov_paths_file_to_parent(self):
        from metatest.core.coverage import cov_paths_for

        assert cov_paths_for(["src/calc.py", "src/service/*.py", "tests"], ["src"]) == \
            ["src", "src/service", "tests"]
        assert cov_paths_for(None, ["src"]) == ["src"]

    def test_filter_coverage_doc_recomputes_overall(self):
        from metatest.core.coverage import filter_coverage_doc

        doc = {"available": True, "line_rate": None, "branch_rate": None, "files": {
            "src/calc.py": {"line_rate": 1.0, "branch_rate": None,
                            "lines_total": 10, "lines_covered": 10},
            "src/extra.py": {"line_rate": 0.0, "branch_rate": None,
                             "lines_total": 10, "lines_covered": 0},
        }}
        out = filter_coverage_doc(doc, ["src/calc.py"])
        assert set(out["files"]) == {"src/calc.py"}
        assert out["line_rate"] == 1.0

    def test_filter_keep_all_when_no_match(self):
        from metatest.core.coverage import filter_coverage_doc

        doc = {"available": True, "line_rate": 0.5, "branch_rate": None,
               "files": {"src/x.py": {"line_rate": 0.5, "branch_rate": None,
                                      "lines_total": 2, "lines_covered": 1}}}
        out = filter_coverage_doc(doc, ["nomatch/*.py"])
        assert out["files"]  # 不误清空


# ---------------------------------------------------------------------------
# 用例来源解析
# ---------------------------------------------------------------------------


class TestResolveCases:
    def _plan(self, project, extra):
        write_cfg(project, extra)
        from metatest.adapters import create_adapter

        cfg = load_config(project / "metatest.yaml", project_root=project)
        from metatest.core.verification import resolve_cases

        return resolve_cases(project, cfg)

    def test_suite(self, project):
        plan = self._plan(project, "")
        assert plan.test_ids is None and plan.snapshot["source"] == "suite"

    def test_list_ids(self, project):
        plan = self._plan(project, "verification: {cases: {source: list, ids_file: cases.txt}}\n")
        assert len(plan.test_ids) == 2 and all("test_calc" in t for t in plan.test_ids)
        assert plan.snapshot["count"] == 2 and plan.snapshot["resampled"] is False

    def test_list_yaml(self, project):
        p = project / "ids.yaml"
        p.write_text("- a\n- b\n", encoding="utf-8")
        plan = self._plan(project,
                          "verification: {cases: {source: list, ids_file: ids.yaml}}\n")
        assert plan.test_ids == ["a", "b"]

    def test_list_missing_file_field_path(self, project):
        with pytest.raises(ConfigError) as exc:
            self._plan(project,
                       "verification: {cases: {source: list, ids_file: nope.txt}}\n")
        assert "verification.cases.ids_file" in str(exc.value)

    def test_dir_missing_path(self, project):
        with pytest.raises(ConfigError) as exc:
            self._plan(project, "verification: {cases: {source: dir, paths: [no_dir]}}\n")
        assert "verification.cases.paths" in str(exc.value)

    def test_dataset_injects_env(self, project):
        plan = self._plan(
            project,
            "verification: {cases: {source: dataset, dataset: cases.yaml, seed: 7}}\n")
        assert plan.snapshot["source"] == "dataset"
        assert plan.snapshot["count"] == 2 and plan.snapshot["resampled"] is False
        assert plan.snapshot["seed"] == 7
        assert "METATEST_CASE_FILE" in plan.case_env
        assert plan.case_env["METATEST_CASE_IDS"] == "two_three,neg_one"
        assert plan.case_env["METATEST_CASE_SEED"] == "7"

    def test_dataset_not_a_list(self, project):
        (project / "bad.yaml").write_text("key: value\n", encoding="utf-8")
        with pytest.raises(ConfigError) as exc:
            self._plan(project,
                       "verification: {cases: {source: dataset, dataset: bad.yaml}}\n")
        assert "verification.cases.dataset" in str(exc.value)


# ---------------------------------------------------------------------------
# 黑盒 N 轮
# ---------------------------------------------------------------------------


class TestVerifyBlack:
    def test_all_pass_exit_0(self, project):
        code, logs = run_cli(project, "--mode", "black")
        assert code == 0
        doc = read_verify_json(project)
        assert doc["schema"] == "metatest/verify@1"
        assert doc["summary"]["cases_passed"] == 2 and doc["gate"]["passed"] is True
        assert (project / ".metatest" / "verify" / "verify.html").exists()

    @requires_cov
    def test_n_rounds_and_per_case_aggregation(self, project):
        make_failing(project)
        code, logs = run_cli(project, "--mode", "black", "--runs", "3")
        assert code == 1
        doc = read_verify_json(project)
        assert len(doc["rounds"]) == 3
        bad = next(c for c in doc["cases"] if c["case_id"].endswith("test_add_bad"))
        assert bad["failed"] == 3 and bad["passed"] == 0
        assert bad["reasons"][0]["code"] == "test_failed" and bad["reasons"][0]["message"]
        ok = next(c for c in doc["cases"] if c["case_id"].endswith("test_add_ok"))
        assert ok["passed"] == 3
        assert any(f["code"] == "case_failures" for f in doc["gate"]["failures"])
        assert any(f["code"] == "pass_rate" for f in doc["gate"]["failures"])
        # 每轮日志落盘
        assert (project / ".metatest" / "verify" / "logs" / "run-1.log").exists()

    def test_list_source_runs_subset(self, project):
        code, logs = run_cli(project, "--mode", "black", "--cases", "cases.txt")
        assert code == 0
        doc = read_verify_json(project)
        assert doc["case_snapshot"]["source"] == "list"
        assert doc["summary"]["cases_total"] == 2

    def test_sandbox_reuse(self, project):
        code, logs = run_cli(project, "--mode", "black", "--runs", "2", "--reuse-sandbox")
        assert code == 0
        assert any("复用沙箱目录" in l for l in logs)

    def test_exit_code_mode_degrades_with_warning(self, project, monkeypatch):
        write_cfg(project, "")
        cfg_path = project / "metatest.yaml"
        text = cfg_path.read_text(encoding="utf-8").replace(
            "test_result_format: junit_xml", "test_result_format: exit_code")
        cfg_path.write_text(text, encoding="utf-8")
        from metatest.config import grant_trust

        grant_trust(cfg_path)
        code, logs = run_cli(project, "--mode", "black")
        assert code == 0  # 套件通过
        doc = read_verify_json(project)
        assert doc["summary"]["cases_total"] == 1  # 伪用例 suite
        assert doc["cases"][0]["case_id"] == "suite"


# ---------------------------------------------------------------------------
# 白盒：覆盖率
# ---------------------------------------------------------------------------


class TestVerifyCoverage:
    @requires_cov
    def test_injected_extra_execution_and_gate(self, project):
        make_untested(project)
        code, logs = run_cli(project, "--mode", "white", "--no-mutation",
                             "--min-line", "80")
        assert code == 1
        doc = read_verify_json(project)
        cov = doc["coverage"]
        assert cov["available"] is True
        assert cov["source"] == "injected" and cov["extra_execution"] is True
        assert cov["case_snapshot"] == doc["case_snapshot"]
        assert any(f["code"] == "coverage_below_threshold"
                   for f in doc["gate"]["failures"])

    @requires_cov
    def test_min_line_reached_exit_0(self, project):
        code, logs = run_cli(project, "--mode", "white", "--no-mutation",
                             "--min-line", "1")
        assert code == 0
        doc = read_verify_json(project)
        assert doc["coverage"]["available"] is True

    @requires_cov
    def test_own_flags_reuse_no_extra_execution(self, project):
        write_cfg(project, "")
        cfg_path = project / "metatest.yaml"
        text = cfg_path.read_text(encoding="utf-8").replace(
            "test_cmd: 'python -m pytest -q'",
            "test_cmd: 'python -m pytest -q --cov=src --cov-branch "
            "--cov-report=xml:coverage.xml'")
        cfg_path.write_text(text, encoding="utf-8")
        from metatest.config import grant_trust

        grant_trust(cfg_path)
        code, logs = run_cli(project, "--mode", "white", "--runs", "2",
                             "--no-mutation")
        assert code == 0
        doc = read_verify_json(project)
        assert len(doc["rounds"]) == 2  # 不额外增加轮次
        assert doc["coverage"]["source"] == "own_flags"
        assert doc["coverage"]["extra_execution"] is False
        assert doc["coverage"]["case_snapshot"] == doc["case_snapshot"]

    @requires_cov
    def test_target_code_filters_coverage(self, project):
        make_untested(project)
        code, logs = run_cli(project, "--mode", "white", "--no-mutation",
                             "--target", "src/calc.py")
        assert code == 0
        doc = read_verify_json(project)
        # pytest-cov 的 cobertura 产物用模块相对名（calc.py 而非 src/calc.py），
        # 过滤器按路径后缀对齐匹配；extra.py（无测试）必须被过滤掉
        assert set(doc["coverage"]["files"]) == {"calc.py"}
        assert doc["coverage"]["line_rate"] is not None

    def test_coverage_na_skips_gate_with_warning(self, project):
        """coverage N/A 默认跳过覆盖率门禁并告警，不判失败。

        用「既有产物路径不存在」构造 N/A（不依赖环境是否装 pytest-cov）。
        """
        write_cfg(project, (
            "verification:\n"
            "  mode: white\n"
            "  white_box:\n"
            "    coverage: {xml: 'nope/coverage.xml', min_line: 90}\n"
        ))
        from metatest.config import grant_trust

        grant_trust(project / "metatest.yaml")
        code, logs = run_cli(project, "--no-mutation")
        assert code == 0
        doc = read_verify_json(project)
        assert doc["gate"]["coverage_gate_skipped"] is True
        assert doc["gate"]["passed"] is True

    def test_require_coverage_true_makes_na_fail(self, project):
        """require_coverage=true 且 N/A → 门禁失败 coverage_unavailable（不算 platform_error）。"""
        write_cfg(project, (
            "verification:\n"
            "  mode: white\n"
            "  white_box:\n"
            "    coverage: {xml: 'nope/coverage.xml', require_coverage: true}\n"
        ))
        from metatest.config import grant_trust

        grant_trust(project / "metatest.yaml")
        code, logs = run_cli(project, "--no-mutation")
        assert code == 1
        doc = read_verify_json(project)
        assert doc["coverage"]["available"] is False
        assert any(f["code"] == "coverage_unavailable"
                   for f in doc["gate"]["failures"])


# ---------------------------------------------------------------------------
# 白盒：变异（v1 一轮；存活默认只展示）
# ---------------------------------------------------------------------------


class TestVerifyMutation:
    def _prepare(self, project, fail_on_survived=False):
        make_untested(project)
        gate = "  gate: {fail_on_survived: true}\n" if fail_on_survived else ""
        write_cfg(project, (
            "verification:\n"
            "  mode: white\n"
            "  white_box:\n"
            "    coverage: {enabled: false}\n"
            "    mutation: {enabled: true, operators: [return_value]}\n"
            + gate
        ))
        from metatest.config import grant_trust

        grant_trust(project / "metatest.yaml")

    def test_mutation_runs_once_survived_display_only(self, project):
        self._prepare(project)
        code, logs = run_cli(project)
        assert code == 0  # 用例全通过，覆盖率关，存活变异默认不进门禁
        doc = read_verify_json(project)
        mut = doc["mutation"]
        assert mut["enabled"] is True and mut["runs"] == 1
        assert mut["total"] > 0 and mut["survived"] > 0  # untested_sub 的变异存活
        assert mut["score_percent"] is not None
        assert doc["coverage"] is None  # coverage.enabled=false

    def test_fail_on_survived_gate(self, project):
        self._prepare(project, fail_on_survived=True)
        code, logs = run_cli(project)
        assert code == 1
        doc = read_verify_json(project)
        assert any(f["code"] == "mutant_survived" for f in doc["gate"]["failures"])


# ---------------------------------------------------------------------------
# both 语义与退出码优先级
# ---------------------------------------------------------------------------


class TestBothAndExitCodes:
    @requires_cov
    def test_both_shares_rounds_and_mutation_once(self, project):
        make_untested(project)
        code, logs = run_cli(project, "--mode", "both", "--runs", "2")
        assert code == 0
        doc = read_verify_json(project)
        assert len(doc["rounds"]) == 2  # 不是 2×2
        assert doc["coverage"]["extra_execution"] is True  # 注入额外执行一次
        assert doc["mutation"]["runs"] == 1  # 变异不随 runs 重复

    @requires_cov
    def test_both_with_own_flags_no_extra_rounds(self, project):
        cfg_path = project / "metatest.yaml"
        cfg_path.write_text(
            BASE_CFG.replace(
                "test_cmd: 'python -m pytest -q'",
                "test_cmd: 'python -m pytest -q --cov=src --cov-branch "
                "--cov-report=xml:coverage.xml'")
            + "verification: {mode: both, runs: 2}\n", encoding="utf-8")
        from metatest.config import grant_trust

        grant_trust(cfg_path)
        code, logs = run_cli(project, "--no-mutation")
        assert code == 0
        doc = read_verify_json(project)
        assert len(doc["rounds"]) == 2
        assert doc["coverage"]["extra_execution"] is False

    def test_platform_error_priority_2(self, project):
        """unittest 命令不产 JUnit XML（junit_xml 格式）→ platform_error → 退出码 2。"""
        cfg_path = project / "metatest.yaml"
        cfg_path.write_text(BASE_CFG.replace(
            "test_cmd: 'python -m pytest -q'",
            "test_cmd: 'python -m unittest discover -s tests -t . '"), encoding="utf-8")
        from metatest.config import grant_trust

        grant_trust(cfg_path)
        code, logs = run_cli(project, "--mode", "black")
        assert code == 2
        doc = read_verify_json(project)
        assert doc["summary"]["platform_errors"] >= 1

    def test_gate_fail_priority_1(self, project):
        make_failing(project)
        code, logs = run_cli(project, "--mode", "black")
        assert code == 1

    def test_untrusted_config_exit_2(self, project, monkeypatch):
        from metatest.config import revoke_trust

        revoke_trust(project / "metatest.yaml", project_root=project)
        code, logs = run_cli(project)
        assert code == 2
        assert any("安全保护" in l for l in logs)


# ---------------------------------------------------------------------------
# dataset 端到端（METATEST_CASE_FILE 注入 → 项目测试消费）
# ---------------------------------------------------------------------------


class TestDatasetEndToEnd:
    def test_dataset_consumed_by_project_tests(self, project):
        (project / "tests" / "test_dataset.py").write_text(
            "import os, yaml, pytest\n"
            "from calc import add\n"
            "_p = os.environ.get('METATEST_CASE_FILE')\n"
            "CASES = yaml.safe_load(open(_p, encoding='utf-8')) if _p else []\n"
            "\n"
            "\n"
            "@pytest.mark.parametrize('case', CASES, ids=[c['id'] for c in CASES])\n"
            "def test_case(case):\n"
            "    assert add(**case['input']) == case['expect']\n",
            encoding="utf-8")
        code, logs = run_cli(project, "--mode", "black", "--cases", "cases.yaml")
        assert code == 0
        doc = read_verify_json(project)
        assert doc["case_snapshot"]["source"] == "dataset"
        ids = {c["case_id"] for c in doc["cases"]}
        assert any("two_three" in i for i in ids) and any("neg_one" in i for i in ids)


# ---------------------------------------------------------------------------
# 基线对比（--baseline：先读后写 / 新增失败口径 / 门禁只认两类 / 缺失 WARN 跳过）
# ---------------------------------------------------------------------------


class TestBaselineDiffUnit:
    """纯函数 compare / regression_failures 的口径单测（无子进程）。"""

    @staticmethod
    def _doc(cases, score=None, passed=True):
        return {
            "schema": "metatest/verify@1",
            "generated_at": "2026-12-06 12:00:00",
            "mode": "black", "runs": 1,
            "cases": cases,
            "summary": {"pass_rate": 100.0, "cases_total": len(cases),
                        "duration_sec": 1.0},
            "coverage": {"available": False},
            "mutation": (None if score is None else
                         {"score_percent": score, "survived_list": ["src/a.py:1:return_value"]}),
            "gate": {"passed": passed},
        }

    def test_new_vs_regressed_kinds(self):
        from metatest.core.baseline_diff import compare

        base = self._doc([
            {"case_id": "A", "failed": 0, "error": 0, "timeout": 0, "platform_error": 0},
            {"case_id": "B", "failed": 0, "error": 0, "timeout": 0, "platform_error": 0},
        ])
        cur = self._doc([
            {"case_id": "A", "failed": 1, "error": 0, "timeout": 0, "platform_error": 0,
             "reasons": [{"message": "boom"}]},
            {"case_id": "B", "failed": 0, "error": 0, "timeout": 0, "platform_error": 0},
            {"case_id": "C", "failed": 1, "error": 0, "timeout": 0, "platform_error": 0},
        ])
        comp = compare(base, cur, baseline_path="base.json")
        kinds = {f["case_id"]: f["kind"] for f in comp["cases"]["new_failures"]}
        assert kinds == {"A": "regressed", "C": "new"}  # 基线不存在 → new
        assert comp["cases"]["fixed"] == []
        assert comp["schema_version"] == 1
        assert comp["baseline"]["path"] == "base.json"

    def test_deleted_case_is_not_new_failure(self):
        from metatest.core.baseline_diff import compare

        base = self._doc([{"case_id": "GONE", "failed": 1, "error": 0,
                           "timeout": 0, "platform_error": 0}])
        cur = self._doc([])  # 用例被删除/重命名
        comp = compare(base, cur)
        assert comp["cases"]["new_failures"] == []

    def test_fixed_reported(self):
        from metatest.core.baseline_diff import compare

        base = self._doc([{"case_id": "A", "failed": 1, "error": 0,
                           "timeout": 0, "platform_error": 0}])
        cur = self._doc([{"case_id": "A", "failed": 0, "error": 0,
                          "timeout": 0, "platform_error": 0}])
        comp = compare(base, cur)
        assert comp["cases"]["new_failures"] == []
        assert comp["cases"]["fixed"] == ["A"]

    def test_gate_only_new_failures_and_score_drop(self):
        from metatest.core.baseline_diff import compare, regression_failures

        base = self._doc([], score=80.0)
        cur = self._doc([], score=70.0)
        comp = compare(base, cur)
        codes = [f["code"] for f in regression_failures(comp)]
        assert "regression_mutation_score" in codes

        # 阈值内不判回归
        comp2 = compare(base, cur)
        assert not [f for f in regression_failures(comp2, threshold=15.0)]

        # 相等得分（浮点噪声）不判回归
        same = compare(self._doc([], score=70.0), self._doc([], score=70.0))
        assert not regression_failures(same)

    def test_coverage_drop_reported_only(self):
        from metatest.core.baseline_diff import compare, regression_failures

        base = self._doc([])
        base["coverage"] = {"available": True, "line_rate": 0.8, "branch_rate": None}
        cur = self._doc([])
        cur["coverage"] = {"available": True, "line_rate": 0.6, "branch_rate": None}
        comp = compare(base, cur)
        assert comp["coverage"]["line"]["delta_pp"] == -20.0
        # 覆盖率下降不进门禁
        assert not regression_failures(comp)


class TestBaselineEndToEnd:
    @staticmethod
    def _release_lock(project: Path) -> None:
        """同进程连续两次 run_cli 时清理 atexit 才释放的运行锁（真实 CLI 无此问题）。"""
        (project / ".metatest" / "run.lock").unlink(missing_ok=True)

    def test_auto_reads_before_write_and_gates(self, project):
        # 第一次：干净基线（写 verify.json）
        code, _ = run_cli(project, "--mode", "black", "--runs", "1", "--no-mutation")
        assert code == 0
        first_generated = read_verify_json(project)["generated_at"]
        # 第二次：把原本通过的用例改为失败（regressed 口径），不加新用例
        (project / "tests" / "test_calc.py").write_text(
            "from calc import add\n"
            "\n"
            "\n"
            "def test_add_ok():\n"
            "    assert add(2, 3) == 6  # 由通过转为失败\n",
            encoding="utf-8")
        self._release_lock(project)
        code, logs = run_cli(project, "--mode", "black", "--runs", "1",
                             "--no-mutation", "--baseline", "auto",
                             "--fail-on-regression")
        assert code == 1
        doc = read_verify_json(project)
        comp = doc["baseline_comparison"]
        assert comp["schema_version"] == 1
        # 先读后写：对比到的基线是第一次运行的结果
        # （generated_at 秒级精度，同秒内两次运行相等也算先读后写成立）
        assert comp["baseline"]["generated_at"] == first_generated
        kinds = {f["case_id"]: f["kind"] for f in comp["cases"]["new_failures"]}
        assert any("test_add_ok" in k and v == "regressed" for k, v in kinds.items())
        codes = [f["code"] for f in doc["gate"]["failures"]]
        assert "regression_new_failure" in codes

    def test_fixed_reported_no_failure(self, project):
        make_failing(project)
        code, _ = run_cli(project, "--mode", "black", "--runs", "1", "--no-mutation")
        assert code == 1
        # 修复 = 同一用例保留但改为通过（删除用例不算修复）
        (project / "tests" / "test_calc.py").write_text(
            GOOD_SRC["tests/test_calc.py"]
            .replace("def test_add_neg():\n    assert add(-1, 1) == 0\n",
                     "def test_add_neg():\n    assert add(-1, 1) == 0\n"
                     "\n\ndef test_add_bad():\n    assert add(2, 2) == 4  # 修复后通过\n"),
            encoding="utf-8")
        self._release_lock(project)
        code, _ = run_cli(project, "--mode", "black", "--runs", "1",
                          "--no-mutation", "--baseline", "auto")
        assert code == 0
        comp = read_verify_json(project)["baseline_comparison"]
        assert comp["cases"]["new_failures"] == []
        assert len(comp["cases"]["fixed"]) >= 1

    def test_missing_baseline_warns_and_exit_unchanged(self, project):
        code, logs = run_cli(project, "--mode", "black", "--runs", "1", "--no-mutation",
                             "--baseline", str(project / ".metatest" / "nope.json"),
                             "--fail-on-regression")
        assert code == 0  # 缺失 → WARN 跳过，退出码不变
        assert any("WARN" in l and "基线" in l for l in logs)
        assert read_verify_json(project)["baseline_comparison"] is None


# ---------------------------------------------------------------------------
# 执行 ETA（engine 进度行 + progress.json）
# ---------------------------------------------------------------------------


class TestEta:
    def test_fmt_eta(self):
        from metatest.core.engine import _fmt_eta

        assert _fmt_eta(45) == "45s"
        assert _fmt_eta(220) == "3m40s"
        assert _fmt_eta(3900) == "1h05m"

    def test_progress_json_contains_eta_sec(self, project):
        write_cfg(project, (
            "verification:\n"
            "  mode: white\n"
            "  white_box:\n"
            "    coverage: {enabled: false}\n"
        ))
        from metatest.config import grant_trust

        grant_trust(project / "metatest.yaml")
        code, logs = run_cli(project)
        assert code == 0
        p = project / ".metatest" / "progress.json"
        assert p.exists()
        d = json.loads(p.read_text(encoding="utf-8"))
        assert "eta_sec" in d
