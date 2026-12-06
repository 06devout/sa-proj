# 五项模型的对抗性复核

复核覆盖递归资源上下文、返回类型、反例重放及模块命名空间。以下分别记录发现的问题与验证范围。
原模型只记录显式函数调用深度，未记录生成器/推导式隐式帧。直接调用递归 GCD 与在生成器中调用同一函数，旧模型会误判 equivalent；实际 CPython 在栈边界附近可一边返回、一边抛 RecursionError。
为复现旧行为，审计脚本仅在受控故障注入时临时关闭新增上下文保护；该结果不是生产分析结果。真实反例及完整两版源码见 review.json。

修复后：生成器和推导式中不使用这些内核摘要，回退有界执行；辅助摘要缓存也区分隐式帧上下文，避免复用先前在普通调用位置生成的摘要。小范围输入仍能完成，无法覆盖的大范围保留 incomplete/unknown，不再误报等价。

本机反例使用 x=2**994，直接调用结果为 return，生成器结果为 RecursionError；阈值依本机 Python 栈限制动态发现，不硬编码为所有平台通用阈值。

另外对正确舍入/溢出边界、正负数、不同位宽做独立 CPython 数值核查，每个输入还比较错误常量作为负对照，要求实际重放确认差异，避免只做等价自比较。

```json
{
  "soundness_defects_reproduced": 1,
  "soundness_defects_fixed": 1,
  "numeric_points": 240,
  "equivalence_controls": 240,
  "validated_difference_controls": 240,
  "numeric_comparisons": 480,
  "float_points": 150,
  "bitwise_points": 90,
  "return_type_families_reproduced": 3,
  "return_type_families_fixed": 3,
  "return_type_counterexamples": 5,
  "nested_standalone_tests_passed": 2
}
```

本轮继续复核还发现 min/max、空 sum 布尔初值和布尔列表元素三类错误整数化；受控故障注入能重现 5 个错误等价，原始 CPython 类型观察均不同。现已保留可表示的布尔类型，混合类型 min/max、布尔 sum 初值和布尔列表返回明确拒绝，不再冒充整数等价。

嵌套元组/列表的重放和导出测试增加递归类型结构，解决 (True,) 与 (1,) 以及嵌套 tuple/list 被默认相等比较混淆的问题；两个独立导出测试均实际执行通过。反例还必须在原版本环境中通过原始输入约束，测试包含故障注入和不同版本全局常量的情况。

模块级重绑定 __builtins__、sys/os 或直接改写其属性会破坏建模前提，现明确拒绝。回归测试覆盖内建名称失效、模块被同名函数替换和模块属性写入，避免错误报告等价。反例同时检查显式输入约束和 ASCII/整数列表等隐式类型域。

这些新增数值检查是明确输入上的验证，不单独证明所有输入。原五项的完整比较、独立参考版本、错误结果检测和 SMT 义务另由完整验证流水线重新运行。
