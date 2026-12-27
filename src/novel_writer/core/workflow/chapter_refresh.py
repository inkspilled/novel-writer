"""过期章级产物的可控重算（写作台 freshness 提示的下一步）。

只重算明确要求、且当前 stale 的章级产物；不运行完整工作流：

- 不调用 ``WorkflowRunner.run``，不写 ``workflow.json`` 进度、不建 run journal、
  不做写后沉淀；
- 每个 kind 只通过 ``runner._execute_step`` 触发对应的内置 handler；
- 自动重算顺序固定：``quality_check``（纯本地规则）→ ``digest`` → ``summary``
  → ``proofread``；每一步后重新调用 :func:`chapter_artifacts_stale` 验证。

契约（供 UI 接入）：

- ``requested``：本次显式要求（``kinds=None`` 时取全部 stale）且**原本就 stale**
  的 kind；``outline`` 若被要求也会出现在这里，但同时进入 ``skipped``。
- ``refreshed``：重算后文件存在、非空且 freshness 不再报 stale 的 kind。
- ``skipped``：未自动处理的 kind（``outline``：需要重跑细纲/规划步骤）以及
  用户传入但未知的 kind。
- ``errors``：重算失败的 kind → 中文错误信息（也写进 ``notes``）。
- ``remaining``：本次尝试的 kind 中，结束后 freshness 仍报 stale 的 kind；
  未要求的其它 stale 产物不算进来（它们仍由 freshness 报告）。
- 多选但当前不 stale 的已知 kind 会被忽略（只记 notes，不进 requested/skipped）。
- 各 kind 列表按固定顺序（同 freshness）：章后抽取 → 概要 → 细纲 → 质量检查 →
  校对报告；``notes`` 为时间顺序的中文短句。

``summary`` / ``proofread`` 的 handler 在旧产物存在时会直接跳过。重算前先把
旧产物改名为同目录的 ``<原名>.stale.bak``（不以 .md 结尾，避免被 freshness /
review 中心 / 概要扫描当成有效产物），成功再删备份；失败、没写出或写出空文件
则恢复旧文件。``quality_check`` / ``digest`` 的 handler 本就会覆写，旧产物先复制
一份同后缀备份（原文件留在原位，``needs_digest`` 等逻辑照常），验证失败时再用
备份恢复，避免半成品留在原路径。旧产物原本存在才会被备份（stale 的产物必然存在）。
重算任务被取消（``CancelledError``）时先恢复已暂存的旧产物，再把取消异常原样抛回。
"""
from __future__ import annotations

import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import project_io
from ..logger import get_logger
from .definition import WorkflowMode, WorkflowStep, build_workflow
from .digest import digest_path
from .freshness import chapter_artifacts_stale
from .runner import WorkflowRunner

logger = get_logger(__name__)

__all__ = ["RefreshOutcome", "refresh_chapter_artifacts"]

# 与 freshness.chapter_artifacts_stale 的返回顺序一致（outcome 各列表用这个顺序）。
KIND_ORDER = ("digest", "summary", "outline", "quality_check", "proofread")
# 实际自动重算顺序：quality_check 纯本地先跑，summary 依赖新的 digest 排在其后。
REFRESH_ORDER = ("quality_check", "digest", "summary", "proofread")
KIND_LABELS = {
    "digest": "章后抽取",
    "summary": "概要",
    "outline": "细纲",
    "quality_check": "质量检查",
    "proofread": "校对报告",
}
_STEP_IDS = {
    "quality_check": "quality_check",
    "digest": "chapter_digest",
    "summary": "chapter_summary",
    "proofread": "proofread",
}
_OUTLINE_NOTE = "细纲过期需重跑细纲/规划步骤，暂不自动重算"
_FAILURE_HINTS = {
    "quality_check": "未生成有效报告，请确认章节正文可读、项目目录可写",
    "digest": "未生成有效结果（没有可用智能体，或模型未返回可用结果）",
    "summary": "未生成有效概要（没有可用智能体，或模型未返回结果）",
    "proofread": "未生成有效校对报告（没有可用智能体，或模型未返回结果）",
}
# 旧产物的临时备份后缀：绝不以 .md 结尾，避免被概要/校对扫描当成有效产物。
_BACKUP_SUFFIX = ".stale.bak"


@dataclass
class RefreshOutcome:
    """一次章级产物重算的结果（字段含义见模块文档）。"""

    chapter: int
    requested: list[str] = field(default_factory=list)
    refreshed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    remaining: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """无 errors 且无 remaining 即成功（outline 跳过不算失败）。"""
        return not self.errors and not self.remaining

    def to_dict(self) -> dict:
        """转成可 JSON 序列化的 dict（含计算出的 ``ok``，列表/字典为副本）。"""
        return {
            "chapter": self.chapter,
            "requested": list(self.requested),
            "refreshed": list(self.refreshed),
            "skipped": list(self.skipped),
            "errors": dict(self.errors),
            "remaining": list(self.remaining),
            "notes": list(self.notes),
            "ok": self.ok,
        }


def _short_text(value: Any, limit: int = 160) -> str:
    """压成一行并截断，用于 notes / errors（不暴露大段模型输出）。"""
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        return text[: max(1, limit - 1)] + "…"
    return text


def _exception_detail(exc: BaseException) -> str:
    detail = _short_text(exc, 200)
    return detail or type(exc).__name__


def _chapter_number(chapter: Any) -> int:
    value = chapter.get("number") if isinstance(chapter, Mapping) else chapter
    try:
        number = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return number if number > 0 else 0


def _normalize_kinds(kinds: Any) -> list[str] | None:
    """None=全部 stale；字符串按单个 kind 处理；去重并保留传入顺序。"""
    if kinds is None:
        return None
    if isinstance(kinds, str):
        return [kinds]
    try:
        values = list(kinds)
    except Exception:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        try:
            key = value if isinstance(value, str) else str(value)
        except Exception:
            continue
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _artifact_path(root: Path, number: int, kind: str, title: str) -> Path:
    """与 freshness 完全一致的产物路径（proofread 还要和 handler 输出对齐）。"""
    if kind == "digest":
        return digest_path(root, number)
    if kind == "summary":
        return project_io.chapter_summary_path(root, number, title)
    if kind == "quality_check":
        return root / "review" / f"质量检查_第{number}章.md"
    if kind == "proofread":
        return root / "review" / f"校对报告_第{number}章.md"
    raise ValueError(f"未知产物类型: {kind}")


def _chapter_title(root: Path, number: int) -> str:
    """按 scan_chapters 取标题（概要文件名依赖它，与 handler 的取名口径一致）。"""
    try:
        for item in project_io.scan_chapters(root):
            if int(item.get("number") or 0) == number:
                return str(item.get("title") or "")
    except Exception as exc:  # 扫描失败时退回空标题，后续 freshness 会给出结论
        logger.debug("章级产物重算扫描章节标题失败: %s", exc)
    return ""


def _nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _reserve_backup_path(path: Path) -> Path:
    """同目录下不以 .md 结尾的备份名；已有同名备份时递增，不覆盖别人的文件。"""
    candidate = path.with_name(path.name + _BACKUP_SUFFIX)
    index = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}{_BACKUP_SUFFIX}.{index}")
        index += 1
    return candidate


async def refresh_chapter_artifacts(
    project_dir,
    project_info,
    agents,
    chapter,
    kinds=None,
    *,
    log=None,
) -> RefreshOutcome:
    """按需重算第 ``chapter`` 章的过期章级产物，返回 :class:`RefreshOutcome`。

    Args:
        project_dir: 项目根目录（``str`` 或 ``Path``）。
        project_info: 项目信息 dict（用于 runner/handler 的模型/语言档位/模板变量）。
        agents: ``{name: BaseAgent}``；quality_check 不需要，其余 kind 没有可用
            智能体时 handler 会静默返回，本函数会按 freshness 判定为失败。
        chapter: 章号（也接受 ``scan_chapters`` 条目）。
        kinds: ``None`` 时取当前 freshness 报的全部 stale kind；否则只处理其中
            原本 stale 的 kind（可只传 ``["quality_check"]``）。
        log: 可选日志回调（``log(message)``，或带 ``append`` 的列表），收到与
            ``outcome.notes`` 相同的每条中文短句；回调异常不会影响重算。

    单步异常/参数异常都会被收敛进 outcome，本函数不因单个 kind 失败而抛出。
    """
    notes: list[str] = []
    number = _chapter_number(chapter)
    outcome = RefreshOutcome(chapter=number, notes=notes)

    def emit(message: str) -> None:
        text = _short_text(message, 400)
        if not text:
            return
        notes.append(text)
        if log is None:
            return
        try:
            if callable(log):
                log(text)
            else:
                append = getattr(log, "append", None)
                if callable(append):
                    append(text)
        except Exception:
            logger.debug("章级产物重算日志回调失败（忽略）", exc_info=True)

    if number <= 0:
        emit("章号无效，未执行重算")
        return outcome
    if not project_dir:
        emit("未提供项目目录，未执行重算")
        return outcome
    try:
        root = Path(project_dir)
    except (TypeError, ValueError, OSError) as exc:
        emit(f"项目目录无效，未执行重算：{_exception_detail(exc)}")
        return outcome
    if not root.is_dir():
        emit("项目目录不存在或不是目录，未执行重算")
        return outcome

    try:
        info = dict(project_info or {})
    except (TypeError, ValueError) as exc:
        info = {}
        emit(f"项目信息格式异常，已按空信息继续：{_exception_detail(exc)}")
    agent_map = agents if agents is not None else {}

    try:
        stale_items = chapter_artifacts_stale(root, number)
    except Exception as exc:  # freshness 约定不抛；兜底也不让本函数抛出
        logger.debug("章级产物重算读取新鲜度失败: %s", exc, exc_info=True)
        emit(f"读取过期状态失败，未执行重算：{_exception_detail(exc)}")
        return outcome
    stale_by_kind: dict[str, dict] = {}
    for item in stale_items or []:
        if not isinstance(item, Mapping):
            continue
        kind = item.get("kind")
        if isinstance(kind, str) and kind not in stale_by_kind:
            stale_by_kind[kind] = dict(item)
    stale_set = set(stale_by_kind)

    selected = _normalize_kinds(kinds)
    if selected is None:
        selected = [kind for kind in KIND_ORDER if kind in stale_set]
    requested = [kind for kind in KIND_ORDER if kind in stale_set and kind in selected]

    # 未知 kind：跳过并说明；已知但当前不 stale 的：忽略并说明。
    unknown: list[str] = []
    for key in selected:
        if key in stale_set:
            continue
        label = KIND_LABELS.get(key)
        if label is None:
            unknown.append(key)
            emit(f"未知的产物类型「{key}」，已跳过")
        else:
            emit(f"{label}当前不过期，已忽略")

    skipped: list[str] = []
    if "outline" in requested:
        skipped.append("outline")
        emit(_OUTLINE_NOTE)
    skipped.extend(unknown)
    outcome.requested = list(requested)
    outcome.skipped = list(skipped)

    if not requested:
        emit(f"第{number}章没有需要重算的过期产物")
        return outcome
    emit(
        f"第{number}章待重算过期产物："
        + "、".join(KIND_LABELS.get(kind, kind) for kind in requested)
    )

    handled = [kind for kind in REFRESH_ORDER if kind in requested]
    if not handled:
        emit("重算结束：成功 0 项，跳过 %d 项，失败 0 项" % len(skipped))
        return outcome

    # ── 构建 runner / 步骤定义：不调用 runner.run，不产生 journal / 进度 ──
    runner: WorkflowRunner | None = None
    steps: dict[str, WorkflowStep] = {}
    setup_error = ""
    try:
        runner = WorkflowRunner(agent_map, root, info)
        workflow = build_workflow(
            WorkflowMode.CONTINUE, info, start_chapter=number, end_chapter=number
        )
        steps = {step.id: step for step in workflow.steps}
    except Exception as exc:
        setup_error = _exception_detail(exc)
        runner = None
        logger.warning("章级产物重算初始化工作流失败: %s", exc, exc_info=True)
        emit(f"初始化工作流失败：{setup_error}")

    title = _chapter_title(root, number) if "summary" in handled else ""
    refreshed: set[str] = set()
    failed: dict[str, str] = {}

    for kind in handled:
        label = KIND_LABELS[kind]
        emit(f"开始重算{label}")
        if setup_error or runner is None:
            message = f"第{number}章{label}重算失败：工作流初始化失败（{setup_error or '未知错误'}）"
            failed[kind] = message
            emit(message)
            continue
        step = steps.get(_STEP_IDS[kind])
        if step is None:
            message = f"第{number}章{label}重算失败：工作流定义缺少步骤 {_STEP_IDS[kind]}"
            failed[kind] = message
            emit(message)
            continue

        path = _artifact_path(root, number, kind, title)
        # proofread：handler 的写出路径由 step.output 插值得到，必须和 freshness 一致。
        if kind == "proofread":
            try:
                handler_rel = runner._format_prompt(step.output, runner.project_info, number)
                handler_path = (root / handler_rel).resolve()
                if handler_path != path.resolve():
                    message = (
                        f"第{number}章{label}重算失败：handler 输出路径与新鲜度检测路径不一致"
                    )
                    failed[kind] = message
                    emit(message)
                    continue
            except Exception as exc:
                message = f"第{number}章{label}重算失败：{_exception_detail(exc)}"
                failed[kind] = message
                emit(message)
                continue

        # summary/proofread 的 handler 在旧文件存在时不会重写，必须先移走；
        # digest/quality_check 的 handler 正常覆写，复制备份后让原文件留在原位。
        backup: Path | None = None
        candidate: Path | None = None
        if path.exists():
            try:
                candidate = _reserve_backup_path(path)
                if kind in ("summary", "proofread"):
                    path.replace(candidate)
                    backup = candidate
                    emit(f"已暂存旧的{label}（{candidate.name}），准备重算")
                else:
                    shutil.copy2(path, candidate)
                    backup = candidate
                    emit(f"已备份旧的{label}（{candidate.name}），准备重算")
            except Exception as exc:
                if backup is None and candidate is not None and candidate.exists():
                    try:
                        candidate.unlink()
                    except OSError:
                        pass
                message = (
                    f"第{number}章{label}重算失败：无法备份旧文件（{_exception_detail(exc)}）"
                )
                failed[kind] = message
                emit(message)
                continue

        callback_errors: list[str] = []

        # 回调只收集 notes，不向外抛任何异常（handler 直接调用它们）。
        def _on_start(step_id, chapter_no, agent_title, _label=label):
            try:
                emit(f"{_label}执行者：{agent_title}")
            except Exception:
                logger.debug("重算 on_step_start 回调失败（忽略）", exc_info=True)

        def _on_end(step_id, chapter_no, agent_title, output, _label=label):
            try:
                text = _short_text(output, 80)
                if text:
                    emit(f"{_label}步骤返回：{text}")
            except Exception:
                logger.debug("重算 on_step_end 回调失败（忽略）", exc_info=True)

        def _on_error(step_id, error, _label=label):
            try:
                detail = _short_text(error, 200)
                if detail:
                    callback_errors.append(detail)
                    emit(f"{_label}步骤报错：{detail}")
            except Exception:
                logger.debug("重算 on_error 回调失败（忽略）", exc_info=True)

        runner.on_step_start = _on_start
        runner.on_step_end = _on_end
        runner.on_error = _on_error

        step_error = ""
        fatal_error: BaseException | None = None
        try:
            # 只触发指定 handler：_execute_step 不会调用 _save_progress / journal。
            await runner._execute_step(step, info, number, {})
        except Exception as exc:
            step_error = _exception_detail(exc)
            logger.debug(
                "章级产物重算 %s 第%d章抛出异常: %s", kind, number, exc, exc_info=True
            )
        except BaseException as exc:  # 取消/中断：先恢复旧产物，再把原异常抛回去
            fatal_error = exc

        if fatal_error is not None:
            if backup is not None and backup.exists():
                try:
                    backup.replace(path)
                    backup = None
                    emit(f"重算被中断，已恢复旧的{label}文件")
                except OSError as exc:
                    emit(f"重算被中断，恢复旧{label}失败：{_short_text(exc, 120)}")
            raise fatal_error

        # 每一步后重新用 freshness 验证；文件必须真实存在且非空（freshness 不把
        # “文件缺失”当 stale，不能只看它）。
        try:
            stale_after = {
                str(item.get("kind"))
                for item in chapter_artifacts_stale(root, number)
                if isinstance(item, Mapping)
            }
            verify_error = ""
        except Exception as exc:
            stale_after = set()
            verify_error = f"无法重新检查新鲜度：{_exception_detail(exc)}"
        fresh = _nonempty_file(path) and not verify_error and kind not in stale_after

        if fresh:
            refreshed.add(kind)
            if backup is not None:
                try:
                    backup.unlink()
                    backup = None
                except OSError as exc:
                    emit(f"旧{label}备份清理失败（不影响重算结果）：{_short_text(exc, 80)}")
                    logger.warning("清理章级产物旧备份失败: %s", exc)
            emit(f"{label}已重算，新鲜度校验通过")
            if step_error:
                emit(f"{label}步骤曾报错，但产物已通过新鲜度校验：{step_error}")
            continue

        detail = step_error or verify_error or (callback_errors[-1] if callback_errors else "")
        if detail:
            message = f"第{number}章{label}重算失败：{detail}"
        else:
            message = f"第{number}章{label}重算失败：{_FAILURE_HINTS[kind]}"

        # 失败：恢复旧产物（覆盖 handler 可能写出的空/无效文件），并清理残留备份。
        if backup is not None:
            if backup.exists():
                try:
                    backup.replace(path)
                    backup = None
                    emit(f"已恢复旧的{label}文件")
                except OSError as exc:
                    message += f"；旧文件恢复失败（备份保留在 {backup.name}）：{_short_text(exc, 80)}"
                    emit(f"恢复旧{label}失败：{_short_text(exc, 120)}")
            else:
                backup = None
        elif not _nonempty_file(path):
            # 原本没有旧产物（理论上不会走到）：不要留下空文件/坏文件。
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass

        failed[kind] = message
        emit(message)

    # ── 结束：再做一次 freshness 校验并汇总 ──
    try:
        final_stale = {
            str(item.get("kind"))
            for item in chapter_artifacts_stale(root, number)
            if isinstance(item, Mapping)
        }
    except Exception as exc:
        logger.debug("章级产物重算结束校验新鲜度失败: %s", exc, exc_info=True)
        final_stale = set(refreshed)  # 无法确认新鲜 → 不计成功
        emit(f"结束时无法确认新鲜度，本应成功的产物计入未完成：{_exception_detail(exc)}")

    for kind in handled:
        if kind in refreshed and kind in final_stale:
            refreshed.discard(kind)
            message = f"第{number}章{KIND_LABELS[kind]}重算失败：最终校验仍显示过期"
            failed.setdefault(kind, message)
            emit(message)

    for kind in handled:
        if kind not in refreshed and kind not in failed:
            failed[kind] = f"第{number}章{KIND_LABELS[kind]}重算失败：{_FAILURE_HINTS[kind]}"

    outcome.refreshed = [kind for kind in KIND_ORDER if kind in refreshed]
    outcome.errors = {kind: failed[kind] for kind in KIND_ORDER if kind in failed}
    outcome.remaining = [
        kind for kind in KIND_ORDER if kind in handled and kind not in refreshed
    ]
    emit(
        "重算结束：成功 %d 项，跳过 %d 项，失败 %d 项"
        % (len(outcome.refreshed), len(outcome.skipped), len(outcome.remaining))
    )
    return outcome
