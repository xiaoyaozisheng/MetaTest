"""桌面窗口启动器：把本地控制台装进原生窗口，双击即用、不依赖浏览器。

与 `metatest ui`（浏览器模式）共用同一套 HTTP 服务、判定语义与前端资源：
  * 服务仍只监听 127.0.0.1；
  * 窗口组件缺失或启动失败时自动退回浏览器模式，功能不降级；
  * 打包成无控制台 exe 后，标准输出重定向到 ~/.metatest/ui.log，便于排查。
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
import webbrowser
from pathlib import Path

WINDOW_TITLE = "MetaTest 控制台"
WINDOW_SIZE = (1280, 860)
MIN_SIZE = (980, 680)


def _redirect_output_to_log() -> None:
    """窗口模式没有控制台，把 print 输出落到日志文件。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_path = Path.home() / ".metatest" / "ui.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    sys.stdout = stream
    sys.stderr = stream
    print(f"\n===== MetaTest 桌面版启动 {time.strftime('%Y-%m-%d %H:%M:%S')} =====", flush=True)


def launch(host: str = "127.0.0.1", port: int = 0, project: str | None = None,
           precheck: str = "background", precheck_groups=None, verbose: bool = False) -> int:
    from metatest.web.launcher import _free_port, init_console

    init_console()
    _redirect_output_to_log()

    try:
        import webview
    except Exception as e:  # 未安装窗口组件：退回浏览器模式
        print(f"[desktop] 窗口组件不可用（{e}），改用浏览器模式", flush=True)
        from metatest.web.server import serve

        return serve(host=host, port=port or _free_port(host), open_browser=True,
                     project=project, out=lambda m: print(m, flush=True),
                     precheck=precheck, precheck_groups=precheck_groups)

    from metatest.web.server import _start_precheck, create_server

    actual_port = port or _free_port(host)
    httpd = create_server(host, actual_port, verbose=verbose)
    actual_port = httpd.server_address[1]
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{actual_port}/"
    if project:
        url += f"?project={project}"

    print("[desktop] " + "=" * 54, flush=True)
    print(f"[desktop] 本地服务: {url}", flush=True)
    print("[desktop] 关闭窗口即退出；服务仅监听本机回环地址。", flush=True)
    print("[desktop] " + "=" * 54, flush=True)

    server_thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.2},
        name="metatest-http", daemon=True,
    )
    server_thread.start()

    if precheck != "off":
        _start_precheck(precheck, precheck_groups, 900, lambda m: print(m, flush=True))

    try:
        webview.create_window(WINDOW_TITLE, url, width=WINDOW_SIZE[0], height=WINDOW_SIZE[1],
                              min_size=MIN_SIZE, text_select=True)
        webview.start()
    except Exception as e:  # 窗口后端异常：退回浏览器，服务保持可用
        print(f"[desktop] 窗口启动失败（{e}），改用浏览器模式", flush=True)
        try:
            webbrowser.open(url)
        except Exception:
            pass
        try:
            server_thread.join()
        except KeyboardInterrupt:
            pass
    finally:
        httpd.shutdown()
        httpd.server_close()
        print("[desktop] 已退出", flush=True)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="metatest-desktop",
        description="MetaTest 桌面版（原生窗口，复用本地 Web 控制台）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=0, help="端口（默认自动选择，从 8777 起）")
    parser.add_argument("--project", default=None, help="启动后直接打开某个项目")
    parser.add_argument("--precheck", default="background", choices=["background", "blocking", "off"],
                        help="启动自检模式：background 后台跑（默认）/ blocking 先跑完 / off 关闭")
    parser.add_argument("--precheck-groups", default=None,
                        help="启动自检只跑部分分组（如 functional,api）")
    parser.add_argument("--no-precheck", action="store_true", help="等同于 --precheck off")
    parser.add_argument("--verbose", action="store_true", help="输出 HTTP 访问日志")
    args = parser.parse_args(argv)
    return launch(host=args.host, port=args.port, project=args.project,
                  precheck="off" if args.no_precheck else args.precheck,
                  precheck_groups=args.precheck_groups, verbose=args.verbose)


if __name__ == "__main__":
    sys.exit(main())
