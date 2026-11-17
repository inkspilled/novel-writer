"""离线缓存模拟器回归：组装可跑、行数正确、命中占比合法。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tools.cache_sim import simulate
from src.novel_writer.core.workflow.definition import _CYCLE_STEPS, WorkflowStep


@pytest.fixture
def sample_project(tmp_path: Path) -> Path:
    (tmp_path / "planning").mkdir()
    (tmp_path / "chapters").mkdir()
    (tmp_path / "planning" / "人物设定.md").write_text("# 人物\n林牧：主角", encoding="utf-8")
    (tmp_path / "planning" / "大纲.md").write_text("第一卷：开局\n### 第1章\n awake", encoding="utf-8")
    for n in (1, 2, 3):
        (tmp_path / "chapters" / f"{n}_第{n}章.txt").write_text(
            f"第{n}章正文。" + "剧情推进。" * 50, encoding="utf-8")
    return tmp_path


def _steps() -> list[WorkflowStep]:
    return [
        WorkflowStep(id="chapter", needs="正文写作", prompt="写第{n}章",
                     input_files=["planning/大纲.md", "planning/人物设定.md"],
                     output="chapters/{n}_第{n}章.txt", repeat=0),
        WorkflowStep(id="proofread", needs="错别字检查", prompt="校对第{n}章",
                     input_files=["chapters/{n}_第{n}章.txt"],
                     output="review/校对报告_第{n}章.md", every=1, repeat=0),
    ]


def test_simulate_rows_structure_and_bounds(sample_project):
    info = {"target_chapters": 3, "title": "测"}
    rows = simulate(sample_project, info, _steps(), chapters=3)
    # 每章两步（proofread every=1），共 6 行
    assert len(rows) == 6
    for r in rows:
        assert r.in_tokens > 0
        assert 0 <= r.hit_tokens <= r.in_tokens
        assert 0.0 <= r.hit_pct <= 100.0
    assert {r.step for r in rows} == {"chapter", "proofread"}


def test_simulate_hit_grows_when_prefix_reused(sample_project):
    info = {"target_chapters": 3, "title": "测"}
    rows = simulate(sample_project, info, _steps(), chapters=3)
    by_chapter = {r.chapter: r for r in rows if r.step == "chapter"}
    # 第 2 章起与第 1 章共享 system 前缀，命中不得为 0（块取整允许很小但应 > 0）
    assert by_chapter[2].hit_tokens > 0
    assert by_chapter[3].hit_tokens > 0


def test_simulate_respects_ttl(sample_project):
    info = {"target_chapters": 3, "title": "测"}
    warm = simulate(sample_project, info, _steps(), chapters=3, ttl_chapters=0)
    cold = simulate(sample_project, info, _steps(), chapters=3, ttl_chapters=1)
    warm_total = sum(r.hit_tokens for r in warm)
    cold_total = sum(r.hit_tokens for r in cold)
    assert cold_total <= warm_total


# ── 保真度回归（2026-11-18 对照真实 usage 数据时发现的两个失真） ──


def _cycle_steps() -> list[WorkflowStep]:
    """真实 _CYCLE_STEPS：含内置步骤（空 prompt/output）与循环末 review。"""
    return [WorkflowStep(
        id=s.get("id", ""), needs=s.get("needs", ""), prompt=s.get("prompt", ""),
        input_files=s.get("input", []), output=s.get("output", ""), every=s.get("every", 0),
    ) for s in _CYCLE_STEPS]


def _full_project(tmp_path: Path) -> Path:
    """带世界观/人物设定/细纲的完整项目（真实 _CYCLE_STEPS 重放所需）。"""
    (tmp_path / "planning").mkdir(parents=True, exist_ok=True)
    (tmp_path / "chapters").mkdir(exist_ok=True)
    (tmp_path / "planning" / "世界观.md").write_text("# 世界观\n灵气复苏，修行分九境。", encoding="utf-8")
    (tmp_path / "planning" / "人物设定.md").write_text("# 人物\n林牧：主角，谨慎。", encoding="utf-8")
    (tmp_path / "planning" / "大纲.md").write_text("# 大纲\n五卷。", encoding="utf-8")
    (tmp_path / "planning" / "章节细纲.md").write_text(
        "## 第1章 开端\n- 事件：A\n\n## 第2章 推进\n- 事件：B\n\n## 第3章 收束\n- 事件：C\n",
        encoding="utf-8")
    for n in (1, 2, 3):
        (tmp_path / "chapters" / f"{n}_第{n}章.txt").write_text(
            f"第{n}章正文。" + "剧情推进。" * 50, encoding="utf-8")
    return tmp_path


def test_builtin_steps_excluded(tmp_path):
    """空 prompt/output 的内置步骤（character_panel/percept_extract 等）不进重放。

    回归：曾把项目目录本身当输出文件读 → PermissionError。
    """
    rows = simulate(_full_project(tmp_path), {"title": "测", "target_chapters": 3},
                    _cycle_steps(), 3)
    steps_seen = {r.step for r in rows}
    builtin = {"character_panel", "chapter_digest", "toc", "world_state_update",
               "percept_extract", "seal_chapter", "offscreen_tick", "chapter_summary",
               "quality_check"}
    assert not steps_seen & builtin
    assert "chapter" in steps_seen  # 标准步骤仍在


def test_final_steps_run_once(tmp_path):
    """every==0 的循环末步骤（review）只跑一次（n=chapters），不逐章灌水。

    回归：review（103K/次）曾逐章重放 23 次、98% 命中，把整体命中虚高到 63.2%。
    """
    rows = simulate(_full_project(tmp_path), {"title": "测", "target_chapters": 3},
                    _cycle_steps(), 3)
    review_rows = [r for r in rows if r.step == "review"]
    assert len(review_rows) == 1
    assert review_rows[0].chapter == 3
    assert len([r for r in rows if r.step == "chapter"]) == 3


def test_p1_layout_adds_l1_and_raises_hit(tmp_path):
    """p1 布局：输入含 L1 稳定区（变大）、chapter 命中提升、整体命中提升。"""
    project = _full_project(tmp_path)
    info = {"title": "测", "target_chapters": 3}
    baseline = simulate(project, info, _cycle_steps(), 3, layout="baseline")
    p1 = simulate(project, info, _cycle_steps(), 3, layout="p1")

    base_ch = next(r for r in baseline if r.step == "chapter" and r.chapter == 3)
    p1_ch = next(r for r in p1 if r.step == "chapter" and r.chapter == 3)
    assert p1_ch.in_tokens > base_ch.in_tokens  # L1 全文进输入
    assert p1_ch.hit_tokens > base_ch.hit_tokens  # L1 跨章命中
    assert sum(r.hit_tokens for r in p1) > sum(r.hit_tokens for r in baseline)

