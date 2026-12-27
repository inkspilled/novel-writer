"""短剧 AI Worker 回归：用假 LLM 验证真实调用链、范围、去重和 JSON 解析。"""
from __future__ import annotations

import json

import pytest

from src.novel_writer.core.drama import DramaStore
from src.novel_writer.core.llm.base import LLMResponse

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _offline_embedding():
    """Worker 用例不联网：语义检索自动回退 BM25（真实 embedding 另跑集成脚本）。"""
    from src.novel_writer.core import rag

    rag.configure_embedding(None)
    yield
    rag.configure_embedding(None)


class FakeLLM:
    model = "fake-model"

    def __init__(self):
        self.calls: list[str] = []

    async def chat(self, messages, temperature=0.7, max_tokens=4096,
                   thinking="auto", tools=None, model=None):
        user = messages[-1].content
        self.calls.append(user)
        if "只输出 JSON" in user or "JSON 结构" in user:
            content = json.dumps({
                "shots": [
                    {"scene_id": "SC01", "shot_size": "特写", "camera": "推近",
                     "duration_sec": 2.5, "location": "山门", "time": "夜",
                     "characters": "林乐天", "action": "掌心渗血",
                     "dialogue": "林乐天：走。", "sfx": "风声",
                     "transition": "硬切", "status": "draft", "notes": ""},
                    {"scene_id": "SC02", "shot_size": "中景", "camera": "固定",
                     "duration_sec": 3, "location": "石阶", "time": "晨",
                     "characters": "苏月", "action": "拦住去路",
                     "dialogue": "苏月：等等。", "sfx": "", "transition": "硬切",
                     "status": "draft", "notes": ""},
                ]
            }, ensure_ascii=False)
        elif "改编圣经" in user:
            content = "# 改编圣经\n\n## 一句话卖点\n\n废柴逆袭，骨牌吞灵。\n"
        else:
            content = "# 第1集 测试\n\n## 第1场 山门 · 夜\n\n林乐天：走。\n"
        return LLMResponse(
            content=content, model="fake-model",
            usage={"total_tokens": 123}, finish_reason="stop",
        )


def _worker(tmp_path, task, scope="current", chapters=None, current_chapter=1, current_episode=1):
    from src.novel_writer.ui.drama.drama_worker import DramaAIWorker

    store = DramaStore(tmp_path)
    store.ensure({"title": "测试", "target_chapters": 30})
    llm = FakeLLM()
    worker = DramaAIWorker(
        llm=llm, store=store, project_info={"title": "测试"},
        task=task, scope=scope, chapters=chapters or [],
        current_chapter=current_chapter, current_episode=current_episode,
    )
    ok: list[str] = []
    failed: list[str] = []
    worker.finished_ok.connect(ok.append)
    worker.failed.connect(failed.append)
    return worker, store, llm, ok, failed


def test_worker_adapt_calls_model_and_writes_bible(qapp, tmp_path):
    planning = tmp_path / "planning"
    planning.mkdir()
    (planning / "立意.md").write_text("# 立意\n\n废柴逆袭\n", encoding="utf-8")
    worker, store, llm, ok, failed = _worker(tmp_path, "adapt")
    worker.run()
    assert ok and not failed
    assert len(llm.calls) == 1
    assert "废柴逆袭" in "".join(store.bible_text())


@pytest.mark.parametrize("recovers", [True, False])
def test_worker_adapt_handles_null_after_gateway_error(qapp, tmp_path, monkeypatch, recovers):
    import asyncio
    from unittest.mock import AsyncMock

    import httpx
    from openai import AsyncOpenAI
    from src.novel_writer.core.llm import client as client_mod

    worker, store, _, ok, failed = _worker(tmp_path, "adapt")
    store.save_bible("# 原有改编圣经\n")
    final_choices = [{
        "index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": "# 更新后的改编圣经"},
    }] if recovers else []
    responses = iter([
        httpx.Response(500, json={"error": {"message": "Internal Server Error"}}),
        httpx.Response(200, content=b"null", headers={"Content-Type": "application/json"}),
        httpx.Response(200, json={"id": "chat-stub", "object": "chat.completion", "created": 0,
                                  "model": "deepseek-flash", "choices": final_choices}),
    ])
    requests = []

    def handle(request):
        requests.append(request)
        return next(responses)

    def build_client(_):
        return AsyncOpenAI(api_key="stub", base_url="https://test.invalid/v1", max_retries=0,
                           http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))

    monkeypatch.setattr(client_mod.LLMClient, "_build_client", build_client)
    monkeypatch.setattr(client_mod._global_limiter, "acquire", AsyncMock())
    monkeypatch.setattr(client_mod.asyncio, "sleep", AsyncMock())
    worker.llm = client_mod.LLMClient("deepseek-flash")
    try:
        worker.run()
    finally:
        asyncio.run(worker.llm.close())

    assert len(requests) == 3
    if recovers:
        assert ok and not failed
        assert store.bible_text() == "# 更新后的改编圣经\n"
    else:
        assert not ok and "接口返回空响应或缺少答复" in failed[0]
        assert store.bible_text() == "# 原有改编圣经\n"


class _EmptyThenTextLLM(FakeLLM):
    """第一次只回 reasoning（content 空），关思考重试后才给正文。"""

    def __init__(self):
        super().__init__()
        self.thinking_modes: list[str] = []

    async def chat(self, messages, temperature=0.7, max_tokens=4096,
                   thinking="auto", tools=None, model=None):
        self.calls.append(messages[-1].content)
        self.thinking_modes.append(thinking)
        if len(self.calls) == 1:
            return LLMResponse(content="", model="fake-model",
                               usage={"total_tokens": 40}, finish_reason="length")
        return LLMResponse(content="# 改编圣经\n\n## 一句话卖点\n\n废柴逆袭。",
                           model="fake-model",
                           usage={"total_tokens": 60}, finish_reason="stop")


class _AlwaysEmptyLLM(FakeLLM):
    async def chat(self, messages, temperature=0.7, max_tokens=4096,
                   thinking="auto", tools=None, model=None):
        self.calls.append(messages[-1].content)
        return LLMResponse(content="", model="fake-model",
                           usage={"total_tokens": 7}, finish_reason="length")


def test_empty_content_retries_without_thinking(qapp, tmp_path):
    """思考吃满预算导致 content 为空时，自动关思考重试一次，而不是直接失败。"""
    worker, store, _, ok, failed = _worker(tmp_path, "adapt")
    worker.llm = _EmptyThenTextLLM()
    worker.run()
    assert ok and not failed
    assert worker.llm.thinking_modes[:2] == ["off", "off"]  # adapt 本身已关思考
    assert "废柴逆袭" in "".join(store.bible_text())


def test_empty_content_twice_reports_actionable_error(qapp, tmp_path):
    """两次都空：错误信息要说清 finish_reason 和下一步，而不是笼统的「没有内容」。"""
    worker, store, _, ok, failed = _worker(tmp_path, "adapt")
    worker.llm = _AlwaysEmptyLLM()
    worker.run()
    assert failed and not ok
    assert "没有返回正文" in failed[0]
    assert "finish=length" in failed[0]


def test_worker_storyboard_parses_json(qapp, tmp_path):
    _, store, _, _, _ = _worker(tmp_path, "storyboard")
    store.upsert_episode_for_chapter(
        1, "第1章", "# 第1集 测试\n\n## 第1场 山门 · 夜\n\n林乐天：走。\n"
    )
    worker, store, llm, ok, failed = _worker(
        tmp_path, "storyboard", scope="current", current_episode=1
    )
    worker.run()
    assert ok and not failed
    data = store.load_storyboard(1)
    assert len(data["shots"]) == 2
    assert data["shots"][0]["shot_id"] == "E01-S001"
    assert data["shots"][0]["shot_size"] == "特写"
    assert data["script_changed"] is False


def test_storyboard_rejects_empty_template(qapp, tmp_path):
    worker, store, llm, ok, failed = _worker(tmp_path, "storyboard")
    worker.run()
    assert failed and not llm.calls


def test_adaptive_worker_uses_planner_then_writer(qapp, tmp_path):
    worker, store, llm, ok, failed = _worker(
        tmp_path, "segment", chapters=[{"number": n, "title": f"章节{n}", "text": f"第{n}章事件"} for n in range(1, 6)]
    )
    class AdaptiveLLM(FakeLLM):
        async def chat(self, messages, temperature=0.7, max_tokens=4096, **kwargs):
            user = messages[-1].content
            self.calls.append(user)
            if "只输出 JSON" in user:
                return LLMResponse(content=json.dumps({"source_chapters": [1, 2, 3, 4],
                    "title": "追踪", "goal": "发现线索", "hook": "来人是谁", "beats": ["相遇", "追踪"],
                    "carry_reason": "第5章是新冲突"}))
            return LLMResponse(content="# 第1集 追踪\n\n## 第1场 山门 · 夜\n\n张三：走。")
    worker.llm = AdaptiveLLM()
    worker.run()
    assert ok and not failed
    assert len(worker.llm.calls) == 2
    assert store.load_episodes()[0]["source_chapters"] == [1, 2, 3, 4]
    assert store.adaptation_state()["pending_chapters"] == [5]


class _FullFlowLLM(FakeLLM):
    """全流程四阶段的假模型：按 prompt 开头特征分流，避免节选内容误命中。"""

    async def chat(self, messages, temperature=0.7, max_tokens=4096, **kwargs):
        user = messages[-1].content
        self.calls.append(user)
        if "分集策划" in user:  # plan：以「你是短剧分集策划」开头
            return LLMResponse(content=json.dumps({
                "source_chapters": [1], "title": "骨牌", "goal": "夺牌",
                "hook": "来人是谁", "beats": ["相遇"],
                "carry_reason": "素材已用完"}, ensure_ascii=False),
                model="fake-model", usage={"total_tokens": 110}, finish_reason="stop")
        if "剧本拆成" in user:  # 分镜：把第N集剧本拆成 20-40 个镜头
            return LLMResponse(content=json.dumps({"shots": [
                {"scene_id": "SC01", "shot_size": "特写", "camera": "推近",
                 "duration_sec": 2.5, "location": "山门", "time": "夜",
                 "characters": "林乐天", "action": "掌心渗血",
                 "dialogue": "林乐天：走。", "sfx": "", "transition": "硬切",
                 "status": "draft", "notes": ""}]}, ensure_ascii=False),
                model="fake-model", usage={"total_tokens": 120}, finish_reason="stop")
        if "短剧改编圣经" in user:  # adapt：请为下面的小说做一份短剧改编圣经
            return LLMResponse(content="# 改编圣经\n\n## 节奏规则\n\n前 3 秒必须出冲突。\n",
                               model="fake-model", usage={"total_tokens": 100},
                               finish_reason="stop")
        return LLMResponse(content="# 第1集 骨牌\n\n## 第1场 山门 · 夜\n\n林乐天：走。\n",
                           model="fake-model", usage={"total_tokens": 130},
                           finish_reason="stop")


def test_worker_full_pipeline_end_to_end(qapp, tmp_path):
    """全流程：圣经 → 智能分集(规划+剧本) → 分镜 → 资产，一次到底。"""
    chapters = [
        {"number": 1, "title": "第1章 骨牌", "text": "林乐天捡到骨牌。"},
    ]
    worker, store, llm, ok, failed = _worker(
        tmp_path, "full", scope="all", chapters=chapters, current_chapter=1
    )
    full_llm = _FullFlowLLM()
    worker.llm = full_llm
    usages: list[dict] = []
    worker.usage_updated.connect(usages.append)
    worker.run()
    assert ok and not failed, failed
    # 调用顺序：圣经 → 分集规划 → 剧本 → 分镜，共 4 次模型调用
    assert len(full_llm.calls) == 4
    assert "短剧改编圣经" in full_llm.calls[0]
    assert "分集策划" in full_llm.calls[1]
    assert store.load_episodes()[0]["source_chapters"] == [1]
    assert len(store.load_storyboard(1)["shots"]) == 1
    assert any(a["name"] == "林乐天" for a in store.load_assets())  # 资产已提取
    assert usages and usages[-1]["total_tokens"] == 460  # usage 逐次累计


def test_worker_full_skips_existing_bible(qapp, tmp_path):
    """全流程不覆盖已有圣经：预置圣经后不再发起改编调用。"""
    store = DramaStore(tmp_path)
    store.ensure({"title": "测试", "target_chapters": 30})
    store.save_bible("# 已有圣经\n\n节奏规则：前 3 秒冲突。\n")
    worker, _, llm, ok, failed = _worker(
        tmp_path, "full", scope="all",
        chapters=[{"number": 1, "title": "第1章", "text": "林乐天捡到骨牌。"}],
    )
    worker.store = store
    full_llm = _FullFlowLLM()
    worker.llm = full_llm
    worker.run()
    assert ok and not failed, failed
    assert all("短剧改编圣经" not in c for c in full_llm.calls)  # 没有改编调用


def test_worker_assets_extracts_locally_without_llm(qapp, tmp_path):
    """资产任务是本地规则提取：零模型调用，仍走统一的 worker 通道。"""
    store = DramaStore(tmp_path)
    store.ensure({"title": "测试", "target_chapters": 30})
    store.upsert_episode_for_chapter(
        1, "第1章", "# 第1集 测试\n\n## 第1场 山门 · 夜\n\n林乐天：走。\n"
    )
    store.save_storyboard(1, {"shots": [{
        "shot_id": "E01-S001", "scene_id": "SC01", "shot_size": "特写",
        "camera": "固定", "duration_sec": 2.5, "location": "山门", "time": "夜",
        "characters": "林乐天、苏月", "action": "掌心渗血", "dialogue": "",
        "sfx": "", "transition": "硬切", "status": "draft", "notes": "",
    }]}, update_source=True)
    worker, store, llm, ok, failed = _worker(tmp_path, "assets")
    worker.run()
    assert ok and not failed
    assert llm.calls == []  # 本地规则，不调模型
    names = {a["name"] for a in store.load_assets()}
    assert {"林乐天", "苏月", "山门"} <= names
    # 再跑一次不堆重复（提取按 kind+name 去重）
    worker2, _, _, ok2, _ = _worker(tmp_path, "assets")
    worker2.run()
    assert ok2
    assert len(store.load_assets()) == 3


def test_adapt_prompt_slices_planning_docs(qapp, tmp_path):
    """改编圣经任务不能把四份规划文档全文塞进去。"""
    planning = tmp_path / "planning"
    planning.mkdir()
    for name in ("立意.md", "大纲.md", "人物设定.md", "世界观.md"):
        (planning / name).write_text(
            f"# {name}\n\n## 节奏规则\n" + "铺陈设定。" * 800, encoding="utf-8"
        )
    worker, store, _, _, _ = _worker(tmp_path, "adapt")
    prompt = worker._adapt_prompt()
    assert "按预算切片" in prompt
    assert len(prompt) < 12000  # 四份各 3200+ 字，必须裁
    assert "切片" in worker._context_note


def test_adapt_prompt_includes_rolling_summary(qapp, tmp_path):
    """改编圣经要用「已写了什么」的滚动摘要，而不是只看规划稿。"""
    (tmp_path / "summary").mkdir()
    (tmp_path / "summary" / "第1-10章摘要.md").write_text(
        "# 剧情摘要\n顾言被退婚，三个月后夺回家产。", encoding="utf-8"
    )
    worker, store, _, _, _ = _worker(tmp_path, "adapt")
    prompt = worker._adapt_prompt()
    assert "已完成章节滚动摘要" in prompt
    assert "夺回家产" in prompt


def test_adapt_imported_novel_uses_bounded_opening_samples(qapp, tmp_path):
    chapters = [{"number": i, "title": f"第{i}回", "text": f"原文线索{i}：" + "风吹过街道。" * 800}
                for i in range(1, 8)]
    worker, _, _, _, _ = _worker(tmp_path, "adapt", chapters=chapters)
    prompt = worker._adapt_prompt()
    assert "原文开篇样本" in prompt
    assert "原文线索1" in prompt
    assert "原文线索5" in prompt
    assert "原文线索6" not in prompt
    assert "不要凭书名" in prompt
    assert "不代表已阅读全书" in prompt
    assert len(prompt) < 9000


def test_adapt_with_planning_does_not_add_raw_opening(qapp, tmp_path):
    planning = tmp_path / "planning"
    planning.mkdir()
    (planning / "大纲.md").write_text("已有剧情大纲。", encoding="utf-8")
    worker, _, _, _, _ = _worker(tmp_path, "adapt", chapters=[
        {"number": 1, "title": "第一回", "text": "不应重复读入的原文"}])
    prompt = worker._adapt_prompt()
    assert "已有剧情大纲" in prompt
    assert "不应重复读入的原文" not in prompt


class _ResumeFlowLLM(FakeLLM):
    """全流程用：分集规划 / 剧本 / 分镜各回各的。"""

    async def chat(self, messages, temperature=0.7, max_tokens=4096,
                   thinking="auto", tools=None, model=None):
        prompt = messages[-1].content
        self.calls.append(prompt)
        if "source_chapters" in prompt:
            content = json.dumps({
                "source_chapters": [3, 4, 5], "title": "反杀", "goal": "夺回家产",
                "hook": "谁在暗处", "beats": ["亮牌", "反杀"], "carry_reason": "本轮吃完",
            }, ensure_ascii=False)
            finish = "stop"
        elif "JSON 结构" in prompt:
            content = json.dumps({"shots": [{
                "scene_id": "SC01", "shot_size": "近景", "camera": "推近",
                "duration_sec": 3, "location": "祠堂", "time": "夜",
                "characters": "顾言", "action": "把令牌拍在桌上",
                "dialogue": "顾言：从今天起。", "sfx": "", "transition": "硬切",
                "status": "draft", "notes": "",
            }]}, ensure_ascii=False)
            finish = "stop"
        else:
            content = "# 第2集 反杀\n\n## 第1场 祠堂 · 夜\n\n顾言：从今天起。"
            finish = "stop"
        return LLMResponse(content=content, model="fake-model",
                           usage={"total_tokens": 100}, finish_reason=finish)


def _seed_half_done_project(tmp_path):
    """第1集已完成（剧本+分镜），第3–5章待用，圣经是人工精修版。"""
    store = DramaStore(tmp_path)
    store.ensure({"title": "测试", "target_chapters": 30})
    chapters = [
        {"number": n, "title": f"章{n}", "text": f"第{n}章正文：顾言拔刀，血溅三尺。"}
        for n in range(1, 6)
    ]
    store.save_bible("# 改编圣经（人工精修）\n\n## 一句话卖点\n\n骨牌吞灵，废柴逆袭。")
    store.commit_adaptive_episode(
        1,
        {"title": "开局", "goal": "退婚", "hook": "令牌现身", "beats": ["退婚"],
         "source_chapters": [1, 2], "carry_reason": ""},
        chapters[:2],
        "# 第1集 开局\n\n## 第1场 山门 · 夜\n\n顾言：走。",
    )
    store.save_storyboard(1, {"shots": [{
        "shot_id": "E01-S001", "scene_id": "SC01", "shot_size": "特写",
        "camera": "固定", "duration_sec": 2, "location": "山门", "time": "夜",
        "characters": "顾言", "action": "握紧骨牌", "dialogue": "",
        "sfx": "", "transition": "硬切", "status": "draft", "notes": "",
    }]}, update_source=True)
    return store, chapters


def test_full_flow_skips_finished_and_only_fills_gaps(qapp, tmp_path):
    """全流程：圣经/已生成剧本/已拆分镜都不动，只补待用章节与缺的分镜。"""
    store, chapters = _seed_half_done_project(tmp_path)
    worker, _, _, ok, failed = _worker(tmp_path, "full", scope="all", chapters=chapters)
    worker.llm = _ResumeFlowLLM()
    worker.run()

    assert ok and not failed, failed
    assert len(worker.llm.calls) == 3  # 分集规划 + 剧本 + 新一集分镜

    # 圣经没被覆盖
    assert "人工精修" in store.bible_text()
    # 第1集剧本与分镜保持原样
    assert "顾言：走。" in store.load_script(1)
    assert store.load_storyboard(1)["shots"][0]["shot_id"] == "E01-S001"
    # 待用章节被消费成第2集
    ep2 = next(e for e in store.load_episodes() if e["number"] == 2)
    assert ep2["source_chapters"] == [3, 4, 5]
    assert "第2集 反杀" in store.load_script(2)
    # 第2集分镜补上，资产清单非空
    assert store.load_storyboard(2)["shots"]
    assert store.load_assets()
    # 汇总里说明了跳过了什么
    assert "跳过" in ok[0] and "圣经" in ok[0]


def test_full_flow_second_run_is_a_noop(qapp, tmp_path):
    """再跑一次全流程：没有任何待用素材/缺分镜时不该报错，也不该再调模型。"""
    store, chapters = _seed_half_done_project(tmp_path)
    worker, _, _, ok, failed = _worker(tmp_path, "full", scope="all", chapters=chapters)
    worker.llm = _ResumeFlowLLM()
    worker.run()
    assert ok and not failed

    again, _, _, ok2, failed2 = _worker(tmp_path, "full", scope="all", chapters=chapters)
    again.llm = _ResumeFlowLLM()
    again.run()
    assert ok2 and not failed2, failed2
    assert again.llm.calls == []  # 全部已完成 → 一次模型都不调
    assert "跳过" in ok2[0]


def test_storyboard_prompt_carries_prompt_engineering_rules(qapp, tmp_path):
    """文章的分镜规则要真的进模型提示词，不能只活在文档里。"""
    from src.novel_writer.ui.drama.drama_worker import DramaAIWorker

    store = DramaStore(tmp_path)
    store.ensure({"title": "测试"})
    worker = DramaAIWorker(None, store, {}, "storyboard")
    prompt = worker._storyboard_prompt(
        {"number": 1, "title": "第1集"}, "## 第1场 山门 · 夜\n\n林乐天：走。", 90
    )
    for needle in (
        "38%", "62%",                 # 黄金比例构图
        "平视正面全片最多两次",        # 每镜换角度
        "机位，运镜",                 # camera 同时写机位和运镜
        "画面左/右",                  # 方向按画面写
        "同时",                       # 多人动作有先后
        "镜子和倒影",                 # AI 固定弱点
        "道具",                       # 道具交代来源
        "transition 写清怎么接下一镜",
    ):
        assert needle in prompt, needle


def test_storyboard_prompt_carries_visual_tone(qapp, tmp_path):
    """企划的风格与配色要进分镜提示词，否则镜头构图和整体视觉会脱节。"""
    from src.novel_writer.ui.drama.drama_worker import DramaAIWorker

    store = DramaStore(tmp_path)
    store.ensure({"title": "测试"})
    store.save_series({"style": "仙侠写实", "palette": "夜戏冷蓝 + 暖黄灯笼"})
    worker = DramaAIWorker(None, store, {}, "storyboard")
    prompt = worker._storyboard_prompt(
        {"number": 1, "title": "第1集"}, "## 第1场 山门 · 夜\n\n林乐天：走。", 90
    )
    assert "视觉基调" in prompt
    assert "仙侠写实" in prompt and "夜戏冷蓝 + 暖黄灯笼" in prompt


class _KeyframeLLM:
    model = "fake-keyframe"

    async def chat(self, messages, temperature=0.7, max_tokens=4096,
                   thinking="auto", tools=None, model=None):
        content = json.dumps({"shots": [{
            "shot_id": "E01-S001",
            "first_frame": "顾言站在藏经阁门口，手边木匣清晰可见",
            "last_frame": "顾言停在书架前，木匣在手里",
            "motion": "顾言朝画面左走两步，抬手抽出木匣",
        }]}, ensure_ascii=False)
        return LLMResponse(content=content, model="fake-keyframe",
                           usage={"total_tokens": 10}, finish_reason="stop")


def test_worker_keyframes_saves_briefs(qapp, tmp_path):
    worker, store, _llm, ok, failed = _worker(tmp_path, "keyframes")
    store.save_storyboard(1, {"shots": [{
        "shot_id": "E01-S001", "shot_size": "全景", "camera": "平视，固定",
        "duration_sec": 3, "location": "藏经阁", "time": "夜", "characters": "顾言",
        "action": "顾言朝画面左走两步", "dialogue": "", "sfx": "",
        "transition": "硬切", "status": "draft", "notes": "",
    }]})
    worker.llm = _KeyframeLLM()
    worker.run()
    assert ok and not failed, failed
    briefs = store.load_keyframes(1)["shots"]
    assert briefs and briefs[0]["shot_id"] == "E01-S001"
    assert "木匣" in briefs[0]["first_frame"]


def test_worker_video_generates_clips_and_episode(qapp, tmp_path, monkeypatch):
    """首尾帧图 → 视频片段 → 合成：用假客户端验证整条链路，不碰真 ComfyUI。"""
    import src.novel_writer.core.image_generation as image_mod
    import src.novel_writer.core.video_generation as video_mod

    worker, store, _llm, ok, failed = _worker(tmp_path, "video")
    store.save_storyboard(1, {"shots": [{
        "shot_id": "E01-S001", "shot_size": "全景", "camera": "平视，固定",
        "duration_sec": 3, "location": "藏经阁", "time": "夜", "characters": "顾言",
        "action": "顾言朝画面左走两步", "dialogue": "", "sfx": "",
        "transition": "硬切", "status": "draft", "notes": "",
    }]})
    store.save_keyframes(1, [{
        "shot_id": "E01-S001", "first_frame": "顾言在门口",
        "last_frame": "顾言在书架前", "motion": "顾言朝画面左走两步",
    }])
    from src.novel_writer.core.drama_production import confirm
    from src.novel_writer.core.drama_review import save_review
    from PIL import Image
    import io
    stream = io.BytesIO()
    Image.new("RGB", (72,128), "blue").save(stream, format="PNG")
    for which in ("first", "last"):
        store.save_keyframe_image(1, "E01-S001", which, stream.getvalue())
    confirm(store, 1, "story")
    confirm(store, 1, "style")
    save_review(store, "submit", 1, "## E01-S001\n通过")

    class FakeImage:
        def generate(self, positive, negative="", prefix="", width=1024, height=1024, **kwargs):
            return b"PNG"
        def close(self):
            pass

    class FakeVideo:
        def generate(self, prompt, first, last, prefix="", width=720, height=1280,
                     seed=None, length=3.0):
            assert first.is_file() and last.is_file()
            return b"MP4", "clip.mp4"
        def close(self):
            pass

    def fake_concat(clips, output):
        output.write_bytes(b"EPISODE")
        return True

    monkeypatch.setattr(image_mod, "config_from_app", lambda: {"provider": "comfyui", "workflow": "x"})
    monkeypatch.setattr(image_mod, "configuration_error", lambda cfg: "")
    monkeypatch.setattr(image_mod, "create_client", lambda cfg: FakeImage())
    monkeypatch.setattr(video_mod, "config_from_app", lambda: {"provider": "comfyui", "workflow": "x"})
    monkeypatch.setattr(video_mod, "configuration_error", lambda cfg: "")
    monkeypatch.setattr(video_mod, "create_client", lambda cfg, *, drama_dir: FakeVideo())
    monkeypatch.setattr(video_mod, "concat_clips", fake_concat)

    worker.run()
    assert ok and not failed, failed

    clip = store.episode_clip_dir(1) / "E01-S001.mp4"
    assert clip.read_bytes() == b"MP4"
    assert store.episode_video_path(1).read_bytes() == b"EPISODE"
