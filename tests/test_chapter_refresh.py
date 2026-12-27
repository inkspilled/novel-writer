"""章级过期产物可控重算（chapter_refresh）的回归测试。

全部使用临时项目与本地假数据，不联网、不调用真实 LLM。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os

import pytest

from src.novel_writer.core import project_io
from src.novel_writer.core.agents.base import AgentConfig, BaseAgent
from src.novel_writer.core.llm.base import LLMResponse
from src.novel_writer.core.workflow.builtin_steps import BUILTIN_STEP_HANDLERS
from src.novel_writer.core.workflow.chapter_refresh import (
    RefreshOutcome,
    refresh_chapter_artifacts,
)
from src.novel_writer.core.workflow.digest import digest_path, load_digest, save_digest
from src.novel_writer.core.workflow.freshness import chapter_artifacts_stale

BASE_TIME = 1_700_000_000.0
OLD_TIME = BASE_TIME
BODY_TIME = BASE_TIME + 100.0
TITLE = "起点"
OLD_BODY = "# 第1章 起点\n\n旧正文，已经被改写过。"
BODY = (
    "# 第1章 起点\n\n"
    "他推开门，看见院子里的灯还亮着。\n\n"
    "“谁？”他问。\n"
)
DIGEST_SUMMARY = "## 第1章 起点 概要\n- **地点**：院子\n- **承接点**：灯下有人"
NEW_SUMMARY = "## 第1章 起点 新概要\n\n- **地点**：院门口"
NEW_PROOFREAD = "## 新校对报告\n\n未发现明显错别字、语法或标点问题。"
PROJECT_INFO = {
    "title": "测试书",
    "genre": "玄幻",
    "narrative_voice": "平实",
    "meme_level": "少",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write(path, text, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _artifact_files(root):
    return {
        "digest": digest_path(root, 1),
        "summary": project_io.chapter_summary_path(root, 1, TITLE),
        "outline": root / "chapters" / f"1_{TITLE}.outline.md",
        "quality_check": root / "review" / "质量检查_第1章.md",
        "proofread": root / "review" / "校对报告_第1章.md",
    }


def _snapshot(root):
    return {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _make_project(root):
    """正文更新、旧 digest 指纹对不上、其余四份旧产物 mtime 早于正文。"""
    (root / "planning").mkdir(parents=True, exist_ok=True)
    _write(root / "meta.json", json.dumps(PROJECT_INFO, ensure_ascii=False), OLD_TIME)
    _write(root / "planning" / "人物设定.md", "# 人物设定\n## 林风\n主角，谨慎。\n", OLD_TIME)
    _write(root / "planning" / "章节细纲.md", "# 章节细纲\n第1章：起点。\n", OLD_TIME)
    body = root / "chapters" / f"1_{TITLE}.txt"
    _write(body, OLD_BODY, OLD_TIME)
    _write(root / "chapters" / f"1_{TITLE}.summary.md", "# 旧概要\n\n旧概要内容。\n", OLD_TIME)
    _write(root / "chapters" / f"1_{TITLE}.outline.md", "# 旧细纲\n\n旧细纲内容。\n", OLD_TIME)
    _write(root / "review" / "质量检查_第1章.md", "# 旧质量检查\n\n旧报告内容。\n", OLD_TIME)
    _write(root / "review" / "校对报告_第1章.md", "# 旧校对报告\n\n旧校对内容。\n", OLD_TIME)
    old_digest = {
        "summary": "## 第1章 起点 旧概要\n\n旧 digest 概要。",
        "world": {},
        "percept": {"events": []},
        "memory": {"open_loops": []},
        "_chapter": 1,
        "_source": "chapter_digest",
        "_content_hash": _sha(OLD_BODY),
    }
    _write(digest_path(root, 1), json.dumps(old_digest, ensure_ascii=False), OLD_TIME)
    # 正文被改过：digest 指纹过期（hash），其余旧产物 mtime 早于正文（mtime）。
    _write(body, BODY, BODY_TIME)
    assert [item["kind"] for item in chapter_artifacts_stale(root, 1)] == [
        "digest", "summary", "outline", "quality_check", "proofread",
    ]
    return root


def _run(root, *, agents=None, kinds=None, project_info=PROJECT_INFO, log=None):
    return asyncio.run(
        refresh_chapter_artifacts(root, project_info, agents, 1, kinds, log=log)
    )


def _new_digest_payload():
    return {
        "summary": DIGEST_SUMMARY,
        "world": {},
        "percept": {"events": []},
        "memory": {"open_loops": []},
        "_content_hash": _sha(BODY),
    }


def _install_success_handlers(monkeypatch, calls):
    """模拟三个需要 LLM 的 handler 成功写盘；并确认旧文件已被移走（否则会跳过）。"""

    async def digest_handler(runner, step, n):
        calls.append("digest")
        save_digest(runner.project_dir, n, _new_digest_payload())

    async def summary_handler(runner, step, n):
        calls.append("summary")
        path = project_io.chapter_summary_path(runner.project_dir, n, TITLE)
        assert not path.exists(), "旧概要应先被移走，handler 才会重写"
        project_io.write_md(path, NEW_SUMMARY)

    async def proofread_handler(runner, step, n):
        calls.append("proofread")
        path = runner.project_dir / "review" / f"校对报告_第{n}章.md"
        assert not path.exists(), "旧校对报告应先被移走，handler 才会重写"
        project_io.write_md(path, NEW_PROOFREAD)

    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, "chapter_digest", digest_handler)
    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, "chapter_summary", summary_handler)
    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, "proofread", proofread_handler)


# ── quality_check：纯本地规则，不需要 agent ──


def test_quality_check_only_without_agents_refreshes_report(tmp_path):
    root = _make_project(tmp_path)
    paths = _artifact_files(root)
    report_path = paths["quality_check"]
    others = {k: _snapshot(root)[str(paths[k].relative_to(root))] for k in
              ("digest", "summary", "outline", "proofread")}

    outcome = _run(root, agents=None, kinds=["quality_check"])

    assert isinstance(outcome, RefreshOutcome)
    assert outcome.chapter == 1
    assert outcome.requested == ["quality_check"]
    assert outcome.refreshed == ["quality_check"]
    assert outcome.skipped == []
    assert outcome.errors == {}
    assert outcome.remaining == []
    assert outcome.ok is True

    report = report_path.read_text(encoding="utf-8")
    assert "质量检查报告" in report
    assert "总分" in report
    assert "旧质量检查" not in report
    assert report_path.stat().st_mtime > BODY_TIME

    stale_after = [item["kind"] for item in chapter_artifacts_stale(root, 1)]
    assert "quality_check" not in stale_after
    assert stale_after == ["digest", "summary", "outline", "proofread"]

    snapshot = _snapshot(root)
    for kind in ("digest", "summary", "outline", "proofread"):
        rel = str(paths[kind].relative_to(root))
        assert snapshot[rel] == others[kind], f"{kind} 不应被 quality_check-only 重算触碰"
    assert list(root.rglob("*.stale.bak*")) == []
    assert not (root / "workflow.json").exists()

    notes = "\n".join(outcome.notes)
    assert "质量检查" in notes
    assert "新鲜度校验通过" in notes
    data = outcome.to_dict()
    assert data == {
        "chapter": 1,
        "requested": ["quality_check"],
        "refreshed": ["quality_check"],
        "skipped": [],
        "errors": {},
        "remaining": [],
        "notes": list(outcome.notes),
        "ok": True,
    }
    json.dumps(data, ensure_ascii=False)


def test_quality_check_only_never_dispatches_other_handlers(tmp_path, monkeypatch):
    root = _make_project(tmp_path)
    called = []

    def fail(name):
        async def _handler(runner, step, n):
            called.append(name)
            raise AssertionError(f"不应调用 {name}")

        return _handler

    for step_id in ("chapter_digest", "chapter_summary", "proofread"):
        monkeypatch.setitem(BUILTIN_STEP_HANDLERS, step_id, fail(step_id))

    outcome = _run(root, agents=None, kinds=["quality_check"])

    assert called == []
    assert outcome.ok is True
    assert outcome.refreshed == ["quality_check"]


# ── outline / 未知 kind / 多选的边界 ──


def test_outline_only_is_skipped_and_ok(tmp_path):
    root = _make_project(tmp_path)
    before = _snapshot(root)

    outcome = _run(root, agents=None, kinds=["outline"])

    assert outcome.chapter == 1
    assert outcome.requested == ["outline"]
    assert outcome.refreshed == []
    assert outcome.skipped == ["outline"]
    assert outcome.errors == {}
    assert outcome.remaining == []
    assert outcome.ok is True
    assert "细纲过期需重跑细纲/规划步骤，暂不自动重算" in outcome.notes
    assert not any("开始重算" in note for note in outcome.notes)
    assert _snapshot(root) == before
    assert not (root / "workflow.json").exists()


def test_unknown_kind_skipped_and_non_stale_selection_ignored(tmp_path):
    root = _make_project(tmp_path)
    paths = _artifact_files(root)
    # 校对报告改成比正文新：不再 stale，但用户仍多选了它。
    os.utime(paths["proofread"], (BODY_TIME + 30, BODY_TIME + 30))
    proof_state = (paths["proofread"].read_bytes(), paths["proofread"].stat().st_mtime_ns)

    outcome = _run(
        root, agents=None, kinds=["bogus", "proofread", "quality_check", "quality_check"]
    )

    assert outcome.requested == ["quality_check"]  # 只含原本 stale 的 kind
    assert outcome.refreshed == ["quality_check"]
    assert outcome.skipped == ["bogus"]
    assert "proofread" not in outcome.skipped
    assert outcome.errors == {}
    assert outcome.remaining == []
    assert outcome.ok is True
    assert any("未知" in note and "bogus" in note for note in outcome.notes)
    assert any("校对报告" in note and "已忽略" in note for note in outcome.notes)
    assert (paths["proofread"].read_bytes(), paths["proofread"].stat().st_mtime_ns) == proof_state


# ── digest / summary / proofread：mock handler 成功与失败 ──


def test_mocked_success_refreshes_three_kinds_and_cleans_backups(tmp_path, monkeypatch):
    root = _make_project(tmp_path)
    paths = _artifact_files(root)
    calls: list[str] = []
    _install_success_handlers(monkeypatch, calls)

    outcome = _run(root, agents={}, kinds=["digest", "summary", "proofread"])

    assert calls == ["digest", "summary", "proofread"]
    assert outcome.requested == ["digest", "summary", "proofread"]
    assert outcome.refreshed == ["digest", "summary", "proofread"]
    assert outcome.skipped == []
    assert outcome.errors == {}
    assert outcome.remaining == []
    assert outcome.ok is True

    digest = load_digest(root, 1)
    assert digest and digest["summary"] == DIGEST_SUMMARY
    assert digest["_content_hash"] == _sha(BODY)
    assert paths["summary"].read_text(encoding="utf-8") == NEW_SUMMARY
    assert paths["proofread"].read_text(encoding="utf-8") == NEW_PROOFREAD
    assert list(root.rglob("*.stale.bak*")) == []

    # 未要求的细纲/质量检查仍由 freshness 报告，但不进入本次 remaining。
    stale_after = [item["kind"] for item in chapter_artifacts_stale(root, 1)]
    assert stale_after == ["outline", "quality_check"]
    assert not (root / "workflow.json").exists()

    notes = "\n".join(outcome.notes)
    for label in ("章后抽取", "概要", "校对报告"):
        assert label in notes
    assert "新鲜度校验通过" in notes


@pytest.mark.parametrize(
    ("kind", "step_id"),
    [("digest", "chapter_digest"), ("summary", "chapter_summary"), ("proofread", "proofread")],
)
def test_silent_handler_failure_is_reported_and_old_file_restored(
    tmp_path, monkeypatch, kind, step_id
):
    root = _make_project(tmp_path)
    path = _artifact_files(root)[kind]
    before_bytes = path.read_bytes()
    before_mtime = path.stat().st_mtime

    async def silent_handler(runner, step, n):
        return None

    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, step_id, silent_handler)

    outcome = _run(root, agents={}, kinds=[kind])

    assert outcome.requested == [kind]
    assert outcome.refreshed == []
    assert outcome.skipped == []
    assert outcome.remaining == [kind]
    assert list(outcome.errors) == [kind]
    assert "重算失败" in outcome.errors[kind]
    assert any("\u4e00" <= ch <= "\u9fff" for ch in outcome.errors[kind])
    assert outcome.ok is False

    assert path.read_bytes() == before_bytes
    assert path.stat().st_mtime == pytest.approx(before_mtime, abs=0.01)
    assert list(root.rglob("*.stale.bak*")) == []
    assert kind in [item["kind"] for item in chapter_artifacts_stale(root, 1)]
    assert any("重算失败" in note for note in outcome.notes)


def test_handler_exception_is_isolated_and_other_kinds_still_refresh(tmp_path, monkeypatch):
    root = _make_project(tmp_path)
    paths = _artifact_files(root)
    old_digest = paths["digest"].read_bytes()
    calls: list[str] = []

    async def digest_boom(runner, step, n):
        calls.append("digest")
        raise RuntimeError("模拟模型连接失败")

    async def summary_ok(runner, step, n):
        calls.append("summary")
        project_io.write_md(
            project_io.chapter_summary_path(runner.project_dir, n, TITLE), NEW_SUMMARY
        )

    async def proofread_ok(runner, step, n):
        calls.append("proofread")
        project_io.write_md(
            runner.project_dir / "review" / f"校对报告_第{n}章.md", NEW_PROOFREAD
        )

    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, "chapter_digest", digest_boom)
    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, "chapter_summary", summary_ok)
    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, "proofread", proofread_ok)

    outcome = _run(root, agents={}, kinds=["digest", "summary", "proofread"])

    assert calls == ["digest", "summary", "proofread"]  # 一个失败不中断后面的 kind
    assert outcome.refreshed == ["summary", "proofread"]
    assert list(outcome.errors) == ["digest"]
    assert "模拟模型连接失败" in outcome.errors["digest"]
    assert outcome.remaining == ["digest"]
    assert outcome.ok is False
    assert paths["digest"].read_bytes() == old_digest
    assert list(root.rglob("*.stale.bak*")) == []
    assert "digest" in [item["kind"] for item in chapter_artifacts_stale(root, 1)]


def test_cancelled_handler_restores_old_file_and_propagates_cancel(tmp_path, monkeypatch):
    root = _make_project(tmp_path)
    path = _artifact_files(root)["summary"]
    old_bytes = path.read_bytes()
    received: list[str] = []

    async def cancelled_handler(runner, step, n):
        raise asyncio.CancelledError

    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, "chapter_summary", cancelled_handler)

    with pytest.raises(asyncio.CancelledError):
        _run(root, agents={}, kinds=["summary"], log=received.append)

    assert path.read_bytes() == old_bytes
    assert list(root.rglob("*.stale.bak*")) == []
    assert any("恢复" in note for note in received)


def test_empty_rewrite_is_failure_and_old_proofread_restored(tmp_path, monkeypatch):
    root = _make_project(tmp_path)
    path = _artifact_files(root)["proofread"]
    old_text = path.read_text(encoding="utf-8")

    async def empty_handler(runner, step, n):
        # 空文件 mtime 是新的，freshness 自己不会报 stale，必须额外检查非空。
        project_io.write_md(runner.project_dir / "review" / f"校对报告_第{n}章.md", "")

    monkeypatch.setitem(BUILTIN_STEP_HANDLERS, "proofread", empty_handler)

    outcome = _run(root, agents={}, kinds=["proofread"])

    assert outcome.refreshed == []
    assert outcome.remaining == ["proofread"]
    assert "proofread" in outcome.errors
    assert outcome.ok is False
    assert path.read_text(encoding="utf-8") == old_text
    assert "proofread" in [item["kind"] for item in chapter_artifacts_stale(root, 1)]
    assert list(root.rglob("*.stale.bak*")) == []


# ── 真实 handler + 空 agents：静默 return 必须判失败 ──


def test_real_handlers_without_agents_fail_instead_of_reporting_success(tmp_path):
    root = _make_project(tmp_path)
    paths = _artifact_files(root)
    old = {kind: paths[kind].read_bytes() for kind in ("digest", "summary", "proofread")}

    outcome = _run(root, agents=None, kinds=["digest", "summary", "proofread"])

    assert outcome.requested == ["digest", "summary", "proofread"]
    assert outcome.refreshed == []
    assert outcome.skipped == []
    assert outcome.remaining == ["digest", "summary", "proofread"]
    assert set(outcome.errors) == {"digest", "summary", "proofread"}
    for message in outcome.errors.values():
        assert "重算失败" in message
        assert "智能体" in message or "模型" in message
        assert any("\u4e00" <= ch <= "\u9fff" for ch in message)
    for kind, content in old.items():
        assert paths[kind].read_bytes() == content, f"失败的 {kind} 应恢复旧文件"
    assert list(root.rglob("*.stale.bak*")) == []
    assert {item["kind"] for item in chapter_artifacts_stale(root, 1)} == {
        "digest", "summary", "outline", "quality_check", "proofread",
    }
    assert not (root / "workflow.json").exists()


# ── 真实 handler + 假 Agent：不联网跑通完整链路 ──


class ScriptedAgent(BaseAgent):
    """按提示词路由的本地假智能体：不联网，只返回固定文本。"""

    def __init__(self, digest_payload: dict, proofread_text: str):
        config = AgentConfig(
            name="scripted",
            role="writer",
            title="测试智能体",
            system_prompt="测试系统提示",
            skills=["剧情审查", "错别字检查", "校对"],
        )
        super().__init__(config, llm=None)
        self.digest_payload = digest_payload
        self.proofread_text = proofread_text
        self.prompts: list[str] = []

    async def run(self, user_input, context="", thinking=None, keep_history=True,
                  max_tokens=None, model=None):
        self.prompts.append(user_input)
        if "书记员" in user_input:
            content = json.dumps(self.digest_payload, ensure_ascii=False)
        elif "校对第" in user_input:
            content = self.proofread_text
        else:
            content = NEW_SUMMARY
        return LLMResponse(content=content, usage={"total_tokens": 12})


def test_real_handlers_with_fake_agent_end_to_end(tmp_path):
    root = _make_project(tmp_path)
    payload = {
        "summary": DIGEST_SUMMARY,
        "world": {},
        "percept": {"events": []},
        "memory": {"open_loops": []},
    }
    agent = ScriptedAgent(payload, NEW_PROOFREAD)

    outcome = _run(root, agents={"scripted": agent}, kinds=None)

    assert outcome.requested == ["digest", "summary", "outline", "quality_check", "proofread"]
    assert outcome.refreshed == ["digest", "summary", "quality_check", "proofread"]
    assert outcome.skipped == ["outline"]
    assert outcome.errors == {}
    assert outcome.remaining == []
    assert outcome.ok is True

    # 只有 digest 和 proofread 需要调模型；summary 复用新 digest，不额外调用。
    assert len(agent.prompts) == 2
    assert any("书记员" in prompt for prompt in agent.prompts)
    assert any("校对第1章" in prompt for prompt in agent.prompts)

    digest = load_digest(root, 1)
    assert digest and digest["summary"] == DIGEST_SUMMARY
    assert digest["_content_hash"] == _sha(BODY)
    paths = _artifact_files(root)
    assert paths["summary"].read_text(encoding="utf-8") == DIGEST_SUMMARY
    assert paths["proofread"].read_text(encoding="utf-8") == NEW_PROOFREAD
    report = paths["quality_check"].read_text(encoding="utf-8")
    assert "质量检查报告" in report and "总分" in report

    # outline 仍需重跑规划步骤，freshness 继续报告它；其余都已新鲜。
    assert [item["kind"] for item in chapter_artifacts_stale(root, 1)] == ["outline"]
    assert list(root.rglob("*.stale.bak*")) == []
    assert not (root / "workflow.json").exists()


# ── workflow.json 不被修改；log 回调；坏参数不抛异常 ──


def test_workflow_json_is_never_modified(tmp_path, monkeypatch):
    root = _make_project(tmp_path)
    workflow_path = root / "workflow.json"
    original = {
        "name": "续写",
        "steps": [{"id": "chapter"}],
        "progress": {
            "chapter": {"current": 7, "total": 20},
            "_usage": {"total_tokens": 123},
        },
        "project": {"title": "测试书"},
    }
    workflow_path.write_text(
        json.dumps(original, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    before = workflow_path.read_bytes()
    calls: list[str] = []
    _install_success_handlers(monkeypatch, calls)

    outcome = _run(root, agents={}, kinds=["digest", "summary", "proofread"])

    assert outcome.ok is True
    assert calls == ["digest", "summary", "proofread"]
    assert workflow_path.read_bytes() == before


def test_log_callback_and_failure_isolation(tmp_path):
    root = _make_project(tmp_path)
    received: list[str] = []

    outcome = _run(root, agents=None, kinds=["quality_check"], log=received.append)

    assert outcome.ok is True
    assert received == outcome.notes
    assert any("质量检查已重算" in note for note in outcome.notes)

    # 日志回调自己抛异常也不能打断重算。
    def broken_log(_message):
        raise RuntimeError("日志面板已关闭")

    outcome_outline = _run(root, agents=None, kinds=["outline"], log=broken_log)
    assert outcome_outline.ok is True
    assert outcome_outline.skipped == ["outline"]

    # to_dict 返回副本，外部修改不会污染 outcome。
    data = outcome.to_dict()
    assert data["ok"] is True
    data["refreshed"].append("summary")
    assert outcome.refreshed == ["quality_check"]


def test_invalid_parameters_return_outcome_instead_of_raising(tmp_path):
    outcome = asyncio.run(refresh_chapter_artifacts(None, None, None, 1))
    assert isinstance(outcome, RefreshOutcome)
    assert outcome.chapter == 1
    assert outcome.requested == []
    assert outcome.errors == {}
    assert outcome.remaining == []

    outcome = asyncio.run(refresh_chapter_artifacts(tmp_path, None, None, "无章号"))
    assert outcome.chapter == 0
    assert outcome.notes

    root = _make_project(tmp_path)
    # project_info=None 时按空信息继续：quality_check 不依赖项目信息也能跑。
    outcome = _run(root, agents=None, kinds=["quality_check"], project_info=None)
    assert outcome.ok is True
    assert outcome.refreshed == ["quality_check"]

    # 非法 agents 被收敛为 error/remaining，不向外抛异常。
    outcome = _run(root, agents=object(), kinds=["digest"])
    assert outcome.requested == ["digest"]
    assert list(outcome.errors) == ["digest"]
    assert outcome.remaining == ["digest"]
    assert outcome.ok is False
