# 适配器协议与插件

## 适配器协议（PRD FR-02）

统一接口，所有语言适配器实现同一生命周期：

```python
class BaseAdapter:
    @classmethod
    def detect(cls, root, config=None) -> int:
        """探测项目是否适合本适配器，返回置信度 0-100（metatest init 自动探测用）。"""

    def prepare(self) -> None:
        """运行前环境校验（pytest / cmake / java+mvn 可用？）；失败抛 AdapterError → 退出码 2。"""

    def generate_mutants(self, operators: list) -> list[MutantSpec]:
        """生成变异候选。command 适配器返回 []（命令级接入不做语法级变异）。"""

    def build(self, work_dir, timeout) -> ProcResult | None:
        """构建（如需）。每个变异体都在独立沙箱目录中重新构建。"""

    def run_tests(self, work_dir, timeout) -> TestRunResult:
        """在沙箱 work_dir 中构建并运行测试，返回结构化结果。"""

    def parse_result(self, work_dir, proc) -> TestRunResult:
        """结果判定：优先 JUnit XML（统一输入），回退退出码。"""

    def cleanup(self) -> None: ...
```

内置适配器：

| 名称 | 变异 | 结果输入 | 典型项目 |
|------|------|----------|----------|
| `python` | AST（10 算子） | pytest `--junitxml`（未配置时自动注入） | pytest / unittest 套件 |
| `c` | tree-sitter（回退：词法级） | ctest `--output-junit` / 自研 harness 退出码 | gcc / Make / CMake+CTest |
| `java` | 内置规则变异（独立符号交换） | Surefire / Gradle `TEST-*.xml`（多模块递归聚合） | Maven / Gradle + JUnit |
| `command` | 无（结果校验+质量分析） | 退出码或任意 JUnit XML | 任意语言/脚本 |

## Java（生产基线）

`metatest init` 探测到 `pom.xml` / `build.gradle(.kts)` / `src/main/java` 时会生成 Java 配置：

```yaml
project:
  name: java_demo
  language: java
  build_cmd: ""                     # 留空 → mvn -q -DskipTests compile（或 gradle compileJava）
  test_cmd: "mvn -q test"
  test_result_format: junit_xml
  source_roots: ["src/main/java"]
  test_roots: ["src/test/java"]
  junit_path: "target/surefire-reports"   # Gradle: build/test-results/test
  timeout_sec: 300
  adapter:
    build_tool: auto                # maven | gradle | auto
    build_timeout_sec: 600          # 首次构建含依赖下载，单独给足
    prebuild: auto                  # auto：mvn test/gradle test 自带编译，不再单独 compile
    test_selection: true            # Surefire -Dtest / Gradle --tests
    require_jdk: true               # 需要 javac；只有 JRE 时提前报错
    offline: false                  # true → mvn -o / gradle --offline
    maven_args: []                  # 追加参数，如 ["-DskipITs"]
    gradle_args: []
```

执行链路：

1. `prepare()` 校验 `java`、`javac`、构建工具（wrapper 优先）与 `test_cmd`，缺一即退出码 2；
2. 需要预编译时先 `build()`（`prebuild: auto` 下 `mvn test` 自带编译，省一次 JVM 启动）；
3. `run_tests()` 执行 `test_cmd`，Maven 自动追加 `-B -ntp`，从 `junit_path` **递归聚合**
   `**/target/surefire-reports/TEST-*.xml`（多模块工程可直接用）；
4. 有 XML 才算可信结果；**没有 XML 或 0 用例时记 ERROR**，避免“测试没跑”被当成 survived。

生产语义上的几个关键点：

* **旧报告不复用**：每次执行前清空报告目录，沙箱里残留的旧 XML 不会被当成本次结果；
* **编译失败不冒充 killed**：无 XML 且输出命中 `COMPILATION ERROR` / `cannot find symbol`
  等强特征时记 ERROR，提示“该变异体无效，不计入变异得分”；
* **筛选失败自动回退**：`test_ids` 非空时用 `-Dtest=Class#method`（Gradle 为 `--tests`），
  若一个用例都没命中则回退全量重跑，避免把空结果判成存活；单次筛选上限 64 个用例；
* **批处理输出**：`-B -ntp` / `--console=plain`，日志无进度条噪声，便于报告与排障；
* **超时**：`build_timeout_sec` 只管构建，`timeout_sec` 只管单个变异体的测试；超时按进程树终止。

Java 变异限制：

* 变异只有 4 类（关系、算术、布尔、条件常量），且为**独立符号交换**，不是 AST 级；
  字符串拼接处的 `+` 等可能产生不可编译变异体（计 ERROR），报告中按 `engine_scores` 单独看；
* 泛型 `List<String>` 会被遮蔽，不会误变异成 `List<=String>`；
* 测试筛选依赖引擎传入 `test_ids`；Java 侧尚未接 JaCoCo 覆盖率映射，默认仍跑全量；
* 只聚合 Surefire（或 Gradle test）报告，Failsafe 集成测试需把 `junit_path` 指向对应目录。

可运行示例：`examples/java_demo`（Maven + JUnit 4，6 个变异体，基线 5 用例）。

运维建议：

* 首次执行会让 Maven 下载依赖，建议先单独跑一次基线（或 `mvn -q test`）预热 `~/.m2`，
  再开始变异评估；`parallelism` 保持 2 以内，避免多个 Maven 进程争抢本地仓库；
* 依赖已齐后可开 `adapter.offline: true`，减少联网解析导致的抖动；
* CI 上建议 `prebuild: true`，把编译失败挡在测试之前，日志更短。

## 命令级接入（任意语言）

只需在 `metatest.yaml` 提供命令与结果格式，即可获得 flaky 检测、测试结果校验、报告与门禁：

```yaml
project:
  name: my_go_project
  language: command
  build_cmd: "go build ./..."
  test_cmd: "go test ./... -json | go-junit-report > report.xml"
  test_result_format: junit_xml     # 或 exit_code
```

### 规则化变异：command 接入也能变异（universalmutator 思路）

command 接入默认零变异体；配置 `mutation.rule_files` 后，任意语言项目可获得
语法层变异 —— 用 YAML 声明"独立符号交换对"，变异器在掩码（注释/字符串）后的
源码上定位并交换（生成引擎记为 `rules`，报告按引擎分列得分）：

```yaml
project:
  name: my_go_project
  language: command
  build_cmd: "go build ./..."
  test_cmd: "go test ./... -json | go-junit-report > report.xml"
  test_result_format: junit_xml
  source_roots: ["src"]                 # 被变异目录（此前可留空，规则化变异时必填）
  mutation:                             # 顶层写法亦可
    rule_files: ["rules/go.yaml"]
    include_globs: ["src/**/*.go"]      # globstar 支持（** 跨目录段）

# rules/go.yaml
# rules:
#   - operator: relational
#     swaps: [["==", "!="], ["<=", "<"], [">=", ">"]]
#   - operator: go_bool
#     swaps: [["&&", "||"], ["!", ""]]
```

要点：只做独立符号交换（不做表达式重写），注释/字符串/行注释自动屏蔽；
规则文件的 operator 名进入报告（可与内置算子名不同）。

### 完整示例：JS + vitest（examples/java_demo/frontend）

`examples/java_demo/frontend` 是可运行的端到端参考：业务代码 `src/money.js`
（与 `java_demo` 的 `OrderService` 同一套语义）、vitest 单测 `tests/`、
JS 规则 `rules/js-rules.yaml`（符号交换与内置 Java 规则同源，跨技术栈分数可比）、
`metatest.yaml` 用 `test_cmd: "vitest run --reporter=junit --outputFile=junit.xml"`
接 JUnit XML 结果解析。

```bash
npm i -g vitest        # 沙箱复制会排除 node_modules，vitest 需全局可用
cd examples/java_demo/frontend && metatest run
```

真实 JS/TS 项目（依赖装在本地 node_modules、config 里 `import from 'vitest/config'`）
用 `sandbox.keep` 把依赖以 junction/symlink 零拷贝链接进沙箱，无需全局安装、
项目文件一行不用改：

```yaml
project:
  sandbox:
    keep: ["node_modules"]   # 目录 → junction/symlink；清理只删链接，不影响真实依赖
```

两个写法陷阱（都会让变异体虚假存活，实测踩过）：

1. **断言引用被测常量**：`expect(shipping(FREE_SHIPPING_TOTAL)).toBe(0)` 在阈值
   `200 → 201` 被变异时输入与期望一起漂移。断言用字面量 `expect(shipping(200)).toBe(0)`。
2. **边界只测极端**：`qty <= 0` 换成 `qty <= 1` 后，只测 0/负数的用例全过；
   补一个"恰好合法的最小值"（`split(1)`）才能杀死。

## 变异策略注册表（按语言自动选择）

统一入口按"策略链"为语言选择最佳可用变异引擎（`mutation.strategy` / CLI `--strategy`）：

| 语言 | 策略链（优先级降序） | 说明 |
|------|---------------------|------|
| python | `ast` | 内置 AST 变异 |
| c | `llvm_ir → tree_sitter → fallback` | `auto` 自动选择；显式指定时缺依赖退出码 2 |
| java | `java_rule` | 内置 4 类规则变异；`--strategy rule` 视为同义 |
| 任意语言 | `rule`（配置 rule_files 时） | 规则化变异器 |

* 每个变异体记录生成引擎（`engine` 字段），报告含 `engine_scores` 分引擎统计；
* `llvm_ir` 是外部插件插槽（Mull/muti 类 IR 级引擎）：插件调用
  `register_mutation_strategy("c", "llvm_ir", factory)` 注册后自动进入链首，
  契约由测试 `test_llvm_ir_plugin_slot` 锁定；
* 选择链与跳过原因写入 results.json 的 `strategy` 字段。

## 插件机制（PRD FR-10）

四类扩展点：变异算子、语言适配器、变异策略、报告格式。加载方式：

1. **entry points**（包分发）：`[project.entry-points."metatest.plugins"]`
2. **本地目录**：`metatest run --plugin-dir my_plugins` 或配置

   ```yaml
   plugins:
     dirs: ["my_plugins"]
   ```

插件契约：模块提供 `register(ctx)`：

```python
# my_plugins/example_operator_plugin.py —— 由 metatest plugins template 导出
import ast
from metatest.mutators.base import Mutation

MIN_METATEST_VERSION = "0.1"     # 可选：版本兼容声明（FR-10），不满足时告警并跳过

OPERATOR_NAME = "zero_constant"

def gen_zero_constant(node, ctx):
    """算子函数签名：fn(node, ctx) -> list[Mutation]"""
    if not isinstance(node, ast.Constant):
        return []
    if isinstance(node.value, bool) or not isinstance(node.value, int) or node.value != 0:
        return []
    start, end = ctx.offset(node)
    return [Mutation(start, end, "1", OPERATOR_NAME, "整数常量 0 → 1")]

def register(ctx):
    ctx.register_python_operator(OPERATOR_NAME, gen_zero_constant)
    # ctx.register_c_operator(name, fn)             # C 算子（tree-sitter 节点）
    # ctx.register_adapter(name, cls)              # 语言适配器（BaseAdapter 子类）
    # ctx.register_mutation_strategy(lang, name, factory)   # 外部变异策略（如 IR 级引擎）
    # ctx.register_report_format(name, writer)     # 自定义报告格式
```

注册 API 一览：

| API | 用途 | 生效位置 |
|-----|------|---------|
| `ctx.register_python_operator(name, fn)` | Python 变异算子 | `--operators` 白名单、报告 |
| `ctx.register_c_operator(name, fn)` | C 变异算子 | tree-sitter 后端 |
| `ctx.register_adapter(name, cls)` | 语言适配器 | 适配器注册表、`metatest init` 探测 |
| `ctx.register_mutation_strategy(lang, name, factory)` | 外部变异策略 | 策略链（如 `c/llvm_ir` 进链首） |
| `ctx.register_report_format(name, writer)` | 自定义报告格式 | 配置 `report.formats: [name]`；writer 接受 `(analysis, out_path, config=, quality=, gate=)` |

报告格式插件示例：

```python
def register(ctx):
    def md_writer(analysis, out_path, config=None, quality=None, gate=None):
        p = Path(out_path).with_suffix(".md")
        p.write_text(f"# 变异得分 {analysis.score_percent()}%\n", encoding="utf-8")
        return str(p)
    ctx.register_report_format("markdown", md_writer)
```

```yaml
report:
  formats: ["html", "markdown"]
```

健壮性保证：

* 任何单个插件导入失败 / register 异常 / 版本不兼容，都**只告警不中断**（日志可见，
  `metatest plugins list` 会显示成功加载的插件与全部已注册扩展）；
* 插件模块级或 `register` 内调用 `sys.exit()` 只被当作一次加载失败处理，不会带走
  宿主进程；导入失败的半成品模块会从 `sys.modules` 摘除；
* 自定义报告格式输出失败同样只告警，不影响内置格式的生成。

### 插件安全边界（v0.1.1）

插件是任意代码执行，加载入口必须受信任约束——**仓库内容不能自我授权**：

| 入口 | 是否受信任约束 | 说明 |
|------|---------------|------|
| `plugins.dirs`（配置） | 是 | 不可信配置时跳过并告警；`metatest allow`（或 CI 的 `METATEST_ALLOW_COMMANDS=1`）后才加载 |
| `--plugin-dir`（命令行） | 否（用户当次显式动作） | 你亲手指定的目录视为可信 |
| entry points（已安装分发包） | 否 | 安装即视为用户授权 |

其它加固：

* `plugins.dirs` 的**相对路径锚定项目根**，不再锚定当前工作目录（避免在任何 CWD 下
  误加载到别的目录）；
* 目录内的**符号链接一律跳过**（链接可指向仓库外，等于绕过插件目录边界）；
* `plugins.dirs` 指向文件、目录不存在、`register` 不是可调用对象，都只告警。

`metatest plugins list` 在不可信仓库里只列内置能力，并提示需要先 `metatest allow`；
在此之前不会执行仓库里的任何插件代码。

`metatest plugins list` 展示：内置适配器与算子、插件算子（Python/C）、插件变异策略、
插件报告格式、已加载插件清单。

使用：`metatest run --operators zero_constant --plugin-dir my_plugins`。

验收路径（PRD 11）：复制模板 → 修改算子函数 → 通过 `--plugin-dir` 加载 → 新算子出现在
`metatest plugins list` 并参与变异。

## C 变异引擎选型说明（PRD 开放问题）

MVP 采用 **tree-sitter**（精度与可移植折中）：

- `tree_sitter` + `tree_sitter_c`：AST 级变异，区分乘法/指针解引用、精确运算符定位；
- 无依赖回退：词法级保守变异（屏蔽注释/字符串/预处理行），支持关系/算术/布尔/条件/边界/返回值/循环算子；
- 预留：`adapter.c_parser` 可切换后端；LLVM IR 级变异（Mull 类）作为后续插件接入点。

Clang AST 方案精度更高但要求用户环境安装 LLVM，未作为 MVP 默认。
