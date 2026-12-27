"""外部小说导入：正文完整、EPUB 顺序、持久化和失败隔离。"""
from pathlib import Path
import zipfile

import pytest

from src.novel_writer.core import novel_importer as ni
from src.novel_writer.models.project import Project


@pytest.mark.parametrize("encoding", ["utf-8-sig", "gb18030", "utf-16"])
def test_txt_encoding_and_chapter_order(tmp_path, encoding):
    source = tmp_path / "测试小说.txt"
    source.write_text("书前说明\r\n第一章 相遇\r\n“你好。”\r\n第2章：重逢\r\n他回来了。", encoding=encoding)
    novel = ni.parse_novel(source)
    assert [c.title for c in novel.chapters] == ["卷首内容", "第一章 相遇", "第2章：重逢"]
    assert "“你好。”" in novel.chapters[1].content
    assert novel.chapters[2].content.endswith("他回来了。")


def test_fallback_keeps_all_text(tmp_path):
    source = tmp_path / "无标题.txt"
    text = "\n\n".join(f"第{i}个自然段，" + "正文。" * 100 for i in range(20))
    source.write_text(text, encoding="utf-8")
    novel = ni.parse_novel(source, fallback_size=500)
    assert len(novel.chapters) > 1
    assert "".join(c.content for c in novel.chapters).replace("\n", "") == text.replace("\n", "")
    assert "未识别" in novel.warnings[0]


def epub(path, *, href="two.xhtml", encrypted=False):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="Book/content.opf"/></rootfiles></container>')
        archive.writestr("Book/content.opf", f'''<package><metadata><title>电子书书名</title></metadata>
        <manifest><item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>
        <item id="two" href="{href}" media-type="application/xhtml+xml"/>
        <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/></manifest>
        <spine><itemref idref="nav"/><itemref idref="two"/><itemref idref="one"/></spine></package>''')
        archive.writestr("Book/one.xhtml", '<html><head><title>网页标题</title><style>隐藏样式</style></head><body><h1>第二章 后来</h1><p>后来的正文。</p></body></html>')
        archive.writestr("Book/two.xhtml", '<html><body><h1>第一章 初见</h1><p>开头<br/>下一行 &amp; 结尾。</p><script>隐藏脚本</script></body></html>')
        if encrypted:
            archive.writestr("META-INF/encryption.xml", '<encryption><CipherReference URI="Book/one.xhtml"/></encryption>')


def epub_with_single_document(path, document: bytes):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="Book/content.opf"/></rootfiles></container>')
        archive.writestr("Book/content.opf", '''<package><metadata><title>旧编码电子书</title></metadata>
        <manifest><item id="one" href="one.xhtml" media-type="application/xhtml+xml"/></manifest>
        <spine><itemref idref="one"/></spine></package>''')
        archive.writestr("Book/one.xhtml", document)


def test_epub_reads_spine_not_zip_order(tmp_path):
    source = tmp_path / "小说.epub"
    epub(source)
    novel = ni.parse_novel(source)
    assert novel.title == "电子书书名"
    assert [c.title for c in novel.chapters] == ["第一章 初见", "第二章 后来"]
    assert "开头\n下一行 & 结尾。" in novel.chapters[0].content
    assert "隐藏" not in "".join(c.content for c in novel.chapters)


@pytest.mark.parametrize("href,encrypted", [("../../outside.xhtml", False), ("two.xhtml", True)])
def test_rejects_invalid_epub(tmp_path, href, encrypted):
    source = tmp_path / "小说.epub"
    epub(source, href=href, encrypted=encrypted)
    with pytest.raises(ValueError):
        ni.parse_novel(source)


def test_epub_gbk_with_meta_charset(tmp_path):
    source = tmp_path / "旧编码.epub"
    document = ('<html><head><meta charset="gbk"><title>旧编码</title></head>'
                '<body><h1>第一章 旧时光</h1><p>“春风又绿江南岸。”</p></body></html>')
    epub_with_single_document(source, document.encode("gbk"))
    novel = ni.parse_novel(source)
    assert [c.title for c in novel.chapters] == ["第一章 旧时光"]
    assert "“春风又绿江南岸。”" in novel.chapters[0].content
    assert "\ufffd" not in novel.chapters[0].content


@pytest.mark.parametrize("document", [
    "<?xml version='1.0' encoding = 'gbk'?><html><head><title>旧</title></head>"
    "<body><h1>第一章 旧时光</h1><p>声明的编码。</p></body></html>",
    "<html><head><META CHARSET='GBK'></head>"
    "<body><h1>第一章 旧时光</h1><p>声明的编码。</p></body></html>",
    '<html><head><meta charset=gbk></head>'
    "<body><h1>第一章 旧时光</h1><p>声明的编码。</p></body></html>",
    '<html><head><meta http-equiv="Content-Type" content="text/html; charset=\'gbk\'"></head>'
    "<body><h1>第一章 旧时光</h1><p>声明的编码。</p></body></html>",
])
def test_epub_accepts_declared_encoding_variants(tmp_path, document):
    source = tmp_path / "编码声明.epub"
    epub_with_single_document(source, document.encode("gbk"))
    novel = ni.parse_novel(source)
    assert [c.title for c in novel.chapters] == ["第一章 旧时光"]
    assert "声明的编码。" in novel.chapters[0].content


def test_epub_bom_takes_priority_over_declaration(tmp_path):
    source = tmp_path / "BOM.epub"
    document = ('<html><head><meta charset="gbk"></head>'
                '<body><h1>第一章 旧时光</h1><p>编码以 BOM 为准。</p></body></html>')
    epub_with_single_document(source, document.encode("utf-8-sig"))
    novel = ni.parse_novel(source)
    assert "编码以 BOM 为准。" in novel.chapters[0].content


def test_epub_unknown_declared_encoding_falls_back(tmp_path):
    source = tmp_path / "未知编码.epub"
    document = ('<html><head><meta charset="x-not-a-real-codec"></head>'
                '<body><h1>第一章 旧时光</h1><p>未知编码名按回退处理。</p></body></html>')
    epub_with_single_document(source, document.encode("utf-8"))
    novel = ni.parse_novel(source)
    assert "未知编码名按回退处理。" in novel.chapters[0].content


def test_epub_undecodable_document_raises_value_error(tmp_path):
    source = tmp_path / "损坏.epub"
    document = b'<html><head><meta charset="utf-8"></head><body>' + b"\xff\xff" + b"</body></html>"
    epub_with_single_document(source, document)
    with pytest.raises(ValueError) as error:
        ni.parse_novel(source)
    message = str(error.value)
    assert "EPUB" in message and "编码" in message


def test_project_roundtrip_and_duplicate_title(tmp_path):
    source = tmp_path / "小说.txt"
    source.write_text("第一章 初见\n“你好！”他推开门。\n第二章 再见\n她回头。", encoding="utf-8")
    novel = ni.parse_novel(source)
    projects = tmp_path / "projects"
    first = ni.create_imported_project(novel, source, projects, "我的小说")
    second = ni.create_imported_project(novel, source, projects, "我的小说")
    assert first != second
    assert (first / "source/original.txt").read_bytes() == source.read_bytes()
    project = Project.load(first)
    assert [c.content for c in project.chapters] == [c.content for c in novel.chapters]
    assert all(c.status.value == "drafted" for c in project.chapters)
    assert project.target_words == project.total_words()
    assert project.target_chapters == 2
    assert (first / "planning/目录.md").exists()
    # 外部项目没有 AI 中间物，仍可走短剧的原文回退。
    from src.novel_writer.core.drama_context import episode_material
    material, kind = episode_material(first, {"number": 1, "text": project.chapters[0].content})
    assert "推开门" in material
    assert kind == "raw"


def test_sanitizes_paths_but_preserves_original_title(tmp_path):
    source = tmp_path / "小说.txt"
    source.write_text('第1章 ../../坏标题:*?\n正文。', encoding="utf-8")
    novel = ni.parse_novel(source)
    target = ni.create_imported_project(novel, source, tmp_path / "projects", "../../CON")
    assert target.parent == (tmp_path / "projects").resolve()
    project = Project.load(target)
    assert Path(project.chapters[0]._content_path).parent == target / "chapters"
    import json
    manifest = json.loads((target / "source/import.json").read_text(encoding="utf-8"))
    assert manifest["chapters"][0]["original_title"] == novel.chapters[0].title


def test_failed_import_leaves_no_partial_project(tmp_path, monkeypatch):
    source = tmp_path / "小说.txt"
    source.write_text("第一章 开始\n正文。", encoding="utf-8")
    novel = ni.parse_novel(source)
    projects = tmp_path / "projects"
    monkeypatch.setattr(ni.shutil, "copyfile", lambda *a: (_ for _ in ()).throw(OSError("磁盘已满")))
    with pytest.raises(OSError, match="磁盘已满"):
        ni.create_imported_project(novel, source, projects, "小说")
    assert list(projects.iterdir()) == []


def test_source_changed_after_preview(tmp_path):
    source = tmp_path / "小说.txt"
    source.write_text("旧正文", encoding="utf-8")
    novel = ni.parse_novel(source)
    source.write_text("新正文", encoding="utf-8")
    with pytest.raises(ValueError, match="发生变化"):
        ni.create_imported_project(novel, source, tmp_path / "projects", "小说")


def test_single_long_paragraph_is_split_without_loss(tmp_path):
    source = tmp_path / "长段.txt"
    text = "这一段没有换行，但是有句号。" * 300
    source.write_text(text, encoding="utf-8")
    novel = ni.parse_novel(source, fallback_size=500)
    assert len(novel.chapters) > 1
    assert all(len(c.content) <= 500 for c in novel.chapters)
    assert "".join(c.content for c in novel.chapters) == text


@pytest.mark.parametrize("data", [b"", b" \n\t", b"abc\x00def"])
def test_rejects_empty_or_binary(tmp_path, data):
    source = tmp_path / "空.txt"
    source.write_bytes(data)
    with pytest.raises(ValueError):
        ni.parse_novel(source)
