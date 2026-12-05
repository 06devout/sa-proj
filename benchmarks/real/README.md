# 外部数据与复现

本目录保存固定版本的外部快照，`sources.json` 记录 URL、版本或 commit、SHA-256。核查可完全离线执行。

```sh
.venv/bin/python scripts/validate_real_data.py
```

也已纳入 `scripts/verify.py`。输出为 `results/REAL_DATA.md` 和 `results/real_data.json`。

## 来源

- HumanEval，commit `b9453e8f1865df0a0057a1383767caa400acfbcf`，包含 164 题、参考解和官方测试，MIT 许可证保存在本目录。来源 https://github.com/openai/human-eval/tree/b9453e8f1865df0a0057a1383767caa400acfbcf
- TheAlgorithms/Python，commit `30507bbe41397065728167fb09aa820f9fce8dc7` 的 `maths/sum_of_digits.py`，MIT 许可证保存在本目录。来源 https://github.com/TheAlgorithms/Python/blob/30507bbe41397065728167fb09aa820f9fce8dc7/maths/sum_of_digits.py
- CPython v3.8.0 的 `Lib/calendar.py` 和 `Lib/datetime.py`，用于与仓库已有 v3.13.0 快照比较。PSF 许可证见 `../upstream/CPYTHON_LICENSE.txt`。

## 核查方法

1. 原样 HumanEval 全量审计。将 prompt 与 canonical solution 直接拼接，自比较测试分析器对每个题目的可接受程度。源码不改变，缺少注解时可推断整数或布尔域，并在 input_types 中记录。自比较只作为覆盖率统计。
2. 每道 HumanEval 参考解在独立 CPython 子进程中执行其官方测试。固定随机种子并设置超时，记录测试对 candidate 的调用次数。这些测试的对象是官方参考解。
3. 从 CPython、HumanEval 和 TheAlgorithms 提取数值函数，包括变量乘法、整数幂、区间求和、反向区间和变量取模。缺少注解时添加 int 参数注解，所有原函数体均作 AST 一致性核对。所选源码、输入约束和适配来源保存于输出 JSON。
4. 每个函数包含原样对照、返回表达式重构及若干人工变异。对指定的完整有限输入网格使用 Python 先计算等价标签，然后检查符号结论是否相同。人工变异的结果可能仍等价，标签完全由实际执行确定。每个差异输入还需实际复核。
5. 比较四个 CPython 函数 v3.8.0 与 v3.13.0 的真实历史源码，未更改函数体。四组均为等价版本，尚无真实缺陷修复提交。
6. 使用 Python 标准库日期序数和字符串逐位求和作为额外独立实现，核对数字函数的具体语义。

## 边界

公开数据集中的大量函数含字符串、列表、浮点或缺少可推断的数值类型，仍超出当前子集。全量审计保留每个拒绝原因和检查输入域。有限域穷举结论只适用于输出记录的域。跨版本结果和人工变异有各自来源标记，均可从脚本重建。
