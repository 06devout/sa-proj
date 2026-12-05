# 项目完整性核对

此表以 README 声明的语言子集和功能为范围。所有本地执行证据由 `scripts/verify.py` 生成。

| 交付 | 实现 | 验证 |
|---|---|---|
| 可直接运行的 CLI/API | `semdiff.py`、`analyzer/api.py` | CLI 退出码测试、`results/demo.json` |
| 多参数分支与提前返回 | `Executor.block` | 阈值测试、生成程序独立穷举 |
| 局部赋值和状态合并 | `Executor.merge_states` | 开关交叉验证、分支消融 |
| SMT 剪枝与增量求解 | `Executor.feasible`、路径对查询 | 不可行条件消融、UNKNOWN 故障注入 |
| 过程间摘要与缓存 | `Executor.call` | 嵌套调用、零参数、缓存命中测试与消融 |
| 归纳循环摘要 | `analyzer/loops.py` | 无界计数与求和、正负步长、五项义务、错误候选拒绝与 SMT-LIB 重查 |
| 有界循环与覆盖完整性 | `Executor.loop`、覆盖查询 | 恰好达到上限、未完成、无限循环、嵌套循环 |
| 正负 range、break/continue | `Executor.loop/block` | 独立 Python 结果核对 |
| 整数除法和取模 | `Executor.expression` | 负整数穷举、CPython 日历案例 |
| None 与异常观察 | `Outcome`、`differs` | 类型敏感、异常类、隐式返回测试 |
| 每个反例实际复核 | `analyzer/replay.py` | different 结果强制复核、故障注入 |
| 可独立运行的反例测试 | `export_test` | 生成后运行、已有文件保留测试 |
| 资源限制与未完成状态 | `Options`、API 状态分类 | 状态/路径对预算、循环上限、求解与复核超时 |
| 真实来源评估 | `benchmarks/` | 4 个固定上游函数、哈希和函数体 AST 核对 |
| 对照与消融实验 | `scripts/run_benchmarks.py` | 26 案例、17 消融运行、同预算随机基线 |
| 人类可读报告 | `REPORT.md` | 覆盖算法、语义、证据、结果和局限 |
| 一键复现 | `scripts/verify.py` | `results/verification.json` |
| CI 配置 | `.github/workflows/ci.yml` | 本地同命令已执行；远程尚待仓库推送后执行 |

## 本地证据

最终数量以 [验证摘要](results/verification.json) 为准。[测试日志](results/tests.txt) 列出每项测试，[实验表](results/RESULTS.md) 展示所有案例和消融结果，[原始数据](results/benchmarks.json) 保存状态、输入、复核、统计与随机测试记录。

生成程序测试包含 80 对程序，每对 81 个输入，共 6480 组独立 CPython 输入核对。每对程序在两种优化配置下运行，共 160 次符号分析。另有 49 对阈值程序与多个专门回归用例。

## 验证边界

本地记录来自 Python 3.9.6 和 Z3 4.13.4。未在本机执行 GitHub Actions 的 Ubuntu/Python 3.12 环境。源码子集、等价观察定义和完整性条件详见 README 与报告。该核对覆盖当前实现声明的功能，未来扩展语义时需同步扩展验证。

## 无界循环验证

`analyzer/loops.py` 的归纳摘要专门验证包含 24 组常量累加配置与 8 组等差累加配置，每组核对 11 个 CPython 输入。无界案例在展开次数 0 时检查摘要有效性，关闭摘要时检查 incomplete 状态。故意注入错误的迭代次数，检查候选被拒绝。每项已接受证书的五项 SMT-LIB 查询均可独立重查；评估证书的实际重查数量见 `rechecked_loop_obligations`。

## 外部真实数据

scripts/validate_real_data.py 已接入一键验证。它核对固定快照哈希，审计 164 题原样 HumanEval，执行全部官方参考测试，比较 13 个真实来源函数的 76 对版本，并用 1,187,695 组完整有限域输入核对标签。另包含 4 组真实历史版本比较及 39,999 次独立实现对照。每次核查启动会删除旧成功输出，失败时不会保留新的成功摘要。

本轮分析结论全部与有限域穷举一致。序列扩展后，原样 HumanEval 在所报告域内有 10 题完成、39 题覆盖未完成、115 题拒绝。此前两个阶段的基线也已保存。详见[外部数据报告](results/REAL_DATA.md)。

## 数值语言扩展验证

tests/test_extensions.py 对推断输入域、显式类型覆盖、元组同时赋值、乘法和幂、变量整除与取模、零除传播、整数短路及 sum/reversed range 做独立验证。正负除数和零除包含 242 个逐输入比较。实际测试总数以验证摘要为准。

## 序列与递归验证

tests/test_strings_recursion.py 与 tests/test_integer_lists.py 核对 ASCII 文字、转义和 NUL、索引异常、切片、替换、大小写、字符转换、生成器短路、只读别名、列表返回、递归和预算相关摘要缓存。列表原地写入、无法完整求值的输入约束会被拒绝。

scripts/validate_domains.py 对另 13 个真实函数枚举 363 行输入，构造独立 CPython 真值表程序。13 次等价证明与 13 次错误表差异检测全部通过。完整声明域及结果见[序列与递归外部核查](results/DOMAINS.md)。该检查已纳入一键验证。

## 自动预算验证

tests/test_budgets.py 验证预算增长、停止条件、总墙钟超时、非法配置、工作进程异常、冻结源码快照、相同输入约束、独立反例导出，以及短路跳过部分调用时无需额外预算。

scripts/evaluate_budgets.py 已接入一键验证。八组实验中，六组有限域未完成案例变为等价，一组已完成控制案例不重试，一组无界控制案例保留未完成。每组基线和自动模式均使用相同源码哈希与输入约束。详见[预算实验](results/BUDGETS.md)。
