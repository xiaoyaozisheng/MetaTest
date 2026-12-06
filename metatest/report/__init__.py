"""报告模块：HTML / JSON / JUnit XML（PRD FR-09）+ 插件自定义格式（FR-10 报告插件）。"""

from __future__ import annotations

import logging
from pathlib import Path

from metatest.models import AnalysisResult, QualityReport
from metatest.report.html_report import write_html_report
from metatest.report.json_report import write_json_report
from metatest.report.junit_report import write_junit_report

logger = logging.getLogger("metatest")

FORMATS = ("html", "json", "junit_xml")

# 插件注册的自定义报告格式（FR-10 报告插件）：name -> writer(analysis, path, **kw)
_custom_report_formats: dict = {}


def register_report_format(name: str, writer) -> None:
    """注册自定义报告格式（供插件经 PluginContext 调用）。

    writer 契约：writer(analysis, out_path, config=..., quality=..., gate=...)
    —— 应接受这三个关键字参数（不需要的可忽略：用 **kw 兜底）。
    """
    if not callable(writer):
        raise ValueError(f"报告格式 {name} 注册失败：writer 必须可调用")
    _custom_report_formats[name] = writer


def custom_report_formats() -> dict:
    return dict(_custom_report_formats)


def write_reports(analysis: AnalysisResult, output_dir, config=None, quality: QualityReport | None = None,
                  selftest=None, project_root=None, gate=None, formats=None) -> dict:
    """按配置写出报告，返回 {format: 路径}。内置格式之外的格式名走插件注册表。"""
    out = Path(output_dir)
    formats = formats or (config.report.formats if config else FORMATS)
    paths = {}
    if "json" in formats:
        paths["json"] = write_json_report(analysis, out / "results.json", quality=quality,
                                          selftest=selftest, config=config, gate=gate)
    if "html" in formats:
        paths["html"] = write_html_report(analysis, out / "report.html", quality=quality,
                                          selftest=selftest, config=config,
                                          project_root=project_root, gate=gate)
    if "junit_xml" in formats:
        paths["junit_xml"] = write_junit_report(analysis, out / "mutation_junit.xml")
    for name in formats:
        writer = _custom_report_formats.get(name)
        if writer is None:
            if name not in FORMATS:
                logger.warning("未知报告格式 %r（既非内置格式，也没有插件注册），已跳过", name)
            continue
        try:
            paths[name] = writer(analysis, out / f"{name}.report",
                                 config=config, quality=quality, gate=gate)
        except Exception as e:  # noqa: BLE001 —— 报告插件失败不致命
            logger.warning("自定义报告格式 %s 输出失败: %s", name, e)
    return paths
