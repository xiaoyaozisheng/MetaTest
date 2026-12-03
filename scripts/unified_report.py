"""统一测试有效性口径报告：聚合多个 MetaTest 项目的变异得分。

用法（在仓库根目录或任意目录执行）：

    python scripts/unified_report.py [项目目录 ...]

项目目录指含 ``.metatest/report/results.json`` 的目录（即执行过
``metatest run`` 的项目根）。缺省聚合本仓库的两个演示项目：

    examples/java_demo            （Java / Maven + JUnit，AST+规则变异）
    examples/java_demo/frontend   （JS / vitest，command 适配器 + 规则变异）

口径说明见 README「测试有效性统一口径」一节。要点：

* 变异得分 = killed / (killed + survived + timeout)，等价变异与 error 不进分母；
* E2E（如 Playwright）只作回归防线与基线门槛，**不参与**得分；
* 跨技术栈可比的前提是算子口径对齐（本仓库前端规则文件与内置 Java 规则同源）。

退出码：聚合得分低于 --fail-under 阈值时为 1，可用于 CI 门槛。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEFAULT_PROJECTS = ("examples/java_demo", "examples/java_demo/frontend")

# results.json 里可判定的"坏"状态；timeout 视为被杀死（测试挂起也是行为差异被发现）
_BAD = ("survived", "error")


def load_result(project_dir: Path) -> dict:
    """读取单个项目的 results.json，缺文件/坏 JSON 时抛 SystemExit 语义的 ValueError。"""
    path = project_dir / ".metatest" / "report" / "results.json"
    if not path.exists():
        raise ValueError(
            f"{project_dir}: 未找到 {path} —— 先在项目目录执行 metatest run"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{project_dir}: results.json 读取失败（{exc}）") from exc
    if data.get("schema") != "metatest/results@1":
        raise ValueError(f"{project_dir}: results.json schema 不受支持: {data.get('schema')!r}")
    return data


def score_of(summary: dict) -> tuple[int, int, float | None]:
    """(分母, killed, 得分)。分母 = killed + survived + timeout；等价/error 不计。"""
    killed = summary.get("killed", 0)
    denom = killed + summary.get("survived", 0) + summary.get("timeout", 0)
    pct = (killed / denom * 100) if denom else None
    return denom, killed, pct


def aggregate(results: list[dict]) -> dict:
    """按同一公式聚合多项目得分。"""
    killed = survived = timeout = equivalent = error = 0
    for r in results:
        s = r["summary"]
        killed += s.get("killed", 0)
        survived += s.get("survived", 0)
        timeout += s.get("timeout", 0)
        equivalent += s.get("equivalent", 0)
        error += s.get("error", 0)
    denom = killed + survived + timeout
    pct = (killed / denom * 100) if denom else None
    return {
        "total": killed + survived + timeout + equivalent + error,
        "killed": killed,
        "survived": survived,
        "timeout": timeout,
        "equivalent": equivalent,
        "error": error,
        "mutation_score_percent": round(pct, 1) if pct is not None else None,
    }


def _engine_of(result: dict) -> str:
    """变异引擎描述：strategy 字段或变异体上的 engine 标记。"""
    strategy = result.get("strategy")
    if isinstance(strategy, dict):
        strategy = strategy.get("name") or strategy.get("kind")
    engines = {m.get("engine") for m in result.get("mutants", []) if m.get("engine")}
    parts = [p for p in (strategy, "/".join(sorted(engines)) or None) if p]
    return " + ".join(parts) or "-"


def render_table(results: list[dict], dirs: list[Path]) -> str:
    rows = []
    for d, r in zip(dirs, results):
        denom, killed, pct = score_of(r["summary"])
        s = r["summary"]
        rows.append((
            r.get("project", {}).get("name", d.name),
            r.get("project", {}).get("language", "?"),
            _engine_of(r),
            f"{s.get('total', 0)}",
            f"{killed}/{denom}",
            f"{pct:.1f}%" if pct is not None else "-",
        ))
    agg = aggregate(results)
    width = max(len(x) for row in rows for x in row) + 2
    lines = []
    head = ("项目", "语言", "引擎", "变异体", "killed/分母", "得分")
    lines.append("".join(f"{h:<{w}}" for h, w in zip(head, [width] * 6)))
    lines.append("-" * (width * 6))
    for row in rows:
        lines.append("".join(f"{c:<{width}}" for c in row))
    lines.append("-" * (width * 6))
    total_line = (f"合计 ({len(rows)} 个项目)", "", "",
                  str(agg["total"]),
                  f"{agg['killed']}/{agg['killed'] + agg['survived'] + agg['timeout']}",
                  f"{agg['mutation_score_percent']:.1f}%" if agg["mutation_score_percent"] is not None else "-")
    lines.append("".join(f"{c:<{width}}" for c in total_line))
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="聚合多个 MetaTest 项目的变异得分")
    parser.add_argument("projects", nargs="*", default=[],
                        help="项目目录（含 .metatest/report/results.json），缺省为仓库两个演示项目")
    parser.add_argument("--json", dest="json_out", metavar="PATH",
                        help="同时输出 JSON 到指定路径")
    parser.add_argument("--fail-under", type=float, default=None, metavar="PCT",
                        help="聚合得分低于该百分比时退出码 1（CI 门槛）")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parent.parent
    dirs = [Path(p) if Path(p).is_absolute() else root / p
            for p in (args.projects or DEFAULT_PROJECTS)]

    results, errors = [], []
    for d in dirs:
        try:
            results.append(load_result(d))
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        for e in errors:
            print(f"[unified_report] {e}", file=sys.stderr)
        return 2
    if not results:
        print("[unified_report] 没有可聚合的项目", file=sys.stderr)
        return 2

    agg = aggregate(results)
    print(render_table(results, dirs))
    if args.json_out:
        out = Path(args.json_out)
        payload = {
            "schema": "metatest/unified-report@1",
            "projects": [
                {"dir": str(d), "name": r.get("project", {}).get("name"),
                 "language": r.get("project", {}).get("language"),
                 "summary": r["summary"]}
                for d, r in zip(dirs, results)
            ],
            "aggregate": agg,
        }
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nJSON 已写入 {out}")
    pct = agg["mutation_score_percent"]
    print(f"\n聚合变异得分: {pct:.1f}%" if pct is not None else "\n聚合变异得分: -")
    if args.fail_under is not None and (pct is None or pct < args.fail_under):
        print(f"低于门槛 {args.fail_under}%：不通过", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
