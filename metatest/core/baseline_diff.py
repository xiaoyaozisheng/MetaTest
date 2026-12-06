"""verify 基线对比（--baseline，纯函数无副作用）。

锁定口径（docs/verification.md「基线对比」）：
* ``--baseline auto`` 必须先读旧结果再写本次结果（CLI 层保证：先 load 后 write）；
* 新增失败 = 本次 failed 且基线为 passed（kind=regressed），或基线中不存在该
  case（kind=new）。删除/重命名的用例不算新增失败（只在本次用例里找）；
  case id 取 JUnit 的稳定 test_id（参数化用例自带参数后缀，等价于
  suite + case id + params hash 的口径）；
* 门禁只认两类：新增失败 + 变异得分下降超过阈值（浮点比较加 epsilon）；
  覆盖率下降、总耗时变化默认只报告不门禁；
* 基线缺失/格式不符：由调用方 WARN 跳过，退出码不变（即使带
  --fail-on-regression 也不失败）；
* baseline_comparison 带 schema_version 与基线来源/时间，方便 HTML/JSON 兼容。
"""

from __future__ import annotations

import json
from pathlib import Path

#: schema_version：baseline_comparison 结构版本（结构变更时递增）
COMPARISON_SCHEMA_VERSION = 1

#: 浮点比较 epsilon：--regression-threshold 0 时避免 1e-12 级噪声误报
EPSILON = 1e-9

_BASE_SCHEMA = "metatest/verify@1"


def load_baseline(path) -> tuple:
    """读取基线 verify.json。

    返回 (doc, warning)：成功 → (doc, None)；缺失/格式不符 → (None, 警告文本)。
    调用方对 warning 只 WARN 不改变退出码。
    """
    p = Path(path)
    if not p.exists():
        return None, f"基线文件不存在: {p}"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, f"基线文件无法解析: {p}（{e}）"
    if not isinstance(doc, dict) or doc.get("schema") != _BASE_SCHEMA:
        return None, f"基线文件 schema 不是 {_BASE_SCHEMA}，跳过对比: {p}"
    return doc, None


def _case_failed(case: dict) -> bool:
    return bool(case.get("failed") or case.get("error")
                or case.get("timeout") or case.get("platform_error"))


def _delta(base, cur) -> dict:
    return {"base": base, "cur": cur,
            "delta": None if (base is None or cur is None) else round(cur - base, 4)}


def compare(base: dict, cur: dict, baseline_path="") -> dict:
    """基线 vs 本次结果的纯 diff 计算。返回 baseline_comparison 文档。"""
    b_cases = {c["case_id"]: c for c in base.get("cases", [])}
    c_cases = {c["case_id"]: c for c in cur.get("cases", [])}

    # 新增失败：本次 failed 且基线 passed（regressed），或基线不存在（new）
    new_failures = []
    for cid, c in c_cases.items():
        if not _case_failed(c):
            continue
        if cid not in b_cases:
            new_failures.append({"case_id": cid, "kind": "new",
                                 "message": (c.get("reasons") or [{}])[0].get("message", "")})
        elif not _case_failed(b_cases[cid]):
            new_failures.append({"case_id": cid, "kind": "regressed",
                                 "message": (c.get("reasons") or [{}])[0].get("message", "")})
    # 本次修复（只报告）：基线 failed 且本次 passed
    fixed = sorted(
        cid for cid, bc in b_cases.items()
        if _case_failed(bc) and cid in c_cases and not _case_failed(c_cases[cid])
    )

    b_sum = base.get("summary") or {}
    c_sum = cur.get("summary") or {}

    # 覆盖率：只报告不门禁（delta 单位为百分点 pp）
    b_cov = base.get("coverage") or {}
    c_cov = cur.get("coverage") or {}
    coverage = {}
    if b_cov.get("available") and c_cov.get("available"):
        for key, label in (("line_rate", "line"), ("branch_rate", "branch")):
            b_rate = b_cov.get(key)
            c_rate = c_cov.get(key)
            if b_rate is None or c_rate is None:
                coverage[label] = None
            else:
                coverage[label] = {
                    "base_pp": round(b_rate * 100, 2),
                    "cur_pp": round(c_rate * 100, 2),
                    "delta_pp": round((c_rate - b_rate) * 100, 2),
                }
    else:
        coverage = {"note": "基线或本次覆盖率不可用，跳过对比"}

    # 变异：得分对比 + 新增存活清单
    b_mut = base.get("mutation") or {}
    c_mut = cur.get("mutation") or {}
    b_surv = set(b_mut.get("survived_list") or [])
    c_surv = set(c_mut.get("survived_list") or [])
    mutation = {
        "score_percent": _delta(
            b_mut.get("score_percent"), c_mut.get("score_percent")),
        "new_survived": sorted(c_surv - b_surv) if b_surv or c_surv else [],
        "note": None if (b_surv or c_surv)
        else "基线或本次缺少 survived_list 明细，无法列新增存活",
    }

    return {
        "schema_version": COMPARISON_SCHEMA_VERSION,
        "baseline": {
            "path": str(baseline_path),
            "generated_at": base.get("generated_at"),
            "mode": base.get("mode"),
            "runs": base.get("runs"),
        },
        "cases": {
            "new_failures": new_failures,
            "fixed": fixed,
        },
        "summary": {
            "pass_rate": _delta(b_sum.get("pass_rate"), c_sum.get("pass_rate")),
            "cases_total": _delta(b_sum.get("cases_total"), c_sum.get("cases_total")),
            "duration_sec": _delta(b_sum.get("duration_sec"), c_sum.get("duration_sec")),
        },
        "coverage": coverage,        # 只报告：--fail-on-coverage-drop 未来单独提供
        "mutation": mutation,
        "gate": {
            "base_passed": (base.get("gate") or {}).get("passed"),
            "cur_passed": (cur.get("gate") or {}).get("passed"),
        },
    }


def regression_failures(comparison: dict, threshold: float = 0.0) -> list:
    """回归门禁（锁定口径：只认两类，其余只报告）。

    1) 新增失败用例（new / regressed）；
    2) 变异得分下降超过 threshold（threshold=0 时加 epsilon 防浮点噪声）。
    """
    fails = []
    for nf in comparison.get("cases", {}).get("new_failures", []):
        kind = "新用例失败" if nf.get("kind") == "new" else "由通过转为失败"
        fails.append({
            "code": "regression_new_failure",
            "message": f"新增失败用例 {nf['case_id']}（{kind}）",
        })
    score = comparison.get("mutation", {}).get("score_percent") or {}
    base, cur = score.get("base"), score.get("cur")
    if base is not None and cur is not None and (base - cur) > threshold + EPSILON:
        fails.append({
            "code": "regression_mutation_score",
            "message": f"变异得分 {base:.1f}% → {cur:.1f}%"
                       f"（下降超过阈值 {threshold}）",
        })
    return fails
