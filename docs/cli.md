# CLI 说明

全局选项：`--verbose`（调试日志）、`--quiet`（精简输出）、`--version`。
所有命令的退出码遵循 PRD FR-09：`0` 成功 · `1` 质量门禁失败 · `2` 平台/配置错误 · `3` 自检失败。

## metatest init

```bash
metatest init [dir] [--language python|c|java|command] [--force]
```

在目标目录生成 `metatest.yaml`（`trust: true`）。

**语言探测**（省略 `--language` 时）按证据分决策，规则确定性、无 AI 参与：

| 证据 | 分值 |
|---|---|
| `pyproject.toml` / `setup.py` | +40 |
| 根目录存在任意 `*.py` | +20 |
| 根目录存在 `src/` 或 `tests/` | +40 |
| `pom.xml` / `build.gradle(.kts)` / wrapper | +50 / +40 / +20 |
| `src/main/java`、`src/test/java` | +30 / +20 |
| `CMakeLists.txt` / `Makefile` / C/C++ 源码（剪枝遍历，不进 node_modules 等） | +50 / +40 / +30 |

判定规则：

1. 最高分 **< 40** 视为「没有证据」，不做猜测（退出码 2，不写盘）——
   根目录散落几个历史验证脚本（`round5_test.py`、`regression_report.py` 之类）只有 20 分，
   不足以认定整个仓库是 Python 项目；
2. 最高分 **≥ 60** 直接采纳；
3. 40–59 分时要求领先第二名 **≥ 20 分**，否则判为歧义（同样不写盘）；
4. 根目录拿不出结论时会 **下探子目录**，列出 `backend/`、`frontend/` 这类子工程的
   语言与建议命令，提示你「去子工程目录执行 init」，而不是在仓库根目录编一份错配置；
   npm/pnpm workspaces（`packages/db` 这类两层结构）会从 package.json 的 workspaces
   字段精确解析，不会漏报。

**JS/TS 仓库识别**（某 JS monorepo 项目 实测驱动）：根目录有 `package.json`/`tsconfig.json` 且
没有其它语言的强标记时，`src/`、`tests/` 这类语言无关的弱布局信号不再参与打分
（旧逻辑曾把带 `tests/` 的 TS monorepo 判成 python、把 node_modules 深处的 .c 文件
算作 C 证据）。识别为 JS/TS 后不自动生成配置，而是给出 command 适配器 +
规则化变异的接入路径（参考 `examples/java_demo/frontend`）。

**写盘前校验**：生成的 `source_roots` / `test_roots` 必须指向真实存在的目录。
`source_roots` 为空或指向不存在的路径 → 拒绝写盘（退出码 2）并说明怎么改；
`test_roots` 缺失只告警（基线会以「0 用例」失败，原因明确）。
`--force` 可跳过该校验强行写入（覆盖已有配置用的也是它）。

命中 java 时同时推断 `build_tool`、`source_roots` 与 Surefire/Gradle 报告目录（`junit_path`）。

## metatest python

```bash
metatest python [--config metatest.yaml] [--project-root DIR] [--set EXE] [--clear]
```

列出候选 Python 解释器（实测 pytest 可用性），或为该项目绑定一个解释器
（用户级存储 `~/.metatest/interpreters.json`，不写入仓库配置）。
解决「PATH 上的 python 没装 pytest → 基线 0 个用例」的典型问题。

## metatest precheck

```bash
metatest precheck [--groups functional,automation,api] [--timeout SEC] [--json] [--no-write] [--list]
```

启动自检：把仓库测试按关注点分三组，各自独立子进程执行：
**功能测试**（282）→ **自动化测试**（45）→ **接口测试**（27），三组合计 354 条；全量 `pytest tests`
收集 355 条（个别用例不属于任何分组）。数字会随用例增长，权威值看 `--json` 报告的 `totals`。

| 分组 | 覆盖 | 来源 |
|------|------|------|
| `functional` | 配置解析、变异算子、判定/评分、报告、命令适配器、插件、启动自检自身 | `test_platform` + `test_regressions` + `test_precheck` |
| `automation` | 调度引擎、缓存/增量、质量分析、自检、测试映射、策略链 | `test_platform` + `test_testmap` + `test_ecosystem` |
| `api` | HTTP API 契约、安全边界、任务链路、SSE、解释器绑定 | `test_web` |

* 单组超时默认 900 秒，超时会终止整个进程树；
* 结果写 `~/.metatest/precheck_last.json`，历史追加 `precheck_history.jsonl`；
* 退出码：`0` 通过、`3` 有用例失败、`2` 环境不可用（无 pytest / 未收集到用例）；
* 找不到 pytest 套件或含 pytest 的解释器时，自动降级为「17 个内置基准 + 对自身
  HTTP 接口探活」，报告中 `mode` 为 `builtin`。

独立脚本与登录自启动（可选）：

```bat
python scripts\startup_check.py
scripts\startup_check.bat

schtasks /Create /SC ONLOGON /TN MetaTestStartupCheck /TR "\"D:\Python\python.exe\" \"C:\path\to\MetaTest\scripts\startup_check.py\" --quiet"
```

## metatest ui

```bash
metatest ui [--host 127.0.0.1] [--port N] [--no-browser] [--project DIR]
            [--precheck background|blocking|off] [--precheck-groups ...] [--no-precheck]
```

启动本地 Web 控制台（仅回环监听），自动打开浏览器。界面上的每次操作都等价于对应 CLI 命令，
结果与退出码语义一致。启动时默认在后台跑一遍 `metatest precheck`（`--no-precheck` 关闭），
界面顶部横幅显示结论。详见 [web-console.md](web-console.md)。

## metatest run（核心命令）

```bash
metatest run [目录] [--config metatest.yaml] [选项]
```

`目录` 是含 `metatest.yaml` 的项目目录（等价于 `--config <dir>/metatest.yaml --project-root <dir>`）；
monorepo 场景在仓库根可直接 `metatest run backend`，不必先 cd。

流程：加载配置 → 加载插件 → 适配器准备 → 生成变异体 →（增量筛选）→ 基线测试 →
并行执行（沙箱 + 超时 + 缓存）→ 质量分析 → 报告 → 门禁判定。

**并发保护**：同一项目同时只允许一个 run（`.metatest/run.lock`，锁内含 pid，
进程死亡自动识别为残留锁并清理）。被拒绝时若确认无实例在跑，用 `--force` 覆盖。

**进度可观测**：长跑期间每判定完 10 个变异体，`.metatest/progress.json` 与缓存
同步落盘（total/judged/status_counts）——无需等 run 结束即可看真实进度，
控制台与自动化据此判断，不会读到上次评估的陈旧 `results.json`。

| 选项 | 说明 |
|------|------|
| `--incremental` | 增量模式：只评估改动相关变异体 |
| `--diff-ref REF` | git diff 基准（默认 `HEAD`，即未提交改动；PR 场景用 `origin/main`） |
| `--changed-files a.py,b.py` | 显式改动文件列表（无 git 场景，如制品构建） |
| `--operators op1,op2` | 算子白名单（覆盖配置） |
| `--exclude-operators op1,op2` | 算子黑名单 |
| `--parallel N` | 并行度（覆盖配置） |
| `--timeout SEC` | 单命令超时（覆盖配置） |
| `--no-cache` | 忽略并禁用结果缓存（缓存键含变异体身份 + 源码哈希 + **测试集指纹**，cache v2：只改测试也会全量重跑） |
| `--test-selection` | 测试关联筛选：coverage 动态上下文建立"行 → 测试"映射，每个变异体只运行覆盖它的测试；零覆盖直接判 survived（Python/pytest） |
| `--flaky` | 强制运行 flaky 检测 |
| `--no-quality` | 跳过质量分析（弱断言/重复/flaky），只做变异测试 |
| `--output-dir DIR` | 报告输出目录（覆盖配置） |
| `--formats html,json,junit_xml` | 报告格式（覆盖配置） |
| `--allow-commands` | 允许执行不可信配置中的命令 |

缓存说明：编译失败的变异体（确定性无效）判定会进缓存，重跑不再重复编译；
其余 error（沙箱/环境类瞬态失败）不缓存，每次重跑都会重新执行。
| `--force` | 忽略 run.lock 并发锁（确认没有其它实例在同一项目上运行时使用） |
| `--equivalents FILE` | 等价变异标记文件（默认 `.metatest/equivalents.yaml`） |
| `--plugin-dir DIR` | 加载插件目录（可多次） |

增量筛选粒度：文件级 + 函数级。Python 通过 AST 定位改动行所在函数（函数内任一改动
→ 该函数整体相关）；C 使用改动行范围（hunk ± 3 行）。

退出码：基线测试失败 / 配置错误 / 环境缺失 → `2`；门禁未达标 → `1`；其余成功 → `0`。
基线运行存在失败或全部跳过时拒绝评估 —— "跳过不等于通过"是元测试核心原则。

## metatest selftest

```bash
metatest selftest [--list] [--case ID]... [--baseline-dir DIR] [--json PATH]
```

运行内置基准项目库（已知答案项目，数量随版本增长，清单见 docs/selftest.md），验证平台判断正确性。
任何非跳过用例失败 → 退出码 `3`。`--baseline-dir` 可指向自有基准库。

## metatest verify（黑盒 / 白盒验证）

```bash
metatest verify [dir] [--mode black|white|both] [--runs N] [--cases PATH]
                [--target GLOB,...] [--runtime URL] [--no-mutation]
                [--min-line PCT] [--min-branch PCT] [--require-coverage]
                [--reuse-sandbox] [--output-dir DIR] [--formats json,html]
                [--baseline PATH|auto] [--fail-on-regression]
                [--regression-threshold PCT]
                [--config ...] [--plugin-dir ...] [--allow-commands] [--force]
```

黑盒/白盒验证：黑盒按 JUnit 用例级统计成功/失败/跳过与失败原因；白盒在同一批用例上
附加覆盖率（Python 注入 `--cov` 额外执行一次；test_cmd 自带覆盖率标记时复用该轮产物
不重复执行）与变异校验（只跑一轮，存活默认只展示得分）。`both` 共享 N 轮执行，不重复跑。
输出 `.metatest/verify/verify.json`（schema `metatest/verify@1`）、`verify.html`
与每轮日志。退出码：存在 platform_error → `2`；门禁失败 → `1`；否则 `0`。

- `--cases`：目录 → `dir`；`.yaml/.json` → `dataset`（注入 `METATEST_CASE_FILE`）；
  其他文件 → `list`（每行一个用例 ID）。精确控制用配置 `verification.cases`。
- `--target`：源码 glob，同时限定覆盖率与变异范围。
- 覆盖率 N/A 默认跳过覆盖率门禁并告警；`--require-coverage` 时判门禁失败。
  Java 项目需自行配置覆盖率采集（如 JaCoCo）：`verification.white_box.coverage.xml`
  指向 surefire/JaCoCo 产物路径，或 `coverage.command` 自定义采集命令——否则报
  「语言 'java' 无内置覆盖率采集」。
- 变异轮与 `run` 的缓存**隔离**：verify 的变异轮显式 `no_cache`（设计意图——
  白盒校验轮要求真实重跑，不复用任何缓存判定）。`both` 模式每次调用都会
  完整重跑全部变异体，大项目耗时与一次 `metatest run` 相当；只要变异得分
  可复用 `run` 的结果时，改用 `--mode black` 或 `--no-mutation` 可大幅提速。
- `--baseline PATH|auto`：与上一次结果对比（auto = 输出目录中上一次的
  verify.json，**先读后写**）。报告新增 `baseline_comparison` 段：新增失败用例
  （基线不存在 → `new`，由通过转失败 → `regressed`）、本次修复、通过率/覆盖率/
  变异得分变化、新增存活变异。基线缺失或格式不符 → WARN 跳过，退出码不变。
- `--fail-on-regression`：回归门禁，**只认两类**——新增失败用例、变异得分下降
  超过 `--regression-threshold`（默认 0，浮点比较含 epsilon）。覆盖率下降与
  耗时变化只报告不门禁。触发 → 退出码 `1`（原因码 `regression_new_failure` /
  `regression_mutation_score`）。
- 完整语义（含锁定语义）、dataset 消费示例与执行矩阵见 [docs/verification.md](verification.md)。

## metatest doctor（环境诊断）

```bash
metatest doctor [dir] [--probe-run] [--strict] [--clear-cache] [--json PATH]
                [--allow-commands] [--config ...]
```

检查 precheck 覆盖不到的**运行时环境**：配置加载与信任状态、语言工具链
（Python 用项目配置口径的解释器探测 pytest / pytest-cov；javac 捕获 stderr；
gcc）、JUnit 输出配置、覆盖率产物链路、缓存健康度。每项输出 `OK / WARN / FAIL`
与修复命令（如 `<解释器> -m pip install pytest-cov`，避免装错环境）。

- 级别语义：pytest-cov 缺失在 black 上下文 → WARN，verify 白盒上下文 → FAIL；
  coverage.command 未配置 → WARN，`--probe-run` 实测后仍无产物 → FAIL；
  缓存损坏/版本不兼容 → WARN（不判 FAIL）。
- `--strict`：任一 FAIL → 退出码 `2`（**平台/环境错误**——环境问题不是质量结论，
  与退出码表中「环境缺失」归 2 的语义一致；WARN 不失败）。默认诊断退出码恒 `0`。
- `--probe-run`：显式 opt-in，在一次性沙箱实跑一次基线测试验证 JUnit/覆盖率
  产物链路。使用最小环境白名单（不继承会话中的敏感变量），沙箱用后即删。
  需要信任（`--allow-commands` 或 `metatest allow`）。
- `--json`：输出 schema `metatest/doctor@1` 的诊断结果。

## metatest flaky

```bash
metatest flaky [目录] [--runs N] [--config ...] [--plugin-dir ...]
```

`目录` 位置参数（可选）：`metatest flaky backend` ≙ `--config backend/metatest.yaml --project-root backend`。

重复运行测试套件 N 次，逐用例统计不稳定率。检测到 flaky → 退出码 `1`（可直接用于 CI）。

## metatest quality

```bash
metatest quality [目录] [--flaky] [--json PATH] [--strict]
```

`目录` 位置参数（可选）：`metatest quality backend` ≙ `--config backend/metatest.yaml --project-root backend`。

静态质量分析：弱断言 / 重复测试（/ flaky）。`--strict` 时发现即退出码 `1`。
覆盖率×变异得分结合在 `metatest run` 报告中展示（需 `coverage.xml`）。

## metatest report

```bash
metatest report --results .metatest/report/results.json --format html --out report.html
```

从 results.json 重新渲染报告（无需重跑变异）。quality/gate 段会从 JSON 重建为结构化对象后再渲染。

## metatest allow / deny

```bash
metatest allow --config metatest.yaml    # 显式信任（写入用户级存储，绑定内容指纹）
metatest deny --config metatest.yaml     # 撤销信任
```

信任判定与安全模型见 docs/configuration.md 安全章节；`metatest init` 已自动登记。

## metatest plugins

```bash
metatest plugins list                    # 内置适配器/算子 + 已加载插件
metatest plugins template [--dest PATH]  # 导出插件模板（新增变异算子示例）
```

## metatest ci

```bash
metatest ci github [--out .github/workflows/metatest.yml]
metatest ci gitlab [--out .gitlab-ci.yml]
```

输出官方 CI 模板（与 docs/ci.md 相同内容）。
