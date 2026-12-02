#!/usr/bin/env python
"""启动自检脚本：一条命令跑完功能测试 + 自动化 + 接口测试。

用法（仓库根目录，或任意目录）：

    python scripts/startup_check.py                 # 全量三组
    python scripts/startup_check.py --groups api     # 只跑接口测试
    python scripts/startup_check.py --json           # 机器可读报告
    python scripts/startup_check.py --timeout 300    # 单组超时

退出码：0 通过；3 有用例失败；2 环境不可用（找不到 pytest / 未收集到用例）。
报告写入 ~/.metatest/precheck_last.json，历史追加到 precheck_history.jsonl。

挂到 Windows 登录启动（可选，需管理员以外的普通权限）：
    schtasks /Create /SC ONLOGON /TN MetaTestStartupCheck ^
             /TR "\"D:\\Python\\python.exe\" \"C:\\path\\to\\MetaTest\\scripts\\startup_check.py\" --quiet"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from metatest import precheck  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="MetaTest 启动自检：功能测试 + 自动化 + 接口测试",
    )
    parser.add_argument("--groups", default=None,
                        help="只跑指定分组：functional,automation,api（逗号分隔）")
    parser.add_argument("--timeout", type=float, default=precheck.DEFAULT_TIMEOUT,
                        help=f"单组超时秒数（默认 {precheck.DEFAULT_TIMEOUT}）")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON 报告")
    parser.add_argument("--no-write", action="store_true", help="不写报告与历史")
    parser.add_argument("--quiet", action="store_true", help="只输出最终结论")
    parser.add_argument("--list", action="store_true", help="列出分组")
    args = parser.parse_args(argv)

    if args.list:
        for group in precheck.GROUPS:
            print(f"  {group['key']:<11} {group['title']}  —  {group['desc']}")
        return 0

    try:
        selected = precheck.select_groups(args.groups)
    except ValueError as e:
        print(f"[precheck] {e}", file=sys.stderr)
        return 2

    progress = None if (args.quiet or args.json) else (lambda msg: print(msg, flush=True))
    try:
        report = precheck.run_precheck(
            groups=[g["key"] for g in selected],
            timeout=args.timeout,
            progress=progress,
            write=not args.no_write,
        )
    except KeyboardInterrupt:
        print("[precheck] 已中断", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.quiet:
        print(report["summary_line"])

    if report["status"] != "passed":
        if not args.json:
            for group in report["groups"]:
                if group["status"] in ("failed", "error") and group["output_tail"]:
                    print(f"\n--- {group['title']} 输出（尾部）---")
                    print(group["output_tail"])
        return precheck.exit_code_for(report)

    if not args.quiet and not args.json:
        print(f"报告: {precheck.REPORT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
