"""text_signals 词表不变量 + RunJournal 直测。

text_signals 是钩子/爽点/微兑现的**唯一权威词表**（质量检查与追读力共用），
消费者假设各清单与关键词字典的键严格对齐——结构性错位会让某类信号静默漏检。
RunJournal 是长跑排障的落盘通道，约定「日志失败绝不影响工作流」。
"""
from __future__ import annotations

import json
import os

from src.novel_writer.core.text_signals import (
    COOL_KEYWORDS,
    COOL_POINTS,
    HOOK_KEYWORDS,
    HOOK_LABELS,
    HOOK_TYPES,
    MICRO_KEYWORDS,
    MICRO_PAYOFFS,
)
from src.novel_writer.core.workflow.journal import RunJournal


# ── text_signals 词表不变量 ──


def test_hook_labels_align_with_types():
    assert set(HOOK_LABELS) == set(HOOK_TYPES)
    assert set(HOOK_KEYWORDS) == set(HOOK_TYPES)


def test_cool_and_micro_families_align():
    assert set(COOL_KEYWORDS) == set(COOL_POINTS)
    # 微兑现关键词是检测全集的子集（认可/情感/伏笔回收暂无词表，靠语义检测）
    assert set(MICRO_KEYWORDS) <= set(MICRO_PAYOFFS)


def test_keywords_are_clean_strings():
    """所有关键词非空、族内无重复——空串会把每行都命中，重复浪费匹配。"""
    for family in (HOOK_KEYWORDS, COOL_KEYWORDS, MICRO_KEYWORDS):
        for category, words in family.items():
            assert words, f"{category} 词表为空"
            for w in words:
                assert isinstance(w, str) and w.strip() == w and w, f"{category} 有脏词: {w!r}"
            assert len(words) == len(set(words)), f"{category} 词表有重复"


# ── RunJournal ──


def test_journal_record_writes_jsonl(tmp_path):
    journal = RunJournal(tmp_path, name="run")
    journal.record("step_start", step="chapter", n=3)
    journal.record("step_end", step="chapter", n=3, duration_s=1.5)

    assert journal.path.parent == tmp_path / "runs"
    assert journal.path.name.endswith("-run.jsonl")
    lines = journal.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["event"] == "step_start" and first["step"] == "chapter"
    assert isinstance(first["ts"], float)


def test_journal_unicode_not_escaped(tmp_path):
    """ensure_ascii=False：中文事件字段落盘保持原文，排障日志可读。"""
    journal = RunJournal(tmp_path)
    journal.record("step_error", error="第3章写入被拒")
    raw = journal.path.read_text(encoding="utf-8")
    assert "第3章写入被拒" in raw


def test_journal_swallows_io_errors(tmp_path):
    """路径被占成目录时追加必失败——吞掉 OSError，绝不能带崩工作流。"""
    journal = RunJournal(tmp_path)
    journal.path.unlink(missing_ok=True)
    journal.path.mkdir()  # 把目标文件位置变成目录，open(append) 必抛
    journal.record("step_start", step="chapter")  # 不应抛异常


def test_journal_filename_is_fs_safe(tmp_path):
    """run 名带空格等字符时替换为下划线（原实现 replace(" ", "_")）。"""
    journal = RunJournal(tmp_path, name="my run")
    assert " " not in journal.path.name
    assert os.path.exists(journal.path) or True  # record 后才落盘
    journal.record("run_start")
    assert journal.path.exists()
