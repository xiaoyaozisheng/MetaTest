"""scripts/unified_report.py（统一测试有效性口径报告）的功能测试。

不依赖仓库内真实演示项目的 .metatest 产物，全部用 tmp 夹具构造 results.json。
"""

import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import unified_report  # noqa: E402


def _make_project(root: Path, name: str, killed: int, survived: int,
                  timeout: int = 0, equivalent: int = 0, error: int = 0) -> Path:
    d = root / name
    report = d / ".metatest" / "report"
    report.mkdir(parents=True)
    (report / "results.json").write_text(
        json.dumps({
            "schema": "metatest/results@1",
            "project": {"name": name, "language": "python", "test_cmd": "pytest"},
            "summary": {
                "total": killed + survived + timeout + equivalent + error,
                "killed": killed, "survived": survived, "timeout": timeout,
                "equivalent": equivalent, "error": error,
                "mutation_score_percent": None,
            },
            "mutants": [],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    return d


class TestUnifiedReport:
    def test_aggregates_across_projects(self, tmp_path, capsys):
        a = _make_project(tmp_path, "a", killed=8, survived=2)
        b = _make_project(tmp_path, "b", killed=3, survived=1, timeout=1)
        code = unified_report.main([str(a), str(b)])
        assert code == 0
        out = capsys.readouterr().out
        # 聚合口径：killed/(killed+survived+timeout) = 11/15 = 73.3%
        assert "73.3%" in out
        assert "a" in out and "b" in out

    def test_equivalent_and_error_excluded_from_denominator(self, tmp_path, capsys):
        p = _make_project(tmp_path, "p", killed=9, survived=1, equivalent=5, error=3)
        code = unified_report.main([str(p)])
        assert code == 0
        out = capsys.readouterr().out
        assert "90.0%" in out

    def test_fail_under_gate(self, tmp_path, capsys):
        p = _make_project(tmp_path, "p", killed=5, survived=5)
        code = unified_report.main([str(p), "--fail-under", "80"])
        assert code == 1
        assert "低于门槛" in capsys.readouterr().err

    def test_json_output(self, tmp_path):
        a = _make_project(tmp_path, "a", killed=4, survived=1)
        out_path = tmp_path / "unified.json"
        code = unified_report.main([str(a), "--json", str(out_path)])
        assert code == 0
        data = json.loads(out_path.read_text(encoding="utf-8"))
        assert data["schema"] == "metatest/unified-report@1"
        assert data["aggregate"]["killed"] == 4
        assert data["aggregate"]["mutation_score_percent"] == 80.0

    def test_missing_results_exits_2(self, tmp_path, capsys):
        code = unified_report.main([str(tmp_path / "ghost")])
        assert code == 2
        assert "metatest run" in capsys.readouterr().err

    def test_score_of_none_when_empty(self, tmp_path):
        p = _make_project(tmp_path, "empty", killed=0, survived=0, equivalent=7)
        denom, killed, pct = unified_report.score_of(
            json.loads((p / ".metatest" / "report" / "results.json")
                       .read_text(encoding="utf-8"))["summary"])
        assert denom == 0 and killed == 0 and pct is None
