"""插件机制健壮性与扩展点测试（FR-10 优化：容错加载 / 版本兼容 / 策略与报告插件）。"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "metatest" / "plugins" / "templates" / "example_operator_plugin.py"

GOOD_PLUGIN = '''
from metatest.mutators.base import Mutation

def register(ctx):
    ctx.register_python_operator("hardening_dummy", lambda node, c: [])
'''

BAD_SYNTAX = "def register(ctx):\n    return 1 +\n"          # 语法错误
BAD_IMPORT = "import nonexistent_module_xyz\n"                # 导入失败
BAD_REGISTER = '''
def register(ctx):
    raise RuntimeError("register exploded")
'''                                                          # register 内部异常
INCOMPATIBLE = '''
MIN_METATEST_VERSION = "999.0"
def register(ctx):
    ctx.register_python_operator("hardening_future", lambda node, c: [])
'''


@pytest.fixture()
def clean_registries():
    """隔离全局注册表：测试结束后清掉本组测试注册的自定义条目。"""
    from metatest.mutators import base as mbase
    import metatest.mutators as mreg
    import metatest.report as report_pkg

    yield
    mbase._custom_python_operators.pop("hardening_dummy", None)
    mbase._custom_python_operators.pop("hardening_future", None)
    for key in [k for k in mreg._custom_mutators if k[1] == "hardening_ir"]:
        mreg._custom_mutators.pop(key, None)
    report_pkg._custom_report_formats.pop("hardening_fmt", None)


def _make_plugin_dir(tmp_path: Path, files: dict) -> Path:
    d = tmp_path / "plugins"
    d.mkdir()
    for name, content in files.items():
        (d / name).write_text(content, encoding="utf-8")
    return d


class TestLoadTolerance:
    """单个插件损坏不拖垮平台（加载失败仅告警不致命）。"""

    def test_broken_plugins_do_not_crash(self, tmp_path, clean_registries):
        from metatest.plugins import load_plugins

        d = _make_plugin_dir(tmp_path, {
            "good_plugin.py": GOOD_PLUGIN,
            "bad_syntax.py": BAD_SYNTAX,
            "bad_import.py": BAD_IMPORT,
            "bad_register.py": BAD_REGISTER,
        })
        loaded = load_plugins(None, extra_dirs=[str(d)])
        # 好插件加载成功
        assert any("good_plugin" in n for n in loaded)
        # 坏插件全部被跳过而不是抛异常
        assert not any("bad_syntax" in n for n in loaded)
        assert not any("bad_import" in n for n in loaded)
        assert not any("bad_register" in n for n in loaded)
        # 好插件的算子已注册
        from metatest.mutators.base import custom_python_operators

        assert "hardening_dummy" in custom_python_operators()

    def test_broken_plugins_log_warnings(self, tmp_path, clean_registries, caplog):
        from metatest.plugins import load_plugins

        d = _make_plugin_dir(tmp_path, {"bad_import.py": BAD_IMPORT})
        with caplog.at_level(logging.WARNING, logger="metatest"):
            load_plugins(None, extra_dirs=[str(d)])
        assert any("bad_import" in r.message for r in caplog.records)

    def test_missing_plugin_dir_only_warns(self, tmp_path):
        from metatest.plugins import load_plugins

        loaded = load_plugins(None, extra_dirs=[str(tmp_path / "nope")])
        assert loaded == []


class TestVersionCompat:
    """FR-10 版本兼容声明：MIN_METATEST_VERSION。"""

    def test_incompatible_plugin_skipped(self, tmp_path, clean_registries):
        from metatest.plugins import load_plugins
        from metatest.mutators.base import custom_python_operators

        d = _make_plugin_dir(tmp_path, {"future_plugin.py": INCOMPATIBLE})
        loaded = load_plugins(None, extra_dirs=[str(d)])
        assert loaded == []
        assert "hardening_future" not in custom_python_operators()

    def test_compatible_version_declared_ok(self, tmp_path, clean_registries):
        from metatest.plugins import load_plugins

        d = _make_plugin_dir(tmp_path, {
            "versioned.py": 'MIN_METATEST_VERSION = "0.1"\n' + GOOD_PLUGIN,
        })
        loaded = load_plugins(None, extra_dirs=[str(d)])
        assert any("versioned" in n for n in loaded)


class TestStrategyAndReportHooks:
    """ctx.register_mutation_strategy / ctx.register_report_format。"""

    def test_ctx_registers_mutation_strategy_into_chain(self, tmp_path, clean_registries):
        """插件经 ctx 注册的 llvm_ir 策略进入 C 策略链首（与 docs/adapters.md 承诺一致）。"""
        from metatest.mutators import resolve_mutator
        from metatest.plugins import PluginContext
        from metatest.mutators.base import Mutator

        class DummyIRMutator(Mutator):
            language = "c"

            def generate_for_file(self, rel_path, source, operators):
                return []

        ctx = PluginContext()
        ctx.register_mutation_strategy("c", "llvm_ir", DummyIRMutator)

        class FakeMutationOpts:
            strategy = "auto"
            rule_files = []
            include_globs = []

        class FakeAdapter(dict):
            def get(self, k, default=None):
                return default

        class FakeConfig:
            language = "c"
            mutation = FakeMutationOpts()
            adapter = FakeAdapter()

        mutator, info = resolve_mutator(FakeConfig(), tmp_path)
        assert info["strategy"] == "llvm_ir"
        assert isinstance(mutator, DummyIRMutator)

    def test_ctx_registers_report_format(self, tmp_path, clean_registries):
        from metatest.models import AnalysisResult
        from metatest.plugins import PluginContext
        from metatest.report import custom_report_formats, write_reports

        def fmt_writer(analysis, out_path, config=None, quality=None, gate=None):
            out_path = Path(out_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text("custom", encoding="utf-8")
            return str(out_path)

        ctx = PluginContext()
        ctx.register_report_format("hardening_fmt", fmt_writer)
        assert "hardening_fmt" in custom_report_formats()

        analysis = AnalysisResult(project_name="demo")
        paths = write_reports(analysis, tmp_path / "out", formats=["hardening_fmt"])
        assert "hardening_fmt" in paths
        assert paths["hardening_fmt"].endswith("hardening_fmt.report")

    def test_broken_report_writer_tolerated(self, tmp_path, clean_registries, caplog):
        from metatest.models import AnalysisResult
        from metatest.plugins import PluginContext
        from metatest.report import write_reports

        ctx = PluginContext()
        ctx.register_report_format("hardening_fmt", lambda *a, **k: 1 / 0)

        analysis = AnalysisResult(project_name="demo")
        with caplog.at_level(logging.WARNING, logger="metatest"):
            paths = write_reports(analysis, tmp_path / "out", formats=["hardening_fmt"])
        assert "hardening_fmt" not in paths
        assert any("hardening_fmt" in r.message for r in caplog.records)

    def test_unknown_format_warns(self, tmp_path, caplog):
        from metatest.models import AnalysisResult
        from metatest.report import write_reports

        analysis = AnalysisResult(project_name="demo")
        with caplog.at_level(logging.WARNING, logger="metatest"):
            write_reports(analysis, tmp_path / "out", formats=["totally_unknown"])
        assert any("totally_unknown" in r.message for r in caplog.records)


class TestPluginsListCLI:
    """metatest plugins list 能看到插件注册的各类扩展。"""

    def test_list_after_loading_plugins(self, tmp_path, clean_registries, capsys):
        import importlib

        cli_main = importlib.import_module("metatest.cli.main")  # 模块属性被 main() 遮蔽，须走 import_module
        from metatest.plugins import load_plugins

        d = _make_plugin_dir(tmp_path, {"good_plugin.py": GOOD_PLUGIN})
        load_plugins(None, extra_dirs=[str(d)])

        class Args:
            plugins_cmd = "list"
            dest = None

        rc = cli_main.cmd_plugins(Args(), lambda msg="": print(msg))
        assert rc == 0
        captured = capsys.readouterr().out
        assert "hardening_dummy" in captured
