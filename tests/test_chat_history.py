"""聊天记录持久化（chat_history，SQLite chat.db）——此前零直测。

UI 聊天面板的持久化路径：save 全量覆盖、load 按 id 顺序读出并按 agent 分组。
"""
from __future__ import annotations

from pathlib import Path

from src.novel_writer.core.chat_history import ChatHistory


def test_save_load_roundtrip_groups_by_agent(tmp_path):
    db = tmp_path / "data" / "chat.db"
    chat = ChatHistory(db)
    chat.save({
        "策划": [
            {"type": "user", "text": "第一句"},
            {"type": "agent", "text": "回复一"},
        ],
        "写手": [{"type": "user", "text": "写手的话"}],
    })

    loaded = ChatHistory(db).load()
    assert list(loaded) == ["策划", "写手"]
    assert loaded["策划"][0] == {"type": "user", "text": "第一句", "agent_name": "策划"}
    assert loaded["策划"][1]["type"] == "agent"
    assert loaded["写手"][0]["text"] == "写手的话"


def test_load_missing_db_returns_empty(tmp_path):
    assert ChatHistory(tmp_path / "not_exist" / "chat.db").load() == {}


def test_save_overwrites_previous(tmp_path):
    """save 是全量覆盖：二次保存后旧消息不残留（UI 切项目/清空语义）。"""
    db = tmp_path / "chat.db"
    chat = ChatHistory(db)
    chat.save({"策划": [{"type": "user", "text": "旧消息"}]})
    chat.save({"写手": [{"type": "agent", "text": "新消息"}]})

    loaded = chat.load()
    assert list(loaded) == ["写手"]
    assert loaded["写手"][0]["text"] == "新消息"


def test_save_creates_parent_dirs(tmp_path):
    db = tmp_path / "a" / "b" / "chat.db"
    ChatHistory(db).save({"策划": [{"type": "user", "text": "x"}]})
    assert db.exists()


def test_empty_history_save_then_load(tmp_path):
    """空历史落盘后 load 回空字典，不残留上一次的内容。"""
    db = tmp_path / "chat.db"
    chat = ChatHistory(db)
    chat.save({"策划": [{"type": "user", "text": "旧"}]})
    chat.save({})
    assert ChatHistory(db).load() == {}
