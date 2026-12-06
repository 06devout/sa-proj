# 五个未完成案例的进一步处理

调用深度保持 8，原始文件哈希和输入约束 True 均不变。
cseppento3 在多轮总预算 30 秒内仅增长循环上限到 128，单查询 1000ms、状态 2000、调用 8 保持固定；其他案例通过语义抽象精化或经过归纳义务检查的内核摘要完成。
原样自比较只测量支持与覆盖；另外与独立重构版本比较，并检测人为错误结果。

| 案例 | 原因与处理 | 循环预算 | 完成 | 独立版本 | 错误版本 |
|---|---|---:|---|---|---|
| cseppento3 | 有限循环含 continue/break，16 次不足；同域重试并由覆盖查询证明无遗漏 | 128 | equivalent | equivalent | different + replay |
| fp | 加入大整数正确舍入的保守抽象、精确溢出界和数值反例精化 | 16 | equivalent | equivalent | different + replay |
| gcd | 递归/迭代内核 AST 形状核对、归纳证明及真实递归栈异常 | 16 | equivalent | equivalent | different + replay |
| hashval | 任意精度纯位运算抽象与精确数值候选精化，替代 64 位截断 | 16 | equivalent | equivalent | different + replay |
| logical_op | 共享纯位运算表达式保留重复条件关联，无界域无需 64 位前提 | 16 | equivalent | equivalent | different + replay |

```json
{
  "previously_unfinished": 5,
  "now_complete": 5,
  "non_reflexive_equivalence_checks": 5,
  "validated_mutation_checks": 5,
  "call_bound": 8,
  "original_input_constraints_unchanged": true,
  "runtime_exception_examples": 2
}
```

FP 与 GCD 的原始 CPython 程序分别在超大输入上产生 OverflowError、RecursionError，边界证据保存在 completion.json；这些错误没有被改写为正常结果。
位运算/舍入采用保守的确定性函数抽象，UNSAT 在更大模型域成立时可证明真实程序等价；SAT 候选需数值精化和 CPython 复核，精化预算用尽返回 unknown。
GCD 摘要只用于完整 AST 形状匹配、整数非负前提成立且无生成器/推导式隐式帧的两个内核；源代码变异不匹配时回退普通执行。证书义务独立重查。递归栈安全区间外保留可能的 RecursionError，不宣称对任意大整数都返回 OK。
全部比较仍只观察返回类型/值或异常类别，不比较 stdout、异常消息与最终文件内容。
