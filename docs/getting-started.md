# MetaTest 快速上手

> 面向使用者的精简版说明：概念、上手、结果解读与常见问题。完整文档见 `README.md` 与 `docs/` 目录。

## 一、MetaTest 是什么

MetaTest 是一个**测试有效性评估平台**，核心回答一个普通测试工具回答不了的问题：

> **测试都通过了，但它们真的能抓出 bug 吗？**

覆盖率只说明「代码被执行过」，不说明「结果被验证过」。一个 100% 覆盖率、零断言的测试套件，覆盖率很漂亮，但任何 bug 都抓不住。MetaTest 用**变异测试**把「测试有效性」变成一个可量化的分数。

**三大能力：**

| 能力 | 回答的问题 |
|------|-----------|
| 变异测试 | 现有测试套件是否有效？（变异得分） |
| 质量分析 | 测试套件是否在退化？（flaky / 弱断言 / 重复测试） |
| 元测试自检 | 测试工具本身可信吗？（17 个已知答案基准，`metatest selftest`） |

## 二、核心概念：变异测试怎么工作

1. MetaTest 向源码注入微小变异（如 `>` 改成 `>=`、返回值替换、边界值偏移），每个变异体都是一个人为引入的 bug；
2. 对每个变异体跑一遍测试套件：
   - **killed**（测试失败）→ 测试发现了这个 bug ✅
   - **survived**（测试通过）→ **漏测**，测试没验证这段逻辑 ⚠️
3. **变异得分 = killed / (killed + survived + timeout)**，等价变异不计入分母。

**得分低不代表代码有 bug，代表测试抓不住潜在 bug。** 存活变异就是你的测试盲区清单。

## 三、快速上手（5 分钟）

```bash
# 1. 安装（本仓库开发安装）
pip install -e .

# 2. 先自检：确认平台自身可信
metatest selftest                     # 17/17 通过才算可信

# 3. 在你的项目里初始化
cd your-project
metatest init                         # 生成 metatest.yaml + 登记信任

# 4. 跑变异评估
metatest run                          # 结果在 .metatest/report/report.html

# 5. 看不懂环境问题时
metatest doctor                       # 诊断解释器 / pytest-cov / JUnit 产出链路
```

不想记命令可以用图形界面：

```bash
metatest ui --desktop                 # 原生窗口（需 pip install -e ".[desktop]"）
metatest ui                           # 或浏览器模式
```

## 四、常用命令速查

| 命令 | 用途 |
|------|------|
| `metatest init [dir]` | 生成配置（探测语言、推断布局、登记信任） |
| `metatest run` | 全量变异评估 + 报告 |
| `metatest run --incremental --diff-ref main` | 只评估改动相关的变异（快很多） |
| `metatest run --no-cache` | 禁用缓存强制全跑（排查用） |
| `metatest verify --mode black/white/both` | 黑盒（用例级 pass/fail）/ 白盒（覆盖率+变异）验证 |
| `metatest verify --baseline auto --fail-on-regression` | 与上次对比：只卡新增失败与得分下降 |
| `metatest doctor [--probe-run] [--strict]` | 环境诊断（CI 前置检查用 `--strict`） |
| `metatest flaky --runs 3` | flaky 测试检测与隔离分类 |
| `metatest quality` | 弱断言 / 重复测试 / 高覆盖低变异分析 |
| `metatest selftest` | 平台自检（17 个已知答案基准） |
| `metatest precheck` | 启动自检：功能 + 自动化 + 接口三组 |
| `metatest ci github` / `ci gitlab` | 输出官方 CI 配置模板 |

## 五、结果怎么读

### 1. 变异体状态

| 状态 | 含义 | 要处理吗 |
|------|------|---------|
| killed | 测试发现了变异 | ✅ 无需处理 |
| survived | **漏测**——报告给出代码位置与上下文 | ⚠️ 补测试 |
| timeout | 执行超时 | 单独统计 |
| equivalent | 等价变异（行为不变，杀不死是正常的） | 不计入得分，可人工标记到 `.metatest/equivalents.yaml` |
| error | 构建/执行错误 | 需报告，检查环境 |

### 2. 存活变异的处理流程

1. 看报告里存活变异的位置和上下文；
2. 判断是不是「等价变异」（变异后行为确实不变，如 dunder 方法内的返回值变异，平台会带启发式提示）；
3. 不是等价 → 写/补一个能杀死它的测试（**断言要用字面量，不要引用被测常量**——否则常量被变异时输入和期望一起漂移，变异体必然存活，这是实际踩过的坑）；
4. 是等价 → 写入 `equivalents.yaml` 标记，不再污染得分。

### 3. 质量分析发现的含义

- **flaky**：同一测试多次运行结果不稳定 → 优先修，会毁掉 CI 信任
- **弱断言**：只执行不断言 / 断言恒真 / 自比较 → 测试在「假装验证」
- **重复测试**：AST 归一化后相同的用例 → 冗余
- **高覆盖低变异**：覆盖率好看但变异得分低 → 测试在「执行」不在「验证」

## 六、CI 门禁（推荐配置）

```bash
# 前置：环境诊断，有 FAIL 就挡住（WARN 不挡；FAIL → 退出码 2，见下方退出码表）
metatest doctor --strict

# 回归门禁：与上次 verify 结果对比，只卡「新增失败」和「变异得分下降超阈值」
metatest verify --mode both --baseline auto --fail-on-regression

# 变异得分绝对门槛
metatest run                            # 退出码 1 = 门禁失败
```

**退出码约定（脚本/CI 判断依据）：**

| 退出码 | 含义 |
|-------|------|
| 0 | 通过（达到门禁阈值） |
| 1 | 质量门禁失败（得分不达标 / verify 回归 / flaky / 弱断言超限） |
| 2 | 平台或配置错误（配置无效、环境缺失、不可信配置；**`doctor --strict` 的环境 FAIL 也归 2**——环境问题不是质量结论，区分「质量没过」和「根本没跑起来」） |
| 3 | 元测试自检失败（平台自身不可信 → 一切结论不可信，CI 必须失败） |

## 七、重要注意事项（FAQ）

**Q1：基线测试显示「0 个用例」？**
九成是解释器不对。平台已内置解析：`test_cmd` 里的裸 `python` 会被替换成「优先用户绑定（`metatest python --set`）、其次能 import pytest 的解释器」；找不到可用解释器时 pytest 项目会直接报错（退出码 2），不会静默用错的。仍建议在 `metatest.yaml` 里写解释器绝对路径（最确定），出问题时用 `metatest doctor` 诊断。

**Q2：第一次跑为什么这么慢？**
变异评估要为每个变异体跑一遍测试。第二次起结果缓存生效（按源码哈希 + 变异位置 + 测试集指纹），未变更部分秒级复用。日常开发用 `--incremental` 只评估改动相关的变异。**只改了测试代码也会自动全量重跑**（缓存键含测试集指纹），不会复用过期结论。

**Q3：为什么提示「拒绝执行命令」（退出码 2）？**
这是安全设计：**仓库内容无法自我授权**。信任存在用户级 `~/.metatest/trusted.json`，`metatest init` / `metatest allow` 登记，配置文件改动一行后自动失效需重新确认。CI 用 `METATEST_ALLOW_COMMANDS=1` 显式放行。

**Q4：verify 白盒覆盖率显示 N/A？**
没装 pytest-cov 或覆盖率产物链路不通。`metatest doctor` 会给出具体修复命令（用项目配置的解释器安装，避免装错环境）。N/A 时覆盖率门禁默认跳过并告警；要强制卡覆盖率加 `require_coverage: true`。

**Q5：跑一半被中断要重来吗？**
不用。每 10 个变异体判定就增量落盘一次，最多丢最近 10 个；重新 `run` 会从缓存续跑。进度和剩余时间看 `.metatest/cache/progress.json`（含 `eta_sec`）。注意：**`eta_sec` 在缓存全命中或完成样本不足 2 个时为 `null`，属正常现象不是故障**——没有待执行任务或数据太少时本来就没有估算值。

## 八、给团队的实践建议

1. **断言用字面量**——引用被测常量的断言在变异测试下形同虚设；
2. **变异得分是唯一有效性口径**——覆盖率只当参考，别拿它当质量指标；
3. **新代码进主干前跑 `verify --baseline auto`**——只看新增失败，不会被历史包袱误伤；
4. **存活变异按流程处理**，不要无脑标记等价——等价标记是「放弃治疗」的最后手段；
5. **flaky 测试当天处理**——一次 flaky 重跑通过就掉以轻心，是测试资产退化的开始。

---

完整文档：`README.md`（总览）· `docs/cli.md`（命令全解）· `docs/verification.md`（黑盒/白盒验证语义）· `docs/configuration.md`（配置说明）· `docs/adapters.md`（多语言接入/插件）
