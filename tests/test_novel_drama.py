"""原著准备只生成可被现有短剧流程读取的资料。"""
import asyncio
import json

import pytest

from src.novel_writer.core import project_io
from src.novel_writer.core.drama import DramaStore
from src.novel_writer.core.drama_context import chapter_brief
from src.novel_writer.core.novel_drama import prepare_novel, read_prepared_planning

RAW = "玄德身长七尺五寸，两耳垂肩。玄德拔剑。玄德与关羽结为兄弟。"


def seed(tmp_path):
    store = DramaStore(tmp_path)
    store.ensure({"title": "原著"})
    chapters = [{"number": 1, "title": "第一回", "text": RAW}]
    return store, chapters


class FakeAnalysis:
    def __init__(self, quote="身长七尺五寸，两耳垂肩。"):
        self.calls = []
        self.quote = quote

    async def __call__(self, prompt):
        self.calls.append(prompt)
        if "原文分析】" in prompt:
            return json.dumps({
                "events": [{"text": "玄德拔剑。", "quote": "玄德拔剑。"}],
                "relationships": [{"text": "玄德与关羽是结义兄弟。", "quote": "玄德与关羽结为兄弟。"}],
                "facts": [{"kind": "character", "name": "玄德", "quote": self.quote}],
            }, ensure_ascii=False)
        return '{"assets":[{"kind":"character","name":"玄德","design":"两耳垂肩，青色布衣，黑色束发，长脸"}]}'


def test_analysis_is_used_by_existing_summary_and_makeup(tmp_path):
    store, chapters = seed(tmp_path)
    ask = FakeAnalysis()
    episodes_before = store.load_episodes()
    result = asyncio.run(prepare_novel(store, chapters, ask))
    assert result["chapters"] == 1 and result["assets"] == 1
    assert "玄德拔剑" in chapter_brief(tmp_path, 1)
    assert "结义兄弟" in result["report"].read_text(encoding="utf-8")
    assert "青色布衣" in store.makeup_prompt(store.load_assets()[0], "front")[0]
    assert "## 玄德" in read_prepared_planning(tmp_path, "人物设定.md")
    assert "结义兄弟" in read_prepared_planning(tmp_path, "人物设定.md")
    assert "玄德拔剑" in read_prepared_planning(tmp_path, "大纲.md")
    assert store.load_episodes() == episodes_before
    assert not list(tmp_path.rglob("*.zip"))


def test_resume_and_manual_visual_edits(tmp_path):
    store, chapters = seed(tmp_path)
    ask = FakeAnalysis()
    asyncio.run(prepare_novel(store, chapters, ask))
    assert len(ask.calls) == 2
    assets = store.load_assets()
    assets[0].update(notes="人工固定：红袍", prompt="自定提示词", image="locked.png")
    store.save_assets(assets)
    result = asyncio.run(prepare_novel(store, chapters, ask))
    assert len(ask.calls) == 2
    assert "人工固定：红袍" in result["report"].read_text(encoding="utf-8")
    assert store.load_assets()[0]["image"] == "locked.png"


def test_new_chapter_preserves_prior_makeup(tmp_path):
    store, chapters = seed(tmp_path)
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))
    assets = store.load_assets()
    assets[0]["notes"] = "固定红袍"
    store.save_assets(assets)
    chapters.append({"number": 2, "title": "第二回", "text": RAW})
    ask = FakeAnalysis()
    asyncio.run(prepare_novel(store, chapters, ask))
    assert len(ask.calls) == 1  # 只分析新增原文，已有造型不重设计。
    assert len(store.load_assets()) == 1
    assert store.load_assets()[0]["notes"] == "固定红袍"


def test_invalid_evidence_is_not_written(tmp_path):
    store, chapters = seed(tmp_path)
    with pytest.raises(ValueError, match="原文引文"):
        asyncio.run(prepare_novel(store, chapters, FakeAnalysis(quote="身穿黄金盔甲")))
    assert not store.load_assets()
    assert not (tmp_path / "chapters/1_第一回.summary.md").exists()


def test_cancel_and_resume_analysis_chunks(tmp_path):
    store, chapters = seed(tmp_path)
    episodes_before = store.load_episodes()
    chapters[0]["text"] = RAW * 300
    calls = []
    async def interrupted(prompt):
        calls.append(prompt)
        if len(calls) == 2:
            raise asyncio.CancelledError
        return '{"events":[],"relationships":[],"facts":[]}'
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(prepare_novel(store, chapters, interrupted))
    resumed = []
    async def retry(prompt):
        resumed.append(prompt)
        return '{"events":[],"relationships":[],"facts":[]}'
    asyncio.run(prepare_novel(store, chapters, retry))
    assert calls[0] not in resumed and calls[1] in resumed
    assert store.load_episodes() == episodes_before


def test_current_chapter_scope_and_manual_summary_are_preserved(tmp_path):
    store, chapters = seed(tmp_path)
    chapters.append({"number": 2, "title": "第二回", "text": RAW})
    path = project_io.chapter_summary_path(tmp_path, 2, "第二回")
    project_io.write_md(path, "人工概要")
    result = asyncio.run(prepare_novel(store, chapters, FakeAnalysis(), selected_numbers=[2]))
    assert result["chapters"] == 1
    assert path.read_text(encoding="utf-8") == "人工概要"
    assert not project_io.chapter_summary_path(tmp_path, 1, "第一回").exists()


def test_placeholder_enriched_but_fixed_asset_not_changed(tmp_path):
    store, chapters = seed(tmp_path)
    store.save_assets([{"id": "placeholder", "kind": "character", "name": "玄德", "source": "storyboard",
                        "notes": "从分镜自动提取（短剧原创）", "prompt": ""}])
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))
    asset = store.load_assets()[0]
    assert asset["id"] == "placeholder"
    assert asset["source"] == "novel"
    assert "青色布衣" in asset["notes"]


@pytest.mark.parametrize("response", ["不是JSON", '{"events":[],"facts":[]}', '{"events":[],"relationships":[],"facts":[{}]}'])
def test_invalid_response_keeps_project_unchanged(tmp_path, response):
    store, chapters = seed(tmp_path)
    async def ask(_):
        return response
    with pytest.raises(ValueError):
        asyncio.run(prepare_novel(store, chapters, ask))
    assert not store.load_assets()


def test_missing_designed_asset_rejects_partial_result(tmp_path):
    store, chapters = seed(tmp_path)
    analysis = FakeAnalysis()
    async def ask(prompt):
        return await analysis(prompt) if "原文分析】" in prompt else '{"assets":[]}'
    with pytest.raises(ValueError, match="没有覆盖全部"):
        asyncio.run(prepare_novel(store, chapters, ask))
    assert not store.load_assets()
