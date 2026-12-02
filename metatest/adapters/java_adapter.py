"""Java 适配器：Maven / Gradle 基线 + JUnit XML 统一结果输入。

生产基线要点（相对 MVP 的增强）：
  * 报告目录在执行前清空，杜绝「上次构建的旧 XML」被当成本次结果；
  * 递归发现多模块报告（``**/target/surefire-reports`` / ``**/build/test-results/test``）；
  * 编译失败与测试失败分流：变异体编译不过记为 ERROR（不计分），不冒充 killed；
  * 支持按测试筛选（Surefire ``-Dtest=Class#method`` / Gradle ``--tests``），
    筛选未命中任何用例时自动回退全量，避免「0 用例」被当成通过；
  * Maven 批处理参数（``-B -ntp``）与可配置的 ``maven_args`` / ``gradle_args`` / ``offline``；
  * ``prebuild: auto`` 时，``mvn test`` 这类生命周期命令不再单独预编译，省一次 JVM 启动。

构建系统自动检测：
  * pom.xml / mvnw      → Maven
  * build.gradle(.kts)  → Gradle

结果文件：
  * Maven Surefire      → ``target/surefire-reports/TEST-*.xml``
  * Gradle Test         → ``build/test-results/test/TEST-*.xml``

变异生成走 ``java_rule`` 规则变异器，详见 metatest/mutators/java_mutator.py。
"""

from __future__ import annotations

import logging
import re
import shutil
import sys
from pathlib import Path

from metatest.adapters.base import BaseAdapter
from metatest.errors import AdapterError
from metatest.junit import (
    apply_summary,
    discover_junit_files,
    parse_junit_files,
)
from metatest.models import RunOutcome, TestRunResult
from metatest.proc import ProcResult, run_command

logger = logging.getLogger("metatest")

DEFAULT_JUNIT_DIRS = {
    "maven": "target/surefire-reports",
    "gradle": "build/test-results/test",
}

# 只认“编译失败”强特征，避免把 surefire 的普通测试失败误判成编译错误
COMPILE_ERROR_MARKERS = (
    "compilation error",
    "compilation failure",
    "compilation failed",
    "compilejava",
    "cannot find symbol",
    "incompatible types",
    "程序包不存在",
    "找不到符号",
    "编译失败",
)

MAX_SELECTED_TESTS = 64


def looks_like_compile_error(text: str) -> bool:
    """输出里是否出现编译失败特征。"""
    low = (text or "").lower()
    return any(marker in low for marker in COMPILE_ERROR_MARKERS)


def _join(args) -> str:
    """拼接命令行参数，含空格的加双引号（Windows cmd / POSIX sh 通用）。"""
    out = []
    for a in args:
        a = str(a)
        out.append(f'"{a}"' if (" " in a or "\t" in a) else a)
    return " ".join(out)


def _first_token(cmd: str) -> str:
    cmd = (cmd or "").strip()
    if not cmd:
        return ""
    token = cmd.split()[0].strip('"').strip("'")
    return Path(token).name.lower()


class JavaAdapter(BaseAdapter):
    name = "java"
    language = "java"

    # -- 探测 -------------------------------------------------------------

    @classmethod
    def detect(cls, root, config=None) -> int:
        root = Path(root)
        score = 0
        if (root / "pom.xml").exists():
            score += 50
        if any((root / f).exists() for f in
               ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")):
            score += 40
        if any((root / f).exists() for f in ("mvnw", "mvnw.cmd", "gradlew", "gradlew.bat")):
            score += 20
        if (root / "src" / "main" / "java").is_dir():
            score += 30
        if (root / "src" / "test" / "java").is_dir():
            score += 20
        if score == 0 and next(root.glob("*.java"), None) is not None:
            score = 20
        return min(score, 100)

    # -- 环境校验 ---------------------------------------------------------

    def prepare(self) -> None:
        root = self.project_root
        if not root.exists():
            raise AdapterError(f"Java 项目根目录不存在: {root}")
        existing = [r for r in self.config.source_roots if (root / r).is_dir()]
        if not existing:
            raise AdapterError(
                "Java 项目的 source_roots 均不存在："
                f"{self.config.source_roots}。请指向真实源码目录（Maven/Gradle 默认 "
                "src/main/java），或先运行 metatest init 重新推断。"
            )
        if not (self.config.test_cmd or "").strip():
            raise AdapterError(
                "Java 项目的 test_cmd 为空：请配置测试命令，"
                "例如 mvn -q test（Maven）或 gradle test --console=plain（Gradle）"
            )

        java = run_command("java -version", cwd=root, timeout=60)
        if java.exit_code != 0:
            raise AdapterError(
                "未找到可用的 java：请安装 JDK 17+ 并确保 java 在 PATH 中"
                f"（当前退出码 {java.exit_code}）"
            )
        if self._bool_opt("require_jdk", True):
            javac = run_command("javac -version", cwd=root, timeout=60)
            if javac.exit_code != 0:
                raise AdapterError(
                    "未找到 javac：变异测试必须能编译源码，JRE 不够。"
                    "请安装完整 JDK 并把 JAVA_HOME/bin 加入 PATH；"
                    "若项目确实自带编译器，可在 adapter.require_jdk=false 关闭该校验"
                )

        missing_tests = [r for r in self.config.test_roots if not (root / r).is_dir()]
        if self.config.test_roots and len(missing_tests) == len(self.config.test_roots):
            logger.warning(
                "Java test_roots 均不存在：%s（不影响执行，但请确认测试目录推断正确）",
                self.config.test_roots,
            )

        if self.config.build_cmd:
            return
        tool = self._build_tool(root)
        if self._wrapper(root, tool) is None and not self._tool_available(tool, root):
            raise AdapterError(
                f"检测到 {tool} 项目，但 {tool} 不可用：请安装 {tool}，"
                f"或在项目根放置 {tool} wrapper（mvnw/gradlew），"
                "或在 metatest.yaml 的 build_cmd 中显式指定构建命令"
            )

    # -- 构建 / 测试 ------------------------------------------------------

    def build(self, work_dir, timeout: float) -> ProcResult | None:
        work_dir = Path(work_dir)
        if self.config.build_cmd:
            return run_command(
                self.config.build_cmd, cwd=work_dir, timeout=self._build_timeout(timeout),
                env_extra=self.config.env,
            )
        tool = self._build_tool(work_dir)
        exe = self._launcher(work_dir, tool)
        flags = self._tool_flags(tool)
        if tool == "maven":
            cmd = _join([exe, *flags, "-q", "-DskipTests", "compile"])
        else:
            cmd = _join([exe, *flags, "-q", "compileJava"])
        return run_command(
            cmd, cwd=work_dir, timeout=self._build_timeout(timeout),
            env_extra=self.config.env,
        )

    def run_tests(self, work_dir, timeout: float, test_ids=None) -> TestRunResult:
        work_dir = Path(work_dir)

        if self._should_prebuild():
            build = self.build(work_dir, timeout)
            if build is not None and build.exit_code != 0:
                run = TestRunResult(
                    exit_code=build.exit_code,
                    duration_sec=build.duration_sec,
                    output_tail=build.output_tail,
                )
                run.outcome = RunOutcome.ERROR
                if looks_like_compile_error(build.output):
                    run.output_tail = (run.output_tail or "") + (
                        "\n[metatest] 编译失败：该变异体无效，不计入变异得分"
                    )
                return run

        run = self._run_once(work_dir, timeout, test_ids)

        if test_ids and run.tests == 0 and not run.timed_out and not looks_like_compile_error(
            run.output_tail
        ):
            logger.warning(
                "按测试筛选（%d 个）未命中任何用例，回退全量运行以避免误判为存活",
                len(test_ids),
            )
            run = self._run_once(work_dir, timeout, None)
        return run

    def _run_once(self, work_dir: Path, timeout: float, test_ids):
        # 先清空报告：沙箱里的旧 XML（例如用户自定义 junit_path 落在被复制的目录）
        # 会让“本次没跑出结果”被误读成上一次的通过/失败
        self._clear_reports(work_dir)
        proc = run_command(
            self._test_command(test_ids), cwd=work_dir, timeout=timeout,
            env_extra=self.config.env,
        )
        return self.parse_result(work_dir, proc)

    def parse_result(self, work_dir, proc: ProcResult) -> TestRunResult:
        work_dir = Path(work_dir)
        run = TestRunResult(
            exit_code=proc.exit_code,
            duration_sec=proc.duration_sec,
            timed_out=proc.timed_out,
            output_tail=proc.output_tail,
        )
        roots = self._junit_roots(work_dir)
        files = discover_junit_files(roots)
        parsed = False
        if self.config.test_result_format == "junit_xml" and files:
            try:
                summary = parse_junit_files(files)
                apply_summary(run, summary)
                run.junit_path = self._describe_junit(work_dir, files)
                parsed = True
            except ValueError as e:
                logger.debug("Java JUnit XML 解析失败: %s", e)

        if self.config.test_result_format == "junit_xml" and not parsed:
            # 没有结果文件就无法区分“测试全过”与“测试根本没跑”，不能当作可信通过；
            # 也不能当作 killed —— 编译失败/启动失败的变异体应记为 ERROR 而非得分。
            run.outcome = RunOutcome.ERROR
            expected = self.config.junit_path or DEFAULT_JUNIT_DIRS.get(
                self._build_tool(self.project_root), "JUnit XML"
            )
            run.output_tail = (run.output_tail or "") + (
                f"\n[metatest] 未找到可解析的 JUnit XML: {expected}"
                "（Maven 请确认 surefire 已执行；Gradle 请确认 test 任务已执行）"
            )
            if looks_like_compile_error(proc.output):
                run.output_tail += "\n[metatest] 编译失败：该变异体无效，不计入变异得分"
            return run

        run.classify()
        if parsed and run.tests == 0 and not run.timed_out and proc.exit_code == 0:
            run.outcome = RunOutcome.ERROR
            run.output_tail = (run.output_tail or "") + (
                "\n[metatest] JUnit XML 中没有任何测试用例：跳过不等于通过，"
                "请检查测试发现配置"
            )
        return run

    def _test_command(self, test_ids=None) -> str:
        cmd = (self.config.test_cmd or "").strip()
        tool = self._build_tool(self.project_root)
        if not self._is_tool_command(cmd, tool):
            if test_ids:
                logger.warning(
                    "test_cmd 不是 %s 原生命令，无法按测试筛选，回退全量运行", tool
                )
            return cmd

        extra = list(self._tool_flags(tool))
        if test_ids and self._bool_opt("test_selection", True):
            extra.extend(self._selection_args(tool, test_ids))
        # 配置文件里已写过的参数不重复追加（例如 test_cmd 自带 --console=plain）
        if extra:
            tokens = set(cmd.split())
            extra = [f for f in extra if f not in tokens]
        return f"{cmd} {_join(extra)}".strip() if extra else cmd

    # -- 报告发现 / 清理 ---------------------------------------------------

    def _resolve_junit_path(self) -> str:
        if self.config.junit_path:
            return self.config.junit_path
        return DEFAULT_JUNIT_DIRS.get(self._build_tool(self.project_root), "_metatest_junit.xml")

    def _junit_roots(self, work_dir) -> list:
        work_dir = Path(work_dir)
        if self.config.junit_path:
            primary = work_dir / self.config.junit_path
            roots = [primary] if primary.exists() else []
            if primary.suffix.lower() != ".xml":
                # 多模块工程：子模块的报告目录同样要纳入（父 pom 只汇总、不产 XML）
                roots.extend(
                    p for p in work_dir.glob(f"**/{self.config.junit_path}")
                    if p.is_dir() and p not in roots
                )
            return roots
        pattern = DEFAULT_JUNIT_DIRS.get(self._build_tool(work_dir), "")
        if not pattern:
            return []
        found = sorted(p for p in work_dir.glob(f"**/{pattern}") if p.is_dir())
        if found:
            return found
        fallback = work_dir / pattern
        return [fallback] if fallback.exists() else []

    def _describe_junit(self, work_dir, files) -> str:
        rels = []
        for f in files:
            try:
                rel = str(Path(f).parent.relative_to(work_dir)).replace("\\", "/")
            except ValueError:
                rel = str(Path(f).parent)
            if rel not in rels:
                rels.append(rel)
        return ", ".join(rels) if rels else self._resolve_junit_path()

    def _clear_reports(self, work_dir) -> None:
        """删除即将读取的报告目录/文件，确保结果只来自本次执行。"""
        work_dir = Path(work_dir)
        targets = []
        if self.config.junit_path:
            primary = work_dir / self.config.junit_path
            targets.append(primary)
            if primary.suffix.lower() != ".xml":
                targets.extend(work_dir.glob(f"**/{self.config.junit_path}"))
        else:
            pattern = DEFAULT_JUNIT_DIRS.get(self._build_tool(work_dir), "")
            if pattern:
                targets.append(work_dir / pattern)
                targets.extend(work_dir.glob(f"**/{pattern}"))
        for target in targets:
            try:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                elif target.exists():
                    target.unlink()
            except OSError as e:
                logger.debug("清理旧报告失败（忽略）%s: %s", target, e)

    # -- 变异生成 ---------------------------------------------------------

    def generate_mutants(self, operators: list) -> list:
        specs = super().generate_mutants(operators)
        if not specs:
            from metatest.mutators.java_mutator import JAVA_RULE_OPERATORS

            supported = ", ".join(JAVA_RULE_OPERATORS)
            raise AdapterError(
                f"source_roots {self.config.source_roots} 中未生成 Java 变异体。"
                f"内置规则仅支持算子: {supported}；当前算子: "
                f"{', '.join(operators) or '（空）'}。"
                "需要更多算子时请配置 mutation.rule_files，或等待 tree-sitter-java 接入。"
            )
        info = self.mutator_info or {}
        logger.info(
            "Java 变异策略: %s（链: %s）",
            info.get("strategy"),
            " → ".join(n for n, _d, _s in info.get("chain", [])),
        )
        return specs

    # -- 命令拼装 ---------------------------------------------------------

    def _build_tool(self, work_dir=None) -> str:
        configured = str(self.config.adapter.get("build_tool", "auto")).strip().lower()
        if configured in ("maven", "gradle"):
            return configured
        root = Path(work_dir or self.project_root)
        if (root / "pom.xml").exists() or any(
            (root / f).exists() for f in ("mvnw", "mvnw.cmd")
        ):
            return "maven"
        if any((root / f).exists() for f in
               ("build.gradle", "build.gradle.kts", "settings.gradle",
                "settings.gradle.kts", "gradlew", "gradlew.bat")):
            return "gradle"
        return "maven"

    def _wrapper(self, work_dir, tool: str):
        root = Path(work_dir)
        base = "mvnw" if tool == "maven" else "gradlew"
        names = (f"{base}.cmd", base) if sys.platform == "win32" else (base,)
        for name in names:
            if (root / name).exists():
                return root / name
        return None

    def _launcher(self, work_dir, tool: str) -> str:
        wrapper = self._wrapper(work_dir, tool)
        if wrapper is not None:
            path = str(wrapper)
            if sys.platform != "win32":
                path = f"./{wrapper.name}"
            return path
        return "mvn" if tool == "maven" else "gradle"

    def _tool_available(self, tool: str, work_dir) -> bool:
        cmd = "mvn -v" if tool == "maven" else "gradle -v"
        try:
            return run_command(cmd, cwd=work_dir, timeout=60).exit_code == 0
        except OSError:
            return False

    def _tool_flags(self, tool: str) -> list:
        """构建/测试命令共用的工具参数（批处理、进度、离线、用户扩展）。"""
        flags = []
        if tool == "maven":
            if self._bool_opt("batch_mode", True):
                flags.append("-B")
            if self._bool_opt("no_transfer_progress", True):
                flags.append("-ntp")
            if self._bool_opt("offline", False):
                flags.append("-o")
            flags.extend(self._list_opt("maven_args"))
        else:
            flags.extend(["--console=plain"])
            if self._bool_opt("offline", False):
                flags.append("--offline")
            flags.extend(self._list_opt("gradle_args"))
        return flags

    def _selection_args(self, tool: str, test_ids) -> list:
        ids = []
        for tid in test_ids:
            tid = str(tid).strip()
            if not tid:
                continue
            # 参数化用例：demo.CalcTest.adds(int)[1] → demo.CalcTest#adds
            tid = re.sub(r"\[[^\]]*\]$", "", tid)
            tid = re.sub(r"\([^)]*\)$", "", tid)
            if "#" not in tid and "." in tid:
                cls, _, method = tid.rpartition(".")
                tid = f"{cls}#{method}"
            ids.append(tid)
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []
        if len(ids) > MAX_SELECTED_TESTS:
            logger.warning(
                "筛选测试过多（%d > %d），回退全量运行", len(ids), MAX_SELECTED_TESTS
            )
            return []
        if tool == "maven":
            return [
                f"-Dtest={','.join(ids)}",
                "-DfailIfNoTests=false",
                "-Dsurefire.failIfNoSpecifiedTests=false",
            ]
        args = []
        for tid in ids:
            args.extend(["--tests", tid.replace("#", ".")])
        return args

    def _is_tool_command(self, cmd: str, tool: str) -> bool:
        token = _first_token(cmd)
        if not token:
            return False
        if tool == "maven":
            return token in ("mvn", "mvn.cmd", "mvnw", "mvnw.cmd")
        return token in ("gradle", "gradle.bat", "gradlew", "gradlew.bat")

    def _should_prebuild(self) -> bool:
        opt = self.config.adapter.get("prebuild", "auto")
        if isinstance(opt, bool):
            return opt
        if str(opt).strip().lower() in ("true", "yes", "on"):
            return True
        if str(opt).strip().lower() in ("false", "no", "off"):
            return False
        cmd = (self.config.test_cmd or "").lower()
        if not self._is_tool_command(cmd, self._build_tool(self.project_root)):
            return True
        # mvn test / gradle test 本身包含编译，无需再单独 compile
        return not re.search(r"\b(test|verify|package|install|check|build|assemble)\b", cmd)

    def _build_timeout(self, timeout: float) -> float:
        configured = self.config.adapter.get("build_timeout_sec")
        try:
            value = float(configured)
        except (TypeError, ValueError):
            return timeout
        return value if value > 0 else timeout

    def _bool_opt(self, key: str, default: bool) -> bool:
        value = self.config.adapter.get(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    def _list_opt(self, key: str) -> list:
        value = self.config.adapter.get(key, [])
        if value is None:
            return []
        if isinstance(value, str):
            return [value] if value.strip() else []
        try:
            return [str(v) for v in value]
        except TypeError:
            return []
