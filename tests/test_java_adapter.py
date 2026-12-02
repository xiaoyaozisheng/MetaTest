"""Java MVP：Maven/Gradle 基线、Surefire XML 聚合与内置规则变异。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from metatest.junit import parse_junit_dir  # noqa: E402

SUITE_ONE = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="demo.CalcTest" tests="3" failures="1" errors="0" skipped="0" time="0.01">
  <testcase name="adds" classname="demo.CalcTest" time="0.001"/>
  <testcase name="subtracts" classname="demo.CalcTest" time="0.001">
    <failure message="expected 3 but was 2">boom</failure>
  </testcase>
  <testcase name="max" classname="demo.CalcTest" time="0.001"/>
</testsuite>
"""

SUITE_TWO = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="demo.OtherTest" tests="1" failures="0" errors="0" skipped="0" time="0.01">
  <testcase name="ok" classname="demo.OtherTest" time="0.001"/>
</testsuite>
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _java_project(tmp_path: Path, build: str = "maven") -> Path:
    if build == "maven":
        _write(tmp_path / "pom.xml", "<project/>")
    else:
        _write(tmp_path / "build.gradle", "plugins { id 'java' }")
    _write(tmp_path / "src/main/java/demo/Calc.java",
           "package demo;\npublic class Calc { int add(int a,int b){return a+b;} }\n")
    _write(tmp_path / "src/test/java/demo/CalcTest.java",
           "package demo;\npublic class CalcTest {}\n")
    return tmp_path


def _config(tmp_path: Path, language: str = "java", adapter_extra: str = "",
            test_cmd: str = "mvn -q test"):
    from metatest.config import load_config

    adapter_block = "  adapter:\n" + (adapter_extra or "    build_tool: auto\n")
    cfg_file = _write(tmp_path / "metatest.yaml", f"""\
project:
  name: java_unit
  language: {language}
  test_cmd: "{test_cmd}"
  test_result_format: junit_xml
  source_roots: ["src/main/java"]
  test_roots: ["src/test/java"]
  junit_path: "target/surefire-reports"
{adapter_block}report: {{formats: []}}
""")
    return load_config(cfg_file, project_root=tmp_path)


def _adapter(tmp_path: Path, adapter_extra: str = "", test_cmd: str = "mvn -q test"):
    from metatest.adapters.java_adapter import JavaAdapter

    return JavaAdapter(
        tmp_path, _config(tmp_path, adapter_extra=adapter_extra, test_cmd=test_cmd)
    )


# ---------------------------------------------------------------------------
# 探测 / 配置 / 模板
# ---------------------------------------------------------------------------


class TestJavaDetection:
    def test_maven_layout_detected_as_java(self, tmp_path):
        _java_project(tmp_path)
        from metatest.adapters import detect_language
        from metatest.adapters.java_adapter import JavaAdapter

        assert JavaAdapter.detect(tmp_path) >= 80
        assert detect_language(tmp_path) == "java"

    def test_gradle_layout_detected(self, tmp_path):
        _java_project(tmp_path, build="gradle")
        from metatest.adapters import detect_language

        assert detect_language(tmp_path) == "java"

    def test_language_validation_accepts_java(self, tmp_path):
        cfg = _config(tmp_path)
        assert cfg.language == "java"
        assert cfg.source_roots == ["src/main/java"]

    def test_unknown_language_rejected(self, tmp_path):
        from metatest.errors import ConfigError

        with pytest.raises(ConfigError):
            _config(tmp_path, language="kotlin")

    def test_init_template_and_inference(self, tmp_path):
        _java_project(tmp_path, build="gradle")
        from metatest.cli.init_templates import template_for
        from metatest.cli.main import _apply_inference, _infer_java_layout

        inferred = _infer_java_layout(tmp_path)
        assert inferred["build_tool"] == "gradle"
        assert inferred["test_cmd"].startswith("gradle test")
        assert inferred["junit_path"] == "build/test-results/test"

        text = _apply_inference(template_for("java", "demo"), inferred,
                                test_cmd_default="mvn -q test")
        assert 'source_roots: ["src/main/java"]' in text
        assert 'test_roots: ["src/test/java"]' in text
        assert 'test_cmd: "gradle test --console=plain"' in text

    def test_build_tool_auto_detection(self, tmp_path):
        _java_project(tmp_path, build="gradle")
        adapter = _adapter(tmp_path)
        assert adapter._build_tool(tmp_path) == "gradle"
        _write(tmp_path / "pom.xml", "<project/>")
        assert adapter._build_tool(tmp_path) == "maven"

    def test_prepare_rejects_missing_source_roots(self, tmp_path):
        _write(tmp_path / "pom.xml", "<project/>")
        from metatest.errors import AdapterError

        adapter = _adapter(tmp_path)
        with pytest.raises(AdapterError, match="source_roots"):
            adapter.prepare()


# ---------------------------------------------------------------------------
# 构建 / 结果解析
# ---------------------------------------------------------------------------


class TestJavaExecution:
    def test_build_uses_maven_compile(self, tmp_path, monkeypatch):
        _java_project(tmp_path)
        calls = []
        import metatest.adapters.java_adapter as mod

        monkeypatch.setattr(mod, "run_command",
                            lambda cmd, **kw: calls.append(cmd) or _proc(0))
        adapter = _adapter(tmp_path)
        adapter.build(tmp_path, 60)
        assert calls == ["mvn -B -ntp -q -DskipTests compile"]

    def test_build_prefers_wrapper(self, tmp_path, monkeypatch):
        _java_project(tmp_path)
        wrapper = tmp_path / ("mvnw.cmd" if sys.platform == "win32" else "mvnw")
        _write(wrapper, "#!/bin/sh\n")
        import metatest.adapters.java_adapter as mod

        captured = []
        monkeypatch.setattr(mod, "run_command",
                            lambda cmd, **kw: captured.append(cmd) or _proc(0))
        _adapter(tmp_path).build(tmp_path, 60)
        assert "mvnw" in captured[0]

    def test_parse_result_aggregates_surefire_reports(self, tmp_path):
        _java_project(tmp_path)
        reports = tmp_path / "target" / "surefire-reports"
        _write(reports / "TEST-demo.CalcTest.xml", SUITE_ONE)
        _write(reports / "TEST-demo.OtherTest.xml", SUITE_TWO)

        run = _adapter(tmp_path).parse_result(tmp_path, _proc(1))
        assert (run.tests, run.failures, run.errors, run.skipped) == (4, 1, 0, 0)
        assert run.junit_path == "target/surefire-reports"
        assert "demo.CalcTest.subtracts" in run.failing_tests
        assert run.outcome.value == "fail"

    def test_missing_junit_is_not_a_pass(self, tmp_path):
        _java_project(tmp_path)
        run = _adapter(tmp_path).parse_result(tmp_path, _proc(0))
        assert run.outcome.value == "error"
        assert "未找到可解析的 JUnit XML" in run.output_tail

    def test_zero_tests_is_error(self, tmp_path):
        _java_project(tmp_path)
        empty = """<?xml version="1.0"?>
<testsuite name="demo.Empty" tests="0" failures="0" errors="0" skipped="0"/>
"""
        _write(tmp_path / "target/surefire-reports/TEST-demo.Empty.xml", empty)
        run = _adapter(tmp_path).parse_result(tmp_path, _proc(0))
        assert run.outcome.value == "error"
        assert "没有任何测试用例" in run.output_tail

    def test_build_failure_marks_error_and_skips_tests(self, tmp_path, monkeypatch):
        _java_project(tmp_path)
        adapter = _adapter(tmp_path, adapter_extra="    prebuild: true\n")
        monkeypatch.setattr(adapter, "build", lambda w, t: _proc(1))
        run = adapter.run_tests(tmp_path, 30)
        assert run.outcome.value == "error"

    def test_parse_junit_dir_single_file(self, tmp_path):
        f = _write(tmp_path / "surefire" / "TEST-a.xml", SUITE_TWO)
        summary = parse_junit_dir(f)
        assert summary.tests == 1 and not summary.failures


def _proc(exit_code: int):
    from metatest.proc import ProcResult

    return ProcResult(exit_code=exit_code, duration_sec=0.1)


# ---------------------------------------------------------------------------
# 生产基线：多模块聚合、旧报告清理、编译失败分流、测试筛选
# ---------------------------------------------------------------------------


class TestJavaProduction:
    def test_prebuild_auto_skips_maven_test(self, tmp_path):
        _java_project(tmp_path)
        assert _adapter(tmp_path)._should_prebuild() is False

    def test_prebuild_auto_for_custom_script(self, tmp_path):
        _java_project(tmp_path)
        adapter = _adapter(tmp_path, test_cmd="bash run_tests.sh")
        assert adapter._should_prebuild() is True

    def test_build_timeout_uses_adapter_setting(self, tmp_path, monkeypatch):
        _java_project(tmp_path)
        captured = {}
        import metatest.adapters.java_adapter as mod

        def fake(cmd, **kw):
            captured["timeout"] = kw.get("timeout")
            return _proc(0)

        monkeypatch.setattr(mod, "run_command", fake)
        _adapter(tmp_path, adapter_extra="    build_timeout_sec: 600\n").build(tmp_path, 30)
        assert captured["timeout"] == 600

    def test_offline_and_maven_args_appended(self, tmp_path):
        _java_project(tmp_path)
        adapter = _adapter(
            tmp_path,
            adapter_extra='    offline: true\n    maven_args: ["-DskipITs"]\n',
        )
        cmd = adapter._test_command()
        assert cmd.startswith("mvn -q test")
        assert "-B" in cmd and "-ntp" in cmd and "-o" in cmd and "-DskipITs" in cmd

    def test_maven_flags_can_be_disabled(self, tmp_path):
        _java_project(tmp_path)
        adapter = _adapter(
            tmp_path,
            adapter_extra="    batch_mode: false\n    no_transfer_progress: false\n",
        )
        cmd = adapter._test_command()
        assert "-B" not in cmd and "-ntp" not in cmd

    def test_gradle_flags_not_duplicated(self, tmp_path):
        _java_project(tmp_path, build="gradle")
        adapter = _adapter(tmp_path, test_cmd="gradle test --console=plain")
        assert adapter._test_command() == "gradle test --console=plain"

    def test_maven_test_selection(self, tmp_path):
        _java_project(tmp_path)
        cmd = _adapter(tmp_path)._test_command(["demo.CalcTest.adds", "demo.OtherTest.ok"])
        assert "-Dtest=demo.CalcTest#adds,demo.OtherTest#ok" in cmd
        assert "-DfailIfNoTests=false" in cmd

    def test_gradle_test_selection(self, tmp_path):
        _java_project(tmp_path, build="gradle")
        adapter = _adapter(tmp_path, test_cmd="gradle test --console=plain")
        cmd = adapter._test_command(["demo.CalcTest.adds"])
        assert "--tests demo.CalcTest.adds" in cmd

    def test_test_selection_can_be_disabled(self, tmp_path):
        _java_project(tmp_path)
        adapter = _adapter(tmp_path, adapter_extra="    test_selection: false\n")
        assert "-Dtest=" not in adapter._test_command(["demo.CalcTest.adds"])

    def test_too_many_tests_falls_back_to_full(self, tmp_path):
        _java_project(tmp_path)
        ids = [f"demo.CalcTest.t{i}" for i in range(80)]
        assert "-Dtest=" not in _adapter(tmp_path)._test_command(ids)

    def test_selection_zero_tests_reruns_full(self, tmp_path, monkeypatch):
        _java_project(tmp_path)
        adapter = _adapter(tmp_path)
        calls = []

        def fake_run(work_dir, timeout, test_ids):
            calls.append(test_ids)
            from metatest.models import TestRunResult

            return TestRunResult(exit_code=0, tests=0)

        monkeypatch.setattr(adapter, "_run_once", fake_run)
        adapter.run_tests(tmp_path, 10, test_ids=["demo.CalcTest.adds"])
        assert calls == [["demo.CalcTest.adds"], None]

    def test_multi_module_reports_aggregated(self, tmp_path):
        _java_project(tmp_path)
        _write(tmp_path / "target/surefire-reports/TEST-demo.OtherTest.xml", SUITE_TWO)
        _write(tmp_path / "module-b/target/surefire-reports/TEST-demo.CalcTest.xml", SUITE_ONE)

        run = _adapter(tmp_path).parse_result(tmp_path, _proc(1))
        assert run.tests == 4 and run.failures == 1
        assert "module-b/target/surefire-reports" in run.junit_path

    def test_stale_reports_removed_before_run(self, tmp_path):
        _java_project(tmp_path)
        stale = _write(tmp_path / "target/surefire-reports/TEST-old.xml", SUITE_TWO)
        _adapter(tmp_path)._clear_reports(tmp_path)
        assert not stale.exists()

    def test_compile_error_without_xml_is_error_not_killed(self, tmp_path):
        _java_project(tmp_path)
        from metatest.core.engine import map_run_to_status
        from metatest.proc import ProcResult

        proc = ProcResult(exit_code=1, duration_sec=1.0,
                          output="[ERROR] COMPILATION ERROR : Calc.java:[3,5] cannot find symbol")
        run = _adapter(tmp_path).parse_result(tmp_path, proc)
        assert run.outcome.value == "error"
        assert "不计入变异得分" in run.output_tail
        assert map_run_to_status(run)[0].value == "error"

    def test_prepare_requires_javac(self, tmp_path, monkeypatch):
        _java_project(tmp_path)
        import metatest.adapters.java_adapter as mod

        def fake(cmd, **kw):
            return _proc(1) if cmd.startswith("javac") else _proc(0)

        monkeypatch.setattr(mod, "run_command", fake)
        with pytest.raises(Exception, match="javac"):
            _adapter(tmp_path).prepare()

    def test_sandbox_ignores_gradle_cache(self, tmp_path):
        _java_project(tmp_path, build="gradle")
        _write(tmp_path / ".gradle/daemon.log", "x")
        from metatest.core.sandbox import Sandbox

        with Sandbox.create(tmp_path) as sb:
            assert not (sb.path / ".gradle").exists()
            assert (sb.path / "build.gradle").exists()

    def test_parse_junit_files_rejects_empty(self):
        from metatest.junit import parse_junit_files

        with pytest.raises(ValueError):
            parse_junit_files([])

    def test_non_junit_xml_in_report_dir_ignored(self, tmp_path):
        reports = tmp_path / "reports"
        _write(reports / "failsafe-summary.xml",
               "<failsafe-summary><completed>1</completed></failsafe-summary>")
        _write(reports / "TEST-demo.OtherTest.xml", SUITE_TWO)
        summary = parse_junit_dir(reports)
        assert summary.tests == 1


# ---------------------------------------------------------------------------
# 规则变异
# ---------------------------------------------------------------------------


class TestJavaMutator:
    SAMPLE = """\
package demo;

public class Sample {
    // comment: a == b should stay
    public boolean check(int a, int b, boolean flag) {
        String s = "x == y";
        if (a == b && flag) {
            return true;
        }
        return !flag;
    }

    java.util.List<String> names = new java.util.ArrayList<>();

    public boolean less(int a, int b) {
        return a < b;
    }
}
"""

    def _specs(self, operators=None):
        from metatest.mutators.java_mutator import JavaMutator

        return JavaMutator().generate_for_file("src/main/java/demo/Sample.java",
                                               self.SAMPLE, operators or [])

    def test_generates_expected_operators(self):
        specs = self._specs()
        changes = {(s.operator, s.original, s.mutated) for s in specs}
        assert ("relational", "==", "!=") in changes
        assert ("boolean_negation", "&&", "||") in changes
        assert ("condition_constant", "true", "false") in changes
        assert ("boolean_negation", "!", "") in changes
        assert ("relational", "<", "<=") in changes
        assert all(s.engine == "rules" for s in specs)

    def test_comments_and_strings_are_masked(self):
        specs = self._specs()
        lines = {s.lineno for s in specs}
        # 第 4 行注释、第 6 行字符串不产生变异
        assert 4 not in lines
        assert 6 not in lines

    def test_generics_are_not_relational_mutants(self):
        specs = self._specs(["relational"])
        # List<String> / ArrayList<> 内不得出现 < → <= 或 > → >=
        assert not any(s.lineno == 13 for s in specs)
        # 真正的比较仍然保留
        assert any(s.lineno == 16 and s.original == "<" for s in specs)

    def test_method_type_parameter_not_relational_mutant(self):
        """`public <T> T id(T v)` 的 <T> 不能被当成比较运算（会产生不可编译变异体）。"""
        src = """\
package demo;

public class Box {
    public <T> T id(T value) {
        return value;
    }

    public <K, V extends Comparable<V>> K first(java.util.Map<K, V> map) {
        return map.keySet().iterator().next();
    }
}
"""
        from metatest.mutators.java_mutator import JavaMutator

        specs = JavaMutator().generate_for_file("Box.java", src, ["relational"])
        assert specs == []

    def test_comparison_in_parentheses_still_mutated(self):
        src = "class A { boolean f(int a, int b) { return (a < b); } }"
        from metatest.mutators.java_mutator import JavaMutator

        specs = JavaMutator().generate_for_file("A.java", src, ["relational"])
        assert [(s.original, s.mutated) for s in specs] == [("<", "<=")]

    def test_operator_filter(self):
        specs = self._specs(["boolean_negation"])
        assert specs
        assert all(s.operator == "boolean_negation" for s in specs)

    def test_resolve_mutator_uses_java_rule(self, tmp_path):
        _java_project(tmp_path)
        from metatest.mutators import resolve_mutator

        cfg = _config(tmp_path)
        mutator, info = resolve_mutator(cfg, tmp_path)
        assert info["strategy"] == "java_rule"
        assert mutator.language == "java"

    def test_adapter_collects_only_java_files(self, tmp_path):
        _java_project(tmp_path)
        _write(tmp_path / "src/main/resources/app.properties", "flag=true\n")
        adapter = _adapter(tmp_path)
        specs = adapter.generate_mutants(adapter.config.effective_operators())
        assert specs
        assert all(s.path.endswith(".java") for s in specs)

    def test_no_mutants_raises_actionable_error(self, tmp_path):
        _write(tmp_path / "pom.xml", "<project/>")
        _write(tmp_path / "src/main/java/demo/Empty.java",
               "package demo;\npublic class Empty {}\n")
        from metatest.errors import AdapterError

        adapter = _adapter(tmp_path)
        with pytest.raises(AdapterError, match="规则"):
            adapter.generate_mutants(adapter.config.effective_operators())
