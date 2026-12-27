"""短剧右侧面板 — 复用小说侧同一套 AgentDock（卡片 + 工作流条）。

不再自己拼布局：卡片、工作流条、空态提示、日志行为都由
`ui/agent/agent_dock.py` 提供，短剧只补「依附当前小说」与项目切换逻辑。
"""
from __future__ import annotations

from ...models.project import Project
from ..agent.agent_dock import AgentDock
from ..common.chat_rendering import COLOR_POOL

DRAMA_AGENTS = {
    "showrunner": {"title": "短剧策划", "emoji": "🎬"},
    "writer": {"title": "分集编剧", "emoji": "🧩"},
    "storyboard": {"title": "分镜师", "emoji": "🎥"},
    "prompt": {"title": "视觉提示词", "emoji": "🎨"},
    "review": {"title": "独立审核", "emoji": "🔍"},
    "supervisor": {"title": "要求监督", "emoji": "📋"},
    "agent": {"title": "偏好代理", "emoji": "🤝"},
}

_FLOW_HINT = (
    "已有原著先选「原著准备」，整理剧情、人物关系与视觉素材。随后使用现有定妆、剧本、分镜和视频流程。"
)


class DramaAgentPanel(AgentDock):
    """短剧右侧：与小说侧同款协作栏，没有聊天区。"""

    def __init__(self, parent=None):
        super().__init__(parent, workflow_title="短剧工作流", empty_hint=_FLOW_HINT)
        self.setObjectName("dramaPanel")
        self.setMinimumWidth(300)
        self.setMaximumWidth(420)
        self.project: Project | None = None
        self._colors = {name: COLOR_POOL[i % len(COLOR_POOL)]
                        for i, name in enumerate(DRAMA_AGENTS)}
        self.set_agents(DRAMA_AGENTS, self._colors)
        self.refresh_theme()

    def on_agent_clicked(self, name: str) -> None:
        info = DRAMA_AGENTS.get(name, {})
        self.append_log(
            f"{info.get('emoji', '🤖')} {info.get('title', name)}：在制作本集工作流中按阶段自动执行，判断记录在 review/。"
        )

    def set_project(self, project: Project | None) -> None:
        self.project = project
        title = project.title if project and project.title else ""
        self.workflow.set_empty_hint(
            (f"依附：{title}\n" if title else "") + _FLOW_HINT
        )
        self.reset_agents()
        self.workflow.set_has_workflow(bool(title))
        self.workflow.clear_log()
        self.workflow.set_progress(0, "")
        self.workflow.set_summary("短剧工作流")
        self.workflow.set_running(False)


# 兼容旧引用
DramaWorkflowPanel = DramaAgentPanel
