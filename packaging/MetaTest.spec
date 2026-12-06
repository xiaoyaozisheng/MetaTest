# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 配置：MetaTest 桌面窗口版（Windows / macOS / Linux 通用）。

打包内容：
  * metatest 包全部子模块
  * 前端静态资源 metatest/web/static
  * 元测试基准项目库 metatest/metatests（自检必须）
  * 插件模板 metatest/plugins/templates
  * pywebview 窗口组件（含 WebView2 / EdgeChromium 后端依赖）
可选依赖（tree-sitter / coverage / pytest-cov）安装时自动打进去。
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent
PACKAGE = ROOT / "metatest"

datas = [
    (str(PACKAGE / "web" / "static"), "metatest/web/static"),
    (str(PACKAGE / "metatests"), "metatest/metatests"),
    (str(PACKAGE / "plugins" / "templates"), "metatest/plugins/templates"),
]

hiddenimports = collect_submodules("metatest")
for optional in ("yaml", "tree_sitter", "tree_sitter_c", "coverage", "pytest_cov"):
    try:
        __import__(optional)
    except Exception:
        continue
    hiddenimports.append(optional)
    if optional.startswith("tree_sitter"):
        hiddenimports.extend(collect_submodules(optional))

# 桌面窗口：源码里是延迟 import，需要显式收集子模块与包内资源
binaries = []
for desktop_pkg in ("webview", "clr_loader"):
    try:
        __import__(desktop_pkg)
    except Exception:
        continue
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(desktop_pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports.extend(pkg_hidden)
    hiddenimports.extend(collect_submodules(desktop_pkg))
try:
    __import__("clr")
    hiddenimports.append("clr")
except Exception:
    pass

icon = ROOT / "packaging" / "metatest.ico"

a = Analysis(
    [str(ROOT / "packaging" / "metatest_app.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "PySide6", "PyQt5", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="MetaTest",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    icon=str(icon) if icon.exists() else None,
)
