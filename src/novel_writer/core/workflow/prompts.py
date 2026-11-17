"""工作流提示词 — 节奏控制、角色锚定、内置步骤的指令模板。"""
from __future__ import annotations

import re

from ..character_sim import parse_characters


def build_pacing_context(n: int, total: int, for_update: bool = False) -> str:
    """生成节奏控制上下文，防止长篇小说节奏失控。

    Args:
        n: 当前章节号
        total: 目标总章节数
        for_update: True 时为反哺模式（强调收束），False 时为写作模式（强调节奏）
    """
    if total <= 0:
        return ""

    progress = n / total
    remaining = total - n
    pct = int(progress * 100)

    if progress < 0.05:
        phase = "开篇铺垫"
        phase_desc = "世界观初次展开阶段"
    elif progress < 0.15:
        phase = "初期建立"
        phase_desc = "核心角色登场、初始冲突建立"
    elif progress < 0.35:
        phase = "前期发展"
        phase_desc = "主线冲突逐步升级、支线铺开"
    elif progress < 0.55:
        phase = "中期推进"
        phase_desc = "核心矛盾深化、角色成长加速"
    elif progress < 0.75:
        phase = "后期高潮"
        phase_desc = "主要冲突进入白热化、伏笔回收密集期"
    elif progress < 0.90:
        phase = "收束阶段"
        phase_desc = "支线收拢、悬念解答、主线走向终局"
    else:
        phase = "终章阶段"
        phase_desc = "最终决战/核心矛盾解决、全文收尾"

    parts = [f"=== 【节奏控制 · {phase}】 ==="]
    parts.append(f"当前：第{n}章 / 共{total}章（进度{pct}%，剩余{remaining}章）")
    parts.append(f"阶段：{phase}（{phase_desc}）")
    parts.append("")

    if for_update:
        # 反哺模式：根据阶段控制更新方向
        if progress < 0.35:
            parts.append("【反哺要求】当前处于前期，可以补充支线和新伏笔，但新支线必须与主线有交汇点。")
        elif progress < 0.55:
            parts.append("【反哺要求】当前处于中期，停止新增支线。聚焦已有支线的推进和伏笔的逐步回收。")
        elif progress < 0.75:
            parts.append("【反哺要求】当前处于后期高潮，必须加速回收伏笔，不允许新增支线或新伏笔。所有已有悬念必须在剩余章节内解决。")
        else:
            parts.append("【反哺要求】当前处于收束/终章阶段，严禁新增任何支线、伏笔、新角色。只允许：1) 回收伏笔 2) 解决悬念 3) 推进主线结局。所有剧情线必须朝完结方向收拢。")
    else:
        # 写作模式：根据阶段控制写作方向
        if progress < 0.15:
            parts.append("【节奏要求】当前处于开篇阶段，重点是世界观展示和角色塑造，不要急于推进主线冲突。每章应有新信息或新角色登场，保持读者好奇心。")
        elif progress < 0.35:
            parts.append("【节奏要求】当前处于前期发展，可以适当展开支线，但每章必须推进主线至少一步。注意埋设伏笔，为后续剧情做铺垫。")
        elif progress < 0.55:
            parts.append("【节奏要求】当前处于中期推进，主线冲突必须持续升级，不要出现剧情停滞。支线应与主线交汇，避免游离于主线之外的独立剧情。")
        elif progress < 0.75:
            parts.append("【节奏要求】当前处于后期高潮，剧情密度要高，每章应有实质性转折或冲突。开始回收伏笔，不要新开支线。注意控制信息量，避免赶进度式写作。")
        elif progress < 0.90:
            parts.append("【节奏要求】当前处于收束阶段，所有支线必须收拢，伏笔必须回收。不要引入新角色或新冲突。剧情应朝结局稳步推进，每章都有明确的收束目标。")
        else:
            parts.append("【节奏要求】当前处于终章阶段，本章必须推进到核心矛盾的解决。不要拖延节奏，不要插入回忆或支线，直接推进主线结局。")

    parts.append(f"【重要】本小说目标{total}章，当前是第{n}章，还剩{remaining}章。请严格按照当前阶段的要求写作，不要提前进入下一阶段。")
    return "\n".join(parts)


def build_character_constraint(char_content: str) -> str:
    """从人物设定内容中提取角色信息，生成写作约束指令。

    角色解析统一走 character_sim.parse_characters（跳过名单唯一来源）。
    """
    profiles = parse_characters(char_content)
    if not profiles:
        return ""

    characters = [p.name for p in profiles]
    protagonist = next((p.name for p in profiles if p.is_protagonist), "")
    # 未显式标记主角时取第一个角色
    if not protagonist:
        protagonist = characters[0]

    parts = ["=== 【写作约束 · 角色锚定】 ==="]
    parts.append(f"主角：{protagonist}")
    parts.append(f"已登场角色：{', '.join(characters)}")
    parts.append("")
    parts.append("【强制规则】：")
    parts.append(f"1. 本小说主角是「{protagonist}」，全文必须以他/她为核心视角展开，不得中途更换主角。")
    parts.append("2. 严格使用人物设定中的角色名，不得擅自改名、拆分、合并角色。")
    parts.append("3. 未在人物设定中出现的新角色，不得突然作为重要角色登场。如需引入新角色，必须先铺垫，且不能喧宾夺主。")
    parts.append("4. 每个角色的性格、说话方式、行为必须与其人物设定一致，不得前后矛盾。")
    parts.append(f"5. 除「{protagonist}」外，其他角色不得替代主角推动主线剧情。")

    return "\n".join(parts)


def build_title_constraint(old_title: str) -> str:
    """章节写作时注入已有标题约束，防止 LLM 每次生成不同标题。"""
    return f"\n\n【标题约束】本章标题必须是「{old_title}」，正文第一行用 # {old_title}，不得更改标题。"


def build_fix_titles_prompt(
    excerpts: list[str],
    style_titles: list[str] | None = None,
) -> str:
    """标题校准：只修占位/重复/空标题，并沿用本书现有标题风格。

    不再要求「统一改成 2-6 字精准标题」——那会把作者原有的两字事件名
    （欠薪/杖责/道种）批量改成四字解释句，越校准越不像原书。
    """
    parts = [
        "你是小说编辑。下面列出的章节标题存在「空标题 / 占位标题 / 标题重复」问题，请只修这些章节。",
        "【硬性要求】沿用本书现有标题的字数与风格，不要统一改成「2-6 字精准标题」。",
    ]
    if style_titles:
        parts.append("本书正常标题示例：" + "、".join(style_titles[:8]))
        parts.append(
            "修复后的标题必须与这些示例保持同一风格：字数相近、偏事件名还是偏意象、"
            "是否使用短句，都要一致。"
        )
    parts.extend([
        "【重要】只输出标题的后半部分，不要包含「第X章」前缀。",
        "只输出下面列出的问题章节；正常章节不要出现在 JSON 里。",
        "",
        "严格输出 JSON 格式，不要输出其他内容：",
        '{"1": "新标题", "2": "新标题", ...}',
        "",
        "\n\n".join(excerpts),
    ])
    return "\n".join(parts)


def build_world_state_prompt(n: int, gs_summary: str, content: str) -> str:
    """大世界状态更新：LLM 输出人物状态变化 JSON。

    正文全文注入：状态变化可能发生在章节后半段（截断会漏采）。
    """
    return (
        f"你是大世界状态追踪器。根据第{n}章正文，输出人物状态变化的 JSON。\n\n"
        f"当前状态：\n{gs_summary[:6000]}\n\n"
        f"第{n}章正文：\n{content}\n\n"
        f"严格输出 JSON，不要输出其他内容：\n"
        f'{{\n'
        f'  "characters": {{"角色名": {{"gold": 数字, "cultivation": {{"level": "炼气", "sub_level": "三层"}}, "location": "地点", "goals": ["当前目标1", "当前目标2"], "hp": 数字, "sp": 数字, "inventory": [{{"name": "物品名", "type": "类型"}}]}}, ...}},\n'
        f'  "items": {{"new": [{{"name": "物品名", "type": "类型", "effect": "效果", "location": "所在地点", "holder": "持有者"}}], "move": [{{"item": "物品名", "location": "新地点", "holder": ""}}], "give": [{{"character": "角色名", "item": "物品名"}}], "remove": [{{"character": "角色名", "item": "物品名"}}]}},\n' 
        f'  "locations": {{"地点名": {{"type": "地点类型", "description": "地点描述"}}}},\n'
        f'  "timeline": [{{"event": "事件描述", "location": "地点"}}],\n' 
        f'  "date": "时间"\n'
        f'}}\n\n'
        f"只输出本章发生变化的部分，没变化的字段不要输出。角色位置变化必须写 location；目标发生变化时必须输出新的 goals（整组替换，不要只写增量）；timeline 只写本章2-3条关键转折，不要逐段复述。"
        f"如果本章时间推进（跨日/跨夜/闭关/赶路/时间跳跃），必须输出新的 date（沿用世界观纪年格式）；时间没变不要输出 date。系统会据此生成地点进出流水。"
        "地点沿用已有 ID/标准名，确认的别称放入 aliases，所属区域写 parent，不得为同一地点反复新建。"
        "coordinates 仅在正文/设定有明确坐标依据时输出，并同时给出 coordinate_frame 和 coordinate_unit；不能凭空编造坐标。"
    )


def build_memory_sediment_prompt(n: int, active_loops: list[dict], content: str) -> str:
    """写后记忆沉淀：LLM 从最终正文提取结构化事实（主通道，正则只作兜底）。

    与 world_state_update 互补：那个管世界状态快照（境界/物品/位置），
    这个管叙事记忆（状态变化/伏笔开关/读者承诺/关系/世界规则）。
    """
    loops_text = ""
    if active_loops:
        lines = [
            f"- {item.get('subject', '')}：{str(item.get('value', ''))[:40]}"
            for item in active_loops[:15]
        ]
        loops_text = (
            "当前未解伏笔列表（若本章剧情已回收其中某条，把它的 subject "
            "原样放进 resolved 数组；没回收的不要动）：\n" + "\n".join(lines) + "\n\n"
        )
    return (
        f"你是小说记忆沉淀器。根据第{n}章正文，提取本章**真正发生**的事实变化，输出 JSON。\n"
        "【铁律】只记录确定发生的事。假设、设想、心理活动、角色口头的「如果…就…」不是事实，不得记录。\n\n"
        f"{loops_text}"
        f"第{n}章正文：\n{content}\n\n"
        "严格输出 JSON，不要输出其他内容：\n"
        "{\n"
        '  "character_state": [{"subject": "角色名", "aspect": "实力|身体|位置|身份", "value": "变化描述"}],\n'
        '  "resources": [{"subject": "角色名", "action": "获得|失去", "item": "物品/金钱/能力名", "from": "给予者，没有就空字符串"}],\n'
        '  "emotions": [{"subject": "角色名", "emotion": "愤怒", "reason": "触发原因，没有就空字符串"}],\n'
        '  "info_boundary": [{"subject": "角色名", "known": true, "info": "信息内容", "from": "信息来源，没有就空字符串"}],\n'
        '  "subplots": [{"subject": "支线名", "status": "推进中|完结|停滞", "note": "本章推进内容一句话"}],\n'
        '  "open_loops": [{"value": "本章新埋设的伏笔/悬念描述"}],\n'
        '  "resolved": ["本章已回收的伏笔 subject（须与上面列表逐字一致）"],\n'
        '  "reader_promises": [{"subject": "承诺主题", "value": "对读者许下的承诺（复仇誓言/目标宣言/重要约定）"}],\n'
        '  "relationships": [{"subject": "角色A↔角色B", "value": "关系变化描述"}],\n'
        '  "world_rules": [{"subject": "规则名", "value": "本章新揭示的世界规则/力量体系/禁忌"}]\n'
        "}\n\n"
        "只输出本章实际发生的部分，没有变化的数组输出空数组。value 要简短（40 字内）。"
        "resources 只记本章实际到手/失去的物品、金钱、能力，口头谈论不算；他人给予时 from 写给予者。"
        "emotions 只记角色实际表现出的情绪（言行可佐证），同一角色取最强烈或最末的一种。"
        "info_boundary 只记影响后续剧情的信息差（谁知道什么/谁还不知道什么），known=false 表示不知道。"
        "subplots 只记本章真正推进的支线，status 三选一；支线名用剧情里的实际支线名，不要写「感情线」这类泛称。"
    )


def build_chapter_summary_prompt(n: int, ch_title: str, content: str) -> str:
    """每章结构化概要生成。"""
    return (
        f"请为以下章节生成结构化概要，严格按此格式输出：\n\n"
        f"## 第{n}章 {ch_title} 概要\n"
        f"- **地点**：主要场景\n"
        f"- **出场人物**：人物列表\n"
        f"- **核心事件**：本章发生的关键事情（2-3句）\n"
        f"- **伏笔/悬念**：埋设或回收的伏笔\n"
        f"- **情绪走向**：如 惊疑→震怒→决心\n"
        f"- **承接点**：本章结尾留给下一章的悬念（1句）\n\n"
        f"正文（全文）：\n{content}"
    )


def build_chapter_digest_prompt(
    n: int,
    content: str,
    *,
    world_text: str = "",
    roster: list[str] | None = None,
    active_loops: list[dict] | None = None,
    threads_context: str = "",
) -> str:
    """章后抽取：一次调用同时产出概要/世界状态/感知事件/记忆/台账推进。

    前四段 schema 分别来自 chapter_summary / world_state_update /
    percept_extract / sediment 的原有提示词；第五段 ``threads`` 让主线/支线
    按台账标题自动推进，不依赖作者手工改。
    """
    names = "、".join((roster or [])[:40]) or "（未登记）"
    loops = ""
    if active_loops:
        loops = "\n".join(
            f"- {item.get('subject', '')}：{str(item.get('value', ''))[:40]}"
            for item in active_loops[:15]
        )
    else:
        loops = "（无）"

    return (
        f"你是小说章节书记员。通读第{n}章正文，一次性产出五份章后数据，"
        f"严格输出一个 JSON 对象，不要输出解释或 Markdown 代码块。\n\n"
        f"【角色名单】\n{names}\n\n"
        f"【当前世界状态】\n{world_text[:6000]}\n\n"
        f"【当前未解伏笔】（若本章剧情已回收其中某条，把它的 subject 原样放进 "
        f"memory.resolved；没回收的不要动）\n{loops}\n\n"
        f"【当前主线/支线台账】（threads 只能引用这些标题；主线不新造，支线新开用 new=true）\n"
        f"{threads_context or '（暂无）'}\n\n"
        f"【第{n}章正文】\n{content[:16000]}\n\n"
        f"【输出格式】\n"
        f"{{\n"
        f'  "summary": "## 第{n}章 标题 概要\\n- **地点**：主要场景\\n- **出场人物**：人物列表\\n'
        f'- **核心事件**：本章关键事情（2-3句）\\n- **伏笔/悬念**：埋设或回收\\n'
        f'- **情绪走向**：如 惊疑→震怒→决心\\n- **承接点**：留给下一章的悬念（1句）",\n'
        f'  "world": {{\n'
        f'    "characters": {{"角色名": {{"gold": 0, "cultivation": {{"level": "炼气", "sub_level": "三层"}}, '
        f'"location": "地点", "goals": ["目标"], "hp": 0, "sp": 0, '
        f'"inventory": [{{"name": "物品", "type": "类型"}}]}}}},\n'
        f'    "items": {{"new": [{{"name": "物品", "type": "类型", "effect": "效果", "location": "地点", "holder": "持有者"}}], '
        f'"move": [{{"item": "物品", "location": "新地点", "holder": ""}}], '
        f'"give": [{{"character": "角色", "item": "物品"}}], '
        f'"remove": [{{"character": "角色", "item": "物品"}}]}},\n'
        f'    "locations": {{"地点名": {{"type": "类型", "description": "描述"}}}},\n'
        f'    "timeline": [{{"event": "事件", "location": "地点"}}],\n'
        f'    "date": "时间"\n'
        f"  }},\n"
        f'  "percept": {{\n'
        f'    "scene": "地点/时间（一句话）",\n'
        f'    "events": [{{\n'
        f'      "actor": "角色名（必须在名单中）",\n'
        f'      "targets": ["相关角色名"],\n'
        f'      "type": "action|dialogue|reveal|death|state_change|belief",\n'
        f'      "observable": "旁人能看到/听到的客观行为（1-2 句）",\n'
        f'      "hidden": "只有 actor 自己知道的意图；没有就空字符串",\n'
        f'      "visibility": "private|participants|public|world",\n'
        f'      "known_by": ["在场或被告知、确实能知道这件事的角色名"]\n'
        f"    }}]\n"
        f"  }},\n"
        f'  "memory": {{\n'
        f'    "character_state": [{{"subject": "角色名", "aspect": "实力|身体|位置|身份", "value": "变化描述"}}],\n'
        f'    "resources": [{{"subject": "角色名", "action": "获得|失去", "item": "物品/金钱/能力名", "from": "给予者，没有就空字符串"}}],\n'
        f'    "emotions": [{{"subject": "角色名", "emotion": "愤怒", "reason": "触发原因，没有就空字符串"}}],\n'
        f'    "info_boundary": [{{"subject": "角色名", "known": true, "info": "信息内容", "from": "信息来源，没有就空字符串"}}],\n'
        f'    "subplots": [{{"subject": "台账里的支线标题", "status": "推进中|完结|停滞", "note": "本章推进内容一句话"}}],\n'
        f'    "open_loops": [{{"value": "本章新埋设的伏笔/悬念"}}],\n'
        f'    "resolved": ["本章已回收的伏笔 subject（与上面列表逐字一致）"],\n'
        f'    "reader_promises": [{{"subject": "承诺主题", "value": "对读者许下的承诺"}}],\n'
        f'    "relationships": [{{"subject": "角色A↔角色B", "value": "关系变化"}}],\n'
        f'    "world_rules": [{{"subject": "规则名", "value": "本章揭示的规则/禁忌"}}]\n'
        f"  }},\n"
        f'  "threads": {{\n'
        f'    "main": [{{"title": "台账里的主线标题", "status": "active|done"}}],\n'
        f'    "subplot": [{{"title": "台账里的支线标题或新支线", "status": "active|done", "new": false}}]\n'
        f"  }}\n"
        f"}}\n\n"
        f"【五段要求】\n"
        f"1. summary：严格按模板，总长 200 字内，只写本章内容。\n"
        f"2. world：只写本章发生变化的部分，没变化就不输出该字段。角色位置变化必须写 "
        f"location；目标变化必须输出整组 goals；timeline 只写 2-3 条关键转折；时间推进时"
        f"必须输出新 date，时间没变不要输出。\n"
        f"3. percept：observable 只写角色能感知到的内容，hidden 只写 actor 的真实意图，"
        f"known_by 只能列名单中的角色；死亡/重伤/身份揭露/关键承诺单独成条；"
        f"每章最多 8 条，同类无信息动作合并；type=death 时 actor 必须是死者。\n"
        f"4. memory：只记录确定发生的事实，假设/设想/心理活动不算；没有变化的数组输出空数组；"
        f"每条 value 控制在 40 字内。resources 只记本章实际到手/失去的物品、金钱、能力"
        f"（口头谈论、假设不算）；他人给予时 from 写给予者；与 world.items 的增删保持一致，"
        f"不要矛盾。emotions 只记角色在本章实际表现出的情绪（言行可佐证），"
        f"同一角色多种情绪取最强烈或最末的一种；emotion 用常见情绪词（愤怒/悲伤/恐惧/喜悦/惊讶/"
        f"平静/坚定/迷茫/绝望/愧疚等），纯内心活动无外在表现的不记。"
        f"info_boundary 只记影响后续剧情的信息差：谁知道了本来不该知道的、谁还不知道"
        f"别人都知道的事；known=false 表示该角色不知道此事；from 只在信息是别人告知时填告知者。"
        f"subplots 只记本章真正推进的支线，status 三选一（推进中/完结/停滞）；"
        f"subject 尽量与上面台账的支线标题逐字一致，台账没有的新支线用剧情里的实际名字。\n"
        f"5. threads：只写本章真正推进/完成的主线/支线；title 必须与上面台账逐字一致"
        f"（新支线除外，且必须 new=true）；没推进就输出空数组；不要复述未变化的条目。\n\n"
        f"【硬规则】\n"
        f"- 五段都必须出现；没有内容的段输出空对象/空数组，不要省略键。\n"
        f"- 不确定的事实宁可留空，不要编造；不要输出 JSON 以外的任何字符。"
    )


def build_proofread_batch_prompt(batch: list[tuple[int, str]], batch_idx: int, total: int) -> str:
    """全书校对（分批）：校对一批章节，按章节列出问题。"""
    parts = [
        f"你是小说校对编辑。正在分批校对全书，当前是第 {batch_idx}/{total} 批。",
        "逐章校对错别字、语法、标点问题，按章节分组列出发现的问题和修改建议。",
        "没有问题的章节不用提及；只列问题，不要复述原文。\n",
    ]
    for num, text in batch:
        parts.append(f"=== 第{num}章 ===\n{text}")
    return "\n\n".join(parts)


def build_review_batch_prompt(
    batch: list[tuple[int, str]],
    planning_summary: str,
    batch_idx: int,
    total: int,
) -> str:
    """全书审核（分批）：审查一批章节的剧情逻辑、人物一致性、节奏。"""
    parts = [
        f"你是小说审稿编辑。正在分批审核全书，当前是第 {batch_idx}/{total} 批。",
        "审查本批各章的剧情逻辑、人物一致性、节奏问题，按章节列出发现（问题 + 修改建议）。",
        "只报告实际问题，不要泛泛而谈；没有问题的章节不用提及。\n",
    ]
    if planning_summary:
        parts.append(f"=== 规划参考（摘要） ===\n{planning_summary}\n")
    for num, text in batch:
        parts.append(f"=== 第{num}章 ===\n{text}")
    return "\n\n".join(parts)


def build_review_aggregate_prompt(findings: list[str], total_chapters: int) -> str:
    """全书审核（汇总）：把各批次的问题清单聚合成最终报告。"""
    return (
        f"你是小说审稿主编。以下是分批审核全部 {total_chapters} 章后各批次的问题清单。\n"
        "请汇总为一份最终审核报告，严格按此结构输出：\n\n"
        "## 总体评价\n（2-3句）\n\n"
        "## 重要问题\n（影响剧情逻辑/人物一致性的，按严重度排序）\n\n"
        "## 一般问题\n（文笔/标点/节奏等）\n\n"
        "## 修改建议\n（可操作的建议清单）\n\n"
        + "\n\n".join(f[:3000] for f in findings)
    )


# ── 全书章节细纲（分批） ──

CHAPTER_OUTLINE_BATCH = 15  # 每批生成的章数（防单次输出截断）


def build_chapter_outline_batch_prompt(
    planning_summary: str,
    start_ch: int,
    end_ch: int,
    total_ch: int,
    prior_beats: str = "",
) -> str:
    """生成一批章节的剧情骨架（每章 3–5 行，无细节）。"""
    parts = [
        f"你是小说结构策划。请为第 {start_ch}–{end_ch} 章（全书共 {total_ch} 章）编写**章节细纲**。",
        "这是全书逐章剧情骨架：只写事件走向，不写对话、描写和心理活动。\n",
        "【输出格式】每章严格用二级标题 + 三行要点：",
        f"## 第X章 暂定标题",
        "- 事件：本章发生什么（1句）",
        "- 转折/冲突：本章的冲突升级或变化（1句）",
        "- 章末钩子：留给下一章的悬念或承接点（1句）",
        f"\n必须覆盖第 {start_ch} 章到第 {end_ch} 章，一章不漏，章号连续。\n",
    ]
    if planning_summary:
        parts.append(f"=== 规划参考 ===\n{planning_summary}\n")
    if prior_beats:
        parts.append(f"=== 已完成的前文细纲（保持衔接） ===\n{prior_beats}\n")
    parts.append(
        f"【节奏约束】全书 {total_ch} 章。第 {start_ch}–{end_ch} 章处于进度 "
        f"{int((start_ch - 1) / total_ch * 100)}%–{int(end_ch / total_ch * 100)}%，"
        "剧情密度必须匹配该阶段，不要提前收束或拖延。\n"
        f"只输出第 {start_ch}–{end_ch} 章的细纲，不要输出其他章节。"
    )
    return "\n".join(parts)


OUTLINE_REVISE_WINDOW = 10  # 每轮只修订未来 10 章：单次输出可控，避免整书覆盖


# ── 多审稿人并行会审（fan-out / fan-in） ──

REVIEW_PANEL_LENSES = (
    ("剧情逻辑", "只审剧情逻辑：因果链、动机可信度、转折是否生硬、有无降智/巧合推动。"),
    ("人物一致性", "只审人物：性格与行为是否一致、台词是否符合声线、关系变化有无铺垫、有无工具人。"),
    ("节奏爽点", "只审节奏与读者体验：场景是否拖沓、信息密度、爽点/微兑现是否到位、章末钩子是否有效。"),
    # 冷读读者：不喂任何设定资料，模拟第一次翻开本书的读者——
    # 带大纲审核会自动脑补"这里应该有铺垫"，只有冷读能发现"读者真看不懂"
    ("冷读读者", "你是第一次读这本书的读者，没有任何设定资料。先简述你看懂的故事，再只列你看不懂或觉得突兀的地方：谁没介绍就出场、术语没解释、因果接不上、剧情跳步。"),
)


def build_review_panel_prompt(lens: str, focus: str, chapter_text: str, n: int) -> str:
    """单个审稿视角：只输出该视角的问题，避免三份报告互相复读。"""
    return (
        f"你是小说审稿人，负责【{lens}】视角。当前已写到第 {n} 章。\n"
        f"审查要求：{focus}\n\n"
        "输出格式：\n"
        "## 结论（一句话）\n"
        "## 问题（按严重度排序，每条给章节位置 + 原文证据 + 修法）\n"
        "## 可保留的优点（最多 3 条）\n\n"
        "只报你视角内的问题，不要面面俱到；没有问题时明确写「未发现」。\n\n"
        f"=== 待审章节 ===\n{chapter_text}"
    )


def build_review_panel_aggregate_prompt(findings: list[str], start_ch: int, end_ch: int) -> str:
    """把多视角发现合并成一份按优先级排序的修改清单。"""
    return (
        f"你是主编。以下是第 {start_ch}–{end_ch} 章的多视角会审记录。\n"
        "请合并去重，输出一份可执行的修改清单：\n"
        "## 总体判断（3 句内）\n"
        "## 必须修（影响逻辑/人设/读者信任）\n"
        "## 建议修（提升质感）\n"
        "## 可以保留\n"
        "每条注明章节与具体改法，不要重复不同视角的同一问题。\n\n"
        + "\n\n".join(findings)
    )


def build_chapter_outline_revise_prompt(
    existing_window: str,
    recent_summaries: str,
    n: int,
    total_ch: int,
    start_ch: int,
    end_ch: int,
) -> str:
    """按实际走向修订未来一小段细纲（只输出 start–end，调用方负责拼接）。

    不要求模型重写整本书：100 章细纲约 1.3 万字，远超单次输出上限；
    要求「完整输出」必然截断，再把结果整文件覆盖就会丢后半本。
    """
    return (
        f"你是小说结构策划。全书计划 {total_ch} 章，已写到第 {n} 章。\n"
        f"请根据实际剧情，**只修订**第 {start_ch} 章到第 {end_ch} 章的章节细纲。\n\n"
        "【规则】\n"
        f"1. 只输出第 {start_ch}–{end_ch} 章，不要输出第 {n} 章及以前的任何内容\n"
        "2. 已写章节的既成事实不得推翻；后续剧情必须能自然接上\n"
        "3. 保持输出格式不变（## 第X章 暂定标题 + 三行要点：事件 / 转折冲突 / 章末钩子）\n"
        f"4. 章号连续完整，必须覆盖 {start_ch}–{end_ch}，一章不漏\n\n"
        f"=== 当前细纲（第 {start_ch}–{end_ch} 章，供你改写） ===\n{existing_window}\n\n"
        f"=== 最近剧情（第 1–{n} 章摘要） ===\n{recent_summaries}\n\n"
        f"请只输出第 {start_ch}–{end_ch} 章修订后的细纲。"
    )


# ── 细纲审核（写正文前的花钱前把关） ──
# 错误越晚发现越贵：细纲错了改一句话，正文错了重写一章。写正文前先审细纲，
# 能自动修的自动修，修不了的把意见带进写作提示词，让写手落笔时就规避。


def build_outline_review_prompt(
    n: int,
    section: str,
    prev_summary: str = "",
    planning_brief: str = "",
    prior_beats: str = "",
    next_section: str = "",
) -> str:
    """写正文前审核本章细纲：只挑写手按细纲写会写坏的问题。

    审的是「执行层」漏洞（承接/铺垫/设定冲突/凭空出现），不是审美偏好；
    没有实质问题时必须明确通过，避免审核者为了显职而硬挑毛病。
    """
    parts = [
        f"你是小说细纲审核。第 {n} 章马上要按下面这份细纲写正文，请在动笔前把关。\n"
        "只挑「照这份细纲写，正文一定会出问题」的执行层漏洞：\n"
        "1. 承接断裂：与上一章结尾/概要对不上，或细纲开头凭空开启新场景\n"
        "2. 人物没铺垫：新角色/新能力无铺垫就出场，或与人物设定（性格、动机、实力）冲突\n"
        "3. 设定冲突：与世界观、大纲、故事线台账矛盾\n"
        "4. 凭空出现：道具、情报、地点在细纲里无来源地被使用\n"
        "5. 伏笔错位：台账安排在本章回收/埋设的伏笔，细纲完全没安排\n"
        "6. 因果跳步：转折缺中间步骤，一章内塞了不相关的多个转折\n"
        "审美偏好、文笔、细节丰富度不在审核范围；没有实质问题时必须通过。\n\n"
        "【输出格式】只输出一个 JSON 对象，不要思考过程：\n"
        '{"verdict": "pass 或 issues", "issues": [{"problem": "问题（引用细纲原文）", "fix": "怎么改（一句话）"}]}\n'
        '通过时 issues 为空数组。\n',
        f"=== 本章细纲（第 {n} 章，被审对象） ===\n{section}",
    ]
    if prev_summary:
        parts.append(f"=== 上一章概要（承接基准） ===\n{prev_summary}")
    if prior_beats:
        parts.append(f"=== 前文细纲尾部（衔接基准） ===\n{prior_beats}")
    if planning_brief:
        parts.append(f"=== 规划参考 ===\n{planning_brief}")
    if next_section:
        parts.append(f"=== 下一章细纲（改完必须还能接上） ===\n{next_section}")
    return "\n\n".join(parts)


def build_outline_fix_prompt(
    n: int,
    section: str,
    issues: list[str],
    prev_summary: str = "",
    prior_beats: str = "",
    next_section: str = "",
) -> str:
    """按审核意见修订本章细纲条目：只修执行层，不改事件走向。"""
    issue_lines = "\n".join(f"- {issue}" for issue in issues)
    parts = [
        f"你是小说结构策划。第 {n} 章的细纲被审核出了问题，请修订这一个章节的细纲条目。\n\n"
        "【规则】\n"
        "1. 只修执行层漏洞（补铺垫、修承接、给道具和情报来源、调整因果步骤），"
        "事件走向、转折方向、章末钩子的悬念目标不得改变\n"
        "2. 修订后必须仍能与上一章结尾和下一章细纲自然衔接\n"
        "3. 保持格式：## 第N章 标题 + 三行要点（事件 / 转折冲突 / 章末钩子）\n"
        f"4. 只输出第 {n} 章这一个条目，不要输出其他章节\n\n"
        f"=== 审核意见（逐条落实） ===\n{issue_lines}\n\n"
        f"=== 当前细纲（第 {n} 章，供你改写） ===\n{section}",
    ]
    if prev_summary:
        parts.append(f"=== 上一章概要（承接基准） ===\n{prev_summary}")
    if prior_beats:
        parts.append(f"=== 前文细纲尾部（衔接基准） ===\n{prior_beats}")
    if next_section:
        parts.append(f"=== 下一章细纲（改完必须还能接上） ===\n{next_section}")
    parts.append(f"\n请只输出第 {n} 章修订后的细纲条目。")
    return "\n\n".join(parts)
