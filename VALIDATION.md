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

已有有结论的核查与有限域穷举一致。序列扩展阶段，原样 HumanEval 在所报告域内有 10 题完成、39 题覆盖未完成、115 题拒绝。此前两个阶段的基线也已保存。详见[外部数据报告](results/REAL_DATA.md)。

## 数值语言扩展验证

tests/test_extensions.py 对推断输入域、显式类型覆盖、元组同时赋值、乘法和幂、变量整除与取模、零除传播、整数短路及 sum/reversed range 做独立验证。正负除数和零除包含 242 个逐输入比较。实际测试总数以验证摘要为准。

## 序列与递归验证

tests/test_strings_recursion.py 与 tests/test_integer_lists.py 核对 ASCII 文字、转义和 NUL、索引异常、切片、替换、大小写、字符转换、生成器短路、只读别名、列表返回、递归和预算相关摘要缓存。列表原地写入、无法完整求值的输入约束会被拒绝。

scripts/validate_domains.py 对另 13 个真实函数枚举 363 行输入，构造独立 CPython 真值表程序。13 次等价证明与 13 次错误表差异检测全部通过。完整声明域及结果见[序列与递归外部核查](results/DOMAINS.md)。该检查已纳入一键验证。

## 自动预算验证

tests/test_budgets.py 验证预算增长、停止条件、总墙钟超时、非法配置、工作进程异常、冻结源码快照、相同输入约束、独立反例导出，以及短路跳过部分调用时无需额外预算。

scripts/evaluate_budgets.py 已接入一键验证。八组实验中，六组有限域未完成案例变为等价，一组已完成控制案例不重试，一组无界控制案例保留未完成。每组基线和自动模式均使用相同源码哈希与输入约束。详见[预算实验](results/BUDGETS.md)。

## PyExZ3 完整顶层测试集合

`scripts/validate_pyexz3.py` 纳入固定上游提交全部 49 个 `test/*.py`。初版 28 个完成、21 个不支持的基线已固定保存。当前同时报告自动推断、整数投影和包含字典/显式文件环境的适当声明域，保留未完成结果。原始主体和依赖均核对哈希；独立 CPython 表核对及错误结果反例检测已接入一键验证，最新数字见 [PyExZ3](results/PYEXZ3.md)。

新增位运算、布尔整数混算、常量容器、字典输入与局部写入、辅助函数实参专门化、类形状、装饰器元数据及显式文件环境测试。文件反例和独立测试均在新临时目录重放。验证范围是返回类型/值或异常类别，不含 stdout 和最终文件内容。有限域未完成者不计入通过次数。

上一轮本地验证共 138 项单元测试，通过完整流水线。49 个 PyExZ3 函数的有限域核查均通过，1,436 行输入、98 次比较；另有四种文件环境的 36 行输入及 8 次比较。声明域全量审计仍保留 5 个无界未完成结果，未将其计为无界证明。

## 五项未完成的完成核查

`scripts/evaluate_completion.py` 已接入一键验证。五项原输入约束保持 True、调用上限为 8，cseppento3 另增长循环预算至 128，其余四项改进模型后完成。五个不同结构的参考程序等价证明、五个错误结果的真实差异核查，以及真实 OverflowError/RecursionError 边界样例均通过。证据见 [后续完成报告](results/COMPLETION.md)。

新增抽象候选精化、局部查询不能充当全域证明、未知模型边界、浮点舍入临界、内核完整 AST 匹配、归纳义务、证明失败回退、负参数拒绝应用、原始 CPython GCD 与 math.gcd 对照测试。所有独立 GCD 证书 SMT-LIB 查询在验证流水线再次解析并检查 UNSAT。最新测试数量及完成状态以 results/verification.json 为准。

## 摘要应用范围的对抗性复核

本轮发现并修复“生成器隐式帧被忽略”导致的错误等价。回归覆盖原始 CPython 栈边界反例、关闭保护时重现旧误判、生成器中的普通分析回退、辅助摘要缓存上下文隔离及小范围输入继续完成。数值复核新增 240 个正对照和 240 个经过实际执行的负对照，已纳入 scripts/verify.py。具体证据见 [复核报告](results/REVIEW.md)，最终状态以 results/verification.json 为准。


本轮还修复了类型与验证链路的问题：min/max 保留布尔返回类型，无法准确表示的混合类型 min/max、布尔 sum 初值及布尔列表明确返回 unsupported；嵌套返回值在重放及独立导出测试中递归核对类型。差异输入必须通过原版本的原始约束和声明类型域，并确认两次真实执行确实不同。模块级重绑定内建命名空间、sys/os 及直接属性写入也明确拒绝，避免模型使用失效的内建语义。细节及有限验证范围见 [复核报告](results/REVIEW.md)。
