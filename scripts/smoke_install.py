"""安装冒烟测试：从干净环境装一遍，确认装完就能用。

回答的问题是：**``pip install .`` 之后，用户拿到的东西能跑吗？**
单元测试跑的是源码目录（cwd 里有 ``metatest/`` 包），掩盖不了打包漏文件、
entry point 写错、示例资源缺失这类发布级问题。

步骤（任何一步失败即退出码 1）：

1. 新建临时 venv（不污染当前环境）；
2. ``pip install .``（走真实构建，不 --no-deps，暴露依赖声明问题）；
3. ``metatest --version`` —— entry point 是否注册成功；
4. ``metatest selftest`` —— 内置基准能否在干净环境跑通；
5. 复制 ``examples/python_demo`` 到临时目录，``metatest run`` —— 最小真实链路。

用法：
    python scripts/smoke_install.py                 # 全流程（约 1–3 分钟，需联网装依赖）
    python scripts/smoke_install.py --skip-run      # 只装 + selftest（CI 快速档）
    python scripts/smoke_install.py --keep          # 保留临时目录便于排查

建议在 CI 里跑：``python scripts/smoke_install.py --skip-run``。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "python_demo"


def _ensure_utf8_stdio() -> None:
    """Windows/CI 管道默认 cp1252，本脚本的中文输出会直接 UnicodeEncodeError。

    GitHub 的 windows runner 就是这样：一旦管道编码不是 UTF-8，脚本第一行
    ``print("[smoke] 临时目录 …")`` 就崩，作业 13 秒失败、看不出任何原因。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _run(cmd: list[str], cwd: Path, timeout: int, label: str) -> subprocess.CompletedProcess:
    print(f"[smoke] {label}: {' '.join(str(c) for c in cmd)}")
    env = dict(os.environ)
    env.pop("METATEST_ALLOW_COMMANDS", None)   # 让信任判定走显式参数，别被环境变量掩盖
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.run(
            [str(c) for c in cmd], cwd=str(cwd), env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        print(f"[smoke] ✗ {label} 超时（>{timeout}s）")
        return subprocess.CompletedProcess(cmd, 124, "", "timeout")
    tail = (proc.stdout or "").strip().splitlines()[-6:]
    for line in tail:
        print(f"        {line}")
    if proc.returncode != 0:
        err = (proc.stderr or "").strip().splitlines()[-6:]
        for line in err:
            print(f"        [stderr] {line}")
    return proc


def main(argv=None) -> int:
    _ensure_utf8_stdio()
    ap = argparse.ArgumentParser(description="安装冒烟测试")
    ap.add_argument("--python", default=sys.executable, help="用于创建 venv 的解释器")
    ap.add_argument("--skip-run", action="store_true", help="跳过示例 run（省时间）")
    ap.add_argument("--keep", action="store_true", help="保留临时目录")
    ap.add_argument("--install-timeout", type=int, default=600)
    args = ap.parse_args(argv)

    work = Path(tempfile.mkdtemp(prefix="metatest-smoke-"))
    venv = work / "venv"
    print(f"[smoke] 临时目录 {work}")
    failures: list[str] = []

    try:
        proc = _run([args.python, "-m", "venv", str(venv)], ROOT, 180, "创建 venv")
        if proc.returncode != 0:
            print("[smoke] ✗ 创建 venv 失败")
            return 1
        py = _venv_python(venv)

        steps = [
            ([py, "-m", "pip", "install", "--quiet", "--upgrade", "pip"], ROOT, 300, "升级 pip"),
            ([py, "-m", "pip", "install", "--quiet", str(ROOT)], ROOT, args.install_timeout, "安装本项目"),
            ([py, "-m", "metatest", "--version"], work, 60, "metatest --version"),
            ([py, "-m", "metatest", "selftest"], work, 600, "metatest selftest"),
        ]
        for cmd, cwd, timeout, label in steps:
            proc = _run(cmd, cwd, timeout, label)
            if proc.returncode != 0:
                failures.append(label)

        # entry point（脚本名）也必须可用，而不只是 python -m
        proc = _run([str(py.parent / ("metatest.exe" if os.name == "nt" else "metatest")), "--version"],
                    work, 60, "console script metatest --version")
        if proc.returncode != 0:
            failures.append("console script")

        if not args.skip_run and not failures:
            demo = work / "python_demo"
            shutil.copytree(EXAMPLE, demo, ignore=shutil.ignore_patterns(
                ".metatest", "__pycache__", "*.pyc"))
            proc = _run([py, "-m", "metatest", "run", "--allow-commands", "--no-cache",
                         "--project-root", str(demo), "--config", str(demo / "metatest.yaml")],
                        demo, 600, "示例 run")
            if proc.returncode not in (0, 1):   # 1 = 质量门禁未过，链路本身是通的
                failures.append("示例 run")
            if not (demo / ".metatest" / "report" / "report.html").exists():
                failures.append("示例 run 未产出报告")
    finally:
        if args.keep:
            print(f"[smoke] 保留临时目录：{work}")
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        print(f"[smoke] ✗ 失败 {len(failures)} 项：{', '.join(failures)}")
        return 1
    print("[smoke] ✓ 干净环境安装、启动、自检、示例链路均通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
