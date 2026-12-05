# SemDiff

**检查 Python 规则函数重构前后是否等价，生成经过真实执行复核的差异输入。**

适用于优惠门槛、日期计算、分段计费、配置约束等整数与布尔规则。工具采用路径敏感符号执行、过程间函数摘要和 Z3 SMT 求解，支持经过归纳验证的循环摘要、有界展开、不可行路径剪枝与状态合并。

## 快速开始

需要 Python 3.9 或更新版本。依赖固定为实验使用的版本。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python semdiff.py examples/old.py examples/new.py \
  --function eligible \
  --assume 'subtotal >= 0 and 0 <= discount <= subtotal'
```

工具找到 `subtotal=10000, discount=2000`。旧版返回 `True`，新版返回 `False`，对应原文件的第 2 行与第 4 行。输出包含 `replay.verified=true`，表示两个隔离子进程的 CPython 执行结果与符号预测一致。发现差异时退出码为 **1**，这是预期结果。

## 复现与完整验证

```sh
.venv/bin/python scripts/verify.py
```

这条命令执行语法检查、全部单元测试、独立穷举交叉验证、26 个评估案例、17 次优化消融，以及 CLI 到独立反例测试文件的端到端验证。结果写入 `results/`。

- [项目报告](REPORT.md) 说明语义、算法、正确性依据与实验局限。
- [实际实验表](results/RESULTS.md) 展示逐案例结果和消融数据。
- [完整性核对表](VALIDATION.md) 对应每项交付与验证证据。
- [验证摘要](results/verification.json) 与 [测试日志](results/tests.txt) 保存本地实际运行记录。

GitHub Actions 配置在 Python 3.9 和 3.12 的 Ubuntu 环境执行同一验证命令。仓库中的运行记录来自本地环境，远程 CI 结果需以 Actions 实际执行为准。

## 更多用法

比较有辅助函数的真实来源案例。

```sh
.venv/bin/python semdiff.py \
  benchmarks/cases/leapdays_refactor/old.py \
  benchmarks/cases/leapdays_refactor/new.py \
  --function leapdays --assume '1 <= y1 <= y2 <= 9999'
```

验证循环重构，并明确给出输入域与展开上限。

```sh
.venv/bin/python semdiff.py \
  benchmarks/cases/loop_refactor/old.py \
  benchmarks/cases/loop_refactor/new.py \
  --function f --assume '0 <= n <= 12' --loop-bound 12
```

导出独立的反例复现测试。目标路径必须尚不存在。

```sh
.venv/bin/python semdiff.py examples/old.py examples/new.py \
  --function eligible --export-test /tmp/semdiff_counterexample.py
python3 /tmp/semdiff_counterexample.py
```

生成文件使用标准库 `unittest`，包含两版函数、固定输入和两边期望结果，断言差异仍能复现。该测试保留当前两版行为的证据。将修复后的版本纳入回归测试时，应将业务期望写入断言。

API 入口保留为 `from semdiff import compare`，也可使用 `from analyzer import compare`。

```python
from analyzer import compare

result = compare('before.py', 'after.py', 'price',
                 assume='0 <= quantity <= 100', loop_bound=16)
print(result['status'])
```

## 结果含义

| `status` | 含义 | CLI 退出码 |
|---|---|---:|
| `equivalent` | 在输入约束内，所有输入均由完整执行路径覆盖，观察结果相同 | 0 |
| `different` | 找到完成路径上的差异输入，并通过 CPython 复核 | 1 |
| `empty_domain` | 输入约束不可满足 | 2 |
| `incomplete` | 循环仍可能继续，或状态、路径对预算耗尽 | 2 |
| `unknown` | SMT 返回未知或超时，无法给出结论 | 2 |
| `unsupported` | 输入文件、约束或可达语义超出支持范围，或导出文件失败 | 2 |
| `validation_failed` | 反例实际执行超时、失败或与预测不符 | 2 |

比较的观察结果包含返回值及其类型，或异常类名。例如 `True` 与 `1` 被视为不同，异常消息与 traceback 不参与等价判断。裸 `return` 和函数末尾隐式返回均按 `None` 建模。

## 支持的语言范围

| 类别 | 支持内容 |
|---|---|
| 参数 | 两版相同的参数名、顺序和 `int` / `bool` 注解，无默认值 |
| 表达式 | 整数、布尔常量，局部变量，`+`、`-`、常量乘法、正整数常量 `//` 与 `%` |
| 条件 | 比较、链式比较、布尔 `and/or/not`、同类型分支的条件表达式 |
| 控制流 | 赋值、类型注解赋值、增量赋值、`if`、`while`、`for range`、`break/continue`、提前返回 |
| 过程间 | 同文件的直接位置参数调用，无递归；辅助函数完整返回路径须为同一种 int/bool 类型 |
| 内建函数 | `abs(x)`、双参数 `min(x,y)` 和 `max(x,y)` |
| 异常 | `assert` 与显式抛出 `ValueError/TypeError/RuntimeError/AssertionError`，消息限字符串字面量 |

整数使用 Python 无界整数语义。`and/or` 操作数和条件必须是布尔表达式。整数和布尔值之间的隐式转换超出支持范围。辅助函数不能抛异常或返回 `None`。循环 `else`、容器、属性访问、浮点、递归、动态调用、全局变量和异常捕获超出范围。

只解析选定函数及其可达辅助函数。模块顶层代码、导入和其他定义不参与语义。反例复核只装载经过检查的函数定义，去除注解后在独立进程执行。`replay` 中的 trace 行号对应规范化后的复核源码；`old.line/new.line` 对应原始源码。进程隔离用于独立执行与超时控制。

## 参数与分析边界

`--timeout` 默认 5000 毫秒，作用于每次 SMT 查询。`--loop-bound` 默认 16，作用于摘要未接受时的每次循环展开次数。`--max-states` 默认 20000，限制每版累计处理状态。`--max-pairs` 默认 100000，限制最终比较的路径对数量。这些参数共同控制开销，单次 SMT 超时与全任务墙钟时间不同。

`--no-accelerate` 关闭循环摘要。`--no-prune`、`--no-merge`、`--no-summaries` 分别关闭 SMT 剪枝、状态合并和辅助函数摘要缓存，用于复现实验。无论优化开关如何，常量为假的路径仍会被直接删除。

展开上限本身不会成为等价证明的前提。只有工具进一步证明所有输入都已退出循环，才返回 `equivalent`。在仍有未覆盖输入时，已经完成的其他输入也可能提供一个可验证的 `different` 结论。辅助函数的未覆盖区域会保守地从差异搜索区域中排除。

## 案例来源

评估包含 CPython **v3.13.0** 的 4 个整数函数，形成 4 对人工重构和 4 对人工变异，以及 18 对自建案例。人工变异用于检测能力实验。原始文件、许可证、SHA-256 和逐函数适配说明均保存在 [benchmarks](benchmarks/README.md)。

## 无界循环的归纳摘要

下面的示例对所有非负整数 n 验证求和循环的 while/for 重构，展开次数设为 0。

```sh
.venv/bin/python semdiff.py examples/loop_before.py examples/loop_after.py \
  --function sum_indices --assume 'n >= 0' --loop-bound 0
```

`stats.loop_proofs` 包含候选不变式、迭代次数、五项证明义务和可独立重查的 SMT-LIB 查询。增加 `--no-accelerate` 后，同一命令返回 `incomplete`。

自动摘要支持固定非零步长、不变边界的单调整数计数器，以及无调用的直线循环体中形如 `value += a*counter+b` 的更新。a 必须为整数常量，b 可依赖循环不变的整数。该方法覆盖常量累加、等差数列求和及正负步长的 range。每个循环的 range 起止值保持进入时的快照，循环体覆盖迭代变量的行为也被保留。

摘要分别检查初始化、归纳保持、退出前条件、退出条件和终止性，全部由 SMT 证明后才使用。循环头含函数调用时使用有界展开。任一证明失败或未知时回退到有界展开。包含分支、break/continue、嵌套循环或指数递推的循环仍使用回退路径。详细公式与正确性依据见报告第 3.5 节。

## 外部真实数据核查

[外部数据报告](results/REAL_DATA.md) 包含 HumanEval 全量审计、官方参考测试、TheAlgorithms 数字函数和 CPython 历史版本比较。7 个真实来源函数的 47 对比较，经过 1,171,681 组完整有限域输入核对，全部与独立 Python 结果一致；另有 39,999 次独立实现对照。

HumanEval 原样 164 题只有 1 题能直接完整分析，另外 163 题被当前子集拒绝。官方参考测试全部通过，记录 1,534 次 candidate 调用。这项测试验证官方参考解，分析器正确性核查则使用有明确输入域的变体与独立穷举。

来源、许可证与适配说明见 [外部数据目录](benchmarks/real/README.md)。这些实验已纳入一键验证，完整逐题状态和逐案例结果见 `results/real_data.json`。
