"""工作流启动/进度/停止"""
from __future__ import annotations

from PySide6.QtWidgets import QDialog, QMessageBox

from ..workflow.workflow_panel import WorkflowThread
from ..workflow.refresh_thread import ChapterRefreshThread
from ..project.project_dialogs import WorkflowModeDialog
from ...core.workflow import (
    WorkflowRunner, WorkflowDef, DEFAULT_WORKFLOW, WorkflowMode, build_workflow,
    PLANNING_STEP_IDS, refresh_builtin_workflow,
)
from ...core.workflow.chapter_refresh import KIND_LABELS, RefreshOutcome
from ...core.workflow.freshness import chapter_artifacts_stale
from ...core import project_io
from ...locales import t
from ...core.logger import get_logger

logger = get_logger(__name__)

_AUTO_REFRESH_KINDS = frozenset({"quality_check", "digest", "summary", "proofread"})


class WorkflowMixin:
    def _setup_workflow(self):
        """初始化工作流：加载定义，连接信号。"""
        bar = self.agent_panel.workflow_bar
        bar.start_requested.connect(self._workflow_start)
        bar.stop_requested.connect(self._workflow_stop)
        self._wf_runner: WorkflowRunner | None = None
        self._wf_thread: WorkflowThread | None = None
        self._refresh_thread: ChapterRefreshThread | None = None
        self._wf_def: WorkflowDef | None = None
        self._wf_progress: dict = {}

    def _default_wf_data(self) -> dict:
        """默认工作流定义（带当前项目信息）。"""
        return {
            "name": DEFAULT_WORKFLOW["name"],
            "description": DEFAULT_WORKFLOW["description"],
            "steps": DEFAULT_WORKFLOW["steps"],
            "project": {
                "title": self.project.title,
                "genre": self.project.genre,
                "style": self.project.style,
                "narrative_voice": self.project.narrative_voice,
                "meme_level": self.project.meme_level,
                "target_chapters": self.project.target_chapters or 100,
            },
        }

    def _load_workflow_for_project(self):
        """为当前项目加载工作流定义。"""
        if not self.project.project_dir:
            return
        saved_wf = project_io.load_workflow(self.project.project_dir)
        self._wf_progress = saved_wf.get("progress", {})
        wf_data = saved_wf.get("workflow")
        if wf_data:
            self._wf_def = WorkflowDef.from_dict(wf_data)
        else:
            self._wf_def = WorkflowDef.from_dict(self._default_wf_data())
        self.agent_panel.workflow_bar.set_has_workflow(True)
        self.agent_panel.workflow_bar.set_progress(
            self._wf_percent(self._wf_progress, self._wf_def)
        )
        self.agent_panel.workflow_bar.set_summary(
            self._wf_summary(self._wf_progress), self._wf_body_percent()
        )

    def _workflow_start(self):
        """开始执行工作流 — 先弹出模式选择对话框。"""
        if self._refresh_thread_running():
            self.statusBar().showMessage(
                "正在重算过期产物，请等待完成后再启动工作流。", 6000
            )
            return
        if getattr(self, "mode_tabs", None) and self.mode_tabs.currentIndex() == 1:
            QMessageBox.information(
                self, "短剧工作流",
                "当前在「短剧」大页签。\n短剧工作流在右侧面板，小说工作流请切回「小说」页签。"
            )
            return
        if not self.project.title:
            QMessageBox.information(self, t("dialog_prompt"), t("workflow_no_project"))
            return
        if not self.agents:
            QMessageBox.information(self, t("dialog_prompt"), t("workflow_no_agents"))
            return

        # 断点恢复：检测上次未完成的进度，询问用户（返回 True 表示已处理，直接返回）
        if self._try_resume_workflow():
            return

        dialog = WorkflowModeDialog(
            self.project.project_dir, self.project.target_chapters or 100, self,
            default_speed=self.project.speed_profile,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        mode, start_ch, end_ch, speed = dialog.get_result()

        # 保存目标章节数与速度档位到项目配置（下次打开默认沿用）
        if end_ch > 0:
            self.project.target_chapters = end_ch
        self.project.speed_profile = speed
        if self.project.project_dir:
            self.project.save()

        # 新书模式：检查是否已有章节内容
        if mode in (WorkflowMode.NEW_BOOK, WorkflowMode.NEW_BOOK_PLANNING) and self.project.project_dir:
            chapters = project_io.scan_chapters(self.project.project_dir)
            has_content = any(c["content_path"].stat().st_size > 0 for c in chapters)
            if has_content:
                QMessageBox.warning(
                    self, t("dialog_prompt"),
                    "该项目已有章节内容，不能执行新书工作流。\n请使用「续写」或「查漏补缺」模式。"
                )
                return

        # 构建工作流
        project_info = {
            "title": self.project.title,
            "genre": self.project.genre,
            "style": self.project.style,
            "narrative_voice": self.project.narrative_voice,
            "meme_level": self.project.meme_level,
            "theme": self.project.theme,
            "target_chapters": end_ch,
            "seal_chapters": self.config.get("seal_chapters", False),
            "enable_offscreen_tick": self.config.get("enable_offscreen_tick", True),
            "fast_model": self.config.get("fast_model", ""),
            "_project_dir": str(self.project.project_dir),
        }
        self._wf_def = build_workflow(
            mode, project_info, start_ch, end_ch, speed_profile=speed,
        )
        self._wf_progress = {}

        # 保存工作流定义
        wf_dict = self._wf_def.to_dict()
        project_io.save_workflow(self.project.project_dir, {
            "workflow": wf_dict,
            "progress": {},
        })

        self._launch_workflow(self._wf_def, self._wf_progress)

    def _try_resume_workflow(self) -> bool:
        """检测 workflow.json 中的未完成进度，询问是否从断点继续。

        Returns:
            True 表示启动流程已被处理（已续跑或用户取消），调用方直接返回；
            False 表示无进度或用户选择重新开始，走正常新建流程。
        """
        if not self.project.project_dir:
            return False
        saved = project_io.load_workflow(self.project.project_dir)
        progress = saved.get("progress") or {}
        wf_data = saved.get("workflow")
        if not wf_data or not self._progress_incomplete(progress):
            return False
        ret = QMessageBox.question(
            self, t("dialog_prompt"),
            "检测到上次工作流未完成，是否从断点继续？\n（选择「No」将重新开始并覆盖进度）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
        )
        if ret == QMessageBox.StandardButton.Cancel:
            return True
        if ret != QMessageBox.StandardButton.Yes:
            return False
        # 内置工作流：用当前代码的提示词刷新定义（旧存档会带着老指令跑完）；
        # 自定义/结构有改动的工作流保持存档原样。
        start_ch = int((progress.get("chapter") or {}).get("current", 0)) + 1
        fresh_wf = refresh_builtin_workflow(
            wf_data,
            {
                "title": self.project.title,
                "genre": self.project.genre,
                "style": self.project.style,
                "narrative_voice": self.project.narrative_voice,
                "meme_level": self.project.meme_level,
                "theme": self.project.theme,
                "_project_dir": str(self.project.project_dir),
            },
            start_chapter=start_ch,
        )
        if fresh_wf:
            wf_data = fresh_wf
            project_io.save_workflow(
                self.project.project_dir, {"workflow": fresh_wf, "progress": progress}
            )
            logger.info("断点续跑：已刷新内置工作流定义（start=%d）", start_ch)
        self._wf_def = WorkflowDef.from_dict(wf_data)
        self._wf_progress = dict(progress)
        self._launch_workflow(self._wf_def, self._wf_progress)
        return True

    @staticmethod
    def _progress_incomplete(progress: dict) -> bool:
        """进度里是否存在未完成的步骤（循环步骤看 current 是否跑满；下划线开头为内部键）。"""
        for k, v in progress.items():
            if k.startswith("_"):
                continue
            if isinstance(v, dict):
                if v.get("current", 0) < v.get("total", 1):
                    return True
            elif v != "done":
                return True
        return False

    def _launch_workflow(self, wf_def, progress: dict):
        """创建工作流执行器与后台线程并启动。"""
        self._configure_retrieval()
        wf_def.project.update(narrative_voice=self.project.narrative_voice, meme_level=self.project.meme_level)
        max_context_tokens = self.config.get("max_context_tokens", 48_000)
        self._wf_runner = WorkflowRunner(
            agents=self.agents,
            project_dir=self.project.project_dir,
            project_info=wf_def.project,
            max_context_tokens=max_context_tokens,
            rotate_agents=self.config.get("rotate_agents", False),
            enable_tools=self.config.get("enable_tools", True),
        )

        self._wf_thread = WorkflowThread(
            self._wf_runner, wf_def, progress
        )

        # 连接线程信号（WorkflowThread.run() 会覆盖 runner 回调，所以连信号）
        self._wf_thread.step_started.connect(self._on_wf_step_started)
        self._wf_thread.step_finished.connect(self._on_wf_step_finished)
        self._wf_thread.step_error.connect(self._on_wf_step_error)
        self._wf_thread.progress_updated.connect(self._on_wf_progress)
        self._wf_thread.log_message.connect(self._on_wf_log)
        self._wf_thread.story_track.connect(self._on_wf_story_track)
        self._wf_thread.chapter_chunk.connect(self._on_wf_chapter_chunk)
        self._wf_thread.workflow_done.connect(self._on_wf_done)
        self._wf_thread.workflow_stopped.connect(self._on_wf_stopped)

        self.agent_panel.workflow_bar.set_usage({})
        self.agent_panel.on_workflow_started()
        self._wf_thread.start()

    def _on_wf_chapter_chunk(self, step_id: str, n: int, kind: str, text: str):
        if step_id != "chapter":
            return
        if kind == "thinking":
            self.editor.set_stream_status("思考中…")
            return
        if kind == "text" and text:
            self.editor.append_stream_chapter(n, text)

    def _on_wf_step_started(self, step_id: str, n: int, agent_title: str):
        self.agent_panel.on_workflow_step_started(step_id, n, agent_title)
        if step_id == "chapter":
            self.editor.start_stream_chapter(n)
        self.agent_panel.workflow_bar.set_current_step(step_id, agent_title, n, 0)
        # 工作流日志只走 WorkflowMiniBar / runs，不写聊天记录，避免污染 chat.db

    def _on_wf_step_finished(self, step_id: str, n: int, agent_title: str, response: str):
        self.agent_panel.on_workflow_step_finished(step_id, n, agent_title)
        # 章节步骤完成后：结束流式预览，刷新侧边栏并载入最终文件
        if step_id == "chapter":
            # 用户中途点了别的章就别抢回编辑器；只刷新侧边栏，让他自己点第 n 章。
            following = self.editor.is_streaming_chapter(n)
            self.editor.end_stream_chapter()
            self._refresh_chapters()
            if following:
                for ch in self.project.chapters:
                    if ch.number == n:
                        self.editor.load_chapter(ch, switch_tab=True)
                        break
        # 规划步骤 / 规划反哺（含章节细纲）完成后刷新编辑器
        if step_id in PLANNING_STEP_IDS or step_id.startswith("update_"):
            self.editor.refresh_planning()
        # 故事线台账：sediment 完成后统一同步并 emit story_track，由 _on_wf_story_track 刷新；
        # chapter 步骤结束时刷新一次，先显示上一章已对账的结果。
        if step_id == "chapter":
            self.editor.world_page.reload_storyline()
        if step_id in ("world_state_update", "percept_extract", "offscreen_tick", "characters", "update_characters"):
            # 世界状态里的位置/目标已同步进角色档案，人物页立即反映
            self.editor.world_page.character_page.reload()
        if step_id in {
            "inspiration", "sim", "chapter_summary", "summary",
            "quality_check", "proofread", "review", "review_panel",
            "outline_review",
            "world_state_update", "sediment",
        }:
            # 写作台只读页：工作流产出后刷新当前页，不打断写作
            self.editor.assist_page.reload()
        if step_id == "world_state_update":
            self.editor.world_page.item_page.reload()
            self.editor.world_page.location_page.reload()

    def _on_wf_story_track(self, payload: dict):
        """故事线台账对账完成 → 刷新「世界→故事线」（唯一刷新点）。"""
        self.editor.world_page.reload_storyline()
        self.editor.world_page.character_page.reload()

    def _on_wf_step_error(self, step_id: str, error: str):
        if step_id == "chapter":
            self.editor.end_stream_chapter()
        self.agent_panel.on_workflow_step_error(step_id, error)

    def _on_wf_log(self, msg: str):
        self.agent_panel.workflow_bar.append_log(msg)
        self.statusBar().showMessage(msg, 5000)

    def _workflow_stop(self):
        if self._wf_thread and self._wf_thread.isRunning():
            self._wf_thread.request_stop()

    def _wf_summary(self, progress: dict | None = None) -> str:
        """两段式摘要：规划完成数 + 正文完成数/目标数。"""
        progress = progress or self._wf_progress or {}
        steps = getattr(self._wf_def, "steps", None) or []
        planning = [s for s in steps if s.id in PLANNING_STEP_IDS]
        if planning:
            done = sum(1 for s in planning if progress.get(s.id) == "done")
            plan_text = f"规划 {done}/{len(planning)}"
        else:
            plan_text = "规划 —"
        chapters = len(self.project.chapters)
        target = self.project.target_chapters or 0
        return f"{plan_text} · 正文 {chapters}/{target}" if target else f"{plan_text} · 正文 {chapters}"

    def _wf_body_percent(self) -> int:
        target = self.project.target_chapters or 0
        if target <= 0:
            return 0
        return int(min(1.0, len(self.project.chapters) / target) * 100)

    @staticmethod
    def _wf_percent(progress: dict, wf_def) -> int:
        """按步骤完成度计算百分比：循环步按 current/total 折算，周期键不参与。

        旧实现只数 "done" 字符串，循环步是 dict 永远不计入；periodic 的
        `sim_3=done` 之类的键又会虚增，进度条会乱跳/提前满格。
        """
        # 只统计主步骤（every==0）；周期步骤的完成键是 `id_n`，不进总进度
        steps = [s for s in (getattr(wf_def, "steps", None) or []) if s.every == 0]
        if not steps:
            return 0
        score = 0.0
        for step in steps:
            value = progress.get(step.id)
            if step.repeat > 0:
                if isinstance(value, dict):
                    total = max(1, int(value.get("total") or step.repeat or 1))
                    score += min(1.0, max(0.0, int(value.get("current") or 0) / total))
            elif value == "done":
                score += 1.0
        return int(score / len(steps) * 100)

    def _on_wf_progress(self, progress: dict):
        self._wf_progress = progress
        self.agent_panel.workflow_bar.set_usage(progress.get("_usage") or {})
        self.agent_panel.on_workflow_progress(
            self._wf_percent(progress, self._wf_def)
        )
        self.agent_panel.workflow_bar.set_summary(
            self._wf_summary(progress), self._wf_body_percent()
        )

    def _on_wf_done(self):
        self._park_wf_thread()
        self.agent_panel.on_workflow_finished()
        self.agent_panel.workflow_bar.set_progress(100)
        self._refresh_chapters()
        self.editor.refresh_planning()
        # 规划/正文都跑完后把四份规划稿+记忆+世界状态对账进台账，进「世界→故事线」即是最新
        self.editor.world_page.reload_storyline()
        self.editor.world_page.character_page.reload()
        self.editor.assist_page.reload()
        self.statusBar().showMessage(t("workflow_finished"))

    def _on_wf_stopped(self):
        self._park_wf_thread()
        # 停止时同步恢复工作流控件
        self.agent_panel.on_workflow_finished()
        self.agent_panel.workflow_bar.set_running(False)
        self.agent_panel.workflow_bar.append_log("── <b>工作流已停止</b> ──")
        self._refresh_chapters()
        self.editor.refresh_planning()
        self.editor.world_page.reload_storyline()
        self.editor.world_page.character_page.reload()
        self.editor.assist_page.reload()
        self.statusBar().showMessage(t("workflow_stopped"))

    def _park_wf_thread(self):
        """把即将结束的 WorkflowThread 挂到 _old_workers，避免 GC 销毁仍在 run() 里的 QThread。"""
        t = self._wf_thread
        self._wf_thread = None
        if t is not None:
            self._old_workers.append(t)
        self._cleanup_workers()

    # ── 过期章级产物一键重算 ────────────────────────────────────────────

    def _refresh_thread_running(self) -> bool:
        thread = getattr(self, "_refresh_thread", None)
        if thread is None:
            return False
        try:
            return bool(thread.isRunning())
        except RuntimeError:
            return False

    def _refresh_project_info(self, project_dir) -> dict:
        """与 _workflow_start 同口径的项目信息，供章级重算 handler 使用。"""
        config = getattr(self, "config", {}) or {}
        project = self.project
        return {
            "title": project.title,
            "genre": project.genre,
            "style": project.style,
            "narrative_voice": project.narrative_voice,
            "meme_level": project.meme_level,
            "theme": project.theme,
            "target_chapters": project.target_chapters or 100,
            "seal_chapters": config.get("seal_chapters", False),
            "enable_offscreen_tick": config.get("enable_offscreen_tick", True),
            "fast_model": config.get("fast_model", ""),
            "_project_dir": str(project_dir),
        }

    def _refresh_stale_chapter(self, chapter: int):
        """写作台「重算过期产物」：确认后后台重算当前章过期产物。"""
        if self._refresh_thread_running():
            self.statusBar().showMessage(
                "正在重算过期产物，请等待本次重算完成。", 5000
            )
            return
        wf_thread = getattr(self, "_wf_thread", None)
        try:
            wf_running = bool(wf_thread is not None and wf_thread.isRunning())
        except RuntimeError:
            wf_running = False
        if wf_running:
            self.statusBar().showMessage(
                "工作流正在运行，请等待完成或停止后再重算过期产物。", 6000
            )
            return

        project_dir = getattr(self.project, "project_dir", None)
        if not project_dir:
            self.statusBar().showMessage("请先打开项目，再重算过期产物。", 5000)
            return
        try:
            chapter = int(chapter or 0)
        except (TypeError, ValueError):
            chapter = 0
        if chapter <= 0:
            self.statusBar().showMessage("当前章号无效，无法重算过期产物。", 5000)
            return

        # 正文/规划可能仍在防抖保存窗口里：先落盘，freshness 与重算读到的才是最新内容。
        flush_content = getattr(self, "_flush_content_save", None)
        if callable(flush_content):
            flush_content()
        flush_planning = getattr(self.editor, "flush_planning_autosave", None)
        if callable(flush_planning):
            flush_planning()

        try:
            stale_items = chapter_artifacts_stale(project_dir, chapter)
        except Exception as exc:  # freshness 约定不抛，兜底按「无过期」处理
            logger.warning("重算前检查章级产物新鲜度失败: %s", exc)
            stale_items = []
        if not stale_items:
            self.editor.assist_page.reload()
            self.statusBar().showMessage(
                f"第{chapter}章没有过期的章级产物。", 5000
            )
            return

        stale_kinds: list[str] = []
        stale_labels: list[str] = []
        for item in stale_items:
            kind = str(item.get("kind") or "")
            if kind and kind not in stale_kinds:
                stale_kinds.append(kind)
            label = str(item.get("label") or KIND_LABELS.get(kind) or kind).strip()
            if label and label not in stale_labels:
                stale_labels.append(label)
        auto_kinds = [kind for kind in stale_kinds if kind in _AUTO_REFRESH_KINDS]
        if not auto_kinds:
            self.editor.assist_page.reload()
            self.statusBar().showMessage(
                "细纲过期需重跑细纲/规划步骤，暂不自动重算。", 6000
            )
            return

        needs_model = any(kind != "quality_check" for kind in auto_kinds)
        lines = [f"第{chapter}章以下过期产物将重算：{'、'.join(stale_labels)}。"]
        if needs_model:
            lines.append(
                "涉及模型的产物会调用当前已配置的模型，可能消耗 token；"
                "若没有可用智能体或模型未返回有效结果，该产物会重算失败。"
            )
        else:
            lines.append("质量检查使用本地规则，不调用模型、不消耗 token。")
        lines.append("细纲不会自动重算，需重跑细纲/规划步骤。")
        lines.append("重算前会先备份旧产物；某一步失败时会自动回滚到旧文件。")
        lines.append("是否继续？")
        answer = QMessageBox.question(
            self,
            "重算过期产物",
            "\n".join(lines),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.statusBar().showMessage("已取消重算过期产物。", 4000)
            return

        project_info = self._refresh_project_info(project_dir)
        raw_agents = getattr(self, "agents", {}) or {}
        try:
            agents = dict(raw_agents)
        except (TypeError, ValueError):
            agents = raw_agents
        thread = ChapterRefreshThread(project_dir, project_info, agents, chapter)
        self._refresh_thread = thread
        thread.log_message.connect(self._on_refresh_log)
        thread.refresh_done.connect(self._on_refresh_done)
        thread.refresh_failed.connect(self._on_refresh_failed)
        thread.finished.connect(self._on_refresh_thread_finished)

        self.editor.assist_page.set_refresh_in_progress(True)
        self.agent_panel.workflow_bar.append_log(
            f"── <b>开始重算第{chapter}章过期产物</b> ──"
        )
        self.statusBar().showMessage(f"正在重算第{chapter}章过期产物…")
        try:
            thread.start()
        except Exception as exc:
            logger.error("启动章级产物重算线程失败: %s", exc)
            self._refresh_thread = None
            self._restore_refresh_ui()
            self.statusBar().showMessage("无法启动重算任务，请稍后重试。", 8000)

    def _restore_refresh_ui(self):
        assist = getattr(self.editor, "assist_page", None)
        if assist is None:
            return
        assist.set_refresh_in_progress(False)
        assist.reload()

    def _on_refresh_log(self, msg: str):
        self.agent_panel.workflow_bar.append_log(msg)
        self.statusBar().showMessage(msg, 5000)

    def _on_refresh_done(self, outcome: RefreshOutcome):
        self._refresh_thread = None
        try:
            self._restore_refresh_ui()
            self._log_refresh_outcome(outcome)
        except Exception as exc:
            logger.warning("章级产物重算完成后的界面刷新失败: %s", exc, exc_info=True)
            self.statusBar().showMessage("重算已完成，详情请查看工作流日志。", 8000)

    def _on_refresh_failed(self, message: str):
        self._refresh_thread = None
        text = (message or "").strip() or "重算过期产物失败，请稍后重试。"
        logger.warning("章级产物重算线程失败: %s", text)
        try:
            self._restore_refresh_ui()
            self._on_refresh_log(f"⚠ {text}")
        except Exception as exc:
            logger.warning("章级产物重算失败后的界面恢复失败: %s", exc, exc_info=True)
        self.statusBar().showMessage(text, 10000)

    def _on_refresh_thread_finished(self):
        """QThread 真正退出后摘除引用；_register_worker 已保证运行期间不被 GC。"""
        thread = self.sender()
        if thread is None:
            thread = getattr(self, "_refresh_thread", None)
        if getattr(self, "_refresh_thread", None) is thread:
            self._refresh_thread = None
            # 自定义 done/failed 未送达时兜底恢复界面，避免按钮一直挂在「正在重算…」。
            if thread is not None:
                try:
                    self._restore_refresh_ui()
                except Exception as exc:
                    logger.debug("章级产物重算线程收尾刷新失败: %s", exc)
        if thread is not None:
            old_workers = getattr(self, "_old_workers", None)
            if old_workers is not None and all(w is not thread for w in old_workers):
                old_workers.append(thread)
            cleanup = getattr(self, "_cleanup_workers", None)
            if callable(cleanup):
                cleanup()

    @staticmethod
    def _format_refresh_outcome(
        outcome: RefreshOutcome,
    ) -> tuple[str, list[str], list[str]]:
        """用 outcome 各字段生成（状态栏文案, 汇总日志行, 逐条错误行）。"""
        try:
            chapter = int(getattr(outcome, "chapter", 0) or 0)
        except (TypeError, ValueError):
            chapter = 0
        refreshed = list(getattr(outcome, "refreshed", None) or [])
        skipped = list(getattr(outcome, "skipped", None) or [])
        errors = dict(getattr(outcome, "errors", None) or {})
        remaining = list(getattr(outcome, "remaining", None) or [])

        def names(kinds) -> str:
            return "、".join(KIND_LABELS.get(str(kind), str(kind)) for kind in kinds)

        failed_kinds = list(dict.fromkeys([*errors.keys(), *remaining]))
        headline = f"重算完成：成功 {len(refreshed)} 项、失败 {len(failed_kinds)} 项"
        if skipped:
            headline += f"、跳过 {len(skipped)} 项"
        lines = [headline]
        if refreshed:
            lines.append(f"已重算：{names(refreshed)}")
        if skipped:
            skipped_detail = names(skipped)
            if "outline" in skipped:
                skipped_detail += "（需重跑细纲/规划步骤，暂不自动重算）"
            lines.append(f"已跳过：{skipped_detail}")
        still_stale = [kind for kind in remaining if kind not in errors]
        if still_stale:
            lines.append(f"仍过期：{names(still_stale)}")
        error_lines: list[str] = []
        for kind, message in errors.items():
            detail = str(message or "").strip()
            if not detail:
                detail = f"{KIND_LABELS.get(str(kind), str(kind))}重算失败"
            error_lines.append(detail)

        status = f"第{chapter}章{headline}"
        if error_lines or remaining:
            status += "，详情见工作流日志"
        elif "outline" in skipped:
            status += "；细纲需重跑规划步骤"
        return status, lines, error_lines

    def _log_refresh_outcome(self, outcome: RefreshOutcome):
        status, lines, error_lines = self._format_refresh_outcome(outcome)
        bar = self.agent_panel.workflow_bar
        for line in lines:
            bar.append_log(line)
        for line in error_lines:
            bar.append_log(f"✗ {line}")
        self.statusBar().showMessage(status, 10000)

    def _open_workflow_panel(self):
        """打开工作流面板（保留兼容，实际通过 workflow_bar 操作）。"""
        if not self.project.title:
            QMessageBox.information(self, t("dialog_prompt"), t("workflow_no_project"))
            return
        self._workflow_start()

    def _load_default_workflow(self):
        """加载默认工作流到当前项目。"""
        if not self.project.title:
            QMessageBox.information(self, t("dialog_prompt"), t("workflow_no_project"))
            return
        project_io.save_workflow(self.project.project_dir, {
            "workflow": self._default_wf_data(),
            "progress": {},
        })
        self._load_workflow_for_project()
        self.statusBar().showMessage(t("workflow_generated"))
