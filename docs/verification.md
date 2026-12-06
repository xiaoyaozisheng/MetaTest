# 黑盒 / 白盒验证（metatest verify）

`metatest verify` 在现有测试框架之上做一层薄编排：黑盒只看外部行为（JUnit 用例级
pass/fail），白盒在同一批用例上附加覆盖率采集与变异校验。它复用沙箱、适配器协议、
JUnit 解析、变异引擎与信任体系，**不改动** `metatest run` 的引擎、变异算子、适配器
协议与现有报告 schema（verify 有独立的 `metatest/verify@1` 报告）。

## 锁定语义（实现与文档同步约束，改动需评审）

1. **覆盖率与黑盒共用同一份用例快照**（`coverage.case_snapshot` 与黑盒完全一致，
   固定 IDs 或同一 dataset 文件）。dataset 不做任何随机重采样；`cases.seed` 仅作为
   `METATEST_CASE_SEED` 注入给项目测试代码。
2. **test_cmd 自带覆盖率标记（`--cov` / `-coverage` / `coverage run` 等）时复用黑盒
   轮次沙箱中的产物**，`coverage.extra_execution=false`，不重复执行；否则 Python/pytest
   注入 `--cov=<target 或 source_roots> --cov-branch` **额外执行一次**，报告明确标注
   `extra_execution=true`，不声称零额外执行。
3. **变异 v1 只跑一轮**（不随 `verification.runs` 重复），与黑盒使用同一套用例集
   （suite 全量；dataset 经环境变量注入；list/dir/file 在 Python/pytest 下把 node id
   追加到 test_cmd，其他语言回退全量并告警）。每个变异体独立沙箱，超时沿用
   `project.timeout_sec`。`target.code` **同时限定覆盖率与变异范围**。
4. **退出码优先级写死**：存在 platform_error（如 junit_xml 格式但结果文件未产出、
   命令无法执行）→ `2`；否则门禁失败 → `1`；否则 `0`。`require_coverage: true` 且
   覆盖率 N/A 属于门禁失败（原因 `coverage_unavailable`），**不算 platform_error**。
5. **CLI 的 `--mode` / `--runs` / `--no-mutation` 覆盖配置**；`require_coverage` 只在
   `verification.white_box.coverage` 下定义；`verification.sandbox_per_run`（默认
   `true`）控制黑盒 N 轮是否每轮独立沙箱，black + runs 大时可关闭以复用沙箱目录。

## 执行矩阵

| 场景 | 用例执行轮数 | 覆盖率 | 变异 |
|------|------------|--------|------|
| `black` + runs=N | N 轮 | 不采集 | 不执行 |
| `white` / `both` + runs=N（test_cmd 无覆盖率标记） | N 轮 + **1 次额外覆盖率执行** | 1 次 | 1 轮 |
| `white` / `both` + runs=N（test_cmd 自带覆盖率标记） | N 轮（复用轮次产物） | 0 额外执行 | 1 轮 |
| 已配置 `coverage.command` / 既有 `coverage.xml` / lcov 产物 | N 轮（直接解析） | 0 额外执行 | 1 轮 |

`both` 不等于 black+white 各跑一遍：黑盒结论与白盒结论来自**同一批 N 轮执行**。

## 快速开始

```bash
metatest verify                                   # black 模式，全量套件，1 轮
metatest verify --mode black --runs 5             # 重复 5 轮，统计每用例 pass/fail
metatest verify --mode white --target src/calc.py # 覆盖率 + 变异限定到目标文件
metatest verify --mode both --cases cases.txt     # 用例来源：ID 清单
metatest verify --cases cases.yaml                # 用例来源：dataset（YAML/JSON）
```

退出码：`0` 通过 · `1` 门禁失败 · `2` 平台/配置错误（同 PRD FR-09 语义）。

## 配置

```yaml
project:
  name: demo
  language: python
  test_cmd: "python -m pytest -q --junitxml=report.xml"
  test_result_format: junit_xml
  source_roots: ["src"]
  test_roots: ["tests"]
  timeout_sec: 120

verification:
  mode: black              # black | white | both（CLI --mode 覆盖）
  runs: 1                  # 每模式重复执行轮数（CLI --runs 覆盖）
  sandbox_per_run: true    # false 时 N 轮复用同一沙箱目录（black+runs 大时省拷贝）

  cases:
    source: suite          # suite | dir | file | list | dataset
    # source=dir/file 时：paths 作为测试目标传给适配器（Python 追加到 pytest 参数）
    # paths: ["tests/api"]
    # source=list 时：ids_file 为用例 ID 清单（每行一个，# 注释；或 YAML/JSON 字符串列表）
    # ids_file: ".metatest/case_ids.txt"
    # source=dataset 时：dataset 为数据文件（见下文）
    # dataset: "cases.yaml"
    seed: null             # 显式配置时注入 METATEST_CASE_SEED；平台自身不做随机重采样

  target:
    code: []               # 源码 glob（相对项目根），同时限定覆盖率与变异范围
    symbols: []            # v1 仅记录展示，过滤由 code 承担
    runtime: null          # 只注入 METATEST_TARGET 环境变量，平台不内置 HTTP/CLI 客户端

  white_box:
    coverage:
      enabled: true
      command: null        # 自备覆盖率命令（在沙箱执行一次，需产出 cobertura XML/lcov）
      xml: null            # 既有 coverage.xml（cobertura）路径，直接解析不执行
      lcov: null           # 既有 lcov.info 路径
      min_line: null       # 行覆盖率门禁 0-100（CLI --min-line 覆盖）
      min_branch: null     # 分支覆盖率门禁 0-100（CLI --min-branch 覆盖）
      require_coverage: false  # true 且覆盖率 N/A → 门禁失败（coverage_unavailable）
    mutation:
      enabled: true        # CLI --no-mutation 覆盖
      operators: []        # 空 = 全部算子

  gate:
    max_failures: 0        # 失败用例数上限（failed/error/timeout/platform_error）
    min_pass_rate: 100.0   # 通过轮次占比下限 0-100
    fail_on_survived: false  # 默认 false：变异存活只展示得分，不参与门禁
```

覆盖率采集优先级：`coverage.xml` / `coverage.lcov` 既有产物（不执行）→
`coverage.command`（沙箱执行一次）→ Python/pytest 注入 `--cov` 额外执行一次 →
其余语言/命令标记为 N/A 并告警（默认跳过覆盖率门禁）。Java 可复用
`adapter.coverage_xml`（JaCoCo Cobertura）；C/command 项目请配置 `coverage.command`
（如 `lcov --capture ...`）。

## dataset：用例数据注入（复用项目测试框架）

平台只校验 dataset 是 YAML/JSON **列表**并注入环境变量，**不解释字段语义、不内置
断言 DSL**；执行语义完全归项目自己的测试框架。N 轮之间使用同一份文件（无随机重采样）。

```yaml
# cases.yaml —— 平台注入 METATEST_CASE_FILE（绝对路径）与 METATEST_CASE_IDS
- id: add_positive
  input: {a: 2, b: 3}
  expect: 5
- id: add_negative
  input: {a: -1, b: 1}
  expect: 0
```

项目测试侧消费示例（pytest）：

```python
# tests/test_dataset.py
import os, yaml, pytest
from mypkg.calc import add

_path = os.environ.get("METATEST_CASE_FILE")
CASES = yaml.safe_load(open(_path, encoding="utf-8")) if _path else []

@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_add(case):
    assert add(**case["input"]) == case["expect"]
```

注入的环境变量：

| 变量 | 内容 |
|------|------|
| `METATEST_CASE_FILE` | dataset 文件绝对路径（同一文件贯穿全部轮次与覆盖率执行） |
| `METATEST_CASE_IDS` | 记录的 `id` 字段逗号拼接（无 id 字段时为空） |
| `METATEST_CASE_SEED` | 仅在配置 `cases.seed` 时注入 |
| `METATEST_TARGET` | 仅在配置 `target.runtime` 时注入（被测服务地址/命令） |

## 报告

- `.metatest/verify/verify.json` —— schema `metatest/verify@1`：模式、runs、
  `case_snapshot`、每轮 outcome/耗时/日志路径、每用例 passed/failed/reasons、
  覆盖率（含 `extra_execution` / `case_snapshot`）、变异摘要、门禁结论、
  `baseline_comparison`（启用 `--baseline` 时）。
- `.metatest/verify/verify.html` —— 人可读汇总（轮次明细 / 用例明细 / 覆盖率 /
  变异 / 门禁 / 基线对比）。
- `.metatest/verify/logs/run-N.log` —— 每轮日志（失败用例 + 输出尾部）。
- 失败原因编码：`test_failed` / `test_error` / `timeout` / `all_skipped` /
  `platform_error` / `coverage_below_threshold` / `branch_coverage_below_threshold` /
  `coverage_unavailable` / `pass_rate` / `case_failures` / `mutant_survived` /
  `regression_new_failure` / `regression_mutation_score`。

## 基线对比（--baseline）

```bash
metatest verify --baseline auto                  # 与输出目录中上一次结果对比
metatest verify --baseline old/verify.json --fail-on-regression
```

锁定口径：

1. **先读后写**：`--baseline auto` 读的是本次 `write_verify_reports` 之前的
   verify.json（即上一次的结果），本次结果不会自己比自己；
2. **新增失败定义**：本次 failed 且基线为 passed（`kind=regressed`），或基线中
   不存在该 case（`kind=new`，新用例失败）。删除/重命名的用例不算新增失败；
   case id 取 JUnit 稳定 test_id（参数化用例自带参数后缀，等价于
   suite + case id + params hash 口径）；
3. **回归门禁只认两类**（`--fail-on-regression`）：新增失败用例 + 变异得分下降
   超过 `--regression-threshold`（默认 0，浮点比较含 epsilon 防噪声）。触发 →
   退出码 `1`；pass_rate 下降由新增失败体现，**覆盖率下降、总耗时变化默认只
   报告不门禁**（未来若需卡覆盖率，单独提供 `--fail-on-coverage-drop`，不混入
   默认回归口径）；
4. **基线缺失/格式不符**：WARN 跳过对比，退出码不变——即使带
   `--fail-on-regression` 也不失败；
5. `baseline_comparison` 带 `schema_version` 与基线来源/时间，JSON/HTML 兼容。
   变异对比依赖 `mutation.survived_list`（path:line:operator 清单），旧版本
   基线缺少该字段时新增存活清单标注为不可用。

## 环境诊断（metatest doctor）

覆盖率 N/A、JUnit 未产出等运行时问题优先用 `metatest doctor` 排查：解释器/
pytest-cov（修复命令用项目配置的解释器）、JUnit 输出配置、覆盖率产物链路、
缓存健康度；`--probe-run` 显式 opt-in 实测产物链路（最小环境白名单，不继承
敏感变量）。详见 [docs/cli.md](cli.md) 的 doctor 章节。

## JUnit XML 要求

黑盒按 JUnit XML 做用例级统计：

- Python：适配器自动注入 `--junitxml`，无需手工配置；
- 其它适配器在 `test_result_format: junit_xml` 下若某轮找不到结果文件，该轮记
  `platform_error`（退出码 2），并提示加 `--junitxml=<路径>` 或 CTest
  `--output-junit` / Surefire 目录；
- `test_result_format: exit_code` 时明确警告「黑盒降级为套件级统计，无用例级
  pass/fail」，继续执行（伪用例 `suite`）。

## 安全

与 `metatest run` 一致：命令默认不执行，需 `metatest allow` /
`metatest verify --allow-commands` / `METATEST_ALLOW_COMMANDS=1`；全部执行在沙箱中；
与 run 共享同一个 `run.lock` 并发锁。

## 与其他能力的关系

- 白盒变异直接复用 `MutationEngine`（策略链、算子语义、超时终止一致），但结果
  独立于 `metatest run` 的 `results.json`，不写缓存（`no_cache=True`）；
- `metatest verify` 不影响 `metatest run` / `selftest` / `precheck` 的任何行为；
  `precheck` 的 functional 组包含 verify 的测试套件（`tests/test_verification.py`）。

## 本地控制台（桌面窗口 / 浏览器）

控制台「黑盒/白盒验证」页是 `metatest verify` 的图形入口，与 CLI 共用同一套编排与判定：

- `POST /api/verify` 提交任务，选项映射为 CLI 参数（模式、`--runs`、`--cases`、
  `--target`、覆盖率门限、`--no-mutation`、`--reuse-sandbox`）；
- 结果来自 `.metatest/verify/verify.json`，页面展示用例级通过率、覆盖率、变异与门禁，
  并提供 `GET /api/verify`（最近一次全文）与 `GET /api/verify/report`（HTML/JSON 下载）；
- 命令执行仍受信任体系约束：未信任的配置需先在「项目设置」或页面横幅里登记信任。

## v1 边界

- 非 Python 语言的覆盖率采集依赖用户自备 `coverage.command`（gcov/lcov、JaCoCo）；
- 变异暂不支持非 Python 项目按用例集筛选执行（回退全量套件并告警）。
