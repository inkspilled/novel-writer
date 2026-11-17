"""四维追踪 LLM 化（第一步：资源账本）。

LLM 沉淀主通道（digest 的 memory.resources 段）接管资源维，正则降为兜底：
有 LLM 产出时跳过 track_resources 正则，避免同一章资源被两路重复入账；
无 LLM（或旧格式 digest 缺 resources 键）时正则照常工作。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.novel_writer.core.chapter_tracker import track_all
from src.novel_writer.core.memory import MemoryScratchpad
from src.novel_writer.core.workflow.prompts import build_chapter_digest_prompt
from src.novel_writer.core.workflow.sediment import apply_llm_sediment, sediment_chapter


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    for d in ("planning", "chapters", "review"):
        (tmp_path / d).mkdir()
    return tmp_path


def test_apply_llm_resources_follows_regex_conventions(project_dir):
    """资源条目与正则通道同约定：aspect=持有:/失去:，payload.action。"""
    mem = MemoryScratchpad(project_dir)
    apply_llm_sediment(mem, 5, {"resources": [
        {"subject": "凌尘", "action": "获得", "item": "养气丹", "from": "苏婉"},
        {"subject": "凌尘", "action": "获得", "item": "玄铁剑"},
        {"subject": "老王", "action": "失去", "item": "护身符"},
    ]})
    items = mem.get_active("resources")
    by_aspect = {i["aspect"]: i for i in items}

    gain = by_aspect["持有:养气丹"]
    assert gain["subject"] == "凌尘"
    assert gain["value"] == "获得「养气丹」（苏婉所给）"
    assert gain["payload"]["action"] == "获得"
    assert gain["payload"]["source"] == "llm"
    assert "持有:玄铁剑" in by_aspect and "苏婉" not in by_aspect["持有:玄铁剑"]["value"]
    assert by_aspect["失去:护身符"]["payload"]["action"] == "失去"


def test_apply_llm_resources_rejects_garbage(project_dir):
    """LLM 输出不可信：非法 action/缺 item/非字典条目一律跳过。"""
    mem = MemoryScratchpad(project_dir)
    apply_llm_sediment(mem, 5, {"resources": [
        {"subject": "凌尘", "action": "偷看", "item": "秘籍"},
        {"subject": "凌尘", "action": "获得"},
        "凌尘获得了什么东西",
        {"subject": "老王", "action": "失去", "item": "令牌"},
    ]})
    items = mem.get_active("resources")
    assert [i["aspect"] for i in items] == ["失去:令牌"]


def test_llm_resources_skip_regex_no_double_count(project_dir):
    """LLM 主通道有资源产出时，正则资源维不再跑（同章不重复入账）。"""
    content = "凌尘获得养气丹，苏婉心中涌起愤怒，握紧了拳。"
    sediment_chapter(project_dir, 5, content, llm_data={
        "resources": [{"subject": "凌尘", "action": "获得", "item": "养气丹"}],
    })
    mem = MemoryScratchpad(project_dir)  # 沉淀内部自建实例并落盘，断言从盘加载
    gains = [i for i in mem.get_active("resources") if i["subject"] == "凌尘"]
    assert len(gains) == 1  # 只有 LLM 条目，无正则重复
    assert mem.get_active("emotional_arcs")  # 其余三维正则照常


def test_no_llm_resources_still_runs_regex(project_dir):
    """无 llm_data 或旧格式 digest 缺 resources 键时，正则资源维兜底。"""
    content = "凌尘获得养气丹。"
    sediment_chapter(project_dir, 5, content, llm_data={"character_state": []})
    mem = MemoryScratchpad(project_dir)
    assert any("养气丹" in i["value"] for i in mem.get_active("resources"))

    sediment_chapter(project_dir, 6, content)
    mem2 = MemoryScratchpad(project_dir)
    assert any("养气丹" in i["value"] for i in mem2.get_active("resources"))


def test_track_all_skip_resources_flag(project_dir):
    """track_all 的 skip_resources 只关资源维，其余维度隔离不受影响。"""
    mem = MemoryScratchpad(project_dir)
    track_all(mem, 5, "凌尘获得养气丹，他心中涌起愤怒。", skip_resources=True)
    assert not mem.get_active("resources")
    assert mem.get_active("emotional_arcs")

    mem2 = MemoryScratchpad(project_dir)
    track_all(mem2, 5, "凌尘获得养气丹。")
    assert mem2.get_active("resources")  # 默认行为不变


def test_digest_prompt_has_resources_schema():
    prompt = build_chapter_digest_prompt(5, "正文")
    assert '"resources"' in prompt
    assert "获得|失去" in prompt
    # 要求与 world.items 一致，防两段互相矛盾
    assert "world.items" in prompt


# ── 情感弧线（四维之二） ──


def test_apply_llm_emotions_follows_regex_conventions(project_dir):
    """情感条目与正则通道同约定：aspect=第{n}章情绪，value 可带触发原因。"""
    mem = MemoryScratchpad(project_dir)
    apply_llm_sediment(mem, 5, {"emotions": [
        {"subject": "苏婉", "emotion": "愤怒", "reason": "被李四欺骗"},
        {"subject": "凌尘", "emotion": "平静"},
    ]})
    items = mem.get_active("emotional_arcs")
    by_subject = {i["subject"]: i for i in items}

    assert by_subject["苏婉"]["aspect"] == "第5章情绪"
    assert by_subject["苏婉"]["value"] == "愤怒（被李四欺骗）"
    assert by_subject["苏婉"]["payload"]["emotion"] == "愤怒"
    assert by_subject["苏婉"]["payload"]["source"] == "llm"
    assert by_subject["凌尘"]["value"] == "平静"  # 无原因时就是情绪词


def test_apply_llm_emotions_rejects_garbage(project_dir):
    """LLM 输出不可信：缺 emotion/非字典条目一律跳过。"""
    mem = MemoryScratchpad(project_dir)
    apply_llm_sediment(mem, 5, {"emotions": [
        {"subject": "苏婉"},
        {"emotion": "愤怒"},
        "苏婉很愤怒",
        {"subject": "凌尘", "emotion": "喜悦"},
    ]})
    items = mem.get_active("emotional_arcs")
    assert [i["subject"] for i in items] == ["凌尘"]


def test_llm_emotions_skip_regex_no_double_count(project_dir):
    """LLM 主通道有情感产出时，正则情绪维不再跑（同章不重复）。"""
    content = "凌尘获得养气丹，苏婉心中涌起愤怒，握紧了拳。"
    sediment_chapter(project_dir, 5, content, llm_data={
        "emotions": [{"subject": "苏婉", "emotion": "愤怒", "reason": "被迫退婚"}],
    })
    mem = MemoryScratchpad(project_dir)
    emotions = mem.get_active("emotional_arcs")
    assert [i["subject"] for i in emotions] == ["苏婉"]
    # 正则条目的 payload 带 keyword，LLM 条目带 source；此处不应有正则条目
    assert all("keyword" not in i["payload"] for i in emotions)
    assert any("养气丹" in i["value"] for i in mem.get_active("resources"))  # 资源正则照常


def test_no_llm_emotions_still_runs_regex(project_dir):
    """无 llm_data 或旧格式 digest 缺 emotions 键时，正则情绪维兜底。"""
    content = "苏婉心中涌起愤怒，握紧了拳。"
    sediment_chapter(project_dir, 5, content, llm_data={"resources": []})
    mem = MemoryScratchpad(project_dir)
    assert mem.get_active("emotional_arcs")

    sediment_chapter(project_dir, 6, content)
    mem2 = MemoryScratchpad(project_dir)
    assert mem2.get_active("emotional_arcs")


def test_track_all_skip_emotions_flag(project_dir):
    """track_all 的 skip_emotions 只关情绪维，资源维正则不受影响。"""
    mem = MemoryScratchpad(project_dir)
    track_all(mem, 5, "凌尘获得养气丹，他心中涌起愤怒。", skip_emotions=True)
    assert not mem.get_active("emotional_arcs")
    assert mem.get_active("resources")

    mem2 = MemoryScratchpad(project_dir)
    track_all(mem2, 5, "他心中涌起愤怒，握紧了拳。")
    assert mem2.get_active("emotional_arcs")  # 默认行为不变


def test_digest_prompt_has_emotions_schema():
    prompt = build_chapter_digest_prompt(5, "正文")
    assert '"emotions"' in prompt
    assert "实际表现出的情绪" in prompt
