# MetaTest（Python · 变异测试 · 元测试自检）

<p align="center">
  <a href="https://github.com/xiaoyaozisheng/MetaTest/actions/workflows/metatest.yml"><img src="https://img.shields.io/github/actions/workflow/status/xiaoyaozisheng/MetaTest/metatest.yml?branch=main&label=CI&style=flat-square" alt="CI"></a>
  <img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT">
  <img src="https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue?style=flat-square" alt="Python 3.10–3.13">
  <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxiaoyaozisheng%2FMetaTest%2Fbadges%2Fversion.json&amp;style=flat-square" alt="version">
  <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxiaoyaozisheng%2FMetaTest%2Fbadges%2Fselftest.json&amp;style=flat-square" alt="selftest">
  <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxiaoyaozisheng%2FMetaTest%2Fbadges%2Ftests.json&amp;style=flat-square" alt="tests">
  <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxiaoyaozisheng%2FMetaTest%2Fbadges%2Fcoverage.json&amp;style=flat-square" alt="coverage">
</p>

<p align="center">
  <a href="README.en.md">English</a> · <b>简体中文</b>
</p>

**一句话定位**：测试通过 ≠ 测试有效。MetaTest 用变异测试量化「现有测试到底能发现多少问题」，再用已知答案的基准证明这个量化本身可信；结论直接变成 CI 退出码。

对源码注入微小变异（`>` → `>=`、删除语句、替换返回值），拿现有测试去杀：杀得掉说明真测到了，杀不掉就是漏测，报告给出具体代码位置与上下文。在此之上叠加 flaky / 弱断言 / 重复检测、17 个已知答案基准的元测试自检，以及 Python / C / Java / 命令级四类适配器——一个平台同时回答「测试有效吗、在退化吗、工具本身可信吗」。

| 文档 | 内容 | 读者 |
|------|------|------|
| [快速上手](docs/getting-started.md) | 安装、核心概念、第一次运行、结果怎么读、FAQ | 使用者 |
| 本文档（README） | 定位、命令、判定语义、架构、安全边界 | 开发者 |
| [English](README.en.md) | English overview and quick start | Developers |
| [配置说明](docs/configuration.md) | `metatest.yaml` 全字段、解释器绑定、布局推断 | 使用者 / 运维 |
| [CLI 说明](docs/cli.md) | 全部子命令、参数、退出码约定 | 使用者 |
| [适配器与插件](docs/adapters.md) | Python/C/Java/命令级接入、插件契约与安全边界 | 扩展开发者 |
| [CI 集成与发布门禁](docs/ci.md) | Actions / GitLab 模板、五条发布前门禁线 | 运维 |
| [本地控制台](docs/web-console.md) | 六页界面、SSE 实时日志、单文件 exe | 使用者 |
| [限制与边界](docs/limitations.md) | 已知短板与不适用场景（先读再评估） | 评估者 |

---

## 快速开始

需要 Python 3.10+ 与 `git`（增量模式、测试关联筛选依赖 diff）；C 示例另需 `gcc`
（CMake 示例需 `cmake`），Java 示例需 Maven + JDK。

```bash
pip install -e .            # 本仓库开发安装（C 变异推荐：pip install -e ".[c]"）
metatest selftest           # 先自检：17 个已知答案基准项目，验证平台自身可信
cd examples/python_demo
metatest allow              # 显式信任该目录配置（用户级登记，仓库内容无法自我授权）
metatest run                # 变异测试 + 报告（.metatest/report/report.html）
echo $?
```

依赖组合（可选 extras，运行时只硬依赖 `PyYAML`）：

| extra | 装什么 | 什么时候需要 |
|-------|--------|-------------|
| `[c]` | `tree-sitter` + `tree-sitter-c` | C 项目语法级变异；不装则退回词法级 |
| `[desktop]` | `pywebview` | `metatest ui --desktop` 原生窗口 |
| `[dev]` | `pytest` + `pytest-cov` | 跑本仓库测试 / 贡献代码 |
| `[full]` | 以上全部 | 想一次装齐 |

## 界面、自检与命令

同一套引擎的三种入口：图形界面（窗口 / 浏览器）、启动自检（控制台与 exe 都会跑）、
命令行。判定语义完全共用，不存在「界面上通过、CLI 上失败」的分叉。

### 图形界面：桌面窗口版

不想记命令时，用桌面窗口完成同样的评估（与 CLI 共用同一引擎与判定语义）。
窗口只访问本机 `127.0.0.1` 服务，关闭窗口即退出：

```bash
pip install -e ".[desktop]"       # 桌面窗口依赖（pywebview）
metatest ui --desktop             # 原生窗口打开控制台
metatest ui --project examples/python_demo   # 浏览器模式（原行为）
python scripts/build_exe.py       # 打包成 dist/MetaTest.exe，双击直接弹窗口
```

界面含六个页面：**概览**（得分环 / 状态分布 / 文件得分 / 报告下载）、**变异评估**
（选项 + 实时日志 + 变异体明细筛选）、**黑盒/白盒验证**（`metatest verify` 的界面入口：
用例级通过率 / 覆盖率 / 变异 / 门禁）、**质量分析**（flaky / 弱断言 / 重复 / 三轴评分）、
**元测试自检**（17 个基准逐项结论）、**项目设置**（init / 信任登记 / 配置在线编辑）。
中英双语、明暗主题、纯离线静态资源。详见 [docs/web-console.md](docs/web-console.md)。

![MetaTest 控制台](docs/screenshots/overview.png)

### 启动自检：功能测试 + 自动化 + 接口测试

`metatest precheck` 把仓库自带的用例按关注点分成三组跑完，并给出统一结论
（三组合计 354 条；全量 `pytest tests` 是 355 条，个别用例不属于任何分组）：

| 分组 | 覆盖 | 用例数 |
|------|------|-------|
| `functional` 功能测试 | 配置解析、变异算子、判定/评分、报告、命令/Java/C 适配器、插件（含安全边界）、init 语言探测、JS/TS 仓库识别、run/quality/flaky 位置目录与并发锁、编译失败缓存、报告 quality 重建、JUnit 目录解析、黑盒/白盒验证、环境诊断、仓库卫生与徽章门禁、自检自身 | 282 |
| `automation` 自动化测试 | 调度引擎、缓存/增量、质量分析、元测试自检、测试映射、策略链、flaky 隔离 | 45 |
| `api` 接口测试 | HTTP API 契约、安全边界、任务链路、SSE、解释器绑定 | 27 |

> 上表与首屏徽章里的数字都不是手写的：CI 每次跑完把用例数、通过/跳过、覆盖率写进
> `badges` 分支的 JSON，徽章从 JSON 读（脚本 `scripts/make_badges.py`）。所以加了用例
> 不用回来改文档，徽章自己会变；要权威值看 `metatest precheck --json` 的 `totals`。

```bash
metatest precheck                        # 三组全跑，失败时打印对应分组输出尾部
metatest precheck --groups api           # 只跑接口测试
metatest precheck --json                 # 机器可读报告（CI 用）
python scripts/startup_check.py          # 独立脚本（可双击 startup_check.bat）
```

* **控制台启动时自动跑**：`metatest ui` / `MetaTest.exe` 默认在后台执行一遍，
  不阻塞界面；顶部横幅显示通过/失败/运行中，可展开看每组明细。
  `--no-precheck` 关闭，`--precheck blocking` 改为先跑完再开界面，
  `--precheck-groups functional,api` 只跑部分分组；`METATEST_PRECHECK=0` 同样可关闭。
* **报告**：`~/.metatest/precheck_last.json`（最近一次）、`precheck_history.jsonl`（历史）、
  `precheck.log`（本次日志）。
* **退出码**：0 通过；3 有用例失败；2 环境不可用（找不到 pytest / 未收集到用例）。
* **纯 exe 环境**：找不到 pytest 套件或含 pytest 的解释器时，降级为「17 个内置基准
  + 对自身 HTTP 接口探活」，仍覆盖功能与接口两条线，报告里 `mode` 为 `builtin`。
* **耗时**：全量三组本机实测 195–257s（自动化组的引擎/编译基准占大头），慢机器按 4–5 分钟估；
  想更快可用 `--precheck-groups functional,api`（约 1 分钟）。

挂到 Windows 登录启动（可选）：用「任务计划程序」新建登录触发任务，程序填 Python
解释器，参数填 `scripts\startup_check.py --quiet`；等价的 `schtasks` 命令见
[docs/cli.md](docs/cli.md#metatest-precheck)。

### CLI 退出码（PRD FR-09）

| 退出码 | 含义 |
|-------|------|
| 0 | 成功且达到质量门禁阈值 |
| 1 | 质量门禁失败（变异得分低于阈值 / flaky / 弱断言超限） |
| 2 | 平台/配置错误（配置无效、环境缺失、基线测试失败、不可信配置） |
| 3 | 元测试自检失败（平台自身不可信，CI 必须失败） |

### 常用命令

```bash
metatest init [dir]                      # 生成 metatest.yaml（探测语言 + 推断布局 + 登记信任）
metatest run [--incremental --diff-ref main]   # 全量 / 增量变异评估
metatest run --test-selection            # 测试关联筛选：只跑覆盖变异行的测试（仅 Python/pytest）
metatest verify                          # 黑盒/白盒验证：用例级 pass/fail + 覆盖率 + 变异（--mode/--runs/--cases/--target）
metatest verify --baseline auto          # 基线对比：新增失败 / 得分变化；--fail-on-regression 回归门禁
metatest doctor [--probe-run]            # 运行时环境诊断：解释器 / pytest-cov / JUnit / 覆盖率链路 / 缓存
metatest selftest [--list]               # 元测试自检
metatest flaky --runs 3 --isolate        # flaky 检测 + 隔离分类（孤立 flaky vs 顺序依赖）
metatest quality [--strict]              # 弱断言 / 重复测试 / flaky 分析
metatest report --results results.json --format html --out report.html
metatest ci github                       # 输出官方 GitHub Actions 模板
metatest ci gitlab                       # 输出官方 GitLab CI 模板
metatest ui [--desktop --project DIR]    # 启动本地控制台（桌面窗口 / 浏览器）
metatest precheck [--groups ...]         # 启动自检：功能 + 自动化 + 接口测试
metatest plugins template                # 导出插件模板（新增变异算子/适配器）
metatest allow / deny                    # 登记或撤销对某配置的信任（用户级存储）
```

完整说明见 [docs/cli.md](docs/cli.md)。

### 示例项目（`examples/`）

每个示例都能直接 `metatest allow && metatest run` 跑通，也是适配器协议的活文档：

| 目录 | 接入方式 | 要点 |
|------|---------|------|
| `python_demo` | python 适配器 | AST 变异 + pytest，分层折扣/阶梯运费业务语义 |
| `c_demo` | c 适配器（CMake） | `metatest-cmake.yaml`，CMake + CTest 链路 |
| `c_geom` / `c_string_utils` | c 适配器（gcc 直编） | 单命令构建 + `exit_code` 结果格式，最小可复现工程 |
| `command_demo` | command 适配器 | 任意语言命令级接入：构建/测试命令 + 结果格式即可 |
| `java_demo` | java 适配器 | Maven 多模块 Surefire 聚合；`frontend/` 是 vitest + 规则化变异，与 Java 同源规则 |

## 参与开发：提交前与发布前检查

仓库自带 `.githooks/pre-commit`，提交前扫**暂存区**（本机绝对路径 / 密钥格式 /
内部代号 / 误跟踪产物），零第三方依赖：

```bash
python scripts/install_hooks.py      # 每台机器跑一次；--uninstall 撤销
```

明确误报时用 `git commit --no-verify` 跳过；CI 侧同样的扫描见 [docs/ci.md](docs/ci.md)。
扫描器用 `git ls-files` 判断「会公开什么」，**git 不可用时直接报退出码 2（未能判定），
不会静默退化为遍历磁盘**——否则 `.vscode/`、`*.egg-info/` 会被误判成误跟踪产物。
内部代号名单走环境变量 `METATEST_SENSITIVE_NAMES` 或仓库根 `.sensitive-names`（不入库）。

本仓库自身的门禁（五条线，缺一条就可能把发布级缺陷漏给用户）：

| 线 | 命令 | 现状 |
|----|------|------|
| 单元/接口 | `python -m pytest tests -q` | 355 条（本地 354 通过 + 1 跳过），ubuntu/windows/macos × py3.10–3.13 |
| 安装冒烟 | `python scripts/smoke_install.py` | 临时 venv 里 `pip install .` → console script → `selftest` → 示例 `run` |
| 敏感信息 | `python scripts/scan_sensitive.py` | 已跟踪文件的全量扫描，提交前另跑（见上），退出码 2 = 未能判定 |
| 自身变异 | `metatest run --incremental --allow-commands` | 元测试门禁：用变异检验本仓库测试的有效性 |
| 行覆盖率 | `pytest --cov=metatest --cov-fail-under=73` | 地板 73%（当前基线约 75%） |

## 核心概念

### 变异测试

对源码生成微小变异（如 `>` → `>=`、删除语句、返回值替换），对每个变异体运行测试套件：

| 状态 | 含义 |
|------|------|
| killed | 测试失败 —— 测试发现了变异（好） |
| survived | 测试通过 —— **漏测**（报告会给出代码位置与上下文） |
| timeout | 执行超时（单独统计） |
| equivalent | 等价变异（人工标记/启发式提示，不计入得分） |
| error | 构建/执行错误（不计入得分但需报告） |

`Mutation Score = killed / (killed + survived + timeout)`，等价变异体从分母排除。

### 元测试自检（差异点）

`metatest selftest` 运行内置的 17 个已知答案基准项目，验证平台不会把失败误报为通过、把跳过误判为成功：

| 类型 | 已知答案 |
|------|---------|
| py_must_fail / c_must_fail / command_must_fail | 测试必失败 → 平台必须判 fail |
| py_must_pass / c_must_pass / command_must_pass | 测试必通过 → 平台必须判 pass |
| py_skip / py_all_skipped | 跳过 ≠ 通过 → 必须判 pass_with_skips / all_skipped |
| py_timeout | 必超时 → 平台必须判 timeout 并终止进程 |
| py_weak_assert | 弱断言必须被质量分析标记 |
| py_flaky | 交替失败必须被 flaky 检测识别 |
| py_mutant_kill / c_mutant_kill / py_mutant_survive | 指定变异必须被杀死 / 存活 |
| py_equivalent_manual | 人工标记的等价变异 → equivalent（不计入得分分母） |
| py_equivalent_suspect | dunder 内返回值变异 → 必须带“疑似等价”启发式标记 |
| c_lexical_guard | 宏/字符串/注释区域零变异体、零 error（词法误伤防护） |

自检失败 → 退出码 3 → CI 应当失败（平台自身不可信时的一切结论都不可信）。

### 适配器协议（多语言接入）

统一接口：`detect() / prepare() / generate_mutants() / run_tests() / parse_result() / cleanup()`

- **python**：AST 变异 + pytest/unittest（JUnit XML 统一结果输入）
- **c**：tree-sitter 变异引擎（无依赖时词法级回退），支持 gcc / Make / CMake+CTest
- **java**：Maven/Gradle 生产基线 —— 多模块 Surefire/Gradle JUnit XML 递归聚合、按测试筛选（`-Dtest`/`--tests`，未命中自动回退全量）、编译失败与测试失败分流（编译不过记 ERROR 不计分）、旧报告执行前清空；变异为内置 4 类规则（关系/算术/布尔/条件常量），泛型参数自动遮蔽。示例见 `examples/java_demo`
- **command**：任意项目命令级接入 —— 提供 build/test 命令与结果格式即可获得 flaky 检测、结果校验与报告；配置 `mutation.rule_files` 后还能做**规则化变异**（universalmutator 思路，任意语言）。JS/vitest 示例见 `examples/java_demo/frontend`
- **策略注册表**：按语言自动选择变异策略（C: llvm_ir 插件插槽 → tree_sitter → fallback；Java: java_rule），CLI `--strategy` 可显式指定，报告含选择链与分引擎得分（`engine_scores`）
- **第三方**：通过插件模板新增变异算子或适配器（见 [docs/adapters.md](docs/adapters.md)）

### 测试有效性统一口径

"测试有多有效"在本仓库统一用**变异得分**回答；E2E 只作回归防线与基线门槛，
**不参与**得分。两个演示项目共用同一套业务语义（分层折扣 + 阶梯运费），
算子口径对齐，分数可直接对比：

| 层 | demo | 测试形态 | 变异引擎 |
|----|------|---------|---------|
| Java 后端 | `examples/java_demo` | JUnit（`mvn test`） | 内置 java 规则（controller/service 两层） |
| JS 前端 | `examples/java_demo/frontend` | vitest（JUnit XML 输出） | command 适配器 + `rules/js-rules.yaml`（与 Java 规则同源） |

聚合与门槛：

```bash
python scripts/unified_report.py                    # 缺省聚合两个演示项目
python scripts/unified_report.py <项目目录> --json out.json
python scripts/unified_report.py --fail-under 80    # CI 门槛：低于 80% 退出码 1
```

口径规则：

1. 变异得分 = killed / (killed + survived + timeout)；等价变异与 error 不进分母
2. 断言用**字面量**，不要引用被测常量——否则常量被变异（如免运费门槛 200→201）时
   输入与期望一起漂移，变异体存活（frontend 实测踩过的坑）
3. 缓存键含测试集指纹（cache v2）：只改测试不改源码也会全量重跑，不会复用旧判定
4. 跨技术栈对比的前提是算子对齐：前端规则文件的符号交换与内置 Java 规则同源

### 测试质量分析（FR-07）

- **flaky 检测**：同一测试重复运行 N 次，统计不稳定率
- **弱断言**：只执行不断言 / 断言恒真 / 自比较断言 / 无条件跳过
- **重复测试**：归一化 AST 相同的用例
- **高覆盖率低变异得分**：覆盖率只说明"执行了"，变异得分才说明"验证了"
- **C 质量分析**（tree-sitter 弱断言检测）与**三轴质量评分**（adequacy / redundancy /
  maintainability，sixth_sense 式框架）进入报告
- 所有发现以"可操作建议"形式输出到报告

## 架构

```
metatest/
├── precheck.py     # 启动自检：功能/自动化/接口三组调度 + 报告
├── cli/            # CLI 入口（run/verify/doctor/init/allow/deny/python/selftest/flaky/
│                   #   quality/report/plugins/ci/precheck/ui）
├── core/           # 调度引擎、沙箱、缓存、增量筛选、质量分析
├── adapters/       # python / c / java / command 适配器 + 插件注册
├── mutators/       # python AST、c tree-sitter、java 规则变异器
├── metatests/      # 已知答案基准项目库（17 个，见 docs/selftest.md）
├── plugins/        # 插件加载与模板（四类扩展点：算子/适配器/变异策略/报告格式，版本兼容声明）
├── report/         # HTML / JSON / JUnit XML 报告
└── web/            # 本地 Web 控制台：HTTP API + SSE 日志 + 前端静态资源
```

> 软件化交付：`metatest ui --desktop` 以原生窗口启动控制台，`python scripts/build_exe.py`
> 产出 `dist/MetaTest.exe`（PyInstaller 单文件，约 29 MB，无控制台黑框，双击即用）。
> 窗口组件不可用时自动退回浏览器模式；控制台复用 CLI 的全部判定逻辑，不引入第二套语义。

仓库其它部分：

```
scripts/            # 门禁与交付脚本：scan_sensitive / install_hooks / smoke_install /
                    #   startup_check / unified_report / build_exe / make_icon / make_og_image
examples/           # 6 个可跑示例：python / c（CMake、gcc）/ command / java（含 vitest 前端）
metatest-landing/   # 官网落地页（首页 / 控制台截图 / 文档 / 示例报告，纯静态、含 og-image）
tests/              # 355 条用例：平台 API、适配器、插件安全、仓库卫生、Web 接口
docs/               # 用户文档 + 截图
```

性能设计（PRD 2.2）：增量模式（只评估改动相关变异，文件级 + 函数级）· 并行执行 ·
每变异体独立沙箱目录 · 超时终止 · 结果缓存（未变更代码直接复用，二次运行秒级完成）。

## 兼容性

Windows 10/11、Linux、macOS 均可运行（Python 3.10+，CI 覆盖 3.10/3.11/3.12/3.13 ×
ubuntu/windows/macos）。Windows 上已实测 CLI 全链路、自检 17/17、启动自检三组与打包版 exe。

C 变异两个后端：装了 `tree-sitter` 走语法级，没装则自动退回词法级（宏/字符串/注释区域
零变异体）；显式指定 `--strategy tree_sitter` 又缺依赖时报「请装 `metatest[c]`」而不是裸
ImportError。

Python 项目里 `test_cmd` 写成 `python -m pytest` 时，MetaTest 会把裸 `python`
解析成「能 import pytest 的解释器」（多 Python 环境下 PATH 上的 `python` 常常不是装了
测试依赖的那个，这是"基线测试 0 个用例"的头号原因）；写了绝对路径则原样使用。
需要固定某个解释器时：`metatest python --set <路径>`（用户级绑定，或界面「项目设置 → Python 解释器」）。

## 安全（重要）

MetaTest 会执行 metatest.yaml 中配置的命令。信任判定原则：**仓库内容无法自我授权**
（攻击者可以随仓库提交带 `trust: true` 的配置，因此该字段已不再授予执行权）：

- 信任存储在**用户级** `~/.metatest/trusted.json`（键 = 配置绝对路径，值 = 配置内容指纹），
  由 `metatest init` 自动登记、`metatest allow` 显式登记、`metatest deny` 撤销；
- 配置文件被改动（哪怕一行注释）后信任自动失效，需重新确认；
- 其它情况默认 **拒绝执行命令**（退出码 2），可用 `--allow-commands` 或
  `METATEST_ALLOW_COMMANDS=1`（CI）一次性放行；
- **插件目录同样受信任约束**：`metatest.yaml` 里的 `plugins.dirs` 会执行任意代码，
  因此只在配置可信（`commands_allowed`）时加载，否则跳过并告警；符号链接目录不加载，
  插件里 `sys.exit()` 之类的自杀式写法不会把宿主进程带走；
- 所有测试命令在独立沙箱目录中执行，不污染工作区，超时后强制终止进程树。

## 全部文档

上半部分的表格是「按角色入口」，这里是完整索引：

- [快速上手](docs/getting-started.md)（精简版：概念、上手、结果解读、FAQ）
- [验收记录](docs/acceptance.md)（对照 PRD 第 11 节逐项验证）
- [配置说明](docs/configuration.md)
- [CLI 说明](docs/cli.md)
- [黑盒/白盒验证（metatest verify）](docs/verification.md)
- [适配器协议与插件](docs/adapters.md)
- [元测试自检](docs/selftest.md)
- [CI 集成与发布门禁](docs/ci.md)
- [限制与边界](docs/limitations.md)
- [本地 Web 控制台（软件化交付）](docs/web-console.md)
- [AI 读取闭环（GitHub MCP + 本地 AST 索引）](docs/mcp-ai-loop.md)
- [真实缺陷基准库（BugsInPy / MetaFL）](docs/bugbench.md)
- [生态借鉴图谱（universalmutator / Mull / flakeguard / sixth_sense）](docs/ecosystem.md)

## 路线图

- ✅ M0-M3（本仓库）：Python CLI + Python/C 变异 + 调度/沙箱/缓存 + 报告 + CI 退出码 + 元测试自检 + flaky/弱断言/重复检测 + 插件模板
- ✅ 软件化：本地 Web 控制台（中英双语 / 明暗主题 / SSE 实时日志）+ 单文件 exe 打包
- ✅ Java 生产基线：Maven/Gradle 构建、多模块 JUnit XML 聚合、测试筛选与回退、编译失败分流、离线/批处理参数（`examples/java_demo`）
- ✅ 工程化门禁：pre-commit 暂存区敏感扫描 + 安装冒烟 + 三平台 × py3.10–3.13 矩阵 + 覆盖率地板
- ⏳ M4：Java/JS/Go 深度语法级变异适配器（Java 待接 tree-sitter-java 与 JaCoCo 测试筛选）、Web 报告服务、LLM 辅助等价变异判定、SaaS 托管（见 PRD 4.3）
