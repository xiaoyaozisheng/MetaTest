"""生成 shields.io endpoint 徽章 JSON —— 让 README 里的数字自己更新。

为什么需要：README 首屏的「测试 351 条」「覆盖率 75%」一旦写死，每加一条用例就过期，
读者看到的数字和仓库真实状态脱节（本仓库真踩过：文档写 196 条，实际 278 条）。改成
CI 每次跑完生成 JSON，徽章从 JSON 读，数字永远跟着代码走。

产物（默认写到 ``.badges-out/``，由 CI 推到 ``badges`` 分支）：

====================  ============================================
tests.json            ``{"label": "tests", "message": "350 passed, 1 skipped"}``
coverage.json         ``{"label": "coverage", "message": "75.2%"}``
selftest.json         ``{"label": "selftest", "message": "17 benchmarks"}``
version.json          ``{"label": "version", "message": "0.1.0"}``
====================  ============================================

没有数据时写成 ``n/a`` + 灰色，而不是猜一个看起来正常的数字。

用法：
    python scripts/make_badges.py --junit junit.xml --coverage coverage.json --out .badges-out
    python scripts/make_badges.py --out .badges-out        # 只出静态项（自检基准数/版本）
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

UNKNOWN = "n/a"
GREY = "lightgrey"


def parse_junit(path: Path) -> dict:
    """统计 JUnit XML：总数 / 通过 / 失败 / 错误 / 跳过。

    用 junit 而不是解析 pytest 的摘要行：摘要行格式随 pytest 版本和 ``-q`` 层级变化，
    XML 是稳定契约，而且失败/错误/跳过三类能分开。
    """
    root = ET.parse(path).getroot()
    total = passed = failed = errors = skipped = 0
    for case in root.iter("testcase"):
        total += 1
        if case.find("failure") is not None:
            failed += 1
        elif case.find("error") is not None:
            errors += 1
        elif case.find("skipped") is not None:
            skipped += 1
        else:
            passed += 1
    return {
        "total": total, "passed": passed, "failed": failed,
        "errors": errors, "skipped": skipped,
    }


def tests_badge(stats: dict | None) -> dict:
    """用例数徽章：失败/错误 → 红，全绿 → 绿，无数据 → 灰。"""
    if not stats or not stats.get("total"):
        return {"schemaVersion": 1, "label": "tests", "message": UNKNOWN, "color": GREY}
    parts = [f"{stats['passed']} passed"]
    if stats.get("failed"):
        parts.append(f"{stats['failed']} failed")
    if stats.get("errors"):
        parts.append(f"{stats['errors']} errors")
    if stats.get("skipped"):
        parts.append(f"{stats['skipped']} skipped")
    bad = stats.get("failed", 0) + stats.get("errors", 0)
    return {
        "schemaVersion": 1, "label": "tests", "message": ", ".join(parts),
        "color": "red" if bad else "green",
    }


def coverage_badge(percent: float | None) -> dict:
    """覆盖率徽章：分档上色。

    绿色档刻意对齐 **门禁地板 73%**（而不是 75% 的基线）：徽章要和 CI 的通过/失败
    说同一句话。按基线分档会让 74.9% 和 75.1% 换来换去——门禁明明是绿的，徽章却在
    「黄绿」和「绿」之间抖，读的人只会以为数据坏了。
    """
    if percent is None:
        return {"schemaVersion": 1, "label": "coverage", "message": UNKNOWN, "color": GREY}
    if percent >= 85:
        color = "brightgreen"
    elif percent >= 73:          # = CI 覆盖率地板
        color = "green"
    elif percent >= 65:
        color = "yellow"
    else:
        color = "red"
    return {
        "schemaVersion": 1, "label": "coverage",
        "message": f"{percent:.1f}%", "color": color,
    }


def selftest_badge(count: int | None) -> dict:
    if not count:
        return {"schemaVersion": 1, "label": "selftest", "message": UNKNOWN, "color": GREY}
    return {
        "schemaVersion": 1, "label": "selftest",
        "message": f"{count} benchmarks", "color": "blueviolet",
    }


def version_badge(version: str | None) -> dict:
    if not version:
        return {"schemaVersion": 1, "label": "version", "message": UNKNOWN, "color": GREY}
    return {"schemaVersion": 1, "label": "version", "message": version, "color": "blue"}


def count_benchmarks(root: Path) -> int:
    """自检基准数 = ``metatest/metatests`` 下的子目录数（每个目录一个已知答案项目）。"""
    base = root / "metatest" / "metatests"
    if not base.is_dir():
        return 0
    return sum(1 for p in base.iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))


def read_version(root: Path) -> str | None:
    """从源码读版本号；不 import metatest——脚本要能在没装包的环境里跑。"""
    init = root / "metatest" / "__init__.py"
    try:
        text = init.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.M)
    return m.group(1) if m else None


def read_coverage(path: Path | None) -> float | None:
    """读 ``coverage json`` 的总覆盖率；字段缺失或文件无效都当作「没有数据」。"""
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    totals = data.get("totals") if isinstance(data, dict) else None
    if not isinstance(totals, dict):
        return None
    pct = totals.get("percent_covered")
    return float(pct) if isinstance(pct, (int, float)) else None


def build(root: Path, junit: Path | None, coverage: Path | None) -> dict:
    stats = None
    if junit is not None and junit.is_file():
        try:
            stats = parse_junit(junit)
        except ET.ParseError:
            stats = None
    return {
        "tests.json": tests_badge(stats),
        "coverage.json": coverage_badge(read_coverage(coverage)),
        "selftest.json": selftest_badge(count_benchmarks(root)),
        "version.json": version_badge(read_version(root)),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成 shields.io endpoint 徽章 JSON")
    ap.add_argument("--junit", type=Path, help="pytest 的 junit xml（--junitxml 产出）")
    ap.add_argument("--coverage", type=Path, help="coverage json（--cov-report=json 产出）")
    ap.add_argument("--out", type=Path, default=Path(".badges-out"), help="输出目录")
    ap.add_argument("--root", type=Path, default=Path("."), help="仓库根（读版本与基准数）")
    args = ap.parse_args(argv)

    payloads = build(args.root.resolve(), args.junit, args.coverage)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, payload in payloads.items():
        (args.out / name).write_text(
            json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"[badges] {name}: {payload['label']}={payload['message']} ({payload['color']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
