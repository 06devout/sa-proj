# PyExZ3 外部符号执行测试集

完整纳入固定提交 test/ 直属的所有 Python 文件，不含子目录。原始源码逐字节保存并核对 SHA256，默认调用深度为 8。保留自动推断、全整数投影两组审计；另按装饰器声明为 decorator_dict 指定只读 dict[int,int] 域，为 filesys 明确声明 tmp.txt 初始不存在。三组结果分别列出，整数投影不等于字典域。
原始无界自比较仅测量前端支持和覆盖完整性，不作为语义正确性证据。对能进入符号分析的函数，使用独立 CPython 执行构建完整有限域查找表，要求证明等价，并检测第一行结果变异，反例必须实际执行验证。
有限域按参数数量统一确定：单参数采用包含负数、分支阈值和 2**32 的 23 个固定值，双参数取 {-2,-1,0,1,2,5,10}，3 个参数取 {-1,0,1}，4 个以上取 {-1,0}。原始无界审计未完成时，各参数统一改用 {-2,-1,0,1,2} 的完整笛卡尔积单独验证，未完成结果继续列出。固定预算审计有 3 秒总上限。仍未完成时另记录最多 30 秒的循环预算重试，循环上限依次为 16/32/64/128，调用上限固定为 8、序列上限固定为 16。每次查找表比较上限为 15 秒，使用该案例的实际循环预算。没有收紧原始输入约束。字典案例使用空字典及键 42 分别取 {-2,-1,0,1,2,6} 的字典，完整限定其键集和取值。没有将有限域结果推广到所有输入。

```json
{
  "files": 49,
  "inferred_audit": {
    "unsupported": 15,
    "equivalent": 33,
    "incomplete": 1
  },
  "integer_domain_audit": {
    "equivalent": 46,
    "incomplete": 1,
    "unsupported": 2
  },
  "fixed_budget_declared_domain_audit": {
    "equivalent": 48,
    "incomplete": 1
  },
  "declared_domain_audit": {
    "equivalent": 49
  },
  "functions_cross_checked": 49,
  "cpython_rows": 1538,
  "verified_cpython_rows": 1538,
  "comparisons": 98,
  "additional_file_environments": 4,
  "additional_environment_rows": 36,
  "additional_environment_comparisons": 8,
  "finite_unfinished": [],
  "baseline": {
    "files": 49,
    "inferred_audit": {
      "unsupported": 26,
      "equivalent": 23
    },
    "integer_domain_audit": {
      "equivalent": 28,
      "unsupported": 21
    },
    "functions_cross_checked": 28,
    "cpython_rows": 925,
    "comparisons": 56
  }
}
```

| 文件 | 自动推断 | 整数投影 | 声明域审计 | 独立核查 | 声明域未完成/拒绝原因 |
|---|---|---|---|---:|---|
| abs_test.py | unsupported | equivalent | equivalent | 2 |  |
| andor.py | unsupported | equivalent | equivalent | 2 |  |
| arrayindex2.py | unsupported | equivalent | equivalent | 2 |  |
| bad_eq.py | equivalent | equivalent | equivalent | 2 |  |
| bignum.py | unsupported | equivalent | equivalent | 2 |  |
| binary_search.py | unsupported | equivalent | equivalent | 2 |  |
| bitwidth.py | equivalent | equivalent | equivalent | 2 |  |
| complex.py | unsupported | equivalent | equivalent | 2 |  |
| cseppento1.py | equivalent | equivalent | equivalent | 2 |  |
| cseppento2.py | equivalent | equivalent | equivalent | 2 |  |
| cseppento3.py | incomplete | incomplete | equivalent | 2 |  |
| decorator.py | equivalent | equivalent | equivalent | 2 |  |
| decorator_dict.py | equivalent | unsupported | equivalent | 2 |  |
| diamond.py | equivalent | equivalent | equivalent | 2 |  |
| dict.py | unsupported | equivalent | equivalent | 2 |  |
| dictionary.py | unsupported | equivalent | equivalent | 2 |  |
| elseif.py | equivalent | equivalent | equivalent | 2 |  |
| expand.py | equivalent | equivalent | equivalent | 2 |  |
| expressions.py | equivalent | equivalent | equivalent | 2 |  |
| filesys.py | unsupported | unsupported | equivalent | 2 |  |
| fp.py | unsupported | equivalent | equivalent | 2 |  |
| gcd.py | equivalent | equivalent | equivalent | 2 |  |
| hashval.py | equivalent | equivalent | equivalent | 2 |  |
| len_test.py | equivalent | equivalent | equivalent | 2 |  |
| list.py | unsupported | equivalent | equivalent | 2 |  |
| logical_op.py | equivalent | equivalent | equivalent | 2 |  |
| loop.py | equivalent | equivalent | equivalent | 2 |  |
| many_branches.py | equivalent | equivalent | equivalent | 2 |  |
| maxtest.py | equivalent | equivalent | equivalent | 2 |  |
| mod.py | equivalent | equivalent | equivalent | 2 |  |
| modulo.py | equivalent | equivalent | equivalent | 2 |  |
| modulo2.py | equivalent | equivalent | equivalent | 2 |  |
| mult_assmt.py | unsupported | equivalent | equivalent | 2 |  |
| polyspace.py | unsupported | equivalent | equivalent | 2 |  |
| power.py | equivalent | equivalent | equivalent | 2 |  |
| power2.py | equivalent | equivalent | equivalent | 2 |  |
| powtest.py | equivalent | equivalent | equivalent | 2 |  |
| reverse.py | equivalent | equivalent | equivalent | 2 |  |
| set.py | unsupported | equivalent | equivalent | 2 |  |
| shallow_branches.py | equivalent | equivalent | equivalent | 2 |  |
| simple.py | equivalent | equivalent | equivalent | 2 |  |
| swap.py | equivalent | equivalent | equivalent | 2 |  |
| tuplecmp.py | unsupported | equivalent | equivalent | 2 |  |
| unnecessary_condition.py | equivalent | equivalent | equivalent | 2 |  |
| unnecessary_condition2.py | equivalent | equivalent | equivalent | 2 |  |
| unnecessary_condition3.py | equivalent | equivalent | equivalent | 2 |  |
| unnecessary_condition4.py | equivalent | equivalent | equivalent | 2 |  |
| weird.py | equivalent | equivalent | equivalent | 2 |  |
| whileloop.py | equivalent | equivalent | equivalent | 2 |  |

上游 expected_result 记录符号探索路径结果，可能重复，也可能明确承认覆盖不足（如 power.py），不能直接视为数学规范。本实验不把那些列表当成完整正确性 oracle。
归纳内核摘要保留递归栈异常，语义抽象的差异候选经精化和实际运行验证；文件系统案例只有在显式初始文件环境下支持，除初始缺失外，另核对 0、4、-4 及非法整数文本四个初始内容；独立 CPython 输入核查和反例复核均逐次在全新临时目录中执行；GCD 等预算耗尽结果保留为未完成，未计作正确性通过。print 只在明确的返回值/异常观察范围内支持，stdout 和最终文件内容不参与等价判断；原始无环境的文件系统审计仍保留拒绝状态。完整原始审计、有限域和验证反例见 pyexz3.json。
