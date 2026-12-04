# 实际实验结果

Python 3.9.6，Z3 4.13.4。

随机测试对每个案例使用与符号分析实测耗时相同的墙钟预算，重复固定种子的三次实验。准备函数的编译时间不计入随机测试预算。符号分析耗时包含反例子进程复核。随机测试未发现差异仅表示预算耗尽。

| 案例 | 符号结果 | 秒 | 随机发现次数 |
|---|---|---:|---:|
| leap_century_mutant | different | 0.0859 | 3/3 |
| leap_refactor | equivalent | 0.0046 | 0/3 |
| leapdays_off_by_one | different | 0.0843 | 3/3 |
| leapdays_refactor | equivalent | 0.0033 | 0/3 |
| days_century_sign | different | 0.0857 | 3/3 |
| days_refactor | equivalent | 0.0040 | 0/3 |
| compare_equal_mutant | different | 0.0843 | 0/3 |
| compare_refactor | equivalent | 0.0025 | 0/3 |
| rare_boundary | different | 0.0879 | 0/3 |
| discount_boundary | different | 0.1002 | 0/3 |
| overlapping_priority | different | 0.0839 | 3/3 |
| exception_type | different | 0.0834 | 3/3 |
| clamp_refactor | equivalent | 0.0023 | 0/3 |
| signed_division | different | 0.0823 | 3/3 |
| loop_refactor | equivalent | 0.0168 | 0/3 |
| loop_mutant | different | 0.0964 | 3/3 |
| loop_unbounded | incomplete | 0.0072 | 未比较 |
| nonlinear_rejected | unsupported | 0.0007 | 未比较 |
| helper_refactor | equivalent | 0.0019 | 0/3 |
| helper_mutant | different | 0.0837 | 3/3 |

## 优化消融

每个配置比较相同函数的两个副本，全部结论应为 equivalent。状态数、检查数等统计只展示旧版执行器，秒数包含两版及最终比较。

| 场景 | 配置 | 状态 | SMT 检查 | 合并 | 摘要构建 | 摘要命中 | 秒 |
|---|---|---:|---:|---:|---:|---:|---:|
| branch_merging | all | 23 | 23 | 7 | 0 | 0 | 0.0093 |
| branch_merging | no_merge | 216 | 216 | 0 | 0 | 0 | 0.3373 |
| branch_merging | no_prune | 23 | 0 | 7 | 0 | 0 | 0.0062 |
| branch_merging | no_summaries | 23 | 23 | 7 | 0 | 0 | 0.0082 |
| branch_merging | baseline | 510 | 0 | 0 | 0 | 0 | 0.4711 |
| infeasible_pruning | all | 23 | 23 | 0 | 0 | 0 | 0.0076 |
| infeasible_pruning | no_merge | 23 | 23 | 0 | 0 | 0 | 0.0071 |
| infeasible_pruning | no_prune | 23 | 0 | 7 | 0 | 0 | 0.0063 |
| infeasible_pruning | no_summaries | 23 | 23 | 0 | 0 | 0 | 0.0069 |
| infeasible_pruning | baseline | 510 | 0 | 0 | 0 | 0 | 0.4868 |
| summary_reuse | all | 2 | 2 | 0 | 1 | 19 | 0.0050 |
| summary_reuse | no_merge | 2 | 2 | 0 | 1 | 19 | 0.0047 |
| summary_reuse | no_prune | 2 | 0 | 0 | 1 | 19 | 0.0045 |
| summary_reuse | no_summaries | 21 | 21 | 0 | 20 | 0 | 0.0081 |
| summary_reuse | baseline | 21 | 0 | 0 | 20 | 0 | 0.0071 |
