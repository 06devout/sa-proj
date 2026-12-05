# 外部真实数据核查

## 数据与适配

HumanEval 原样审计全部 164 题，并执行每题官方参考解及官方测试。审计原样源码的自比较用于测量支持范围。
选取 7 个整数函数做完整小域穷举与差分分析，其中 CPython 和 HumanEval/138 仅添加 int 参数注解，函数体 AST 经核对保持一致。TheAlgorithms 的函数保持原样。
变体包含人工重构和人工变异，标签来自 CPython 在完整指定有限域中的执行结果。另比较四个 CPython 函数的真实历史版本。

## 实测摘要

```json
{
  "humaneval_tasks": 164,
  "audit_statuses": {
    "unsupported": 163,
    "equivalent": 1
  },
  "official_passed": 164,
  "official_candidate_calls": 1534,
  "selected_real_functions": 7,
  "comparison_pairs": 47,
  "exhaustive_input_pairs": 1171681,
  "historical_pairs": 4,
  "independent_runtime_checks": 39999,
  "different": 32,
  "equivalent": 15
}
```

## 逐函数变体核对

| 函数 | 来源 | 变体数 | 每变体输入数 | 结论一致 |
|---|---|---:|---:|---|
| add | HumanEval/53 | 3 | 1681 | 是 |
| is_equal_to_sum_even | HumanEval/138 | 7 | 41 | 是 |
| isleap | CPython v3.13.0 | 10 | 999 | 是 |
| leapdays | CPython v3.13.0 | 7 | 160801 | 是 |
| _days_before_year | CPython v3.13.0 | 7 | 999 | 是 |
| _cmp | CPython v3.13.0 | 7 | 1681 | 是 |
| sum_of_digits | TheAlgorithms/Python | 6 | 1999 | 是 |

## 结论的适用范围

本次未发现符号结论与指定有限域穷举结果不一致。所有 different 均额外验证了具体输入。此结果覆盖实际检查过的代码与输入域。
HumanEval 官方测试通过验证的是原始参考解，原样自比较的 equivalent 也只用于支持范围统计。正确性证据来自变体与独立穷举的交叉核对。
工具对原样 HumanEval 的覆盖率较低，详细拒绝原因保存在 real_data.json。现有类型与语法子集限制了直接用于一般 Python 程序的能力。
本次人工变异用于核查分析器，没有把它们当作真实历史缺陷。四组历史版本比较均为等价，尚未覆盖真实缺陷修复提交。
