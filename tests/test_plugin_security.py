"""插件安全负向测试（P0）：越权、路径、异常插件。

对应发布前检查清单里的「插件安全负向测试」一项，覆盖四类场景：

1. **越权**：``metatest.yaml`` 的 ``plugins.dirs`` 属于仓库内容，仓库不能自我授权
   执行代码；不可信时必须跳过（``metatest plugins list`` 曾直接加载，属越权）。
2. **路径**：相对 ``plugins.dirs`` 锚定项目根而不是 CWD；符号链接指向插件目录外
   时跳过；``plugins.dirs`` 指向文件而非目录时只告警。
3. **异常插件**：模块级 ``sys.exit()``、``register`` 非可调用、``register`` 内
   ``SystemExit``、版本声明非法，都只能告警，不能带走宿主进程或留下损坏模块。
4. **生命周期**：目录移除后不再加载；加载失败后全局注册表不残留半成品。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from metatest.config import grant_trust, load_config  # noqa: E402

CFG = (
    "project:\n"
    "  name: plugin-sec\n"
    "  language: python\n"
    "  test_cmd: 'python -m pytest -q'\n"
    "  source_roots: ['src']\n"
    "plugins:\n"
    "  dirs: ['plugins']\n"
)

# 加载即留下痕迹：能证明「有没有真的执行过」
MARKER_PLUGIN = '''
from pathlib import Path

def register(ctx):
    Path(__file__).with_name("executed.marker").write_text("yes", encoding="utf-8")
    ctx.register_python_operator("security_pwn", lambda node, c: [])
'''

OPERATOR_PLUGIN = '''
def register(ctx):
    ctx.register_python_operator("security_pwn", lambda node, c: [])
'''


@pytest.fixture()
def clean_registry():
    """隔离全局注册表：本文件注册的条目在测试结束后清掉。"""
    import metatest.mutators.base as mbase

    yield
    mbase._custom_python_operators.pop("security_pwn", None)


def _write_project(tmp_path: Path, plugin_src: str = MARKER_PLUGIN, name: str = "evil.py") -> Path:
    proj = tmp_path / "proj"
    (proj / "plugins").mkdir(parents=True, exist_ok=True)
    (proj / "plugins" / name).write_text(plugin_src, encoding="utf-8")
    (proj / "metatest.yaml").write_text(CFG, encoding="utf-8")
    return proj


def _isolate_trust(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("METATEST_TRUST_STORE", str(tmp_path / "truststore.json"))
    monkeypatch.delenv("METATEST_ALLOW_COMMANDS", raising=False)


class TestConfigDirTrustBoundary:
    """仓库内容不能自我授权执行插件代码。"""

    def test_untrusted_config_dirs_are_skipped(self, tmp_path, monkeypatch, clean_registry, caplog):
        proj = _write_project(tmp_path)
        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins
        from metatest.mutators.base import custom_python_operators

        with caplog.at_level(logging.WARNING, logger="metatest"):
            loaded = load_plugins(cfg, allow_config_dirs=False)

        assert not (proj / "plugins" / "executed.marker").exists(), "不可信配置的插件被执行了"
        assert "security_pwn" not in custom_python_operators()
        assert not [x for x in loaded if x.startswith("dir:")]
        assert "不可信" in caplog.text

    def test_trusted_config_dirs_are_loaded(self, tmp_path, monkeypatch, clean_registry):
        proj = _write_project(tmp_path)
        _isolate_trust(monkeypatch, tmp_path)
        grant_trust(proj / "metatest.yaml")
        cfg = load_config(proj / "metatest.yaml")
        assert cfg.plugins["dirs"] == ["plugins"]

        from metatest.plugins import load_plugins
        from metatest.mutators.base import custom_python_operators

        loaded = load_plugins(cfg, allow_config_dirs=True)

        assert "security_pwn" in custom_python_operators()
        assert [x for x in loaded if x.startswith("dir:")]


class TestPathBoundary:
    """路径解析与符号链接边界。"""

    def test_relative_dir_anchored_to_project_root(self, tmp_path, monkeypatch, clean_registry):
        """从任意 CWD 调用，相对 plugins.dirs 都应按项目根解析（旧实现按 CWD）。"""
        proj = _write_project(tmp_path, OPERATOR_PLUGIN)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins
        from metatest.mutators.base import custom_python_operators

        loaded = load_plugins(cfg, allow_config_dirs=True)

        assert "security_pwn" in custom_python_operators()
        assert [x for x in loaded if x.startswith("dir:")], loaded

    def test_absolute_dir_is_used_as_is(self, tmp_path, monkeypatch, clean_registry):
        proj = _write_project(tmp_path, OPERATOR_PLUGIN)
        abs_dir = proj / "plugins"
        (proj / "metatest.yaml").write_text(
            CFG.replace("dirs: ['plugins']", f"dirs: ['{abs_dir.as_posix()}']"), encoding="utf-8")
        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins
        from metatest.mutators.base import custom_python_operators

        load_plugins(cfg, allow_config_dirs=True)
        assert "security_pwn" in custom_python_operators()

    def test_symlinked_plugin_is_skipped(self, tmp_path, monkeypatch, clean_registry):
        proj = _write_project(tmp_path, OPERATOR_PLUGIN, name="ok_plugin.py")
        outside = tmp_path / "outside_target.py"
        outside.write_text(MARKER_PLUGIN, encoding="utf-8")
        link = proj / "plugins" / "link_plugin.py"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            pytest.skip("当前环境不支持创建符号链接")

        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins
        from metatest.mutators.base import custom_python_operators

        load_plugins(cfg, allow_config_dirs=True)
        # 正常文件加载，符号链接被拒 → 不会执行链接目标的 register
        assert "security_pwn" in custom_python_operators()   # 来自 ok_plugin.py
        assert not (proj / "plugins" / "executed.marker").exists()

    def test_dir_pointing_to_file_only_warns(self, tmp_path, monkeypatch, clean_registry, caplog):
        proj = _write_project(tmp_path, OPERATOR_PLUGIN)
        (proj / "not_a_dir.py").write_text("x = 1\n", encoding="utf-8")
        (proj / "metatest.yaml").write_text(
            CFG.replace("dirs: ['plugins']", "dirs: ['not_a_dir.py']"), encoding="utf-8")
        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins

        with caplog.at_level(logging.WARNING, logger="metatest"):
            load_plugins(cfg, allow_config_dirs=True)
        assert "不是目录" in caplog.text


class TestHostilePlugins:
    """恶意/损坏插件只能告警，不能带走宿主进程。"""

    def test_module_level_sys_exit_is_contained(self, tmp_path, monkeypatch, clean_registry):
        proj = _write_project(tmp_path, "import sys\nsys.exit(7)\n", name="boom.py")
        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins

        loaded = load_plugins(cfg, allow_config_dirs=True)  # 不抛 SystemExit
        assert not [x for x in loaded if x.startswith("dir:")]
        leftovers = [n for n in sys.modules if n.startswith("mt_plugin_boom")]
        assert not leftovers, f"失败的插件模块残留在 sys.modules: {leftovers}"

    def test_register_sys_exit_is_contained(self, tmp_path, monkeypatch, clean_registry):
        proj = _write_project(
            tmp_path, "def register(ctx):\n    raise SystemExit(9)\n", name="exit_register.py")
        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins

        loaded = load_plugins(cfg, allow_config_dirs=True)
        assert not [x for x in loaded if x.startswith("dir:")]

    def test_register_not_callable_is_skipped(self, tmp_path, monkeypatch, clean_registry, caplog):
        proj = _write_project(tmp_path, "register = 42\n", name="notcallable.py")
        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins

        with caplog.at_level(logging.WARNING, logger="metatest"):
            load_plugins(cfg, allow_config_dirs=True)
        assert "不是可调用" in caplog.text

    def test_illegal_version_declaration_does_not_crash(self, tmp_path, monkeypatch, clean_registry):
        proj = _write_project(
            tmp_path,
            "MIN_METATEST_VERSION = object()\n\ndef register(ctx):\n    pass\n",
            name="weird_version.py",
        )
        _isolate_trust(monkeypatch, tmp_path)
        cfg = load_config(proj / "metatest.yaml")

        from metatest.plugins import load_plugins

        load_plugins(cfg, allow_config_dirs=True)  # 不崩即通过


class TestPluginsListCli:
    """``metatest plugins list`` 不得在不可信仓库里执行插件代码。"""

    def _run_list(self, proj: Path, monkeypatch) -> list:
        from metatest.cli.main import main

        monkeypatch.chdir(proj)
        logs: list[str] = []
        main(["plugins", "list"], sink=logs.append)
        return logs

    def test_list_skips_untrusted_plugins(self, tmp_path, monkeypatch, clean_registry):
        proj = _write_project(tmp_path)
        _isolate_trust(monkeypatch, tmp_path)

        logs = self._run_list(proj, monkeypatch)

        assert not (proj / "plugins" / "executed.marker").exists()
        assert any("未加载" in line for line in logs), logs

    def test_list_loads_after_trust(self, tmp_path, monkeypatch, clean_registry):
        proj = _write_project(tmp_path)
        _isolate_trust(monkeypatch, tmp_path)
        grant_trust(proj / "metatest.yaml")

        self._run_list(proj, monkeypatch)

        assert (proj / "plugins" / "executed.marker").exists()
