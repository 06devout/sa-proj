# 实际实验结果

Python 3.9.6，Z3 4.13.4。

随机测试对每个案例使用与符号分析实测耗时相同的墙钟预算，重复固定种子的三次实验。准备函数的编译时间不计入随机测试预算。符号分析耗时包含反例子进程复核。随机测试未发现差异仅表示预算耗尽。

| 案例 | 符号结果 | 秒 | 随机发现次数 |
|---|---|---:|---:|
| leap_century_mutant | different | 0.0843 | 3/3 |
| leap_refactor | equivalent | 0.0055 | 0/3 |
| leapdays_off_by_one | different | 0.0845 | 3/3 |
| leapdays_refactor | equivalent | 0.0040 | 0/3 |
| days_century_sign | different | 0.0828 | 3/3 |
| days_refactor | equivalent | 0.0046 | 0/3 |
| compare_equal_mutant | different | 0.0817 | 0/3 |
| compare_refactor | equivalent | 0.0027 | 0/3 |
| rare_boundary | different | 0.0837 | 0/3 |
| discount_boundary | different | 0.0827 | 0/3 |
| overlapping_priority | different | 0.0814 | 3/3 |
| exception_type | different | 0.0803 | 3/3 |
| clamp_refactor | equivalent | 0.0025 | 0/3 |
| signed_division | different | 0.0821 | 3/3 |
| loop_refactor | equivalent | 0.0064 | 0/3 |
| loop_mutant | different | 0.0864 | 3/3 |
| loop_unbounded | equivalent | 0.0073 | 0/3 |
| while_unbounded | equivalent | 0.0046 | 0/3 |
| while_stride_two | equivalent | 0.0038 | 0/3 |
| negative_range_unbounded | equivalent | 0.0045 | 0/3 |
| loop_dependent_fallback | incomplete | 0.0083 | 未比较 |
| sum_unbounded_refactor | equivalent | 0.0090 | 0/3 |
| sum_unbounded_mutant | different | 0.0874 | 3/3 |
| variable_power_rejected | unsupported | 0.0009 | 未比较 |
| helper_refactor | equivalent | 0.0020 | 0/3 |
| helper_mutant | different | 0.0812 | 3/3 |

## 优化消融

每个配置比较相同函数的两个副本。无界循环关闭摘要时返回 incomplete，其余均为 equivalent。状态数、检查数等统计只展示旧版执行器，秒数包含两版及最终比较。

| 场景 | 配置 | 状态 | SMT 检查 | 合并 | 摘要构建 | 摘要命中 | 循环摘要 | 结果 | 秒 |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|
| branch_merging | all | 23 | 23 | 7 | 0 | 0 | 0 | equivalent | 0.0107 |
| branch_merging | no_merge | 216 | 216 | 0 | 0 | 0 | 0 | equivalent | 0.3395 |
| branch_merging | no_prune | 23 | 0 | 7 | 0 | 0 | 0 | equivalent | 0.0078 |
| branch_merging | no_summaries | 23 | 23 | 7 | 0 | 0 | 0 | equivalent | 0.0102 |
| branch_merging | baseline | 510 | 0 | 0 | 0 | 0 | 0 | equivalent | 0.4943 |
| infeasible_pruning | all | 23 | 23 | 0 | 0 | 0 | 0 | equivalent | 0.0084 |
| infeasible_pruning | no_merge | 23 | 23 | 0 | 0 | 0 | 0 | equivalent | 0.0084 |
| infeasible_pruning | no_prune | 23 | 0 | 7 | 0 | 0 | 0 | equivalent | 0.0072 |
| infeasible_pruning | no_summaries | 23 | 23 | 0 | 0 | 0 | 0 | equivalent | 0.0080 |
| infeasible_pruning | baseline | 510 | 0 | 0 | 0 | 0 | 0 | equivalent | 0.4888 |
| summary_reuse | all | 2 | 2 | 0 | 1 | 19 | 0 | equivalent | 0.0057 |
| summary_reuse | no_merge | 2 | 2 | 0 | 1 | 19 | 0 | equivalent | 0.0051 |
| summary_reuse | no_prune | 2 | 0 | 0 | 1 | 19 | 0 | equivalent | 0.0051 |
| summary_reuse | no_summaries | 21 | 21 | 0 | 20 | 0 | 0 | equivalent | 0.0084 |
| summary_reuse | baseline | 21 | 0 | 0 | 20 | 0 | 0 | equivalent | 0.0072 |
| unbounded_loop | all | 8 | 8 | 0 | 0 | 0 | 1 | equivalent | 0.0075 |
| unbounded_loop | no_accelerate | 4 | 6 | 0 | 0 | 0 | 0 | incomplete | 0.0027 |
