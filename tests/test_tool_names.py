"""
工具名冲突 / 保留名 fail-closed 测试（五问 2026-12-04 第 3 条复现的静默降级）。

复现过的两个坑：
  * 用户工具叫 `tool_search`：`_execute` 里内部实现优先，用户工具**永远不执行**
    （实测：模型连调 25 轮、stop=turn_budget，用户工具调用次数 0）；
  * 用户工具叫 `load_skill`：下一行 `self.tools["load_skill"] = ...` 静默覆盖。
两者都属"静默降级"，构造期必须报错而不是运行时才发现。
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent_loop import Agent, Tool


def tool(name, writes=False):
    return Tool(name, "d", {"type": "object", "properties": {}}, lambda a: "ok", writes=writes)


class FakeClient:
    def create(self, *, model, max_tokens, system, tools, messages):
        raise AssertionError("构造期就该被拒绝，不应该跑到模型调用")


class TestReservedToolNames(unittest.TestCase):
    def test_tool_search_name_rejected(self):
        with self.assertRaises(ValueError) as cm:
            Agent(system="s", tools=[tool("tool_search")], client=FakeClient())
        self.assertIn("tool_search", str(cm.exception))

    def test_load_skill_name_rejected_when_skills_present(self):
        d = tempfile.mkdtemp(prefix="skills-")
        os.makedirs(os.path.join(d, "s1"))
        with open(os.path.join(d, "s1", "SKILL.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: s1\ndescription: d\n---\nbody\n")
        with self.assertRaises(ValueError) as cm:
            Agent(system="s", tools=[tool("load_skill")], client=FakeClient(), skills_dir=d)
        self.assertIn("load_skill", str(cm.exception))

    def test_duplicate_tool_names_rejected(self):
        with self.assertRaises(ValueError) as cm:
            Agent(system="s", tools=[tool("a"), tool("a")], client=FakeClient())
        self.assertIn("a", str(cm.exception))

    def test_ordinary_names_still_work(self):
        # 反证：不冲突的名字不应被误伤（构造成功即可，不跑模型）
        Agent(system="s", tools=[tool("lookup"), tool("publish", writes=True)],
              client=FakeClient(), approve=lambda t, a: False)
        # 没有 skills 时 load_skill 不是保留名，允许用户自定义
        Agent(system="s", tools=[tool("load_skill")], client=FakeClient())


if __name__ == "__main__":
    unittest.main()
