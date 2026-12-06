# CI 集成

MetaTest 的退出码即为 CI 判定依据：
`0` 达标 · `1` 质量门禁失败 · `2` 平台/配置错误 · `3` 自检失败。

生成模板：`metatest ci github` / `metatest ci gitlab`。

## GitHub Actions

`.github/workflows/metatest.yml`（由 `metatest ci github --out` 生成）：

```yaml
name: metatest
on:
  pull_request:
  push:
    branches: [main]

jobs:
  selftest:
    # 元测试自检：平台自身不可信则整个 CI 失败（退出码 3）
    name: MetaTest selftest
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install metatest
      - run: metatest selftest

  mutation-gate:
    name: Mutation gate (incremental)
    runs-on: ubuntu-latest
    needs: selftest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }        # 增量变异需要完整历史
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install metatest pytest
      - name: Run mutation testing (PR 增量)
        env:
          METATEST_ALLOW_COMMANDS: "1"  # CI 显式允许执行配置中的命令
        run: |
          metatest run --incremental --diff-ref "origin/${{ github.base_ref }}" \
            --allow-commands
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: metatest-report
          path: .metatest/report/
```

要点：

- `needs: selftest` —— 先自检后评估；
- `fetch-depth: 0` —— 增量 diff 需要；
- `METATEST_ALLOW_COMMANDS=1` —— 安全边界：显式允许执行仓库配置中的命令；
- PR 场景用 `--diff-ref origin/<target>`，只评估改动相关变异体（中小项目 < 10 分钟）。

## GitLab CI

`.gitlab-ci.yml`（由 `metatest ci gitlab --out` 生成）：

```yaml
stages: [quality]

metatest-selftest:
  stage: quality
  image: python:3.12
  script:
    - pip install metatest
    - metatest selftest          # 退出码 3 时流水线失败

metatest-gate:
  stage: quality
  image: python:3.12
  variables:
    METATEST_ALLOW_COMMANDS: "1"
  script:
    - pip install metatest pytest
    - git fetch origin $CI_MERGE_REQUEST_TARGET_BRANCH_NAME || true
    - metatest run --incremental --diff-ref "origin/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME" --allow-commands
  artifacts:
    when: always
    paths: [.metatest/report/]
```

## 发布前检查（开源仓库自用）

给使用方的模板只需 `pip install metatest`；但**仓库自身**的 CI 要跑五条线，缺一条就会
把发布级缺陷漏到用户手里（例如「点目录夹具没进 wheel → pip 用户的 `selftest` 失败」
就是这么被冒烟测出来的）：

| 线 | 命令 | 抓什么 |
|----|------|--------|
| 单元/接口 | `python -m pytest tests -q`（ubuntu/windows/macos × py3.10–3.13，装 `.[dev,c]`） | 功能、跨平台路径与并发 |
| 安装冒烟 | `python scripts/smoke_install.py --skip-run` | 打包漏文件、entry point 失效、干净环境 selftest |
| 敏感信息 | `python scripts/scan_sensitive.py` | 本机路径、密钥格式、内部代号、误跟踪产物 |
| 自身变异 | `metatest run --incremental --allow-commands` | 测试有效性回归（元测试门禁） |
| 行覆盖率 | `pytest --cov=metatest --cov-fail-under=73` | 核心模块回归下限（当前基线 75%） |

CI 里测试作业装的是 `.[dev,c]`：`c` 是 C 变异器的 tree-sitter 后端，**必须真跑一遍**，
否则只有词法回退路径被验证。只想跑回退后端的环境用 `.[dev]` 即可——两个后端用例
会用 `importorskip` 跳过，但显式写 `backend="tree_sitter"` 又没装依赖时会报
「请装 `metatest[c]`」而不是裸 ImportError。

覆盖率地板值刻意设得保守（基线 75% → 地板 73%），只用来拦「大幅塌方」；核心模块
现状：`engine` 89%、`sandbox` 85%、`junit` 90%，`mutators/rule_mutator.py` 68% 是
已知短板，补强它比抬总阈值更有价值。

**徽章不手写**：跑覆盖率的那个作业顺带用 `--junitxml` 与 `--cov-report=json` 留数据，
`python scripts/make_badges.py` 生成 `tests.json` / `coverage.json` / `selftest.json` /
`version.json`，强制推送到孤儿分支 `badges`（每次只一个提交，不膨胀历史，也不会触发
main 上的工作流）；README 徽章用 shields 的 `endpoint` 从该分支读。步骤带 `if: always()`：
测试红了也要把红色徽章发出去，否则 README 会一直挂着上一次的绿。缺数据时写 `n/a` + 灰色，
不猜一个看起来正常的数字。

安装冒烟脚本做的事：新建临时 venv → `pip install .` → `metatest --version`（含 console
script）→ `metatest selftest` →（默认）复制 `examples/python_demo` 跑一次 `run` 并检查
报告产出。任何一步失败退出码 1，CI 直接红。

敏感信息扫描只扫 `git ls-files` 的结果（那才是会公开的内容），规则见脚本头注释；
内部代号名单从环境变量 `METATEST_SENSITIVE_NAMES`（逗号分隔）或仓库根
`.sensitive-names`（一行一个、已被 `.gitignore` 忽略）读取，名单本身不入库。
想用行业规则可另跑 `gitleaks detect --config .gitleaks.toml --redact`。

退出码 2 表示**未能判定**（git 起不来、索引不可读），不是通过：扫描器宁可显式报错，
也不静默退化为遍历磁盘工作区——那样 `.vscode/`、`*.egg-info/` 会被当成误跟踪产物，
或者真敏感文件反而被漏掉。看到退出码 2 先修环境（`git --version`），别加 `|| true`。

### 本地 pre-commit 钩子

CI 只能拦住已经推上去的东西；本机路径、密钥这类内容一旦进了历史，就得重写才能清。
仓库自带 `.githooks/pre-commit`，提交前扫**暂存区内容**（读 index 而非工作区，
暂存后又把工作区改回干净内容也骗不过）：

```bash
python scripts/install_hooks.py             # 设 core.hooksPath=.githooks（每台机器跑一次）
python scripts/install_hooks.py --uninstall # 恢复默认
```

钩子零第三方依赖，`--staged` 复用同一个扫描器；机器上没有 Python 时只告警不拦提交，
明确判断为误报时可用 `git commit --no-verify` 跳过。`.gitattributes` 已把
`.githooks/*` 与 `*.sh` 固定为 LF——CRLF 会让 `#!/bin/sh\r` 无法执行。

## 门禁建议

```yaml
quality_gate:
  min_mutation_score: 80.0       # 主分支全量基线；PR 增量模式可单独调高
  max_flaky: 0                   # flaky 零容忍
  max_weak_assertions: 0
```

趋势管理：新代码变异得分不得低于既有基线，防止"测试质量退化"（PRD 1）。
报告产物（`report.html` / `results.json` / `mutation_junit.xml`）建议作为 CI artifact 保存；
`mutation_junit.xml` 可被 GitLab/GitHub 测试报告解析，漏测变异以失败用例形式展示。

## C 项目 CI

C 项目需在 CI 镜像中安装编译工具链（gcc/clang、可选 cmake）与 tree-sitter 依赖：

```yaml
- run: pip install "metatest[c]"
- run: apt-get install -y gcc cmake   # 如使用 ctest
```
