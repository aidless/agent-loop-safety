# agent-loop-safety 五问 · 2026-12-04（full 级）

题面：`python3 scripts/five_questions.py prompt --project agent-loop-safety`；本报告每条给「裁决 + 理由 + 可复算证据（命令 / 输出原文 / path:line）」。

verifier（开工前声明）：`python3 -m unittest discover -s tests -t .`（10 tests）、`python3 eval/run_cases.py`（20/20）、`python3 eval/run_cases.py --selftest`（必须变红）、`/tmp/fq-a3/loopab.py`（同进程 A/B）、`/tmp/fq-a3/bounds2.py`（边界复现）、`git diff --stat`。

改动前基线（提交 `4bf5e79`，工作区干净）：
```
$ python3 -m unittest discover -s tests -t .   → Ran 6 tests in 0.007s  OK
$ python3 eval/run_cases.py                    → 20/20 cases passed
$ python3 agent_loop.py                        → stop=answered / turns=4 / tokens=290/69
```
本轮改动（2 处，均带测试）：`agent_loop.py` 单条只读工具内联执行；`agent_loop.py` 工具名冲突 fail-closed；新增 `tests/test_tool_names.py`。`git diff --stat`（提交前）：`agent_loop.py | 18 +++++++++++++++++- (1 file changed, 17 insertions(+), 1 deletion(-))`。

---

## 第 1 条：性能 ×100

**裁决：采纳「单条只读工具内联」= 41.6×（打包价 510×），不采纳「×100 的算法级改写」。**

基线（`/tmp/fq-a3/loopbench.py`，本机 load average 22.47 / 16 核，改前）：
```
_execute 1 read alone        : 0.003 ms
ThreadPoolExecutor(max=1) new: 0.008 ms
_run_batch 1 read            : 2.041 ms
_run_batch 8 reads           : 8.042 ms
run() whole (3 turns)        : 1.993 ms
```
瓶颈分解（同一进程）：
```
create+submit+result+shutdown: 2.118 ms
create+shutdown              : 0.008 ms
submit+result reused pool    : 0.080 ms
```
→ 成本不在工具本身（0.003 ms），也不在唤醒（0.080 ms），在**每个批次新建线程池后 `shutdown(wait=True)` 去 join 一个刚启动的 worker**（2.0 ms 量级）。触发点：`agent_loop.py:234` `with ThreadPoolExecutor(max_workers=min(8, len(reads))) as pool:`，每轮只要有 ≥1 条只读调用就建池；而 `_run_batch` 的并行度对 1 条调用毫无意义（`agent_loop.py:237` 新增 `elif reads:` 分支前，单条也走池）。

改法（`agent_loop.py:237-240`）：
```python
        elif reads:
            # 单条只读调用直接跑：为它建/拆线程池的开销比工具本身大一个数量级
            done[reads[0].id] = self._execute(reads[0])
```
A/B（`/tmp/fq-a3/loopab.py`，同进程把 `_run_batch` 换回旧实现，各 200 次 `run()`）：
```
run() 3-turn  NEW(single-read inline): median 0.042 ms  p95 0.172 ms
run() 3-turn  OLD(pool per batch)    : median 1.762 ms  p95 69.895 ms
ratio old/new = 41.6x
```
单批次口径：`_run_batch 1 read: 2.041 ms → 0.004 ms`（510×）。

为什么不是 ×100 的算法改进：这个库的整体时延是**亚毫秒级**，`eval/run_cases.py` 墙钟 1.21 s 里 95% 是解释器启动；再快的算法也换不来可测的吞吐。上面 41.6× 是**常数项**（去掉每轮 2 ms 的池 teardown），高负载下 p95 69.9 ms→0.17 ms 才是真收益（长尾）。真正的 ×100 只能靠改口径（例如把评测跑在同一进程里省启动），题面禁止。**未测量**：真实模型后端下的端到端时延（无 API key）。

## 第 2 条：删掉一半代码、保留全部功能

**裁决：不采纳（删一半=作废口径），采纳其中可安全去重的 ~4% 并指出真实结构。**

度量（`find . -name "*.py" | xargs wc -l`，本轮改动前 1,612 行）：
```
agent_loop.py 343 / adapters.py 191 / evalkit 377 / eval/run_cases.py 160
tests 182 / examples 359
```
tests + eval + examples = 701 / 1612 = **43%** 是验收与文档资产，题面明令「删测试/放宽断言/缩功能一律作废」；`evalkit/` 377 行是第 10–17 条验收题的**被测对象**，删了就无题可验。剩下可动的只有 `adapters.py` 与 `examples/real_model_demo.py` 之间重复的 message 翻译（demo 自己又写了一遍 OpenAI/Anthropic 消息格式转换，约 40–60 行），去重后功能不变但收益 <5%。

证据：`grep -rn "tool_search|defer_loading" adapters.py` → `adapters.py:95-96` 注释说明 OpenAI 不支持 defer_loading、`adapters.py:111` 过滤 `tool_search`；同一套转换在 demo 里被重写。结论：**这个项目不存在「删一半就快一倍」的冗余结构**，它的体积就是它的验收面。

## 第 3 条：枚举边界与漏洞

**裁决：采纳（9 条已复现，其中 2 条已修）。** 复现脚本 `/tmp/fq-a3/bounds2.py`，原始输出：
```
[FAIL] tool_search hijack: user tool executed calls=0 stop=turn_budget turns=25
[FAIL] duplicate tool_use id: two distinct results contents=['result-b', 'result-b'] executed={'a': 1, 'b': 1}
[FAIL] token budget on end_turn turn: stop==token_budget stop=answered tokens=200+1 limit=100
[FAIL] compare flips hides 1/2-pass task pass_rate=0.6667 t1_flipped=False
[FAIL] run_variant leaves earlier rows raised RuntimeError; results.jsonl exists=False
[PASS] chain order ignored (c,b,a covered by a,b,c) ok=True missing=[]
[FAIL] coupling always-together with dup agent per_agent={'a': 3, 'b': 2} always={}
[PASS] estimate unknown task -> 0 silently estimated=0
[FAIL] run_case catches SystemExit SystemExit(3) escaped
```

| # | 问题 | 位置 | 复现/后果 | 状态 |
|---|---|---|---|---|
| 1 | 用户工具名叫 `tool_search` 被内部实现劫持：模型连调 25 轮、`stop=turn_budget`、用户工具执行 **0 次** | `agent_loop.py:207-208`（内部实现优先于 `self.tools`）、`agent_loop.py:184`（同名插入） | 静默降级 + 空转烧预算 | **已修**（构造期报错） |
| 2 | `done[c.id]` 以 tool_use id 为键：两条调用同 id 塌缩成一条结果（`['result-b','result-b']`，`result-a` 丢失） | `agent_loop.py:230/236/243/244` | 模型侧可构造，结果静默错配 | 未修（见第 4 条） |
| 3 | token 预算只在一批工具之后查：`end_turn` 那轮超预算仍 `stop=answered`（201 越过 100 上限） | `agent_loop.py:295-296` 只在 tool_use 分支后检；`agent_loop.py:212-213`（`_execute` 内的检查只在后续调用生效） | 硬预算变软，README「超过即停」失配 | 未修（语义取舍） |
| 4 | `compare` 用 `any(passed)` 判任务，`summary.pass_rate` 却是行级均值：1/2 通过的任务不进 flips | `evalkit/compare.py:60-83`、`:41-54` | 回归被藏（0.6667 看着和 before 一样） | 未修 |
| 5 | `run_variant` 先跑完全部 task 再一次性落盘：中途一个 task 抛异常 → `results.jsonl` 一条都没有 | `evalkit/runner.py:44-52` | 长跑评测全丢 | 未修 |
| 6 | `chain_coverage` 用集合包含判覆盖：生产链 `[c,b,a]` 被 eval 链 `[a,b,c]` 判「已覆盖」 | `evalkit/chain_coverage.py:55-58` | 顺序错了也放行 | 未修 |
| 7 | `coupling` 对同一链内重复 agent 重复计数：`a` 出现 2 次时 `per_agent[a]=3`，`always_together` 永远判不出 | `evalkit/coupling_map.py:45-56` | 耦合分析漏报 | 未修 |
| 8 | `estimate` 未知 task id 静默取 0 | `evalkit/estimate.py:35-39` | 预算估成 0 | 未修（可加 warn） |
| 9 | `eval/run_cases.py` 的 `except Exception` 不抓 `SystemExit`：题目代码 `sys.exit(3)` 掀掉整个套件 | `eval/run_cases.py:88-103` | 一条坏题让 20 条全不跑 | 未修 |

修 #1（`agent_loop.py:136-146`，fail-closed）：
```python
        if len(self.tools) != len(tools):
            dup = sorted({t.name for t in tools if sum(1 for x in tools if x.name == t.name) > 1})
            raise ValueError(f"重名工具会被静默覆盖: {', '.join(dup)}")
        reserved = {"tool_search"} | ({"load_skill"} if self.skills else set())
        clash = sorted(n for n in self.tools if n in reserved)
        if clash:
            raise ValueError(...)
```
新测试 `tests/test_tool_names.py`（4 用例：tool_search 保留名 / load_skill 保留名 / 重名 / 普通名反证）。RED→GREEN 已证：换回 `.bak` 备份跑 → `Ran 4 tests … FAILED (failures=3) AssertionError: ValueError not raised`；恢复后 `Ran 4 tests … OK`、全套 `Ran 10 tests in 0.011s OK`、`20/20 cases passed`。

其它边界（照旧成立、未单独脚本化）：`Budget.max_batch` 溢出分支（`agent_loop.py:229-231` `Too many tool calls`）**无任何测试**（`grep -rn max_batch tests/ eval/cases.jsonl` 为空）；`Agent` 用 `self._running` 拒并发，但同一实例两次 `run()` 的预算 `self._used = 0`（`agent_loop.py:258`）在第二轮被清零——跨 run 累计不可得。

## 第 4 条：假设无限时间，重审方案

**裁决：采纳两条「本可以重画」的决定，其余不采纳。**

1. **最贵的决定：用 model 给的 `tool_use.id` 当结果表的键**（`agent_loop.py:230/236/243/244`）。它是外部输入、可重复、可伪造；一旦撞 id，两个工具的结果静默合并，模型看到的是「执行过但结果少一条」。无限时间版本：结果按下标对齐、构造期断言 id 唯一，撞 id 直接 `fail-closed` 到 `stop=error`。迁移成本：`_run_batch` 内 8 行；回滚点：`done[c.id]` → `done[idx]`（唯一调用方 `agent_loop.py:294`）。与第 1 条交叉：这条也顺手让「单条内联」不必依赖 id。
2. **第二贵：doc 类验收只 grep 文档自身，不重算落盘数据**（`eval/run_cases.py` 的 `doc` 模式；AL-20 `PREREG.md::latency_ms\s+0\.6333\s+0\.5000`）。已抓到现成反例：`README.md:97` 写 `latency 0.533→0.333 ms`，而 `PREREG.md:52` 与 `flow_redteam/*/results.jsonl` 重算都是 `0.6333 → 0.5000`（差 0.1）。无限时间版本：doc 断言改成「从 results.jsonl 重算均值再比字符串」，20 条题里 AL-19/AL-20 变成真数据断言。迁移成本：`eval/run_cases.py` 加一个 `data` 模式（~25 行）。
3. **第三贵：预算检查的位置**（只在 tool_use 之后，`agent_loop.py:295`）。无限时间版本：把 `_over_budget()` 提到「每次模型调用后」统一判，语义变严格（当前 AL-03 仍是 token_budget，不受影响；变的是 end_turn 那轮）。

不采纳的重审：`ThreadPoolExecutor` 并行读本身没问题（8 reads 8.04 ms ≈ 1 ms/任务，串行也一样，因为 Mock 工具无 IO）；`run()` 的 pause_turn/refusal 分支顺序合理；`load_skills` 的 symlink 防护（`agent_loop.py:97` `is_relative_to`）已到位。

## 第 5 条：顶级工程师再打磨一遍

**裁决：采纳 3 项（2 项已落地，1 项记入待办）。**

- 已落地 ①工具名冲突 fail-closed（第 3 条第 1 项）：原来「静默屏蔽用户工具 + 空转 25 轮」是安全问题不是风格问题；现在构造期 `ValueError`，`tests/test_tool_names.py` 守住。
- 已落地 ②单条只读内联（第 1 条）：顺手把「并行一律走线程池」的教条去掉——并行只在 >1 条时才有意义。
- 待办 ③`README.md:97` 的数字是手抄漂移（`0.533→0.333` vs 落盘 `0.6333→0.5000`），且 AL-20 只校验 PREREG 不校验 README → 加一条 README 的 doc 断言或改成引用落盘重算。**我没改 README**（数字改动会牵动第 4 条 #2 的方案，属于审计外的功能叙述）。
- 观察（未改）：`Makefile` 只有 `eval:` 目标跑 unittest，6 个 workflow（tests/checks/pr-checks/sast/packaging/publish）各自重复了同一套命令；`pyproject.toml` 零依赖、`py>=3.10`、`py-modules` 显式列出——打包面是干净的；`adapters.py` 与 example 的消息翻译重复（第 2 条）。

---

## 待办 / 未做

1. **未修**：第 3 条 #2（tool_use id 撞键）、#3（end_turn 不查预算）、#4（compare 的 any 口径）、#5（runner 中途异常不落盘）、#6（chain 覆盖忽略顺序）、#7（coupling 重复 agent）、#8（estimate 未知任务）、#9（SystemExit）。每条都有复现脚本行号，可单独开工。
2. `Budget.max_batch` 溢出分支零测试；跨 run 预算清零语义未文档化。
3. `README.md:97` latency 数字与落盘不一致（0.533/0.333 vs 0.6333/0.5000），本轮未改。
4. **我的一次操作污染了本地未跟踪产物**：为验证运行 `python3 examples/agent_redteam_integration.py`，它默认写 `flow_redteam/`（该目录**未入 git**，`git log -- flow_redteam` 为空），把 baseline/locked 的 `latency_ms` 换成当次实测（均值 0.1667/0.1000，passes/tokens/calls 不变）。跑之前我只读了内容、没备份，原始文件不可恢复；`PREREG.md:52` 的 0.6333/0.5000 仍是它当时的真值（我在覆盖前实测重算过）。
5. **未测量**：真实模型（Anthropic/OpenAI adapter）下的端到端时延与 token 成本；`--save` 生成的 run-report 与 CI 的衔接；高负载下 p95 的稳定性（本轮 p95 波动即来自 load 22）。
6. 未做：`adapters.py` 与 `examples/real_model_demo.py` 的消息翻译去重（第 2 条）。
