import os
import json

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from src.novel_writer.core.llm.base import LLMResponse
from src.novel_writer.core.drama import DramaStore
from src.novel_writer.core.drama_adaptation import AdaptiveDramaRunner
from src.novel_writer.ui.drama.drama_worker import DramaAIWorker
from tests.test_novel_drama import FakeAnalysis, RAW


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class LLM:
    model = "test"
    def __init__(self):
        self.analysis = FakeAnalysis()

    async def chat(self, messages, temperature=.3, max_tokens=8192, **kwargs):
        return LLMResponse(content=await self.analysis(messages[-1].content), model=self.model, usage={"total_tokens": 20})


def test_imported_txt_preparation_feeds_normal_drama_without_creating_episode(qapp, tmp_path, monkeypatch):
    from src.novel_writer.core.novel_importer import parse_novel, create_imported_project
    from src.novel_writer.models.project import Project
    source = tmp_path / "原著.txt"
    source.write_text("第一回\n" + RAW, encoding="utf-8")
    directory = create_imported_project(parse_novel(source), source, tmp_path / "projects", "原著")
    novel = Project.load(directory)
    store = DramaStore(directory)
    store.ensure({"title": novel.title})
    episodes_before = store.load_episodes()
    worker = DramaAIWorker(LLM(), store, {"title": novel.title}, "novel_prep", "all",
                           [{"number": c.number, "title": c.title, "text": c.content} for c in novel.chapters])
    async def forbidden(*args, **kwargs):
        pytest.fail("原著准备不应分集、出图、分镜或生成视频")
    for method in ("_run_segment", "_asset_images", "_run_storyboard", "_frame_images", "_video_production"):
        monkeypatch.setattr(worker, method, forbidden)
    errors, ok = [], []
    worker.failed.connect(errors.append)
    worker.finished_ok.connect(ok.append)
    worker.run()
    assert ok and not errors
    assert store.load_episodes() == episodes_before
    assert "青色布衣" in store.makeup_prompt(store.load_assets()[0], "front")[0]
    assert "玄德拔剑" in worker._adapt_prompt()
    assert "## 玄德" in worker._read_planning("人物设定.md")
    runner = AdaptiveDramaRunner(store, forbidden)
    assert "玄德" in runner._known_names()
    assert not list(directory.rglob("*.zip"))


def test_prep_modes_are_original_chapter_scopes(qapp):
    from src.novel_writer.ui.drama.drama_mode_dialog import DramaModeDialog
    dialog = DramaModeDialog(initial_task="novel_prep")
    try:
        assert dialog.get_result() == ("novel_prep", "all")
        dialog.radio_current.setChecked(True)
        assert dialog.get_result() == ("novel_prep", "current")
        assert dialog._mode_combo.findData("novel_trial") == -1
        assert "原文" in dialog._scope_group.title()
    finally:
        dialog.close()


def test_manual_planning_remains_primary(qapp, tmp_path):
    from src.novel_writer.core import project_io
    store = DramaStore(tmp_path)
    store.ensure({"title": "原著"})
    project_io.write_md(tmp_path / "planning/人物设定.md", "## 人工人物\n固定设定")
    project_io.write_md(store.root / "novel_prep/planning/人物设定.md", "## 原著人物\n自动分析")
    worker = DramaAIWorker(LLM(), store, {}, "novel_prep")
    assert "人工人物" in worker._read_planning("人物设定.md")


def test_import_preparation_flows_through_all_normal_text_stages(qapp, tmp_path):
    from src.novel_writer.core.novel_importer import parse_novel, create_imported_project
    from src.novel_writer.models.project import Project
    from src.novel_writer.core import rag
    rag.configure_embedding(None)
    source = tmp_path / "原著.txt"
    source.write_text("第一回\n" + RAW, encoding="utf-8")
    directory = create_imported_project(parse_novel(source), source, tmp_path / "projects", "原著")
    novel = Project.load(directory)
    store = DramaStore(directory)
    store.ensure({"title": novel.title})
    chapters = [{"number": c.number, "title": c.title, "text": c.content} for c in novel.chapters]
    prep = DramaAIWorker(LLM(), store, {"title": novel.title}, "novel_prep", "all", chapters)
    prep.run()
    class TextLLM:
        model = "test"
        def __init__(self):
            self.calls = {}

        async def chat(self, messages, temperature=.3, max_tokens=8192, **kwargs):
            prompt = messages[-1].content
            if "first_frame" in prompt and "last_frame" in prompt:
                stage = "keyframes"
                text = json.dumps({"shots": [{"shot_id": "E01-S001", "first_frame": "玄德穿青色布衣站在画面左侧，剑在腰间。",
                                             "last_frame": "玄德站在原位，剑已拔出。", "motion": "玄德抬手拔剑，手停在腰间。"}]}, ensure_ascii=False)
            elif prompt.startswith("你是短剧分集策划"):
                stage = "plan"
                text = json.dumps({"source_chapters": [1], "title": "出发", "goal": "拔剑", "hook": "下一步去哪里", "beats": ["拔剑"], "carry_reason": ""}, ensure_ascii=False)
            elif "JSON 结构" in prompt:
                stage = "storyboard"
                text = json.dumps({"shots": [{"shot_id": "E01-S001", "characters": "玄德", "location": "", "action": "玄德拔剑", "duration_sec": 3}]}, ensure_ascii=False)
            elif "短剧改编圣经" in prompt:
                stage = "adapt"
                text = "# 改编圣经\n\n## 视觉锚点\n玄德两耳垂肩，青色布衣。"
            else:
                stage = "script"
                text = "# 第1集 出发\n\n## 第1场 室外 · 日\n\n玄德拔剑。\n玄德：走。"
            self.calls[stage] = prompt
            return LLMResponse(content=text, model=self.model, usage={"total_tokens": 20})
    llm = TextLLM()
    errors = []
    worker = DramaAIWorker(llm, store, {"title": novel.title}, "full", "current", chapters)
    worker.failed.connect(errors.append)
    worker.run()
    assert not errors
    assert {"adapt", "plan", "script", "storyboard"} <= set(llm.calls)
    for stage in ("adapt", "plan", "script"):
        assert "玄德拔剑" in llm.calls[stage]
        assert "结义兄弟" in llm.calls[stage]
    assert "青色布衣" in llm.calls["storyboard"]
    frames = DramaAIWorker(llm, store, {}, "keyframes", "current", chapters, current_episode=1)
    frames.failed.connect(errors.append)
    frames.run()
    assert not errors
    assert "青色布衣" in llm.calls["keyframes"]
    assert store.load_keyframes(1)["shots"]
    assert "青色布衣" in store.makeup_prompt(store.load_assets()[0], "front")[0]


def test_storyboard_visual_hints_follow_processing_episode(qapp, tmp_path):
    from src.novel_writer.core import project_io
    store = DramaStore(tmp_path)
    store.ensure({"title": "原著"})
    store.save_assets([
        {"id": "a", "kind": "character", "name": "玄德", "source": "novel", "notes": "青衣长脸"},
        {"id": "b", "kind": "character", "name": "悟空", "source": "novel", "notes": "金睛猴脸"},
    ])
    project_io.write_md(store.script_path(1), "玄德拔剑")
    project_io.write_md(store.script_path(2), "悟空举棒")
    worker = DramaAIWorker(LLM(), store, {}, "storyboard", "all", current_episode=1)
    prompt = worker._storyboard_prompt({"number": 2}, "悟空举棒", 60)
    assert "金睛猴脸" in prompt
    assert "青衣长脸" not in prompt
