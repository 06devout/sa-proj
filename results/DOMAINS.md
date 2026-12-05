# 列表、字符串与递归的外部核查

原始 HumanEval 函数体保持不变，参数域按题目的整数列表、ASCII 字符串或整数用途显式指定。每个域完整枚举，以独立 CPython 执行构造查找表程序。
分析器必须证明原函数与整张查找表等价，并找出修改第一行结果后的差异，反例还需通过实际执行。所有列表项和字符串字符都受显式约束，查找表覆盖完整声明域。

```json
{
  "real_functions": 13,
  "comparisons": 26,
  "truth_table_rows": 363,
  "equivalent": 13,
  "different": 13
}
```

| 题目 | 函数 | 输入行数 | 正确表 | 修改表 |
|---|---|---:|---|---|
| HumanEval/3 | below_zero | 40 | equivalent | different |
| HumanEval/8 | sum_product | 40 | equivalent | different |
| HumanEval/18 | how_many_times | 14 | equivalent | different |
| HumanEval/23 | strlen | 40 | equivalent | different |
| HumanEval/27 | flip_case | 40 | equivalent | different |
| HumanEval/42 | incr_list | 40 | equivalent | different |
| HumanEval/48 | is_palindrome | 40 | equivalent | different |
| HumanEval/50 | decode_shift | 13 | equivalent | different |
| HumanEval/51 | remove_vowels | 40 | equivalent | different |
| HumanEval/55 | fib | 6 | equivalent | different |
| HumanEval/63 | fibfib | 6 | equivalent | different |
| HumanEval/73 | smallest_change | 40 | equivalent | different |
| HumanEval/100 | make_a_pile | 4 | equivalent | different |

有限域检查覆盖空序列、正负整数、重复元素、混合大小写、空格与递归基例。字符串域限定 ASCII，列表域限定只读整数列表。
表程序与原始实现采用不同控制结构，原始实现的循环、递归和序列操作都必须在给定域内完整覆盖。原始全量审计的 incomplete 表示无界输入覆盖不足，有限域成功结果另行记录。
本检查证明的是明确有限域内的行为一致，未将有限枚举结果推广到所有输入。完整域、原始源码、表程序、结果和反例保存在 domains.json。
