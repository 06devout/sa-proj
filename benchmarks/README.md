# 评估语料

`manifest.json` 是唯一案例清单，共 26 对。每项包含函数名、输入约束、随机采样范围、期望状态、来源与循环展开上限。

## 上游来源

固定为 CPython v3.13.0。`upstream/` 保存原始源码快照与完整许可证，`provenance.json` 保存文件 SHA-256、原始行号和适配信息。

- `calendar.isleap`、`calendar.leapdays` 来源于 https://github.com/python/cpython/blob/v3.13.0/Lib/calendar.py
- `_days_before_year`、`_cmp` 来源于 https://github.com/python/cpython/blob/v3.13.0/Lib/_pydatetime.py
- 许可证来源于 https://github.com/python/cpython/blob/v3.13.0/LICENSE

旧版提取仅添加 `int` 参数注解，函数体 AST 与上游完全一致。构建与评估脚本均核对这一点。重构与变异版本由本项目编写，变化见各目录的 `new.py`。这些是基于真实函数的人工改动，评估没有采用历史缺陷提交。

## 复现

```sh
.venv/bin/python scripts/build_benchmarks.py
.venv/bin/python scripts/run_benchmarks.py
```

构建脚本从仓库快照重新生成案例，不需要联网。评估脚本对全部期望结果做断言，对 `different` 结果自动复核。随机基线只处理可完整判定的 24 对案例，使用同一次符号分析的实测墙钟耗时作为每轮预算，固定三个随机种子。时间预算与机器负载会影响采样数和发现次数。

## 消融设计

`branch_merging` 包含七个独立条件，测试状态合并减少状态数的作用。`infeasible_pruning` 包含七个不可满足条件，测试剪枝效果。`summary_reuse` 重复调用同一辅助函数二十次，测试摘要缓存。每个场景运行全优化、关闭合并、关闭剪枝、关闭缓存、全部关闭五种配置，并断言结论一致。

无界循环评估包含 while/for 重构、步长为 2 的闭区间循环、负步长 range 和等差数列累加。`loop_dependent_fallback` 使用指数递推，检查摘要不匹配时仍返回 incomplete。循环消融在展开次数为 0 时分别开启与关闭循环摘要，结果应为 equivalent 与 incomplete。
