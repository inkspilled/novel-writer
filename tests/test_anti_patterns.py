"""反模式追踪器（anti_patterns）——审稿发现的 AI 味问题反哺写作约束。

此前零直测。它连着两条主链路：审稿聚合 → add_from_review 入库；
写作上下文 → get_constraint_text 注入禁忌；沉淀收尾 → clear_resolved 过期清理。
"""
from __future__ import annotations

import json
from pathlib import Path

from src.novel_writer.core.anti_patterns import (
    AntiPattern,
    AntiPatternTracker,
    DEFAULT_ANTI_PATTERNS,
)


def test_add_dedups_same_pattern_and_updates_evidence(tmp_path):
    tracker = AntiPatternTracker(tmp_path)
    tracker.add(AntiPattern(pattern="对话过于书面", evidence="旧证据", source_chapter=1))
    tracker.add(AntiPattern(pattern="对话过于书面", evidence="新证据", source_chapter=9))

    assert len(tracker._patterns) == 1
    assert tracker._patterns[0]["evidence"] == "新证据"
    assert tracker._patterns[0]["source_chapter"] == 9


def test_add_from_review_extracts_keyword_lines(tmp_path):
    """只提取带 AI 味关键词的行；连续问题行各自成条；剥列表符号不剥正文。"""
    review = (
        "## 必须修\n"
        "- 对话有 AI感，像念稿\n"
        "- 修辞堆砌，模板化明显\n"
        "- 这条没有关键词，不入库\n"
        "节奏拖沓但不含关键词\n"
    )
    tracker = AntiPatternTracker(tmp_path)
    tracker.add_from_review(review, chapter=4)

    patterns = [p["pattern"] for p in tracker._patterns]
    assert patterns == ["对话有 AI感，像念稿", "修辞堆砌，模板化明显"]
    assert all(p["category"] == "ai_flavor" for p in tracker._patterns)
    assert all(p["source_chapter"] == 4 for p in tracker._patterns)


def test_constraint_text_defaults_when_empty(tmp_path):
    text = AntiPatternTracker(tmp_path).get_constraint_text()
    assert "【写作禁忌 · AI 味检查】" in text
    assert DEFAULT_ANTI_PATTERNS[0] in text


def test_constraint_text_sorts_by_severity_and_renders_evidence(tmp_path):
    tracker = AntiPatternTracker(tmp_path)
    tracker.add(AntiPattern(pattern="低严重度问题", severity="low", source_chapter=2))
    tracker.add(AntiPattern(pattern="高严重度问题", severity="high", source_chapter=3,
                            evidence="他感到一阵强烈的愤怒涌上心头久久不能平息"))

    text = tracker.get_constraint_text()
    assert "【写作禁忌 · 基于审稿反馈】" in text
    assert text.index("高严重度问题") < text.index("低严重度问题")  # high 排前
    assert "第3章例" in text and "他感到一阵强烈的愤怒" in text  # 证据截断渲染


def test_constraint_text_appends_missing_defaults(tmp_path):
    """已有条目之外的默认反模式补在后面（按前 10 字去重）。"""
    tracker = AntiPatternTracker(tmp_path)
    tracker.add(AntiPattern(pattern=DEFAULT_ANTI_PATTERNS[0]))
    text = tracker.get_constraint_text()

    assert text.count(DEFAULT_ANTI_PATTERNS[0]) == 1  # 已录入的不重复
    assert DEFAULT_ANTI_PATTERNS[1] in text  # 其余默认仍补齐


def test_clear_resolved_keeps_high_and_recent(tmp_path):
    """超过 10 章的低/中严重度清理，high 永久保留。"""
    tracker = AntiPatternTracker(tmp_path)
    tracker.add(AntiPattern(pattern="旧低", severity="low", source_chapter=1))
    tracker.add(AntiPattern(pattern="旧高", severity="high", source_chapter=1))
    tracker.add(AntiPattern(pattern="新中", severity="medium", source_chapter=8))

    tracker.clear_resolved(chapter=15)

    subjects = {p["pattern"] for p in tracker._patterns}
    assert "旧低" not in subjects      # 15-1=14 > 10
    assert "旧高" in subjects          # high 不过期
    assert "新中" in subjects          # 15-8=7 ≤ 10


def test_persistence_roundtrip(tmp_path):
    tracker = AntiPatternTracker(tmp_path)
    tracker.add(AntiPattern(pattern="对话全是信息倾倒变体", severity="high", source_chapter=2))

    reloaded = AntiPatternTracker(tmp_path)
    assert len(reloaded._patterns) == 1
    assert reloaded._patterns[0]["severity"] == "high"
    # 落盘的是合法 JSON
    raw = json.loads((tmp_path / "anti_patterns.json").read_text(encoding="utf-8"))
    assert raw[0]["pattern"] == "对话全是信息倾倒变体"


def test_corrupt_file_loads_empty(tmp_path):
    """损坏的存量文件按空库处理，不抛异常。"""
    (tmp_path / "anti_patterns.json").write_text("{不是JSON", encoding="utf-8")
    tracker = AntiPatternTracker(tmp_path)
    assert tracker._patterns == []
    assert "AI 味检查" in tracker.get_constraint_text()
