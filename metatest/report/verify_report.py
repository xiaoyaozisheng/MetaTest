"""metatest verify 的独立报告（schema metatest/verify@1）。

与现有报告管线（report/__init__.py 的 write_reports）完全分离，不改动
results.json 的 schema；JSON 面向机器（CI 断言），HTML 面向人（本地查看）。
"""

from __future__ import annotations

import html
import json
import time
from pathlib import Path

from metatest import __version__
from metatest.models import VerificationResult


def verification_to_dict(result: VerificationResult) -> dict:
    """VerificationResult → metatest/verify@1 JSON 文档。"""
    total_runs = result.total_runs
    return {
        "schema": "metatest/verify@1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "metatest_version": __version__,
        "project": {
            "name": result.project_name,
            "language": result.language,
            "test_cmd": result.test_cmd,
        },
        "mode": result.mode,
        "runs": result.runs,
        "case_snapshot": result.case_snapshot,
        "summary": {
            "cases_total": result.cases_total,
            "cases_passed": result.cases_passed,
            "cases_failed": result.cases_failed,
            "cases_timeout": result.cases_timeout,
            "cases_skipped": result.cases_skipped,
            "total_runs": total_runs,
            "failed_runs": result.total_failed_runs,
            "pass_rate": round(result.pass_rate(), 2) if result.pass_rate() is not None else None,
            "platform_errors": result.platform_errors,
            "duration_sec": round(result.duration_sec, 2),
        },
        "rounds": [
            {
                "index": r.index,
                "purpose": r.purpose,
                "outcome": r.outcome,
                "exit_code": r.exit_code,
                "duration_sec": round(r.duration_sec, 3),
                "tests": r.tests,
                "failures": r.failures,
                "errors": r.errors,
                "skipped": r.skipped,
                "has_junit": r.has_junit,
                "log_file": r.log_file,
            }
            for r in result.rounds
        ],
        "cases": [c.as_dict() for c in result.cases],
        "coverage": result.coverage,
        "mutation": result.mutation,
        "baseline_comparison": result.baseline_comparison,
        "gate": result.gate,
        "logs_dir": result.logs_dir,
    }


def write_verify_reports(result: VerificationResult, output_dir, formats=("json", "html")) -> dict:
    """写出 verify.json / verify.html，返回 {format: 路径}。未知格式忽略。"""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = verification_to_dict(result)
    paths = {}
    for fmt in formats:
        fmt = str(fmt).lower()
        if fmt == "json":
            p = out_dir / "verify.json"
            p.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
            paths["json"] = p
        elif fmt == "html":
            p = out_dir / "verify.html"
            p.write_text(_render_html(doc), encoding="utf-8")
            paths["html"] = p
    return paths


# ---------------------------------------------------------------------------
# 终端摘要
# ---------------------------------------------------------------------------


def terminal_summary(result: VerificationResult) -> list:
    """终端摘要行（CLI 与 Web 控制台共用同一份文案）。"""
    lines = []
    lines.append("=" * 62)
    total_runs = result.total_runs
    pass_rate = result.pass_rate()
    lines.append(
        f"模式 {result.mode} | runs {result.runs} | 用例 {result.cases_total}"
        f" | 执行 {total_runs} 轮次"
    )
    lines.append(
        f"成功 {result.cases_passed} | 失败 {result.cases_failed}"
        f" | 超时 {result.cases_timeout} | 跳过 {result.cases_skipped}"
        + (f" | 通过率 {pass_rate:.1f}%" if pass_rate is not None else " | 通过率 N/A")
    )
    if result.platform_errors:
        lines.append(f"平台错误轮次: {result.platform_errors}（退出码 2）")
    cov = result.coverage
    if cov is not None:
        if cov.get("available"):
            line_pct = cov.get("line_rate")
            branch_pct = cov.get("branch_rate")
            lines.append(
                f"行覆盖率 {'N/A' if line_pct is None else f'{line_pct * 100:.1f}%'}"
                f" | 分支覆盖率 {'N/A' if branch_pct is None else f'{branch_pct * 100:.1f}%'}"
                f" | 来源 {cov.get('source')}"
                + (" | 额外执行一次" if cov.get("extra_execution") else " | 无额外执行")
            )
        else:
            lines.append(f"覆盖率 N/A：{cov.get('reason')}")
            if result.gate.get("coverage_gate_skipped"):
                lines.append("  （覆盖率门禁已跳过并告警；require_coverage=true 可改为失败）")
    mut = result.mutation
    if mut is not None:
        score = mut.get("score_percent")
        lines.append(
            f"变异（1 轮）: 共 {mut.get('total', 0)} | killed {mut.get('killed', 0)}"
            f" | survived {mut.get('survived', 0)} | timeout {mut.get('timeout', 0)}"
            f" | error {mut.get('error', 0)}"
            + (f" | 得分 {score:.1f}%" if score is not None else " | 得分 N/A")
        )
        if not result.gate.get("fail_on_survived") and mut.get("survived", 0):
            lines.append("  （变异存活仅展示得分，未参与门禁；fail_on_survived=true 可启用）")
    for f in result.gate.get("failures", []):
        lines.append(f"  ✗ [{f.get('code')}] {f.get('message')}")
    verdict = "通过" if result.gate.get("passed") else "未通过"
    lines.append(f"门禁: {verdict} | 总耗时 {result.duration_sec:.1f}s")
    for line in baseline_summary(result.baseline_comparison):
        lines.append(line)
    if result.logs_dir:
        lines.append(f"日志: {result.logs_dir}/")
    lines.append("=" * 62)
    return lines


def baseline_summary(comp: dict | None) -> list:
    """基线对比摘要行（无对比时为空）。"""
    if not comp:
        return []
    lines = [f"基线对比（{comp.get('baseline', {}).get('generated_at', '?')} · "
             f"mode {comp.get('baseline', {}).get('mode', '?')}）:"]
    nf = comp.get("cases", {}).get("new_failures") or []
    fixed = comp.get("cases", {}).get("fixed") or []
    lines.append(f"  新增失败 {len(nf)} | 修复 {len(fixed)}"
                 + (f": {'、'.join(f['case_id'] for f in nf[:5])}" if nf else ""))
    pr = (comp.get("summary") or {}).get("pass_rate") or {}
    if pr.get("base") is not None and pr.get("cur") is not None:
        lines.append(f"  通过率 {pr['base']:.1f}% → {pr['cur']:.1f}%"
                     f"（Δ{pr['delta']:+.1f}）")
    cov = (comp.get("coverage") or {})
    if isinstance(cov, dict) and cov.get("line"):
        ln = cov["line"]
        lines.append(f"  行覆盖率 {ln['base_pp']:.1f}% → {ln['cur_pp']:.1f}%"
                     f"（Δ{ln['delta_pp']:+.2f}，只报告不门禁）")
    mut = (comp.get("mutation") or {})
    ms = mut.get("score_percent") or {}
    if ms.get("base") is not None and ms.get("cur") is not None:
        lines.append(f"  变异得分 {ms['base']:.1f}% → {ms['cur']:.1f}%"
                     f"（Δ{ms['delta']:+.1f}）")
    if mut.get("new_survived"):
        lines.append(f"  新增存活变异 {len(mut['new_survived'])} 个: "
                     + "、".join(mut["new_survived"][:5]))
    return lines


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------


def _e(v) -> str:
    return html.escape(str(v if v is not None else "N/A"))


def _render_html(doc: dict) -> str:
    s = doc.get("summary", {})
    cov = doc.get("coverage")
    mut = doc.get("mutation")
    gate = doc.get("gate", {})

    round_rows = "".join(
        f"<tr><td>{_e(r['index'] if r['purpose'] == 'verify' else 'cov')}</td>"
        f"<td>{_e(r['outcome'])}</td><td>{_e(r['exit_code'])}</td>"
        f"<td>{r['tests']}</td><td>{r['failures']}</td><td>{r['errors']}</td>"
        f"<td>{r['skipped']}</td><td>{r['duration_sec']:.1f}s</td>"
        f"<td><code>{_e(r['log_file'] or '-')}</code></td></tr>"
        for r in doc.get("rounds", [])
    )

    case_rows = "".join(
        f"<tr><td><code>{_e(c['case_id'])}</code></td><td>{c['runs']}</td>"
        f"<td class='ok'>{c['passed']}</td>"
        f"<td class='{'bad' if (c['failed'] or c['error'] or c['timeout'] or c['platform_error']) else ''}'>"
        f"{c['failed'] + c['error'] + c['timeout'] + c['platform_error']}</td>"
        f"<td>{c['skipped']}</td><td>{_e(c['reasons'][0]['code']) if c['reasons'] else '-'}</td>"
        f"<td class='msg'><code>{_e(c['reasons'][0]['message'][:160]) if c['reasons'] else ''}</code></td></tr>"
        for c in doc.get("cases", [])
    )

    cov_html = ""
    if cov is None:
        cov_html = "<p class='muted'>未采集覆盖率（black 模式）。</p>"
    elif not cov.get("available"):
        cov_html = f"<p class='warn'>覆盖率 N/A：{_e(cov.get('reason'))}</p>"
    else:
        files = cov.get("files") or {}
        def _file_row(path, info):
            branch = info.get("branch_rate")
            branch_txt = "N/A" if branch is None else f"{branch * 100:.1f}%"
            return (f"<tr><td><code>{_e(path)}</code></td>"
                    f"<td>{info['line_rate'] * 100:.1f}%</td>"
                    f"<td>{branch_txt}</td></tr>")

        file_rows = "".join(
            _file_row(path, info) for path, info in sorted(files.items())
        ) or "<tr><td colspan='3' class='muted'>无文件明细</td></tr>"
        cov_html = (
            f"<p>行覆盖率 <b>{_e(_pct(cov.get('line_rate')))}</b> · 分支覆盖率 "
            f"<b>{_e(_pct(cov.get('branch_rate')))}</b> · 来源 {_e(cov.get('source'))}"
            f" · {'额外执行一次' if cov.get('extra_execution') else '无额外执行'}</p>"
            "<table><tr><th>文件</th><th>行</th><th>分支</th></tr>" + file_rows + "</table>"
        )

    mut_html = ""
    if mut is None:
        mut_html = "<p class='muted'>未执行变异校验。</p>"
    else:
        score = mut.get("score_percent")
        mut_html = (
            f"<p>共 {_e(mut.get('total', 0))} · killed <b>{_e(mut.get('killed', 0))}</b>"
            f" · survived <b>{_e(mut.get('survived', 0))}</b> · timeout {_e(mut.get('timeout', 0))}"
            f" · error {_e(mut.get('error', 0))} · 得分 "
            f"<b>{_e(f'{score:.1f}%' if score is not None else 'N/A')}</b>（1 轮）</p>"
        )

    gate_html = ""
    if gate.get("passed"):
        gate_html = "<p class='ok'>门禁通过。</p>"
    else:
        items = "".join(
            f"<li><b>{_e(f.get('code'))}</b>：{_e(f.get('message'))}</li>"
            for f in gate.get("failures", [])
        )
        gate_html = f"<p class='bad'>门禁未通过：</p><ul>{items}</ul>"
    if gate.get("coverage_gate_skipped"):
        gate_html += "<p class='warn'>覆盖率 N/A：覆盖率门禁已跳过（告警）。</p>"

    snap = doc.get("case_snapshot") or {}
    snap_html = "".join(
        f"<li><code>{_e(k)}</code>: <code>{_e(json.dumps(v, ensure_ascii=False))}</code></li>"
        for k, v in snap.items()
    )

    comp = doc.get("baseline_comparison")
    comp_html = ""
    if comp:
        nf = comp.get("cases", {}).get("new_failures") or []
        fixed = comp.get("cases", {}).get("fixed") or []
        nf_rows = "".join(
            f"<tr><td><code>{_e(f['case_id'])}</code></td>"
            f"<td class='{'bad' if f['kind'] == 'regressed' else 'warn'}'>{_e(f['kind'])}</td>"
            f"<td class='msg'><code>{_e(f.get('message', ''))}</code></td></tr>"
            for f in nf
        ) or "<tr><td colspan='3' class='ok'>无新增失败</td></tr>"
        fixed_txt = "、".join(fixed) if fixed else "无"
        base = comp.get("baseline") or {}
        comp_html = (
            f"<p class='muted'>基线: {_e(base.get('generated_at'))} · "
            f"mode {_e(base.get('mode'))} · runs {_e(base.get('runs'))} · "
            f"schema_version {_e(comp.get('schema_version'))}</p>"
            "<table><tr><th>新增失败用例</th><th>类型</th><th>信息</th></tr>" + nf_rows + "</table>"
            f"<p>本次修复: <span class='ok'>{_e(fixed_txt)}</span></p>"
        )
        ms = (comp.get("mutation") or {}).get("score_percent") or {}
        if ms.get("base") is not None and ms.get("cur") is not None:
            delta_cls = "bad" if (ms.get("delta") or 0) < 0 else "ok"
            comp_html += (f"<p>变异得分 <b>{ms['base']:.1f}%</b> → "
                          f"<b>{ms['cur']:.1f}%</b>（<span class='{delta_cls}'>"
                          f"Δ{ms['delta']:+.1f}</span>）</p>")
        new_surv = (comp.get("mutation") or {}).get("new_survived") or []
        if new_surv:
            items = "".join(f"<li><code>{_e(x)}</code></li>" for x in new_surv)
            comp_html += f"<p class='warn'>新增存活变异 {len(new_surv)} 个：</p><ul>{items}</ul>"
        cov_c = comp.get("coverage") or {}
        if isinstance(cov_c, dict) and cov_c.get("line"):
            ln = cov_c["line"]
            comp_html += (f"<p class='muted'>行覆盖率 {ln['base_pp']:.1f}% → "
                          f"{ln['cur_pp']:.1f}%（Δ{ln['delta_pp']:+.2f}，只报告不门禁）</p>")

    return f"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>MetaTest 验证报告 · {_e(doc.get('project', {}).get('name'))}</title>
<style>
  body {{ font-family: "Segoe UI", "Microsoft YaHei", sans-serif; margin: 24px; color: #1f2328; }}
  h1 {{ font-size: 20px; }} h2 {{ font-size: 16px; margin-top: 28px; }}
  table {{ border-collapse: collapse; width: 100%; margin: 8px 0; }}
  th, td {{ border: 1px solid #d0d7de; padding: 4px 8px; text-align: left; font-size: 13px; }}
  th {{ background: #f6f8fa; }}
  code {{ font-size: 12px; }}
  .ok {{ color: #1a7f37; }} .bad {{ color: #cf222e; }} .warn {{ color: #9a6700; }}
  .muted {{ color: #6e7781; }} .msg {{ max-width: 420px; word-break: break-all; }}
  .kpis span {{ display: inline-block; margin-right: 16px; padding: 4px 10px;
    background: #f6f8fa; border-radius: 4px; font-size: 14px; }}
</style>
</head>
<body>
<h1>MetaTest 验证报告 · {_e(doc.get('project', {}).get('name'))}
  <span class="muted">({_e(doc.get('mode'))} · runs {_e(doc.get('runs'))})</span></h1>
<p class="muted">schema {_e(doc.get('schema'))} · {_e(doc.get('generated_at'))} ·
  v{_e(doc.get('metatest_version'))} · test_cmd <code>{_e(doc.get('project', {}).get('test_cmd'))}</code></p>

<div class="kpis">
  <span>用例 {s.get('cases_total', 0)}</span>
  <span class="ok">通过 {s.get('cases_passed', 0)}</span>
  <span class="bad">失败 {s.get('cases_failed', 0)}</span>
  <span>超时 {s.get('cases_timeout', 0)}</span>
  <span>跳过 {s.get('cases_skipped', 0)}</span>
  <span>通过率 {_e(_pct_rate(s.get('pass_rate')))}</span>
  <span>耗时 {s.get('duration_sec', 0)}s</span>
</div>

<h2>门禁</h2>
{gate_html}

<h2>轮次明细</h2>
<table><tr><th>轮</th><th>结果</th><th>exit</th><th>用例</th><th>失败</th><th>错误</th><th>跳过</th><th>耗时</th><th>日志</th></tr>
{round_rows}</table>

<h2>用例明细</h2>
<table><tr><th>用例</th><th>轮数</th><th>通过</th><th>失败/错误</th><th>跳过</th><th>原因</th><th>首条信息</th></tr>
{case_rows}</table>

<h2>覆盖率（白盒）</h2>
{cov_html}

<h2>变异校验（白盒，1 轮）</h2>
{mut_html}

<h2>用例快照（case_snapshot）</h2>
<ul>{snap_html}</ul>

<h2>基线对比</h2>
{comp_html if comp_html else '<p class="muted">未启用基线对比（--baseline）。</p>'}

<p class="muted">日志目录：{_e(doc.get('logs_dir'))}</p>
</body>
</html>
"""


def _pct(rate) -> str:
    return "N/A" if rate is None else f"{rate * 100:.1f}%"


def _pct_rate(rate) -> str:
    return "N/A" if rate is None else f"{rate:.1f}%"
