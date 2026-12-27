"""离线 RAG 检索评测：固定 queries.jsonl，纯 BM25，可重复、可对照。

用法::

    python tools/eval_retrieval.py <project_dir> --queries <queries.jsonl> [--top-k 5] [--json]

设计约束：
- 每次评测新建 ``RAGRetriever``，不走 ``core.rag`` 的模块级 ``_RETRIEVER_CACHE``；
- 只取 ``search_chunks(..., use_semantic=False)`` 的 BM25 结果，并屏蔽重排客户端；
- 禁止 ``_save_index`` / ``_save_vectors`` 落盘：``load_chapters`` 重建索引时不会写回项目；
- 退出码：0=评测完成且无泄漏；1=发现 forbidden 章节命中或越界（chapter >= up_to_chapter）；
  2=参数、项目目录或 queries 文件错误。漏检/零结果只计入指标，不改变退出码。

queries JSONL 每行至少 ``{"query": "..."}``，可选 ``id``、``expected_chapters``、
``forbidden_chapters``、``up_to_chapter``（排他上界：只检索 chapter < up_to_chapter 的块；
写作第 N 章时填 N）。空行跳过，坏行报错并带行号。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.novel_writer.core.rag import RAGRetriever  # noqa: E402

REPORT_VERSION = 1
DEFAULT_TOP_K = 5
# 与 RAGRetriever.load_chapters 识别章节文件的口径一致
_CHAPTER_FILE_RE = re.compile(r"^(\d+)_.+(?<!\.bak)\.txt$")


class EvalError(ValueError):
    """评测输入或环境错误（CLI 退出码 2）。"""


@dataclass(frozen=True)
class QuerySpec:
    """一条已校验的评测查询。"""

    query: str
    id: str = ""
    expected_chapters: tuple[int, ...] = ()
    forbidden_chapters: tuple[int, ...] = ()
    up_to_chapter: int | None = None
    line: int = 0


# ── 查询集解析 ──


def _parse_chapter_list(data: dict, key: str) -> tuple[int, ...]:
    value = data.get(key)
    if value is None:
        return ()
    if not isinstance(value, list):
        raise EvalError(f"{key} 必须是章节号整数数组")
    chapters: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item < 1:
            raise EvalError(f"{key} 只能包含正整数章节号，收到 {item!r}")
        chapters.append(item)
    return tuple(sorted(set(chapters)))


def _parse_query_record(data, ordinal: int, line: int) -> QuerySpec:
    if not isinstance(data, dict):
        raise EvalError('每行必须是 JSON 对象（如 {"query": "..."}）')
    raw_query = data.get("query")
    if not isinstance(raw_query, str) or not raw_query.strip():
        raise EvalError("缺少非空字符串字段 query")

    raw_id = data.get("id")
    if raw_id is None:
        query_id = f"q{ordinal}"
    elif isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
        raise EvalError("id 必须是字符串或整数")
    elif isinstance(raw_id, str) and not raw_id.strip():
        raise EvalError("id 不能为空字符串")
    else:
        query_id = str(raw_id)

    limit = data.get("up_to_chapter")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise EvalError("up_to_chapter 必须是正整数（写作第 N 章时填 N，只能看到第 N 章之前）")

    return QuerySpec(
        query=raw_query,
        id=query_id,
        expected_chapters=_parse_chapter_list(data, "expected_chapters"),
        forbidden_chapters=_parse_chapter_list(data, "forbidden_chapters"),
        up_to_chapter=limit,
        line=line,
    )


def parse_queries_text(text: str, source: str = "queries") -> list[QuerySpec]:
    """解析 JSONL 文本；空行跳过，任何坏行都抛 ``EvalError`` 并汇总行号。"""
    specs: list[QuerySpec] = []
    errors: list[str] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"第 {line_no} 行不是合法 JSON：{exc.msg}（第 {exc.colno} 列）")
            continue
        try:
            specs.append(_parse_query_record(data, len(specs) + 1, line_no))
        except EvalError as exc:
            errors.append(f"第 {line_no} 行：{exc}")
    if errors:
        detail = "\n".join(f"  - {item}" for item in errors)
        raise EvalError(f"{source} 格式错误：\n{detail}")
    if not specs:
        raise EvalError(f'{source} 为空：至少需要一行 {{"query": "..."}}')
    return specs


def load_queries(path: Path) -> list[QuerySpec]:
    """读取并校验 queries JSONL；文件缺失/编码/格式错误抛 ``EvalError``。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise EvalError(f"queries 文件不存在：{path}") from exc
    except IsADirectoryError as exc:
        raise EvalError(f"queries 路径是目录而不是文件：{path}") from exc
    except UnicodeDecodeError as exc:
        raise EvalError(f"queries 文件不是 UTF-8 文本：{path}") from exc
    except OSError as exc:
        raise EvalError(f"读取 queries 文件失败：{path}（{exc}）") from exc
    return parse_queries_text(text, source=str(path))


# ── 指标 ──


def score_query(
    spec: QuerySpec,
    hits: Sequence[tuple[int, str, float]],
    *,
    limit: int,
    top_k: int,
) -> dict:
    """按题计算 hit@k / 首命中名次 / RR / 泄漏；``hits`` 为按名次降序的
    ``(chapter, chunk_id, score)``，取前 ``top_k`` 条。
    """
    used = list(hits[:top_k])
    chapters = [int(chapter) for chapter, _, _ in used]
    expected = set(spec.expected_chapters)
    forbidden = set(spec.forbidden_chapters)

    if expected:
        first_rank = next(
            (rank for rank, chapter in enumerate(chapters, start=1) if chapter in expected),
            None,
        )
        hit: bool | None = first_rank is not None
        reciprocal: float | None = (1.0 / first_rank) if first_rank else 0.0
    else:
        first_rank = None
        hit = None
        reciprocal = None

    results = [
        {
            "rank": rank,
            "chapter": chapter,
            "chunk_id": str(chunk_id),
            "score": round(float(score), 6),
        }
        for rank, (chapter, chunk_id, score) in enumerate(used, start=1)
    ]
    return {
        "id": spec.id,
        "line": spec.line,
        "query": spec.query,
        "expected_chapters": list(spec.expected_chapters),
        "forbidden_chapters": list(spec.forbidden_chapters),
        "up_to_chapter": limit,
        "top_k": top_k,
        "chapters": chapters,
        "hit_at_k": hit,
        "first_rank": first_rank,
        "reciprocal_rank": reciprocal,
        "leaks": sorted({chapter for chapter in chapters if chapter in forbidden}),
        "scope_violations": sorted({chapter for chapter in chapters if chapter >= limit}),
        "empty": not chapters,
        "results": results,
    }


def summarize(results: Sequence[dict]) -> dict:
    """汇总逐题结果；只统计有 expected 的题算 hit_rate / MRR。"""
    scored = [item for item in results if item["expected_chapters"]]
    hit_queries = sum(1 for item in scored if item["hit_at_k"])
    reciprocal_sum = sum(float(item["reciprocal_rank"]) for item in scored)
    return {
        "queries": len(results),
        "scored_queries": len(scored),
        "hit_queries": hit_queries,
        "hit_rate_at_k": (hit_queries / len(scored)) if scored else None,
        "mrr": (reciprocal_sum / len(scored)) if scored else None,
        # 以下都是「题数」，逐题命中的章号见 leaks / scope_violations
        "leak_queries": sum(1 for item in results if item["leaks"]),
        "scope_violations": sum(1 for item in results if item["scope_violations"]),
        "empty_queries": sum(1 for item in results if item["empty"]),
    }


# ── 评测执行（只读、离线） ──


def list_chapter_numbers(project_dir: Path) -> list[int]:
    """列出 RAG 会加载的章节文件章号（``N_标题.txt``，跳过 ``.bak.txt``）。"""
    chapters_dir = project_dir / "chapters"
    if not chapters_dir.is_dir():
        return []
    numbers: set[int] = set()
    for path in chapters_dir.glob("*.txt"):
        match = _CHAPTER_FILE_RE.match(path.name)
        if match:
            numbers.add(int(match.group(1)))
    return sorted(numbers)


def _new_offline_retriever(project_dir: Path) -> RAGRetriever:
    """新建干净检索器，并禁用落盘与重排（不经模块级 ``_RETRIEVER_CACHE``）。"""
    retriever = RAGRetriever(project_dir)
    # load_chapters 重建索引时会 _save_index；评测只读，绝不写回项目。
    retriever._save_index = lambda: None
    retriever._save_vectors = lambda: None
    # use_semantic=False 只跳过 embedding；全局配置了 rerank 时 search_chunks
    # 仍会尝试重排。实例上短路它，保证离线、确定、无网络。
    retriever._get_rerank_client = lambda: None
    return retriever


def evaluate(
    project_dir: Path | str,
    queries: Sequence[QuerySpec],
    top_k: int = DEFAULT_TOP_K,
) -> dict:
    """跑完整评测，返回可 JSON 序列化的报告；不修改项目目录、不联网。"""
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise EvalError("top_k 必须是正整数")
    project_path = Path(project_dir)
    if not project_path.is_dir():
        raise EvalError(f"项目目录不存在：{project_path}")
    if not (project_path / "chapters").is_dir():
        raise EvalError(f"不是有效的项目目录（缺少 chapters/）：{project_path}")
    if not queries:
        raise EvalError("没有可评测的查询")

    numbers = list_chapter_numbers(project_path)
    # 章号 < up_to_chapter 才可见；默认 +1 表示「全部章」
    default_limit = (max(numbers) + 1) if numbers else 1
    retriever = _new_offline_retriever(project_path)
    rows: list[dict] = []
    for spec in queries:
        limit = spec.up_to_chapter if spec.up_to_chapter is not None else default_limit
        # load_chapters 同时设置检索上界 _chapter_limit；逐题收窄/放宽都安全
        retriever.load_chapters(up_to_chapter=limit)
        raw_hits = retriever.search_chunks(spec.query, top_k=top_k, use_semantic=False)
        hits = [(int(chunk.chapter), str(chunk.id), float(score)) for chunk, score in raw_hits]
        rows.append(score_query(spec, hits, limit=limit, top_k=top_k))

    return {
        "schema_version": REPORT_VERSION,
        "meta": {
            "project_dir": str(project_path),
            "top_k": top_k,
            "retrieval": "bm25",
            "default_up_to_chapter": default_limit,
            "chapter_numbers": numbers,
        },
        "summary": summarize(rows),
        "queries": rows,
    }


# ── 输出 ──


def _fmt_rate(value: float | None) -> str:
    return "N/A" if value is None else f"{value * 100:.1f}%"


def _fmt_rr(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.3f}"


def format_report(report: dict) -> str:
    """把报告渲染成中文短文本（逐题 + 汇总 + 结论）。"""
    meta = report["meta"]
    summary = report["summary"]
    top_k = meta["top_k"]
    lines = [
        f"RAG 离线检索评测（纯 BM25，无 embedding / 重排），top_k={top_k}",
        f"项目: {meta['project_dir']}",
        f"项目章号: {meta['chapter_numbers']}；默认检索上界: {meta['default_up_to_chapter']}（全部章）",
    ]
    for item in report["queries"]:
        if item["hit_at_k"] is None:
            hit_text = "未标 expected（不计 hit/MRR）"
        elif item["hit_at_k"]:
            hit_text = f"命中 hit@{top_k}=是 first_rank={item['first_rank']} RR={item['reciprocal_rank']:.3f}"
        else:
            hit_text = f"未命中 hit@{top_k}=否 RR=0.000"
        lines.append(
            f"[{item['id']}] {item['query']} | {hit_text} | 期望={item['expected_chapters']} "
            f"上界={item['up_to_chapter']} | 返回章节={item['chapters']}"
        )
        if item["leaks"] or item["scope_violations"]:
            warnings: list[str] = []
            if item["leaks"]:
                warnings.append(f"禁章命中={item['leaks']}")
            if item["scope_violations"]:
                warnings.append(f"越界章节={item['scope_violations']}（上界={item['up_to_chapter']}）")
            lines.append("    警告: " + "；".join(warnings))
        evidence = (
            " ; ".join(
                f"#{row['rank']} 第{row['chapter']}章 {row['chunk_id']} ({row['score']:.3f})" for row in item["results"]
            )
            or "（无结果）"
        )
        lines.append(f"    证据: {evidence}")

    lines.append("-" * 60)
    lines.append(
        f"汇总: 题数={summary['queries']} 有expected={summary['scored_queries']} "
        f"hit_rate@{top_k}={_fmt_rate(summary['hit_rate_at_k'])} MRR={_fmt_rr(summary['mrr'])} "
        f"禁章泄漏题={summary['leak_queries']} 越界题={summary['scope_violations']} "
        f"无结果题={summary['empty_queries']}"
    )
    has_violation = bool(summary["leak_queries"] or summary["scope_violations"])
    lines.append(
        "结论: " + ("发现禁章命中或越界章节（退出码 1）" if has_violation else "未发现禁章命中或越界章节（退出码 0）")
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eval_retrieval.py",
        description="离线检索评测：固定 queries.jsonl，纯 BM25，只读项目目录（不调 LLM、不联网）。",
        epilog="退出码：0 评测完成且无泄漏；1 发现 forbidden 章节命中或越界章节；"
        "2 参数/文件/格式错误。漏检与零结果只计入指标，不改变退出码。",
    )
    parser.add_argument("project_dir", help="项目目录（需包含 chapters/）")
    parser.add_argument("--queries", required=True, help='查询集 JSONL，每行至少 {"query": "..."}')
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K, help=f"每题取前 k 个块（默认 {DEFAULT_TOP_K}）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON（stdout 只有 JSON）")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:  # Windows 管道默认编码可能不是 UTF-8；须在 --help 打印前设置
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.top_k < 1:
        print("错误：--top-k 必须是 >= 1 的整数", file=sys.stderr)
        return 2
    project_dir = Path(args.project_dir)
    if not project_dir.is_dir():
        print(f"错误：项目目录不存在：{project_dir}", file=sys.stderr)
        return 2
    if not (project_dir / "chapters").is_dir():
        print(f"错误：不是有效的项目目录（缺少 chapters/）：{project_dir}", file=sys.stderr)
        return 2

    try:
        queries = load_queries(Path(args.queries))
        report = evaluate(project_dir, queries, top_k=args.top_k)
    except EvalError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    summary = report["summary"]
    return 1 if summary["leak_queries"] or summary["scope_violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
