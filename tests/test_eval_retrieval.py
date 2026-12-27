"""离线检索评测工具回归：指标、范围上界、禁章、错误行为、只读保证。

用 tmp_path 合成 4 章（每章 3 段）；四个关键词互不共享汉字，保证 BM25 词项
只落在目标章，不依赖真实 data/projects 内容。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.novel_writer.core import rag as rag_module
from src.novel_writer.core import rerank as rerank_module
from tools.eval_retrieval import (
    EvalError,
    QuerySpec,
    evaluate,
    load_queries,
    main,
    parse_queries_text,
    score_query,
    summarize,
)

# 关键词：1 玄铁令（4 次）、2 青铜罗盘（2 次）、3 赤焰灵芝（2 次）、4 星陨碎片（2 次全词）
CHAPTER_TEXTS: dict[int, tuple[str, list[str]]] = {
    1: (
        "玄铁令",
        [
            "林舟沿着河滩慢慢往前走，风从远处吹来，水面泛起细小的亮光。",
            "他低头看见泥沙里露出乌黑的一角，便蹲下去把那东西捡起来擦净，发现竟是一块玄铁令。"
            "玄铁令背面刻着细密的纹路，他用指腹轻轻摸了几遍，心里忽然安定下来。",
            "天色渐暗，他把玄铁令收进怀里，又望了一眼来时的路，随后转身朝镇上走去。"
            "衣襟里的玄铁令轻轻碰着胸口，像在提醒他什么。",
        ],
    ),
    2: (
        "青铜罗盘",
        [
            "集市上的摊位一个挨着一个，阿蘅提着竹篮穿过人群，在旧货摊前停下脚步。",
            "摊主翻出一只青铜罗盘，罗盘边缘布满绿色的锈迹，指针却还在轻轻颤动。"
            "阿蘅把它托在掌心看了许久，问摊主这东西是从哪里来的。",
            "摊主摇摇头说自己也不清楚，只说是从老宅的箱底翻出来的。阿蘅付了钱，把青铜罗盘用布包好，放进竹篮最底下。",
        ],
    ),
    3: (
        "赤焰灵芝",
        [
            "山谷深处常年飘着薄雾，石壁上生着厚厚的苔藓，脚下几乎看不清路。",
            "采药人举着火把走到崖边，忽然看见石缝里长着一株赤焰灵芝，赤红的菌盖在暗处格外醒目，边缘还泛着淡淡的光。",
            "他屏住呼吸，小心地把赤焰灵芝连根取下，用湿布裹好放进背篓，然后沿着原路慢慢退了回去。",
        ],
    ),
    4: (
        "星陨碎片",
        [
            "夜色沉下来以后，村口的古井边忽然亮起一点蓝光，几个孩子吓得躲到了大人身后。",
            "老石匠提着灯走过去，从井沿的裂缝里摸出几枚星陨碎片，碎片表面布满细小的孔洞，握在手里却出奇地轻。",
            "天刚亮，他把星陨碎片装进木匣，走了半天的山路来到县城的当铺，想请掌柜帮忙看看这究竟是什么东西。",
        ],
    ),
}


def _make_project(root: Path) -> Path:
    chapters = root / "chapters"
    chapters.mkdir(parents=True)
    for number, (title, paragraphs) in CHAPTER_TEXTS.items():
        (chapters / f"{number}_{title}.txt").write_text("\n\n".join(paragraphs), encoding="utf-8")
    return root


def _jsonl(*records: dict) -> str:
    return "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n"


def _snapshot(root: Path) -> dict[str, tuple[int, int, str]]:
    """文件列表 + mtime_ns + 大小 + SHA-256。"""
    snapshot: dict[str, tuple[int, int, str]] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            stat = path.stat()
            snapshot[path.relative_to(root).as_posix()] = (
                stat.st_mtime_ns,
                stat.st_size,
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return snapshot


# ── 解析 ──


def test_parse_queries_skips_blank_lines_and_applies_defaults():
    text = (
        '\n{"query": "玄铁令"}\n\n'
        '  {"id": 7, "query": "罗盘 下落", "expected_chapters": [2, 2], '
        '"forbidden_chapters": [4], "up_to_chapter": 3}  \n'
    )
    specs = parse_queries_text(text)
    assert [spec.id for spec in specs] == ["q1", "7"]
    assert specs[0].query == "玄铁令"
    assert specs[0].line == 2
    assert specs[0].expected_chapters == ()
    assert specs[0].forbidden_chapters == ()
    assert specs[0].up_to_chapter is None
    assert specs[1].line == 4
    assert specs[1].expected_chapters == (2,)
    assert specs[1].forbidden_chapters == (4,)
    assert specs[1].up_to_chapter == 3


@pytest.mark.parametrize(
    ("content", "needle"),
    [
        ("", "为空"),
        ("\n  \n\n", "为空"),
        ('{"query": "a"}\n{"query": \n', "第 2 行"),
        ('{"query": "a"}\n[1, 2]\n', "第 2 行"),
        ('{"query": "a"}\n{"id": "x"}\n', "第 2 行"),
        ('{"query": "a"}\n{"query": "   "}\n', "第 2 行"),
        ('{"query": "a"}\n{"query": "b", "id": true}\n', "id"),
        ('{"query": "a"}\n{"query": "b", "expected_chapters": "1"}\n', "expected_chapters"),
        ('{"query": "a"}\n{"query": "b", "expected_chapters": [true]}\n', "正整数"),
        ('{"query": "a"}\n{"query": "b", "forbidden_chapters": [0]}\n', "forbidden_chapters"),
        ('{"query": "a"}\n{"query": "b", "up_to_chapter": 0}\n', "up_to_chapter"),
        ('{"query": "a"}\n{"query": "b", "up_to_chapter": "3"}\n', "up_to_chapter"),
    ],
)
def test_parse_queries_rejects_bad_jsonl(content: str, needle: str):
    with pytest.raises(EvalError) as excinfo:
        parse_queries_text(content)
    message = str(excinfo.value)
    assert needle in message
    if "第 2 行" in needle:
        assert "第 2 行" in message


# ── 指标：hit@k / 首命中名次 / RR / MRR ──


def test_hit_at_k_and_mrr_on_predictable_queries(tmp_path):
    project = _make_project(tmp_path / "project")
    queries = parse_queries_text(
        _jsonl(
            {"id": "iron", "query": "玄铁令", "expected_chapters": [1]},
            # 第1章「玄铁令」出现次数更多，应压过第2章；预期第2章不是第一名
            {"id": "mixed", "query": "玄铁令 罗盘", "expected_chapters": [2]},
        )
    )
    report = evaluate(project, queries, top_k=5)
    rows = {row["id"]: row for row in report["queries"]}

    iron = rows["iron"]
    assert iron["chapters"][0] == 1
    assert set(iron["chapters"]) == {1}
    assert iron["hit_at_k"] is True
    assert iron["first_rank"] == 1
    assert iron["reciprocal_rank"] == 1.0
    assert iron["leaks"] == []
    assert iron["scope_violations"] == []
    assert iron["empty"] is False
    # 证据可追溯到块：rank / chapter / chunk_id / score 齐全
    assert iron["results"][0]["rank"] == 1
    assert iron["results"][0]["chapter"] == 1
    assert iron["results"][0]["chunk_id"]

    mixed = rows["mixed"]
    assert mixed["chapters"][0] == 1
    assert 2 in mixed["chapters"]
    rank = mixed["chapters"].index(2) + 1
    assert rank > 1
    assert mixed["hit_at_k"] is True  # top_k=5 仍命中
    assert mixed["first_rank"] == rank
    assert mixed["reciprocal_rank"] == pytest.approx(1 / rank)
    assert mixed["leaks"] == [] and mixed["scope_violations"] == []

    summary = report["summary"]
    assert summary["queries"] == 2
    assert summary["scored_queries"] == 2
    assert summary["hit_queries"] == 2
    assert summary["hit_rate_at_k"] == 1.0
    assert summary["mrr"] == pytest.approx((1.0 + 1 / rank) / 2)

    # top_k 截断：k=1 时同一混合查询不命中，RR=0
    narrow = evaluate(project, queries[1:], top_k=1)
    narrow_row = narrow["queries"][0]
    assert narrow_row["chapters"] == [1]
    assert narrow_row["hit_at_k"] is False
    assert narrow_row["first_rank"] is None
    assert narrow_row["reciprocal_rank"] == 0.0
    assert narrow["summary"]["hit_rate_at_k"] == 0.0
    assert narrow["summary"]["mrr"] == 0.0


def test_query_without_expected_is_not_scored(tmp_path):
    project = _make_project(tmp_path / "project")
    report = evaluate(project, parse_queries_text(_jsonl({"query": "玄铁令"})), top_k=3)
    row = report["queries"][0]
    assert row["id"] == "q1"
    assert row["hit_at_k"] is None
    assert row["first_rank"] is None
    assert row["reciprocal_rank"] is None
    assert row["chapters"][0] == 1
    summary = report["summary"]
    assert summary["queries"] == 1
    assert summary["scored_queries"] == 0
    assert summary["hit_queries"] == 0
    assert summary["hit_rate_at_k"] is None
    assert summary["mrr"] is None
    assert summary["empty_queries"] == 0


def test_score_query_flags_forbidden_and_out_of_scope_hits():
    """纯函数层：即使检索层未来回归放进了未来章，指标也必须报出越界。"""
    spec = QuerySpec(
        query="试",
        id="q1",
        expected_chapters=(2,),
        forbidden_chapters=(3,),
        up_to_chapter=4,
        line=7,
    )
    hits = [
        (2, "ch2_p0", 5.0),
        (3, "ch3_p0", 3.0),
        (2, "ch2_p1", 2.0),
        (4, "ch4_p0", 1.0),
        (5, "ch5_p0", 0.5),
    ]
    row = score_query(spec, hits, limit=4, top_k=5)
    assert row["chapters"] == [2, 3, 2, 4, 5]
    assert row["leaks"] == [3]  # 禁章命中，去重
    assert row["scope_violations"] == [4, 5]  # chapter >= up_to_chapter，去重
    assert row["hit_at_k"] is True
    assert row["first_rank"] == 1
    assert row["reciprocal_rank"] == 1.0
    assert row["results"][1] == {
        "rank": 2,
        "chapter": 3,
        "chunk_id": "ch3_p0",
        "score": 3.0,
    }

    summary = summarize([row])
    assert summary["queries"] == 1
    assert summary["leak_queries"] == 1
    assert summary["scope_violations"] == 1
    assert summary["empty_queries"] == 0
    assert summary["hit_rate_at_k"] == 1.0
    assert summary["mrr"] == 1.0

    # 只看前 top_k 条：第4、5章不进指标
    narrow = score_query(QuerySpec(query="试", expected_chapters=(5,)), hits, limit=10, top_k=2)
    assert narrow["chapters"] == [2, 3]
    assert narrow["hit_at_k"] is False
    assert narrow["first_rank"] is None
    assert narrow["reciprocal_rank"] == 0.0
    assert narrow["scope_violations"] == []


# ── 上界 / 禁章 / 退出码 ──


def test_up_to_chapter_hides_future_chapter(tmp_path):
    project = _make_project(tmp_path / "project")
    queries = parse_queries_text(
        _jsonl(
            # 先全量加载（默认上界 5），再收窄到上界 4：已进索引的未来章也必须被过滤
            {"id": "all", "query": "星陨碎片", "expected_chapters": [4]},
            {"id": "future", "query": "星陨碎片", "expected_chapters": [4], "up_to_chapter": 4},
        )
    )
    report = evaluate(project, queries, top_k=5)
    all_row, future_row = report["queries"]
    assert all_row["first_rank"] == 1
    assert 4 in all_row["chapters"]
    assert all_row["up_to_chapter"] == 5

    # 「星陨碎片」的词项只出现在第4章，写第4章时只能看到第1–3章 → 零结果
    assert future_row["chapters"] == []
    assert future_row["hit_at_k"] is False
    assert future_row["empty"] is True
    assert future_row["scope_violations"] == []
    assert future_row["up_to_chapter"] == 4
    assert report["meta"]["default_up_to_chapter"] == 5
    assert report["meta"]["chapter_numbers"] == [1, 2, 3, 4]
    assert report["summary"]["empty_queries"] == 1
    assert report["summary"]["scope_violations"] == 0
    assert report["summary"]["hit_rate_at_k"] == 0.5


def test_existing_rag_index_with_future_chunks_is_not_rewritten(tmp_path):
    project = _make_project(tmp_path / "project")
    # 用 core 的真实路径生成既有索引（索引里含未来章），模拟真实项目缓存
    seed = rag_module.RAGRetriever(project)
    seed.load_chapters(up_to_chapter=100)
    assert (project / "rag_index.json").exists()
    before = _snapshot(project)

    report = evaluate(
        project,
        parse_queries_text(_jsonl({"id": "scoped", "query": "星陨碎片", "up_to_chapter": 4})),
        top_k=5,
    )
    row = report["queries"][0]
    # 从 rag_index.json 恢复的未来章块不得被返回，索引也不得被重写
    assert row["chapters"] == []
    assert row["scope_violations"] == []
    assert _snapshot(project) == before


def test_forbidden_chapters_detected_and_json_cli_exit_one(tmp_path, capsys):
    project = _make_project(tmp_path / "project")
    queries_path = tmp_path / "queries.jsonl"
    queries_path.write_text(
        _jsonl(
            {"id": "clean", "query": "玄铁令", "expected_chapters": [1]},
            {"id": "leak", "query": "玄铁令", "expected_chapters": [1], "forbidden_chapters": [1]},
            {"id": "ok", "query": "罗盘", "expected_chapters": [2], "forbidden_chapters": [1]},
        ),
        encoding="utf-8",
    )

    code = main([str(project), "--queries", str(queries_path), "--top-k", "3", "--json"])
    assert code == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)  # --json 时 stdout 只有 JSON
    rows = {row["id"]: row for row in payload["queries"]}

    assert rows["clean"]["leaks"] == []
    assert rows["leak"]["leaks"] == [1]
    assert rows["leak"]["chapters"][0] == 1
    assert rows["ok"]["leaks"] == []
    assert rows["ok"]["first_rank"] == 1
    assert payload["summary"]["queries"] == 3
    assert payload["summary"]["leak_queries"] == 1
    assert payload["summary"]["scope_violations"] == 0
    assert payload["meta"]["retrieval"] == "bm25"
    assert payload["meta"]["top_k"] == 3


def test_text_output_shows_metrics_and_leak_warning(tmp_path, capsys):
    project = _make_project(tmp_path / "project")
    queries_path = tmp_path / "queries.jsonl"
    queries_path.write_text(
        _jsonl(
            {"id": "leak", "query": "玄铁令", "expected_chapters": [1], "forbidden_chapters": [1]},
        ),
        encoding="utf-8",
    )

    code = main([str(project), "--queries", str(queries_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert "[leak]" in out
    assert "命中 hit@5=是 first_rank=1 RR=1.000" in out
    assert "禁章命中=[1]" in out
    assert "hit_rate@5=100.0%" in out
    assert "MRR=1.000" in out
    assert "越界题=0" in out
    assert "退出码 1" in out
    assert "证据:" in out


# ── 错误行为 ──


def test_main_rejects_bad_and_empty_query_file(tmp_path, capsys):
    project = _make_project(tmp_path / "project")
    queries_path = tmp_path / "queries.jsonl"

    queries_path.write_text('{"query": "玄铁令"}\n{broken\n', encoding="utf-8")
    assert main([str(project), "--queries", str(queries_path), "--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""  # 出错时不输出半份报告
    assert "第 2 行" in captured.err
    assert "格式错误" in captured.err

    queries_path.write_text("", encoding="utf-8")
    assert main([str(project), "--queries", str(queries_path), "--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "为空" in captured.err


def test_main_rejects_missing_files_and_bad_arguments(tmp_path, capsys):
    project = _make_project(tmp_path / "project")

    assert main([str(project), "--queries", str(tmp_path / "missing.jsonl")]) == 2
    assert "不存在" in capsys.readouterr().err

    valid = tmp_path / "q.jsonl"
    valid.write_text('{"query": "玄铁令"}\n', encoding="utf-8")
    assert main([str(project), "--queries", str(valid), "--top-k", "0"]) == 2
    assert "--top-k" in capsys.readouterr().err

    assert main([str(tmp_path / "no-such-project"), "--queries", str(valid)]) == 2
    assert "项目目录" in capsys.readouterr().err

    bare = tmp_path / "bare"
    bare.mkdir()
    assert main([str(bare), "--queries", str(valid)]) == 2
    assert "chapters" in capsys.readouterr().err

    with pytest.raises(EvalError):
        load_queries(tmp_path / "missing.jsonl")


# ── 只读 / 离线 / 不经缓存 ──


def test_evaluation_does_not_modify_project_directory(tmp_path, capsys):
    project = _make_project(tmp_path / "project")
    queries_path = tmp_path / "queries.jsonl"
    queries_path.write_text(
        _jsonl(
            {"id": "normal", "query": "玄铁令", "expected_chapters": [1]},
            {"id": "scoped", "query": "星陨碎片", "up_to_chapter": 4},
        ),
        encoding="utf-8",
    )
    before = _snapshot(project)
    assert not (project / "rag_index.json").exists()

    report = evaluate(project, load_queries(queries_path), top_k=3)
    assert report["summary"]["queries"] == 2
    assert _snapshot(project) == before
    assert not (project / "rag_index.json").exists()

    code = main([str(project), "--queries", str(queries_path), "--top-k", "3", "--json"])
    capsys.readouterr()
    assert code == 0
    assert _snapshot(project) == before
    assert not list(project.rglob("rag_*.json"))
    assert [path.name for path in sorted(project.rglob("*")) if path.is_file()] == [
        "1_玄铁令.txt",
        "2_青铜罗盘.txt",
        "3_赤焰灵芝.txt",
        "4_星陨碎片.txt",
    ]


def test_evaluate_ignores_module_cache_and_network_clients(tmp_path, monkeypatch):
    project = _make_project(tmp_path / "project")
    queries = parse_queries_text(_jsonl({"query": "玄铁令", "expected_chapters": [1]}))
    calls = {"embed": 0, "rerank": 0}

    def _no_get_retriever(*args, **kwargs):
        raise AssertionError("评测不应走模块级 get_retriever 缓存")

    def _no_embed(*args, **kwargs):
        calls["embed"] += 1
        raise AssertionError("离线评测不应创建 embedding 客户端")

    def _no_rerank(*args, **kwargs):
        calls["rerank"] += 1
        raise AssertionError("离线评测不应创建 rerank 客户端")

    monkeypatch.setattr(rag_module, "get_retriever", _no_get_retriever)
    monkeypatch.setattr(rag_module.RAGRetriever, "_get_embed_client", _no_embed)
    monkeypatch.setattr(rag_module.RAGRetriever, "_get_rerank_client", _no_rerank)
    # 即便进程里全局配置了重排，评测也必须屏蔽
    monkeypatch.setattr(rerank_module, "rerank_config", lambda: {"model": "fake-rerank"})

    report = evaluate(project, queries, top_k=3)
    assert calls == {"embed": 0, "rerank": 0}
    assert report["queries"][0]["hit_at_k"] is True
    assert report["summary"]["mrr"] == 1.0
