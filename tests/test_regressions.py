"""全项目测试中发现的问题的回归锁定。"""

import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class TestPluginOperatorWhitelist:
    """回归：插件算子曾无法通过算子白名单（normalize_operators 只认内置算子）。"""

    def test_strict_accepts_registered_custom_operator(self):
        from metatest.config import normalize_operators
        from metatest.mutators import base as mut_base

        def dummy(node, ctx):
            return []

        mut_base.register_python_operator("probe_reg_op", dummy)
        try:
            assert normalize_operators(["probe_reg_op"]) == ["probe_reg_op"]
        finally:
            mut_base._custom_python_operators.pop("probe_reg_op", None)

    def test_strict_still_rejects_unknown(self):
        from metatest.config import normalize_operators
        from metatest.errors import ConfigError

        with pytest.raises(ConfigError):
            normalize_operators(["definitely_not_an_op"])

    def test_config_load_keeps_plugin_ops_lenient(self, tmp_path):
        """配置文件可写插件算子名（插件在配置加载之后载入）。"""
        from metatest.config import load_config

        (tmp_path / "metatest.yaml").write_text(
            "project: {name: x, language: python, test_cmd: t, source_roots: ['src']}\n"
            "mutation: {operators: [probe_cfg_op, relational]}\n", encoding="utf-8")
        cfg = load_config(tmp_path / "metatest.yaml")
        assert cfg.mutation.operators == ["probe_cfg_op", "relational"]

    def test_plugin_operator_end_to_end_via_cli(self, tmp_path, monkeypatch):
        """文档承诺的用法：--plugin-dir + --operators <插件算子> 必须端到端可用。"""
        import os
        import shutil
        import subprocess

        from tests.test_platform import MINI_PROJECT

        proj = tmp_path / "proj"
        for rel, content in MINI_PROJECT.items():
            p = proj / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

        template = ROOT / "metatest" / "plugins" / "templates" / "example_operator_plugin.py"
        plugin_dir = tmp_path / "plugins"
        plugin_dir.mkdir()
        shutil.copy(template, plugin_dir / "example_operator_plugin.py")
        monkeypatch.setenv("METATEST_TRUST_STORE", str(tmp_path / "ts.json"))
        from metatest.config import grant_trust

        grant_trust(proj / "metatest.yaml")
        proc = subprocess.run(
            [sys.executable, "-m", "metatest", "run", "--no-cache", "--no-quality",
             "--plugin-dir", str(plugin_dir), "--operators", "zero_constant"],
            cwd=str(proj), capture_output=True, text=True, timeout=600,
            encoding="utf-8", errors="replace")
        assert proc.returncode in (0, 1), proc.stdout[-1500:]
        results = json.loads((proj / ".metatest/report/results.json").read_text(encoding="utf-8"))
        ops = {m["operator"] for m in results["mutants"]}
        assert ops == {"zero_constant"}, f"应只包含插件算子，实际: {sorted(ops)}"


class TestCacheAtomicWrite:
    """回归：并发保存曾以非原子方式写 cache.json（交错写可损坏 JSON）。"""

    def test_concurrent_save_keeps_valid_json(self, tmp_path):
        from metatest.core.cache import ResultCache
        from metatest.models import Mutant, MutantStatus

        path = tmp_path / "cache.json"
        cfg_like = type("C", (), {"name": "t", "language": "python", "test_cmd": "t",
                                  "test_result_format": "exit_code", "timeout_sec": 10})()

        def worker(offset: int):
            cache = ResultCache(path, enabled=True)
            for i in range(15):
                m = Mutant(path="src/x.py", start_offset=offset * 100 + i,
                           end_offset=offset * 100 + i + 1, lineno=1,
                           operator="probe", original="a", mutated="b")
                m.stable_id()
                m.status = MutantStatus.KILLED
                cache.put(ResultCache.key(cfg_like, m, "h"), m)
                cache.save()

        threads = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data.get("version") == 2  # v2：缓存键含测试集指纹
        assert len(data.get("entries", {})) > 0

    def test_load_survives_corrupt_file(self, tmp_path):
        from metatest.core.cache import ResultCache

        p = tmp_path / "cache.json"
        p.write_text("{corrupted!!", encoding="utf-8")
        cache = ResultCache(p, enabled=True)  # 不应抛异常
        assert cache.size() == 0


class TestCacheKeyTestsFingerprint:
    """回归：缓存键必须含测试集指纹——只改测试不改源码时不得复用旧判定。

    2026-12 实测踩坑：java_demo 只补测试后重跑，分数与存活明细纹丝不动，
    根因即旧键不含测试指纹，"survived" 判定被原样复用。
    """

    def _mutant(self):
        from metatest.models import Mutant

        m = Mutant(path="src/x.py", start_offset=0, end_offset=1, lineno=1,
                   operator="probe", original="a", mutated="b")
        m.stable_id()
        return m

    def _cfg_like(self):
        return type("C", (), {"name": "t", "language": "python", "test_cmd": "t",
                              "test_result_format": "exit_code", "timeout_sec": 10})()

    def test_key_changes_with_tests_fingerprint(self):
        from metatest.core.cache import ResultCache

        cfg, m = self._cfg_like(), self._mutant()
        k1 = ResultCache.key(cfg, m, "h", "fp1")
        k2 = ResultCache.key(cfg, m, "h", "fp2")
        assert k1 != k2
        assert k1 == ResultCache.key(cfg, m, "h", "fp1")  # 同指纹同键

    def test_key_without_fingerprint_still_works(self):
        # 兼容旧调用方：不传指纹也能生成键（但引擎始终传入）
        from metatest.core.cache import ResultCache

        assert ResultCache.key(self._cfg_like(), self._mutant(), "h")

    def test_tests_fingerprint_reflects_test_changes(self, tmp_path):
        from metatest.core.engine import _tests_fingerprint

        tests = tmp_path / "tests"
        tests.mkdir()
        f = tests / "test_a.py"
        f.write_text("def test_a(): pass\n", encoding="utf-8")
        fp1 = _tests_fingerprint(tmp_path, ["tests"])
        # 内容变化 → 指纹变化
        f.write_text("def test_a(): return 1\n", encoding="utf-8")
        assert _tests_fingerprint(tmp_path, ["tests"]) != fp1
        # 目录缺失 → 稳定的 missing 指纹
        fp_missing_a = _tests_fingerprint(tmp_path, ["nope"])
        fp_missing_b = _tests_fingerprint(tmp_path, ["nope"])
        assert fp_missing_a == fp_missing_b and fp_missing_a != fp1


class TestCacheIncrementalSave:
    """回归：缓存必须增量落盘，不能只在 run 结束时保存一次。

    2026-12 实测踩坑：某 Java+Vue 全栈项目 287 变异体评估跑到 233/287 时进程被杀，
    因 cache.save() 只在 run 末尾调用，233 个判定全部丢失、评估从头重来。
    """

    def _build_project(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        (tmp_path / "src" / "norm.py").write_text(
            "def normalize(raw):\n"
            "    items = tuple(raw)\n"
            "    items = list(items)\n"
            "    return items\n",
            encoding="utf-8")
        (tmp_path / "conftest.py").write_text(
            "import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).parent / 'src'))",
            encoding="utf-8")
        (tmp_path / "tests" / "test_norm.py").write_text(
            "from norm import normalize\n\n\n"
            "def test_normalize():\n"
            "    r = normalize((1, 2))\n"
            "    assert r == [1, 2] and isinstance(r, list)\n",
            encoding="utf-8")
        (tmp_path / "metatest.yaml").write_text(
            "project: {name: inc, language: python, test_cmd: 'python -m pytest -q',"
            " source_roots: ['src'], test_roots: ['tests'], parallelism: 1, timeout_sec: 30,"
            " flaky: {enabled: false}}\nreport: {formats: []}\n", encoding="utf-8")

    def test_cache_file_appears_during_run(self, tmp_path, monkeypatch):
        import threading
        import time as _time

        from metatest.adapters import create_adapter
        from metatest.config import load_config
        from metatest.core import engine as engine_mod
        from metatest.core.engine import MutationEngine
        from metatest.mutators.python_mutator import PythonMutator
        from metatest.mutators.base import read_source

        self._build_project(tmp_path)
        cfg = load_config(tmp_path / "metatest.yaml", project_root=tmp_path)
        adapter = create_adapter(cfg, tmp_path)
        adapter.prepare()
        src = read_source(tmp_path / "src" / "norm.py")
        specs = PythonMutator().generate_for_file("src/norm.py", src, ["statement_deletion", "arithmetic"])
        assert len(specs) >= 2

        monkeypatch.setattr(engine_mod, "CACHE_SAVE_EVERY", 1)
        orig = MutationEngine._execute_mutant

        def slow(self, m, text, timeout, tids):
            _time.sleep(0.25)
            return orig(self, m, text, timeout, tids)

        monkeypatch.setattr(MutationEngine, "_execute_mutant", slow)

        eng = MutationEngine(cfg, tmp_path, adapter, progress=lambda msg: None)
        mutants = [s.to_mutant() for s in specs]
        box = {}

        def work():
            box["result"] = eng.run(mutants)

        t = threading.Thread(target=work, daemon=True)
        t.start()
        cache_path = tmp_path / ".metatest" / "cache.json"
        seen_mid_run = False
        deadline = _time.time() + 30
        while t.is_alive() and _time.time() < deadline:
            if cache_path.exists():
                seen_mid_run = True
                break
            _time.sleep(0.05)
        t.join(timeout=60)
        assert seen_mid_run, "run 结束前缓存文件从未落盘"
        assert "result" in box


class TestCompileFailErrorCached:
    """回归：编译失败的 ERROR 判定必须进缓存（2026-12 某 Java+Vue 全栈项目实测）。

    287 体里 6 个编译失败变异体每次重跑都重新执行（约 1 分钟浪费），
    因为 _CACHEABLE 不含 ERROR。编译失败是确定性结果，应缓存；
    其余 ERROR（沙箱/环境瞬态失败）不缓存。
    """

    def _make_mutant(self, status, message):
        from metatest.models import Mutant, MutantStatus

        return Mutant(id="m1", path="a.py", lineno=1, operator="op", start_offset=0, end_offset=1,
                      original="x", mutated="y", status=status, message=message)

    def test_compile_fail_error_is_cached(self, tmp_path):
        from metatest.core.cache import ResultCache
        from metatest.models import MutantStatus

        cache = ResultCache(tmp_path / "cache.json", enabled=True)
        m = self._make_mutant(MutantStatus.ERROR,
                              "构建/执行错误 exit_code=1 [metatest] 编译失败：该变异体无效")
        cache.put("k1", m)
        assert cache.get("k1") is not None, "编译失败 ERROR 应可缓存命中"

    def test_transient_error_not_cached(self, tmp_path):
        from metatest.core.cache import ResultCache
        from metatest.models import MutantStatus

        cache = ResultCache(tmp_path / "cache.json", enabled=True)
        m = self._make_mutant(MutantStatus.ERROR, "执行异常: sandbox crash")
        cache.put("k2", m)
        assert cache.get("k2") is None, "瞬态 ERROR 不应缓存"


class TestReportQualityDict:
    """回归：metatest report 从 results.json 重渲染时 quality 是 dict（2026-12 实测）。

    cmd_report 把原始 dict 传给 build_suggestions/html_report，按属性访问抛
    AttributeError: 'dict' object has no attribute 'flaky_tests'。
    quality_from_dict 必须把 dict 重建为 QualityReport。
    """

    def test_quality_from_dict_roundtrip(self):
        from metatest.models import QualityReport, quality_from_dict

        data = {
            "flaky_tests": [{"test_id": "t::x", "runs": 3, "passed": 2, "failed": 1,
                             "unstable_rate": 0.333, "flaky": True, "mode": "order_dependent"}],
            "weak_assertions": [{"file": "a.py", "test": "t1", "line": 5, "reason": "trivial_assert"}],
            "duplicate_tests": [["f1.py", "ta", "f2.py", "tb"]],
            "high_coverage_low_mutation": [{"file": "s.py", "coverage": 90, "score": 10}],
            "suggestions": ["补测试"],
            "axes": {"adequacy": 1},
        }
        q = quality_from_dict(data)
        assert isinstance(q, QualityReport)
        assert q.flaky_tests[0].is_flaky is True and q.flaky_tests[0].mode == "order_dependent"
        assert q.weak_assertions[0].lineno == 5
        assert q.duplicate_tests[0] == ("f1.py", "ta", "f2.py", "tb")
        assert q.axes == {"adequacy": 1}

    def test_none_and_passthrough(self):
        from metatest.models import QualityReport, quality_from_dict

        assert quality_from_dict(None) is None
        q0 = QualityReport()
        assert quality_from_dict(q0) is q0

    def test_empty_dict(self):
        from metatest.models import quality_from_dict

        q = quality_from_dict({})
        assert q.flaky_tests == [] and q.suggestions == [] and q.axes is None


class TestCompileFailErrorCached:
    """回归：编译失败的 ERROR 判定必须进缓存（2026-12 某 Java+Vue 全栈项目实测）。

    287 体里 6 个编译失败变异体每次重跑都重新执行（约 1 分钟浪费），
    因为 _CACHEABLE 不含 ERROR。编译失败是确定性结果，应缓存；
    其余 ERROR（沙箱/环境瞬态失败）不缓存。
    """

    def _make_mutant(self, status, message):
        from metatest.models import Mutant, MutantStatus

        return Mutant(id="m1", path="a.py", lineno=1, operator="op", start_offset=0, end_offset=1,
                      original="x", mutated="y", status=status, message=message)

    def test_compile_fail_error_is_cached(self, tmp_path):
        from metatest.core.cache import ResultCache
        from metatest.models import MutantStatus

        cache = ResultCache(tmp_path / "cache.json", enabled=True)
        m = self._make_mutant(MutantStatus.ERROR,
                              "构建/执行错误 exit_code=1 [metatest] 编译失败：该变异体无效")
        cache.put("k1", m)
        assert cache.get("k1") is not None, "编译失败 ERROR 应可缓存命中"

    def test_transient_error_not_cached(self, tmp_path):
        from metatest.core.cache import ResultCache
        from metatest.models import MutantStatus

        cache = ResultCache(tmp_path / "cache.json", enabled=True)
        m = self._make_mutant(MutantStatus.ERROR, "执行异常: sandbox crash")
        cache.put("k2", m)
        assert cache.get("k2") is None, "瞬态 ERROR 不应缓存"


class TestReportQualityDict:
    """回归：metatest report 从 results.json 重渲染时 quality 是 dict（2026-12 实测）。

    cmd_report 把原始 dict 传给 build_suggestions/html_report，按属性访问抛
    AttributeError: 'dict' object has no attribute 'flaky_tests'。
    quality_from_dict 必须把 dict 重建为 QualityReport。
    """

    def test_quality_from_dict_roundtrip(self):
        from metatest.models import QualityReport, quality_from_dict

        data = {
            "flaky_tests": [{"test_id": "t::x", "runs": 3, "passed": 2, "failed": 1,
                             "unstable_rate": 0.333, "flaky": True, "mode": "order_dependent"}],
            "weak_assertions": [{"file": "a.py", "test": "t1", "line": 5, "reason": "trivial_assert"}],
            "duplicate_tests": [["f1.py", "ta", "f2.py", "tb"]],
            "high_coverage_low_mutation": [{"file": "s.py", "coverage": 90, "score": 10}],
            "suggestions": ["补测试"],
            "axes": {"adequacy": 1},
        }
        q = quality_from_dict(data)
        assert isinstance(q, QualityReport)
        assert q.flaky_tests[0].is_flaky is True and q.flaky_tests[0].mode == "order_dependent"
        assert q.weak_assertions[0].lineno == 5
        assert q.duplicate_tests[0] == ("f1.py", "ta", "f2.py", "tb")
        assert q.axes == {"adequacy": 1}

    def test_none_and_passthrough(self):
        from metatest.models import QualityReport, quality_from_dict

        assert quality_from_dict(None) is None
        q0 = QualityReport()
        assert quality_from_dict(q0) is q0

    def test_empty_dict(self):
        from metatest.models import quality_from_dict

        q = quality_from_dict({})
        assert q.flaky_tests == [] and q.suggestions == [] and q.axes is None


class TestJunitDirParse:
    """回归：parse_junit 必须接受目录路径（2026-12 某 Java+Vue 全栈项目实测踩坑）。

    java 适配器的 junit_path 是 surefire-reports 目录；verify 的轮次二次解析
    把目录直接传给 parse_junit，Windows 上 ET.parse(目录) 抛 PermissionError，
    导致测试全过的轮次被误降级为 platform_error。
    """

    def test_parse_junit_accepts_directory(self, tmp_path):
        from metatest.junit import parse_junit

        reports = tmp_path / "surefire-reports"
        reports.mkdir()
        (reports / "TEST-a.xml").write_text(
            '<testsuite name="A" tests="3" failures="1" errors="0" skipped="0">'
            '<testcase name="x" classname="A"><failure message="boom"/></testcase>'
            "</testsuite>",
            encoding="utf-8")
        (reports / "TEST-b.xml").write_text(
            '<testsuite name="B" tests="2" failures="0" errors="0" skipped="0">'
            "</testsuite>",
            encoding="utf-8")
        (reports / "not-junit.txt").write_text("noise", encoding="utf-8")

        s = parse_junit(reports)
        assert s.tests == 5 and s.failures == 1  # 两份 XML 汇总
        assert s.cases and s.cases[0].status == "failed"

    def test_parse_junit_empty_dir_raises_valueerror(self, tmp_path):
        import pytest as _pytest

        from metatest.junit import parse_junit

        d = tmp_path / "empty-reports"
        d.mkdir()
        with _pytest.raises(ValueError):
            parse_junit(d)
