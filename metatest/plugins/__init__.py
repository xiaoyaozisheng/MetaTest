"""插件机制（PRD FR-10）：变异算子插件、语言适配器插件、变异策略插件、报告插件。

加载方式：
  * entry_points 组 "metatest.plugins"（安装包形式分发）
  * 配置 plugins.dirs / CLI --plugin-dir（本地目录：单个 .py 或含 __init__.py 的包）

插件契约：模块提供 register(ctx) 函数；ctx 提供注册 API（见 templates/）。
可选声明：MIN_METATEST_VERSION = "0.1" —— 平台版本低于该值时告警并跳过（FR-10 版本兼容）。

健壮性承诺：任何一个插件加载/注册失败只告警，不中断平台运行。
"""

from __future__ import annotations

import importlib.util
import logging
import re
import sys
from pathlib import Path

logger = logging.getLogger("metatest")


def _version_tuple(v: str) -> tuple:
    """'0.2.1' -> (0, 2, 1)；忽略非数字后缀（如 '0.2rc1' -> (0, 2)）。"""
    parts = re.findall(r"\d+", str(v))
    return tuple(int(p) for p in parts) if parts else (0,)


def _check_compat(module) -> str | None:
    """返回需要拦截的最低版本要求（不满足时），满足则返回 None。"""
    required = getattr(module, "MIN_METATEST_VERSION", None)
    if not required:
        return None
    from metatest import __version__

    if _version_tuple(required) > _version_tuple(__version__):
        return str(required)
    return None


class PluginContext:
    """提供给插件的注册 API。"""

    def register_python_operator(self, name: str, fn) -> None:
        from metatest.mutators.base import register_python_operator

        register_python_operator(name, fn)
        logger.info("插件注册 Python 变异算子: %s", name)

    def register_c_operator(self, name: str, fn) -> None:
        from metatest.mutators.base import register_c_operator

        register_c_operator(name, fn)
        logger.info("插件注册 C 变异算子: %s", name)

    def register_adapter(self, name: str, cls) -> None:
        from metatest.adapters import register_adapter

        register_adapter(name, cls)
        logger.info("插件注册适配器: %s", name)

    def register_mutation_strategy(self, language: str, name: str, factory) -> None:
        """注册外部变异策略（如 IR 级引擎）；注册后进入该语言的策略链。"""
        from metatest.mutators import register_mutation_strategy

        register_mutation_strategy(language, name, factory)
        logger.info("插件注册变异策略: %s/%s", language, name)

    def register_report_format(self, name: str, writer) -> None:
        """注册自定义报告格式（write_reports 按名分发，config report.formats 可引用）。"""
        from metatest.report import register_report_format

        register_report_format(name, writer)
        logger.info("插件注册报告格式: %s", name)


def _invoke_register(module, ctx, label: str) -> bool:
    """版本兼容检查 + 调用 register(ctx)。不满足兼容或注册失败均只告警。"""
    required = _check_compat(module)
    if required is not None:
        from metatest import __version__

        logger.warning(
            "插件 %s 要求 MetaTest >= %s，当前 %s，已跳过（FR-10 版本兼容声明）",
            label, required, __version__,
        )
        return False
    register = getattr(module, "register", None)
    if register is None:
        logger.warning("插件 %s 未定义 register(ctx)，已跳过", label)
        return False
    if not callable(register):
        logger.warning("插件 %s 的 register 不是可调用对象，已跳过", label)
        return False
    try:
        register(ctx)
    except (Exception, SystemExit) as e:  # noqa: BLE001 —— 插件失败不致命
        # SystemExit 单独兜住：插件在模块级调用 sys.exit() 会把宿主进程带走，
        # 与「任何单个插件失败只告警」的承诺冲突（KeyboardInterrupt 仍向上传播）。
        logger.warning("注册插件 %s 失败: %s", label, e)
        return False
    return True


def load_plugins(config=None, extra_dirs=(), allow_config_dirs: bool = True) -> list:
    """加载所有插件，返回已加载模块名列表。任何单个插件失败仅告警不致命。

    ``allow_config_dirs`` 是安全边界：``metatest.yaml`` 的 ``plugins.dirs`` 属于
    仓库内容，仓库无法自我授权执行代码。调用方须传入信任判定结果（
    ``commands_allowed``），不可信时跳过配置里的目录（仅告警），CLI 显式
    ``--plugin-dir`` 仍照常加载（那是用户当前会话的显式动作）。
    """
    ctx = PluginContext()
    loaded = []
    # 1. entry points（来自已安装分发包：用户主动安装，视为可信）
    try:
        from importlib.metadata import entry_points

        eps = entry_points(group="metatest.plugins")
        for ep in eps:
            try:
                module = ep.load()
                if _invoke_register(module, ctx, f"entry_point:{ep.name}"):
                    loaded.append(f"entry_point:{ep.name}")
            except (Exception, SystemExit) as e:
                logger.warning("加载插件 %s 失败: %s", ep.name, e)
    except Exception as e:
        logger.warning("扫描 entry point 插件失败: %s", e)

    # 2. CLI 显式目录
    for d in list(extra_dirs):
        for module, path in _load_dir(Path(d)):
            if _invoke_register(module, ctx, str(path)):
                loaded.append(f"dir:{getattr(module, '__name__', d)}")

    # 3. 配置里的目录（受信任约束；相对路径锚定项目根，不锚定 CWD）
    cfg_dirs = list((config.plugins.get("dirs") or [])) if config is not None else []
    if cfg_dirs and not allow_config_dirs:
        logger.warning(
            "配置 plugins.dirs 含 %d 个目录，但当前配置不可信，已跳过；"
            "确认后再执行 metatest allow（或 CI 用 METATEST_ALLOW_COMMANDS=1）",
            len(cfg_dirs),
        )
        cfg_dirs = []
    base = Path(getattr(config, "project_root", None) or Path.cwd())
    for d in cfg_dirs:
        p = Path(d)
        resolved = p if p.is_absolute() else (base / p)
        for module, path in _load_dir(resolved):
            if _invoke_register(module, ctx, str(path)):
                loaded.append(f"dir:{getattr(module, '__name__', d)}")
    return loaded


def _load_dir(d: Path):
    """加载目录下的 .py 插件与包插件；单个文件导入失败只告警，不影响其余插件。"""
    if not d.exists():
        logger.warning("插件目录不存在: %s", d)
        return
    if not d.is_dir():
        logger.warning("插件路径不是目录: %s", d)
        return
    for path in sorted(d.iterdir()):
        if path.name.startswith("_") or path.name.startswith("."):
            continue
        # 符号链接可指向仓库外/系统目录，加载它等于绕过「插件目录」边界
        if path.is_symlink():
            logger.warning("跳过符号链接插件: %s", path)
            continue
        try:
            if path.is_file() and path.suffix == ".py":
                yield _import_file(path), path
            elif path.is_dir() and (path / "__init__.py").exists():
                yield _import_file(path / "__init__.py", module_name=f"mt_plugin_{path.name}"), path
        except (Exception, SystemExit) as e:  # noqa: BLE001 —— 坏插件不拖垮平台
            logger.warning("导入插件 %s 失败: %s", path, e)


def _import_file(path: Path, module_name: str | None = None):
    name = module_name or f"mt_plugin_{path.stem}_{abs(hash(str(path))) % 10000}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法为插件创建模块规格: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        # 导入失败（含插件模块级 sys.exit）要把半成品模块从 sys.modules 摘掉，
        # 否则后续同名导入会拿到损坏模块。
        sys.modules.pop(name, None)
        raise
    return module
