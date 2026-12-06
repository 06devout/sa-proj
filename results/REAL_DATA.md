# 外部真实数据核查

## 数据与适配

HumanEval 原样审计全部 164 题，并执行每题官方参考解及官方测试。审计原样源码的自比较用于测量支持范围，输入约束为 True，未自动提取题目文字中的正数或长度前提。
选取 13 个整数函数做完整有限域穷举与差分分析；缺少注解时添加 int 参数注解，函数体 AST 经核对保持一致。TheAlgorithms 的函数保持原样。
变体包含人工重构和人工变异，标签来自 CPython 在完整指定有限域中的执行结果。另比较四个 CPython 函数的真实历史版本。

## 实测摘要

```json
{
  "humaneval_tasks": 164,
  "audit_statuses": {
    "unsupported": 114,
    "incomplete": 40,
    "equivalent": 10
  },
  "coverage_baseline": {
    "unsupported": 163,
    "equivalent": 1
  },
  "previous_extension": {
    "unsupported": 151,
    "incomplete": 6,
    "equivalent": 7
  },
  "official_passed": 164,
  "official_candidate_calls": 1534,
  "selected_real_functions": 13,
  "comparison_pairs": 76,
  "exhaustive_input_pairs": 1187695,
  "historical_pairs": 4,
  "independent_runtime_checks": 39999,
  "different": 49,
  "equivalent": 27
}
```

## 逐函数变体核对

| 函数 | 来源 | 变体数 | 每变体输入数 | 结论一致 |
|---|---|---:|---:|---|
| add | HumanEval/53 | 3 | 1681 | 是 |
| is_equal_to_sum_even | HumanEval/138 | 7 | 41 | 是 |
| largest_divisor | HumanEval/24 | 4 | 11 | 是 |
| car_race_collision | HumanEval/41 | 3 | 41 | 是 |
| sum_to_n | HumanEval/60 | 3 | 41 | 是 |
| multiply | HumanEval/97 | 4 | 1681 | 是 |
| choose_num | HumanEval/102 | 10 | 400 | 是 |
| right_angle_triangle | HumanEval/157 | 5 | 1000 | 是 |
| isleap | CPython v3.13.0 | 10 | 999 | 是 |
| leapdays | CPython v3.13.0 | 7 | 160801 | 是 |
| _days_before_year | CPython v3.13.0 | 7 | 999 | 是 |
| _cmp | CPython v3.13.0 | 7 | 1681 | 是 |
| sum_of_digits | TheAlgorithms/Python | 6 | 1999 | 是 |

## 负数个位的规格核查

另对 HumanEval/97 按“有符号整数的个位取绝对值十进制表示的最后一位”这一规格解释，与参考解作差分比较。分析器生成的反例通过 Python 复核，期望个位值还使用字符串实现独立计算。具体假设、比较源码和输入保存在 specification_check。
参考解使用 abs(a % 10)，在部分负数上与 abs(a) % 10 不同。官方测试包含的负数以 5 结尾，未区分这两种行为。此项是单独的规格解释核查，未计入源码等价验证的正确标签。

## 结论的适用范围

本次未发现符号结论与指定有限域穷举结果不一致。所有 different 均额外验证了具体输入。此结果覆盖实际检查过的代码与输入域。
HumanEval 官方测试通过验证的是原始参考解，原样自比较的 equivalent 也只用于支持范围统计。正确性证据来自变体与独立穷举的交叉核对。
原样 HumanEval 的源码保持不变，推断输入域保存在 input_types 中，字符串域限定 ASCII。equivalent 表示在所报告的输入域内证明自等价，incomplete 表示语法已接受但覆盖尚未完成。详细拒绝原因保存在 real_data.json。
列表、字符串和递归还在 DOMAINS.md 中以明确有限域与完整真值表独立核查。
本次人工变异用于核查分析器，没有把它们当作真实历史缺陷。四组历史版本比较均为等价，尚未覆盖真实缺陷修复提交。
