"""细纲审核（写正文前的花钱前把关）：审 → 自动修一轮 → 复审 → 意见注入写作。

回归背景：细纲错了改一句话，正文错了重写一章。2026-11-06 对标文章的
「花钱前审核 gate」在短剧侧落地后，小说侧补上细纲→正文之间的这道闸。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from src.novel_writer.core.workflow import builtin_steps as bs
from src.novel_writer.core.workflow.constants import (
    POST_CHAPTER_PERIODIC_IDS,
    PRE_CHAPTER_PERIODIC_IDS,
)
from src.novel_writer.core.workflow.context import ContextBuilder
from src.novel_writer.core.workflow.definition import WorkflowStep, _CYCLE_STEPS


def make_outline(nums: range) -> str:
    parts = ["# 全书章节细纲"]
    for i in nums:
        parts.append(
            f"## 第{i}章 标题{i}\n"
            f"- 事件：第{i}章事件\n"
            f"- 转折/冲突：第{i}章冲突\n"
            f"- 章末钩子：第{i}章钩子"
        )
    return "\n\n".join(parts) + "\n"


PASS_JSON = '{"verdict": "pass", "issues": []}'
ISSUES_JSON = (
    '{"verdict": "issues", "issues": ['
    '{"problem": "反派没有铺垫就出场", "fix": "事件里补一笔预告"}, '
    '{"problem": "密钥凭空出现", "fix": "写明来源"}]}'
)


def fixed_section(n: int = 3) -> str:
    return (
        f"## 第{n}章 标题{n}\n"
        f"- 事件：第{n}章事件（反派已在第{n-1}章预告登场）\n"
        f"- 转折/冲突：第{n}章冲突（密钥取自上章遗留）\n"
        f"- 章末钩子：第{n}章钩子"
    )


class ScriptedAgent:
    """按队列逐次返回内容；记录每次 prompt 供断言。"""

    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.calls: list[str] = []
        self.title = "审稿"

    def clear_history(self):
        pass

    async def run(self, prompt, **kwargs):
        self.calls.append(prompt)

        class R:
            pass

        r = R()
        r.content = self.responses.pop(0) if self.responses else ""
        r.usage = {"total_tokens": 10}
        return r


def make_runner(tmp_path: Path, agent: ScriptedAgent):
    (tmp_path / "planning").mkdir(parents=True, exist_ok=True)
    (tmp_path / "chapters").mkdir(exist_ok=True)
    (tmp_path / "review").mkdir(exist_ok=True)
    (tmp_path / "planning" / "章节细纲.md").write_text(make_outline(range(1, 8)), encoding="utf-8")

    class FakeRunner:
        project_dir = tmp_path
        project_info = {"target_chapters": 20}
        _stop = False
        on_step_start = None
        on_step_end = None
        agents = {}

        def find_agent(self, skill):
            return agent

    return FakeRunner(), agent


def make_step() -> WorkflowStep:
    return WorkflowStep(id="outline_review", needs="剧情审查")


def report_path(tmp_path: Path, n: int = 3) -> Path:
    return tmp_path / "review" / f"细纲审核_第{n}章.md"


# ── 审核通过 ──


def test_review_pass_writes_report_and_keeps_outline(tmp_path):
    runner, agent = make_runner(tmp_path, ScriptedAgent([PASS_JSON]))
    original = (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8")

    asyncio.run(bs._run_outline_review(runner, make_step(), 3))

    assert (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8") == original
    report = report_path(tmp_path).read_text(encoding="utf-8")
    assert "通过（无实质问题）" in report
    assert "<!-- outline_digest:" in report
    # 报告指纹应与本章条目一致
    _, sections = bs.parse_outline_sections(original)
    assert bs._outline_section_digest(sections[3]) in report
    assert len(agent.calls) == 1


# ── 发现问题 → 自动修一轮 → 复审 ──


def test_issues_fixed_and_recheck_pass(tmp_path):
    runner, agent = make_runner(
        tmp_path, ScriptedAgent([ISSUES_JSON, fixed_section(), PASS_JSON]))

    asyncio.run(bs._run_outline_review(runner, make_step(), 3))

    _, sections = bs.parse_outline_sections(
        (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8"))
    assert "反派已在第2章预告登场" in sections[3]
    # 其他章节不受影响
    assert "第4章事件" in sections[4]
    report = report_path(tmp_path).read_text(encoding="utf-8")
    assert "已自动修订并复审通过" in report
    # 修复后的指纹落进报告
    assert bs._outline_section_digest(sections[3]) in report
    # 三次调用：审 → 修 → 复审
    assert len(agent.calls) == 3
    # 修复提示词带审核意见与衔接上下文
    assert "反派没有铺垫就出场" in agent.calls[1]


def test_recheck_still_issues_recorded(tmp_path):
    runner, agent = make_runner(
        tmp_path, ScriptedAgent([ISSUES_JSON, fixed_section(), ISSUES_JSON]))

    asyncio.run(bs._run_outline_review(runner, make_step(), 3))

    report = report_path(tmp_path).read_text(encoding="utf-8")
    assert "已自动修订，仍有问题" in report
    assert "- 反派没有铺垫就出场" in report


def test_fix_garbage_keeps_outline_and_issues(tmp_path):
    runner, agent = make_runner(tmp_path, ScriptedAgent([ISSUES_JSON, "我看了一下，没有问题"]))
    original = (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8")

    asyncio.run(bs._run_outline_review(runner, make_step(), 3))

    assert (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8") == original
    report = report_path(tmp_path).read_text(encoding="utf-8")
    assert "发现问题（写作时按意见规避）" in report
    assert "- 密钥凭空出现" in report


def test_review_non_json_writes_nothing(tmp_path):
    runner, agent = make_runner(tmp_path, ScriptedAgent(["让我想想……"]))
    original = (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8")

    asyncio.run(bs._run_outline_review(runner, make_step(), 3))

    assert (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8") == original
    assert not report_path(tmp_path).exists()
    assert len(agent.calls) == 1


# ── 指纹跳过 / 重审 ──


def test_unchanged_outline_skips_second_review(tmp_path):
    runner, agent = make_runner(tmp_path, ScriptedAgent([PASS_JSON]))
    step = make_step()
    asyncio.run(bs._run_outline_review(runner, step, 3))
    assert len(agent.calls) == 1

    asyncio.run(bs._run_outline_review(runner, step, 3))
    assert len(agent.calls) == 1  # 细纲未变，不再调用


def test_changed_outline_reruns_review(tmp_path):
    runner, agent = make_runner(tmp_path, ScriptedAgent([PASS_JSON, PASS_JSON]))
    step = make_step()
    asyncio.run(bs._run_outline_review(runner, step, 3))

    text = (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8")
    (tmp_path / "planning" / "章节细纲.md").write_text(
        text.replace("第3章事件", "第3章事件（改）"), encoding="utf-8")

    asyncio.run(bs._run_outline_review(runner, step, 3))
    assert len(agent.calls) == 2


def test_missing_section_skips(tmp_path):
    runner, agent = make_runner(tmp_path, ScriptedAgent([PASS_JSON]))

    asyncio.run(bs._run_outline_review(runner, make_step(), 99))

    assert agent.calls == []
    assert not report_path(tmp_path, 99).exists()


# ── 工作流装配 ──


def test_outline_review_in_cycle_before_chapter():
    ids = [s["id"] for s in _CYCLE_STEPS]
    assert "outline_review" in ids
    assert ids.index("outline_review") < ids.index("chapter")
    step = next(s for s in _CYCLE_STEPS if s["id"] == "outline_review")
    assert step["every"] == 1 and step["optional"] and step["model"] == "fast"


def test_outline_review_is_pre_chapter():
    """审核必须在写正文**之前**触发；漏声明会被 runner 默认排到章后。"""
    assert "outline_review" in PRE_CHAPTER_PERIODIC_IDS
    assert "outline_review" not in POST_CHAPTER_PERIODIC_IDS


# ── 写作上下文注入 ──


def test_review_pass_not_injected(tmp_path):
    runner, _ = make_runner(
        tmp_path, ScriptedAgent([ISSUES_JSON, fixed_section(), PASS_JSON]))
    asyncio.run(bs._run_outline_review(runner, make_step(), 3))

    builder = ContextBuilder(tmp_path, {"title": "测试书"})
    prompt = builder.build([], 3, step_id="chapter")
    assert "=== 细纲审核意见 ===" not in prompt  # 复审已通过，无残留意见


def test_review_issues_injected_into_chapter_context(tmp_path):
    make_runner(tmp_path, ScriptedAgent([]))
    _, sections = bs.parse_outline_sections(
        (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8"))
    report_path(tmp_path).write_text(
        "# 细纲审核 · 第3章\n\n"
        f"<!-- outline_digest: {bs._outline_section_digest(sections[3])} -->\n\n"
        "## 结论\n已自动修订，仍有问题（写作时按意见规避）\n\n"
        "## 问题清单\n- 密钥凭空出现（建议：写明来源）\n",
        encoding="utf-8",
    )
    builder = ContextBuilder(tmp_path, {"title": "测试书"})
    prompt = builder.build([], 3, step_id="chapter")
    assert "=== 细纲审核意见 ===" in prompt
    assert "密钥凭空出现" in prompt


def test_stale_report_not_injected(tmp_path):
    make_runner(tmp_path, ScriptedAgent([]))
    # 报告指纹与当前细纲条目不一致 → 视为过时，不注入
    report_path(tmp_path).write_text(
        "# 细纲审核 · 第3章\n\n"
        "<!-- outline_digest: " + "0" * 64 + " -->\n\n"
        "## 结论\n发现问题\n\n## 问题清单\n- 过时的意见\n",
        encoding="utf-8",
    )
    builder = ContextBuilder(tmp_path, {"title": "测试书"})
    prompt = builder.build([], 3, step_id="chapter")
    assert "细纲审核意见" not in prompt


def test_other_steps_not_injected(tmp_path):
    make_runner(tmp_path, ScriptedAgent([]))
    _, sections = bs.parse_outline_sections(
        (tmp_path / "planning" / "章节细纲.md").read_text(encoding="utf-8"))
    report_path(tmp_path).write_text(
        "# 细纲审核 · 第3章\n\n"
        f"<!-- outline_digest: {bs._outline_section_digest(sections[3])} -->\n\n"
        "## 结论\n发现问题\n\n## 问题清单\n- 某问题\n",
        encoding="utf-8",
    )
    builder = ContextBuilder(tmp_path, {"title": "测试书"})
    assert "细纲审核意见" not in builder.build([], 3, step_id="polish")
    assert "细纲审核意见" not in builder.build([], 3, step_id="sim")
