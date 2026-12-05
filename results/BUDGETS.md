# 自动预算增长实验

每组比较的源码快照与输入约束保持不变。基线运行一次，自动模式最多运行四次。两种模式每组总墙钟预算均为 20 秒，初始 SMT 查询预算为 500 毫秒，其他深度参数采用默认值。
字符串案例使用具体的 24 字符输入，整数与列表案例使用表中给出的有限域。预算增加未对输入域增加限制。

| 案例 | 原输入约束 | 初始结果 | 自动结果 | 自动尝试次数 |
|---|---|---|---|---:|
| recursive_counter | `0 <= n <= 24` | incomplete | equivalent | 3 |
| HumanEval/55_fib | `0 <= n <= 10` | incomplete | equivalent | 2 |
| HumanEval/42_incr_list | `len(l) <= 24` | incomplete | equivalent | 2 |
| HumanEval/48_palindrome | `text == 'abcddcbaabcddcbaabcddcba'` | incomplete | equivalent | 2 |
| HumanEval/27_swapcase | `string == 'Ab aAb aAb aAb aAb aAb a'` | incomplete | equivalent | 2 |
| exponential_loop | `0 <= n <= 24` | incomplete | equivalent | 2 |
| already_complete | `True` | equivalent | equivalent | 1 |
| unbounded_control | `True` | incomplete | incomplete | 4 |

```json
{
  "cases": 8,
  "resolved_incomplete": 6,
  "remaining_incomplete": 1,
  "already_complete": 1
}
```

无界控制案例保留 incomplete，表明增长预算没有被当作输入假设或等价证明。原样 HumanEval 的无界审计与这里的有限域预算实验分别记录。
每次尝试的循环、调用、序列、单查询上限，未覆盖样例、实际耗时、停止原因及源码哈希保存在 budgets.json。
