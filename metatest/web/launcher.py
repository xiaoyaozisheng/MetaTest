"""控制台启动器：`metatest ui` / `python -m metatest.web` / 打包后的 exe 共用入口。"""

from __future__ import annotations

import argparse
import socket
import sys


def init_console() -> None:
    """Windows 控制台默认 GBK，中文输出会乱码；统一切到 UTF-8。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        ctypes.windll.kernel32.SetConsoleCP(65001)
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _free_port(host: str, start: int = 8777) -> int:
    for port in range(start, start + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
            except OSError:
                continue
            return port
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="metatest-ui",
        description="MetaTest 本地控制台（浏览器界面）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=0,
                        help="端口（默认自动选择，从 8777 起）")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--project", default=None, help="启动后直接打开某个项目")
    parser.add_argument("--precheck", default="background", choices=["background", "blocking", "off"],
                        help="启动自检模式：background 后台跑（默认）/ blocking 先跑完 / off 关闭")
    parser.add_argument("--precheck-groups", default=None,
                        help="启动自检只跑部分分组（如 functional,api）")
    parser.add_argument("--no-precheck", action="store_true", help="等同于 --precheck off")
    parser.add_argument("--verbose", action="store_true", help="输出 HTTP 访问日志")
    args = parser.parse_args(argv)
    init_console()

    from metatest.web.server import serve

    port = args.port or _free_port(args.host)
    return serve(host=args.host, port=port, open_browser=not args.no_browser,
                 project=args.project, out=lambda m: print(m, flush=True),
                 precheck="off" if args.no_precheck else args.precheck,
                 precheck_groups=args.precheck_groups)


if __name__ == "__main__":
    sys.exit(main())
