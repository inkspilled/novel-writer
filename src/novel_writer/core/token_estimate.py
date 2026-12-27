"""LLM 输入 token 估算 — 全仓唯一来源（纯同步，无 Qt / 项目内依赖）。

公式（2026-12-27 起已校准，见 docs/上下文缓存与1M预算.md §17）::

    estimate_tokens(text) = int((cn_chars * 1.5 + en_words * 1.3) * 0.75)
                          = int(cn_chars * 1.125 + en_words * 0.975)

- ``cn_chars``：U+4E00–U+9FFF 汉字数；``en_words``：``[A-Za-z]+`` 英文单词数。
  数字、标点、空白不计（沿用原 workflow/context 与 agents/base 的口径）。
- 取整约定：先用未校准权重求和（不取中间整数），乘校准系数后只做一次 ``int()``
  截断；不是「旧公式先 int 再 ×0.75」（如单个汉字：本口径 1，两次截断口径 0）。
- 校准依据：真实样本 est/prompt ≈ 1.33（仅 21 次调用、单样本），整体 ×0.75；
  仍待更多样本复核，复核时用 ``runs/usage.jsonl`` 里校准后的 est_tokens 对账。
"""
from __future__ import annotations

import re

# 未校准的旧公式权重
CN_CHAR_WEIGHT = 1.5
EN_WORD_WEIGHT = 1.3

# 实测 est/prompt≈1.33 → 整体乘 0.75（≈1/1.33）。见 docs/上下文缓存与1M预算.md §17。
TOKEN_ESTIMATE_CALIBRATION = 0.75

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_EN_WORD_RE = re.compile(r"[A-Za-z]+")


def estimate_tokens(text: str) -> int:
    """估算文本 token 数（已校准，最终只做一次 int 截断）。"""
    if not text:
        return 0
    cn_chars = len(_CJK_RE.findall(text))
    en_words = len(_EN_WORD_RE.findall(text))
    return int(
        (cn_chars * CN_CHAR_WEIGHT + en_words * EN_WORD_WEIGHT)
        * TOKEN_ESTIMATE_CALIBRATION
    )


def max_chars_for_tokens(max_tokens: int) -> int:
    """按最密的汉字口径换算硬切时的最大字符数（至少 1 个字符）。

    校准后单个汉字的估算权重为 CN_CHAR_WEIGHT * TOKEN_ESTIMATE_CALIBRATION
    （= 1.125），英文的逐字符密度更低；所以正预算下按汉字权重换算，硬切出的
    片段满足 ``estimate_tokens(piece) <= max_tokens``。
    """
    per_char = CN_CHAR_WEIGHT * TOKEN_ESTIMATE_CALIBRATION
    return max(1, int(max_tokens / per_char))
