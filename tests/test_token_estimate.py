"""token_estimate 单测：校准公式、取整取舍、三处入口同口径。"""
from __future__ import annotations

import pytest

from src.novel_writer.core.agents.base import _estimate_messages_tokens
from src.novel_writer.core.llm.base import LLMMessage
from src.novel_writer.core.rag_chunking import _hard_wrap
from src.novel_writer.core.rag_chunking import estimate_tokens as rag_estimate_tokens
from src.novel_writer.core.token_estimate import (
    TOKEN_ESTIMATE_CALIBRATION,
    estimate_tokens,
    max_chars_for_tokens,
)
from src.novel_writer.core.workflow.context import (
    estimate_tokens as context_estimate_tokens,
)


class TestNumericCalibration:
    def test_calibration_constant_is_0_75(self):
        assert TOKEN_ESTIMATE_CALIBRATION == 0.75

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("", 0),
            ("   \n\t", 0),
            ("，。！？……", 0),
            ("天地玄黄宇宙洪荒", 9),  # 8 汉字 × 1.5 × 0.75 = 9
            ("你好，世界！", 4),  # 4 汉字 → 4.5 → 截断 4
            ("hello world", 1),  # 2 词 × 1.3 × 0.75 = 1.95 → 1
            ("The quick brown fox jumps over the lazy dog", 8),  # 9 词 → 8.775 → 8
            ("第26章 token 预算 48000，校准 ×0.75。", 7),  # 6 汉字 + 1 英文词 → 7.725
        ],
    )
    def test_estimate_matches_calibrated_formula(self, text, expected):
        assert estimate_tokens(text) == expected

    def test_truncates_only_once_after_calibration(self):
        # 单汉字：1.5×0.75=1.125→1；若先 int(1.5) 再 ×0.75 会得到 0。
        assert estimate_tokens("天") == 1
        # 单英文词：1.3×0.75=0.975→0。
        assert estimate_tokens("hello") == 0
        assert estimate_tokens("ab cd") == 1

    def test_digits_and_underscores_are_not_words(self):
        # 统一采用原 workflow/context 的 [A-Za-z]+ 口径，纯数字不计。
        assert estimate_tokens("12345") == 0
        assert estimate_tokens("snake_case_name") == 2
        assert estimate_tokens("版本 2.0 于 2026 年发布") == 6


class TestSingleSource:
    def test_context_and_rag_reexport_the_same_function(self):
        assert context_estimate_tokens is estimate_tokens
        assert rag_estimate_tokens is estimate_tokens

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "天",
            "第26章 token 预算 48000，校准 ×0.75。",
            "Mix 中文 with English words 12345 and snake_case.",
        ],
    )
    def test_context_and_rag_entries_agree(self, text):
        expected = estimate_tokens(text)
        assert context_estimate_tokens(text) == expected
        assert rag_estimate_tokens(text) == expected


class TestMessagesEstimate:
    def test_messages_use_same_helper(self):
        messages = [
            LLMMessage(role="system", content="你是小说写作助手，回答简洁。"),
            LLMMessage(role="user", content="Write chapter 26 about 江湖 and 48000 tokens."),
            LLMMessage(role="assistant", content=""),
            LLMMessage(role="assistant", content="好的，下面开始。"),
        ]
        assert _estimate_messages_tokens(messages) == sum(
            estimate_tokens(m.content or "") for m in messages
        )
        assert _estimate_messages_tokens(messages[:2]) == (
            estimate_tokens(messages[0].content) + estimate_tokens(messages[1].content)
        )

    def test_single_message_matches_entry(self):
        for text in ("天", "hello world", "第26章 token 预算 48000，校准 ×0.75。"):
            message = LLMMessage(role="user", content=text)
            assert _estimate_messages_tokens([message]) == estimate_tokens(text)
        assert _estimate_messages_tokens([]) == 0

    def test_message_total_is_sum_of_per_message_estimates(self):
        messages = [
            LLMMessage(role="user", content="天地玄黄"),
            LLMMessage(role="assistant", content="hello world"),
        ]
        assert _estimate_messages_tokens(messages) == 5


class TestMaxCharsForTokens:
    def test_uses_calibrated_chinese_weight(self):
        # 1.5×0.75=1.125 token/汉字：1500/1.125=1333，100/1.125=88。
        assert max_chars_for_tokens(1500) == 1333
        assert max_chars_for_tokens(100) == 88

    def test_hard_wrap_pieces_stay_within_budget(self):
        text = "甲" * 1000
        pieces = _hard_wrap(text, 100)
        assert "".join(pieces) == text
        assert len(pieces) >= 2
        assert all(estimate_tokens(piece) <= 100 for piece in pieces)
