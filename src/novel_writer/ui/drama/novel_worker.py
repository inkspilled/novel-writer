"""原著准备只做原文分析与素材登记，后续使用现有短剧工作流。"""
import asyncio

from ...core.novel_drama import prepare_novel


class NovelWorkerMixin:
    async def _run_novel_prep(self):
        agent = self._make_agent("原著准备", "你是原著分析与短剧美术设定助手。只依据提供的原文分析事实，区分事实与视觉设计，按要求返回 JSON。", .3, 8192)
        selected = None
        if self.scope == "current":
            number = self.current_chapter or (int(self.chapters[0]["number"]) if self.chapters else 0)
            selected = [number]
        async def ask(prompt):
            if self._stop:
                raise asyncio.CancelledError
            text, usage, elapsed = await self._ask(agent, prompt, thinking="off", max_tokens=8192)
            self.log.emit(f"原著准备 · {elapsed:.1f}s · {self._usage(usage)}")
            return text
        self.agent_state.emit("prompt", "working", "分析原著剧情、人物关系与视觉素材")
        try:
            result = await prepare_novel(self.store, self.chapters, ask, selected_numbers=selected,
                                         stopped=lambda: self._stop, log=self.log.emit, progress=self.progress.emit)
        except BaseException:
            self.agent_state.emit("prompt", "error", "本次未完成，已完成进度保留")
            raise
        self.agent_state.emit("prompt", "done", "原著摘要、关系与素材已就绪")
        return (f"原著准备完成：{result['chapters']}章，现有{result['assets']}项素材。"
                "可在资产页查看原著资料，接下来使用现有短剧流程生成定妆、剧本与分镜。")
