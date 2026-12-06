# SemDiff

**检查 Python 规则函数重构前后是否等价，生成经过真实执行复核的差异输入。**

适用于整数规则、ASCII 字符串处理和只读整数列表重构。工具采用路径敏感符号执行、过程间函数摘要和 Z3 SMT 求解，支持归纳循环摘要、有界递归、序列分析、不可行路径剪枝与状态合并。

## 快速开始

需要 Python 3.9 或更新版本。依赖固定为实验使用的版本。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python semdiff.py examples/old.py examples/new.py \
  --function eligible \
  --assume 'subtotal >= 0 and 0 <= discount <= subtotal'
```

工具找到 `subtotal=10000, discount=2000`。旧版返回 `True`，新版返回 `False`，对应原文件的第 2 行与第 4 行。输出包含 `replay.verified=true`，表示两个隔离子进程的 CPython 执行结果与符号预测一致。发现差异时退出码为 **1**，这是预期结果。

## 复现与完整验证

```sh
.venv/bin/python scripts/verify.py
```

这条命令执行语法检查、全部单元测试、独立穷举交叉验证、26 个评估案例、17 次优化消融，以及 CLI 到独立反例测试文件的端到端验证。结果写入 `results/`。

- [项目报告](REPORT.md) 说明语义、算法、正确性依据与实验局限。
- [实际实验表](results/RESULTS.md) 展示逐案例结果和消融数据。
- [完整性核对表](VALIDATION.md) 对应每项交付与验证证据。
- [序列和递归的真实案例](results/DOMAINS.md) 对照完整有限域真值表核查实现。
- [自动预算实验](results/BUDGETS.md) 比较同一输入域在提高预算前后的完成情况。
- [验证摘要](results/verification.json) 与 [测试日志](results/tests.txt) 保存本地实际运行记录。

GitHub Actions 配置在 Python 3.9 和 3.12 的 Ubuntu 环境执行同一验证命令。仓库中的运行记录来自本地环境，远程 CI 结果需以 Actions 实际执行为准。

## 更多用法

比较有辅助函数的真实来源案例。

```sh
.venv/bin/python semdiff.py \
  benchmarks/cases/leapdays_refactor/old.py \
  benchmarks/cases/leapdays_refactor/new.py \
  --function leapdays --assume '1 <= y1 <= y2 <= 9999'
```

验证循环重构，并明确给出输入域与展开上限。

```sh
.venv/bin/python semdiff.py \
  benchmarks/cases/loop_refactor/old.py \
  benchmarks/cases/loop_refactor/new.py \
  --function f --assume '0 <= n <= 12' --loop-bound 12
```

导出独立的反例复现测试。目标路径必须尚不存在。

```sh
.venv/bin/python semdiff.py examples/old.py examples/new.py \
  --function eligible --export-test /tmp/semdiff_counterexample.py
python3 /tmp/semdiff_counterexample.py
```

生成文件使用标准库 `unittest`，包含两版函数、固定输入和两边期望结果，断言差异仍能复现。该测试保留当前两版行为的证据。将修复后的版本纳入回归测试时，应将业务期望写入断言。

API 入口保留为 `from semdiff import compare`，也可使用 `from analyzer import compare`。

```python
from analyzer import compare

result = compare('before.py', 'after.py', 'price',
                 assume='0 <= quantity <= 100', loop_bound=16)
print(result['status'])
```

## 结果含义

| `status` | 含义 | CLI 退出码 |
|---|---|---:|
| `equivalent` | 在输入约束内，所有输入均由完整执行路径覆盖，观察结果相同 | 0 |
| `different` | 找到完成路径上的差异输入，并通过 CPython 复核 | 1 |
| `empty_domain` | 输入约束不可满足 | 2 |
| `incomplete` | 循环、递归或序列覆盖不足，或状态、路径对预算耗尽 | 2 |
| `unknown` | SMT 返回未知或超时，无法给出结论 | 2 |
| `unsupported` | 输入文件、约束或可达语义超出支持范围，或导出文件失败 | 2 |
| `validation_failed` | 反例实际执行超时、失败或与预测不符 | 2 |

当覆盖查询找到了尚未覆盖的区域，incomplete 会包含 uncovered_inputs 输入样例和当前循环、调用、序列预算；求解器无法判定覆盖时会给出 solver_reason。未覆盖样例用于诊断分析范围，判断行为差异需要 different 结果。

工具不会自动读取题目文字中的正数或长度前提。比如原样 fib 的类型域包含负数，而实际需求可能只允许非负数，需要显式写入 --assume。限定 0 <= n <= 5 后可完成验证；仅限定非负数时，任意大的 n 仍可能超出有界递归预算。

比较的观察结果包含返回值及其类型，或异常类名。例如 `True` 与 `1` 被视为不同，异常消息、traceback、stdout 及最终文件内容不参与等价判断；文件读取依赖显式声明的初始快照。裸 `return` 和函数末尾隐式返回均按 `None` 建模。

## 支持的语言范围

| 类别 | 支持内容 |
|---|---|
| 参数 | int、bool、str、list[int]、只读 dict[int,int]，使用注解、用途推断或显式 --type，无默认值 |
| 表达式 | 整数算术、固定整数幂、字符串和整数列表拼接与重复、索引、切片 |
| 条件 | 比较、链式比较、成员判断、标量或序列真值、短路 and/or/not |
| 控制流 | 赋值、元组解包、if、while、range 或序列迭代、break/continue、提前返回 |
| 过程间 | 同文件及本地纯辅助模块调用、有界递归；摘要区分实参形状与剩余深度 |
| 内建函数 | abs、min/max、sum、all/any、len、ord/chr、str/int、range/reversed(range) 的受支持形式 |
| 序列 | 只读整数列表、单层推导式和生成器，顶层函数可返回标量、整数列表或元组 |
| 异常 | ValueError、TypeError、RuntimeError、AssertionError、ZeroDivisionError、IndexError、KeyError、OverflowError、FileNotFoundError，可跨调用传播 |

整数使用 Python 无界整数语义。and/or 保留同类型操作数的值并按顺序短路。辅助函数可返回一个固定的标量或整数列表类型，元组返回目前仅支持入口函数。辅助函数 None 返回、循环 else、一般浮点运算、动态调用及异常捕获仍超出范围。模块字面量常量、只读整数集合/字典、受限局部字典与文件快照的支持范围见下文。

列表模型为只读整数序列。普通拼接会创建新值，append、元素写入和列表 += 等原地修改会被拒绝，以保留 Python 别名语义。List[int]、list[int] 和未参数化的 list 注解均在所报告的整数列表子域内分析。

字符串输入域明确限定 ASCII，并在 string_domain 中报告。支持 startswith/endswith/find/count/replace、大小写转换、strip 系列、join 和 ASCII 字符分类。方法参数形式以测试为准，关键词参数、一般 split 和字符串列表仍未建模。

只解析选定函数及其可达辅助函数。模块顶层任意代码不会执行；受支持的字面量常量、安全形状的类及本地纯辅助模块会被显式快照。只识别已建模的 sys.maxsize、整数 hash 与 os 文件接口。反例复核装载经过检查的定义和常量，去除注解后在独立进程执行。`replay` 中的 trace 行号对应规范化后的复核源码；`old.line/new.line` 对应原始源码。进程隔离用于独立执行与超时控制。

## 参数与分析边界

`--timeout` 默认 5000 毫秒，作用于每次 SMT 查询。`--loop-bound` 默认 16，作用于摘要未接受时的每次循环展开次数。`--max-states` 默认 20000，限制每版累计处理状态。`--max-pairs` 默认 100000，限制最终比较的路径对数量。这些参数共同控制开销，单次 SMT 超时与全任务墙钟时间不同。

`--call-bound` 默认 8，限制包括入口在内的活动调用栈深度。`--sequence-bound` 默认 16，控制推导式、聚合、反向或步进切片、字符串变换等展开。达到上限的区域会记录为未覆盖，等价结论仍要求证明该区域在输入约束内不可达。

`--no-accelerate` 关闭循环摘要。`--no-prune`、`--no-merge`、`--no-summaries` 分别关闭 SMT 剪枝、状态合并和辅助函数摘要缓存，用于复现实验。无论优化开关如何，常量为假的路径仍会被直接删除。

展开上限本身不会成为等价证明的前提。只有工具进一步证明所有输入都已退出循环，才返回 `equivalent`。在仍有未覆盖输入时，已经完成的其他输入也可能提供一个可验证的 `different` 结论。辅助函数的未覆盖区域会保守地从差异搜索区域中排除。

## 案例来源

评估包含 CPython **v3.13.0** 的 4 个整数函数，形成 4 对人工重构和 4 对人工变异，以及 18 对自建案例。人工变异用于检测能力实验。原始文件、许可证、SHA-256 和逐函数适配说明均保存在 [benchmarks](benchmarks/README.md)。

## 无界循环的归纳摘要

下面的示例对所有非负整数 n 验证求和循环的 while/for 重构，展开次数设为 0。

```sh
.venv/bin/python semdiff.py examples/loop_before.py examples/loop_after.py \
  --function sum_indices --assume 'n >= 0' --loop-bound 0
```

`stats.loop_proofs` 包含候选不变式、迭代次数、五项证明义务和可独立重查的 SMT-LIB 查询。增加 `--no-accelerate` 后，同一命令返回 `incomplete`。

自动摘要支持固定非零步长、不变边界的单调整数计数器，以及无调用的直线循环体中形如 `value += a*counter+b` 的更新。a 必须为整数常量，b 可依赖循环不变的整数。该方法覆盖常量累加、等差数列求和及正负步长的 range。每个循环的 range 起止值保持进入时的快照，循环体覆盖迭代变量的行为也被保留。

摘要分别检查初始化、归纳保持、退出前条件、退出条件和终止性，全部由 SMT 证明后才使用。循环头含函数调用、整除或取模时使用有界展开。任一证明失败或未知时回退到有界展开。包含分支、break/continue、嵌套循环或指数递推的循环仍使用回退路径。详细公式与正确性依据见报告第 3.5 节。

## 外部真实数据核查

[外部数据报告](results/REAL_DATA.md) 包含 HumanEval 全量审计、官方参考测试、TheAlgorithms 数字函数和 CPython 历史版本比较。最新比较数量、有限域穷举与独立实现核对计数以该报告和原始 JSON 为准。

扩展前覆盖为 1 题完整、163 题拒绝，基线保存在 benchmarks/real/coverage_baseline.json。扩展后保持同一份原始源码重新审计。推断的数值域在 input_types 中记录。官方参考测试验证官方参考解，分析器正确性核查使用明确输入域内的变体与独立穷举。

来源、许可证与适配说明见 [外部数据目录](benchmarks/real/README.md)。这些实验已纳入一键验证，完整逐题状态和逐案例结果见 `results/real_data.json`。

## 无注解函数与输入类型

`def f(n): return n % 2 == 0` 可以从数值用法推断 n 为整数。只有 return x 等无法推断的参数需要显式指定。

以下无注解示例会验证区间求和与闭式公式对所有非负整数等价，并输出 input_types 中的 n=int。

```sh
.venv/bin/python semdiff.py examples/numeric_before.py examples/numeric_after.py \
  --function sum_to_n --assume 'n >= 0'
```

```sh
.venv/bin/python semdiff.py before.py after.py --function f --type x=int
```

API 使用 parameter_types={'x': 'int'}，也支持 bool、str、list[int] 和 dict[int,int]。覆盖必须与已有注解的受支持域一致。用途推断不能替代问题规格，结论应结合 input_types、string_domain 和输入约束阅读。

非线性算术与字符串理论可能增加 SMT 开销。输入约束只采用有定义的输入，不能包含需要有界展开的操作。range 步长须为非零常量。int 字符串转换目前完整处理可选正负号与十进制数字，符号文本的空白、下划线等其他格式仍标为未覆盖；常量文本按 CPython 解析。chr 的正常输出限制 ASCII，其他有效 Unicode 输出标为未覆盖。

## 列表与递归示例

```sh
.venv/bin/python semdiff.py examples/sequence_before.py examples/sequence_after.py \
  --function positive_total --assume 'len(values) <= 3' --loop-bound 3 --sequence-bound 3

.venv/bin/python semdiff.py examples/recursive_before.py examples/recursive_after.py \
  --function fib --assume '0 <= n <= 5' --call-bound 8 --loop-bound 6
```

API 对应参数为 call_bound 和 sequence_bound。无界输入上的 incomplete 可以通过符合实际需求的输入约束或更高预算进一步分析，展开上限本身不会被当作输入假设。

## 自动增长分析预算

已有上限可以直接调整，例如 --call-bound 32、--loop-bound 64、--sequence-bound 64。自动模式会从当前值逐级翻倍，直到得到明确结果、达到上限或用尽总时间。

```sh
.venv/bin/python semdiff.py examples/recursive_before.py examples/recursive_after.py \
  --function fib --assume '0 <= n <= 10' --auto-budget --total-timeout 30
```

API 使用 adaptive=True、total_timeout=30。默认最多进行四次分析，调用、循环、序列上限分别增至 64、128、128，单次 SMT 查询最多增至 20000 毫秒。可用 --max-attempts、--max-call-bound、--max-loop-bound、--max-sequence-bound 和 --max-query-timeout 调整。状态数与路径对上限仍保持用户指定值。

总时间以秒计，单次查询时间以毫秒计。每次分析在独立进程中运行，总预算耗尽后终止工作进程及其子进程。单次模式保持原有行为；总时间限制适用于自动模式。输出 adaptive.attempts 记录每轮预算、状态和耗时，并记录停止原因。

所有重试使用相同源码快照、相同参数类型和相同输入约束。输出保存源码哈希，既不会通过收紧输入域来消除未完成，也不会把达到上限当作等价证明。无界 n、任意长列表及尚未建模的输入形式仍可能返回 incomplete。

当前实验中，六个有限域案例从 incomplete 变为 equivalent，包含更深 Fibonacci、24 元素列表、24 字符字符串与非线性循环。一个已完成案例只运行一次，无界控制案例继续返回 incomplete。逐轮记录见 results/budgets.json。

## PyExZ3 外部符号执行测试集

[PyExZ3](https://github.com/thomasjball/PyExZ3) 固定提交的完整 `test/*.py` 顶层集合包含 49 个程序，不含子目录。初版显式整数域只有 28 个完成、21 个不支持，这份基线已保存。当前扩展增加位运算、常量容器、字典输入、简单类与显式文件环境支持，保留自动推断、全整数投影和适当声明域三组结果。调用深度始终为 8，未完成案例继续列出。

本轮本地结果如下，默认调用深度为 8。

| 审计条件 | 完成 | 未完成 | 不支持 |
|---|---:|---:|---:|
| 初版整数入口基线 | 28 | 0 | 21 |
| 当前整数入口投影，固定预算 | 46 | 1 | 2 |
| 当前适当声明域，固定预算 | 48 | 1 | 0 |
| 当前适当声明域，循环预算重试后 | 49 | 0 | 0 |

默认调用深度仍为 8。最后一个固定预算未完成案例 cseppento3 在相同输入约束下逐级展开到 128 后完成，单查询和状态上限保持固定。字典需正确类型，文件案例仍需显式初始快照。

49 个函数均通过完整有限域表核查，共 1,538 行输入、98 次比较；另四种文件初始环境有 36 行输入、8 次比较。原先五项还分别通过了不同写法参考版本的等价检查和错误版本的真实反例检测，共 10 次额外比较。项目测试与完整验证见 results/verification.json，五项详情见 [后续处理报告](results/COMPLETION.md)。

原始函数体和依赖源码均保存哈希。正确性使用独立 CPython 完整有限域结果表及错误表反例检测核查，自比较只测量支持与覆盖。文件系统另声明初始快照，并在临时目录独立核查多种初始内容。最新计数、每个案例的范围和未完成原因见 [PyExZ3 报告](results/PYEXZ3.md)。运行 `.venv/bin/python scripts/validate_pyexz3.py` 可单独复现，也已接入一键验证。

## 位运算、字典与文件环境

支持布尔值参与整数运算、常量移位和按位取反。非负常量掩码的 AND 及 XOR 的结合、交换和重复项消去采用 Python 任意精度整数恒等式。其他整数 AND/OR/XOR 在能证明操作数适合时用 64 位精确编码，否则用保守的确定性函数抽象；不会将 64 位范围当作输入前提。等价证明对更大的模型集合成立，差异候选则按实际整数运算精化并经 CPython 复核。动态移位只展开 0..63，范围外也保留未覆盖，负移位产生 ValueError。不会把这些边界偷偷加入输入假设。

新增只读 `dict[int,int]` 输入，可查询整数键、读取值、与有限字典比较，缺键产生 KeyError。不支持任意输入字典的长度、迭代、修改和跨辅助函数传递。字典反例保留实际观察键及有限字典比较的见证，并转成真实 CPython 字典复核。新建局部字典允许字面整数键的写入，拒绝可变别名；模块集合和字典保持只读。

```sh
.venv/bin/python semdiff.py before.py after.py --function f --type 'd=dict[int,int]'
.venv/bin/python semdiff.py before.py after.py --function f --files-json '{"tmp.txt":null}'
```

`files={"tmp.txt": None}` 表示初始文件缺失，`files={"tmp.txt": "4\n"}` 表示初始 ASCII 内容。文件名只能是显式声明的 basename。支持入口函数中的 open(r/w)、os.path.exists、readline、write、close；读取符号化写入、同文件同时打开多个句柄及辅助函数中的文件操作会被拒绝。分析不访问真实文件，反例和导出测试在全新临时目录初始化快照。这里只比较返回类型/值或异常类别，不证明最终文件内容及 stdout 相同。

简单类仅覆盖单参数构造后由同一字段提供 `__len__` 的固定形状，以及经过 AST 形状核对的旧式 has_key 字典子类。已知 PyExZ3 symbolic/concrete 装饰器仅附加元数据，按其实际运行语义移除，不把初始种子当作参数固定值。一般类、任意装饰器和动态导入仍不支持。

`int(a / b)` 限定为不超过 2**52 的正二次幂常量除数。小整数精确编码，大整数使用带正确舍入性质和精确 OverflowError 边界的保守模型；候选差异再用 CPython 数值精化。它不代表通用浮点支持。常量十进制文本的 int 转换按本机 CPython 核对，包括空白及非法文本异常。

## 归纳内核与抽象精化

两个二进制 GCD 内核在完整 AST 形状匹配、非负整数前提成立且没有生成器/推导式隐式帧时使用归纳摘要，名字可变化，代码行为不能变化。检查递推、自然数递减、循环不变式和缩放关系，并导出 SMT-LIB 义务供独立重查；改坏代码或证明失败时回退普通执行。它不是对任意递归函数的自动证明。

GCD 摘要保留 CPython 可能出现的 RecursionError。能证明栈安全的输入使用正常结果；其余输入保留资源异常的保守分支。超大输入的 OverflowError 和 RecursionError 均已有真实子进程复核证据。递归栈限额在重放和导出测试中固定为分析时的值。

抽象采用“证明可保守，差异必须具体”的规则。精化时先固定候选输入，避免不断更换整数而绕开已知事实；局部不可满足只排除该候选，不能冒充全域证明。达到 128 轮精化上限或无法精确物化资源/数值模型时返回 unknown。MemoryError、宿主机物理内存等一般系统资源仍不属于数学整数语义。

## 对抗性复核与已修复问题

[模型复核报告](results/REVIEW.md) 记录了一处已修复的错误等价：直接递归调用与生成器内调用在栈边界附近可表现不同，先前的资源摘要漏掉了隐式帧上下文。现在这些上下文回退普通有界分析，辅助函数缓存也区分上下文；未能覆盖时返回 incomplete/unknown。原五个案例不含该上下文，完成结果仍需完整流水线重新核查。数值复核同时使用正确常量与错误常量，后者必须经 CPython 反例重放，以防仅做等价正对照漏掉问题。


本轮还修复了类型与验证链路的问题：min/max 保留布尔返回类型，无法准确表示的混合类型 min/max、布尔 sum 初值及布尔列表明确返回 unsupported；嵌套返回值在重放及独立导出测试中递归核对类型。差异输入必须通过原版本的原始约束和声明类型域，并确认两次真实执行确实不同。模块级重绑定内建命名空间、sys/os 及直接属性写入也明确拒绝，避免模型使用失效的内建语义。细节及有限验证范围见 [复核报告](results/REVIEW.md)。
