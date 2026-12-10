# SemDiff · Python 函数等价性分析

SemDiff 检查重构前后的两个 Python 函数在给定输入范围内是否行为一致。它比较返回值及其类型，或抛出的异常类别。找到差异时，它给出具体输入，用 CPython 复核两版结果，并可以导出可独立运行的反例测试。若仍有路径未覆盖，它会标记未完成。

**最终版在 PyExZ3 的 49 个案例上全部完成分析。** 其中 48 个在固定预算内完成，剩下 1 个提高循环预算后完成。

## 运行方式

需要 Python 3.9 或更新版本。在仓库根目录安装依赖并运行优惠规则示例：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python semdiff.py examples/old.py examples/new.py \
  --function eligible \
  --assume 'subtotal >= 0 and 0 <= discount <= subtotal'
```

这个示例会找到一个使两版优惠规则返回不同布尔值的输入。输出中的 `replay.verified=true` 表示两版已用 CPython 实际执行，结果与分析器的预测一致。要保存反例，可给上述命令追加 `--export-test counterexample.py`，再运行 `python3 counterexample.py`。导出路径须尚不存在。

| 结果 | 含义 | 退出码 |
|---|---|---:|
| `equivalent` | 在声明的输入域内完成覆盖检查，证明两版观察结果相同 | 0 |
| `different` | 找到且复核了一个合法的差异输入 | 1 |
| `incomplete` | 有路径超出循环、调用或其他分析预算 | 2 |
| `unsupported` / `unknown` | 遇到未建模的语义，或求解器无法给出结论 | 2 |
| `empty_domain` / `validation_failed` | 输入约束无解，或候选反例未能通过复核 | 2 |

参数类型可从注解或用法推断，也可用 `--type NAME=TYPE` 指定。循环和调用上限分别通过 `--loop-bound`、`--call-bound` 设置，默认是 16 和 8。其他选项见 `.venv/bin/python semdiff.py --help`。

## 实现思路

1. **用符号值代替具体输入。** 解析两版函数的 Python AST，为同名参数创建共享的符号输入。每遇到分支，就在路径条件中加入对应的真假约束，用 Z3 丢弃不可达路径。能安全合并的分支用条件表达式表示变量值，减少重复分析。重复的辅助函数调用使用缓存摘要，摘要区分实参形状和剩余调用深度。
2. **处理循环和递归。** 对计数器单调变化、累加量可表示为等差数列的循环，构造候选退出状态，通过 SMT 检查初始化、归纳保持、退出前条件、退出条件和终止性。证明通过后，可以直接计算循环结束时的状态。例如，仓库中的 `sum_indices` 示例对非负 `n` 的 while 和 for 写法，即使设定 `--loop-bound 0` 也能证明等价。其他循环和一般递归使用有界展开，超出预算的路径保留为未覆盖。二进制 GCD 的特定循环和递归形式另外使用经过验证的内核摘要，递归摘要保留可能的 `RecursionError`。
3. **查询差异并核查覆盖。** 对两版已完成的路径，向 Z3 查询是否存在同时满足输入约束、两条路径条件且观察结果不同的输入。若找到候选，重新检查其输入类型和原始约束，再用独立 CPython 进程运行两版。对于任意精度位运算和受限整数转浮点运算，先用保守模型求解，再按具体 Python 语义精化候选。只有差异不可满足且声明域内没有未覆盖路径时，才返回等价。

主要支持整数、布尔、ASCII 字符串、只读整数列表和受限字典。字典参数支持整数键查询，文件案例通过 `--files-json '{"tmp.txt":null}'` 声明初始文件缺失。比较范围为返回类型、返回值和异常类别，标准输出、最终文件内容和通用对象状态都在观察范围之外。

代码入口在 [semdiff.py](semdiff.py)，比较流程在 [analyzer/api.py](analyzer/api.py)，符号执行、归纳摘要和具体重放分别位于 [engine.py](analyzer/engine.py)、[loops.py](analyzer/loops.py) 和 [replay.py](analyzer/replay.py)。

## PyExZ3 评估

评估使用 PyExZ3 固定提交 `7dac957d57bddb5db51a9b2adb130d47b2a71504` 的全部 49 个顶层 `test/*.py` 文件。原始源码、SHA-256 和上游版权说明保存在 [数据目录](benchmarks/real/pyexz3)。每个函数与自身比较，用于检查 SemDiff 能否完整分析该函数的声明域。字典案例声明 `dict[int,int]`，文件案例声明初始文件环境。

| 最终版配置 | 完成 | 未完成 |
|---|---:|---:|
| 固定预算，循环上限 16 | 48 | 1 |
| 对剩余案例提高循环预算后 | **49** | **0** |

需要重试的是 `cseppento3`。它含有 `break` 和 `continue`，超出了直线循环摘要的适用范围。循环展开上限从 16 逐步提高到 128 后，分析器证明不存在仍留在循环中的输入。调用深度上限始终为 8，原始输入约束未收窄。

### 独立正确性核查

对每个案例，使用 CPython 枚举预先指定的有限输入域，生成结果表。分析器先证明原函数与结果表程序等价，再比较一份故意改错的结果表，要求找到差异并通过实际重放。49 个案例共核对 **1,538 行输入**，完成 **49 次等价检查和 49 次差异检测**。四种额外的文件初始环境另核对了 36 行输入和 8 次比较。上述独立结果表覆盖各自枚举的有限域。

最后解决的五个案例还各自与一种不同写法的参考程序比较，并各测试一次故意改错的版本。五次等价检查和五次反例重放都通过。具体案例和证据见 [PyExZ3 逐项结果](results/PYEXZ3.md) 与 [五项完成核查](results/COMPLETION.md)。

### 复现评估

```sh
.venv/bin/python scripts/validate_pyexz3.py  # 单独运行 49 个案例
.venv/bin/python scripts/verify.py          # 执行完整验证流程
```

仓库已保存一次完整本地验证，包含 **163 项单元测试**以及 **60 项循环和 45 项内核 SMT 证明义务**的重新检查。详细结果见 [验证摘要](results/verification.json)、[对抗性复核](results/REVIEW.md) 与 [交付核对表](VALIDATION.md)。
