"""本地小说导入：解析与落盘分离，预览确认后才创建独立项目。"""
from __future__ import annotations

import codecs
import hashlib
import posixpath
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

from . import project_io
from .app_config import safe_project_dirname
from ..models.chapter import Chapter, ChapterStatus
from ..models.project import Project

MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_EPUB_BYTES = 256 * 1024 * 1024
_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*)?((?:第[零〇一二两三四五六七八九十百千万\d]+[章回节卷部篇]"
    r"(?:\s*.*)?)|(?:chapter\s+\d+\b.*)|(?:序章|楔子|序言|引子|尾声|后记|番外)(?:\s*.*)?)\s*$",
    re.I,
)


@dataclass
class ImportedChapter:
    title: str
    content: str
    source: str = ""


@dataclass
class ParsedNovel:
    title: str
    chapters: list[ImportedChapter]
    encoding: str = ""
    warnings: list[str] = field(default_factory=list)
    source_sha256: str = ""


def _segments(text: str, size: int) -> list[str]:
    """优先在段落边界拆分，超长单段按句末或字数拆分，不丢正文。"""
    result, current = [], []
    used = 0
    for line in text.splitlines(keepends=True):
        if len(line) > size:
            if current:
                result.append("".join(current).strip())
                current, used = [], 0
            # 单段超长时优先在句末拆；无标点的极长文本才按字数切。
            while len(line) > size:
                boundaries = list(re.finditer(r"[。！？!?；;]\s*", line[:size]))
                end = boundaries[-1].end() if boundaries else size
                result.append(line[:end].strip())
                line = line[end:]
        if used >= size and current:
            result.append("".join(current).strip())
            current, used = [], 0
        current.append(line)
        used += len(line)
    if current:
        result.append("".join(current).strip())
    return [part for part in result if part]


def split_chapters(text: str, fallback_size: int = 5000) -> tuple[list[ImportedChapter], bool]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\ufeff \n\t")
    lines = text.splitlines(keepends=True)
    headings = [(i, m.group(1).strip()) for i, line in enumerate(lines)
                if len(line.strip()) <= 100 and (m := _HEADING.fullmatch(line.rstrip("\n")))]
    if not headings:
        return ([ImportedChapter(f"第{i}段", part)
                 for i, part in enumerate(_segments(text, fallback_size), 1)], True)
    result = []
    preface = "".join(lines[:headings[0][0]]).strip()
    if preface:
        result.append(ImportedChapter("卷首内容", preface))
    for index, (start, title) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        result.append(ImportedChapter(title, "".join(lines[start:end]).strip()))
    return result, False


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.heading: list[str] = []
        self._in_heading = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style", "nav"}:
            self._skip += 1
        if self._skip:
            return
        if tag in {"p", "div", "br", "section", "li", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")
        if tag in {"h1", "h2", "h3", "h4"} and not self.heading:
            self._in_heading = True

    def handle_endtag(self, tag):
        if tag in {"head", "script", "style", "nav"}:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in {"h1", "h2", "h3", "h4"}:
            self._in_heading = False
        if tag in {"p", "div", "section", "li", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)
            if self._in_heading:
                self.heading.append(data)


def _archive_path(base: str, href: str) -> str:
    url = urlsplit(href)
    if url.scheme or url.netloc:
        raise ValueError("EPUB 包含外部阅读资源，无法离线导入")
    path = posixpath.normpath(posixpath.join(base, unquote(url.path)))
    if path.startswith(("/", "../")) or path == ".." or "\\" in path:
        raise ValueError("EPUB 内部资源路径无效")
    return path


_EPUB_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
_EPUB_XML_ENCODING = re.compile(
    br"<\?xml\b[^>]*?\bencoding\s*=\s*(?:\"([^\"]+)\"|'([^']+)')", re.I | re.S)
_EPUB_META_CHARSET = re.compile(
    br"<meta\b[^>]*?\bcharset\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s\"'<>/;]+))", re.I | re.S)


def _epub_declared_encodings(raw: bytes) -> list[str]:
    """从文档开头的 XML 声明或 HTML meta 中提取声明的编码名。"""
    head = raw[:4096]
    names: list[str] = []
    for pattern in (_EPUB_XML_ENCODING, _EPUB_META_CHARSET):
        for match in pattern.finditer(head):
            value = next((group for group in match.groups() if group is not None), b"")
            try:
                name = value.decode("ascii").strip()
            except UnicodeDecodeError:
                continue
            if name and name not in names:
                names.append(name)
    return names


def _decode_epub_document(raw: bytes) -> str:
    """按 BOM、文档声明、UTF-8/GB18030 的顺序解码；非法编码名按回退处理。"""
    bom_codec = next((codec for bom, codec in _EPUB_BOMS if raw.startswith(bom)), None)
    candidates = [bom_codec] if bom_codec else []
    candidates += _epub_declared_encodings(raw)
    candidates += ["utf-8-sig", "gb18030"]
    tried: set[str] = set()
    for codec in candidates:
        key = codec.strip().lower()
        if not key or key in tried:
            continue
        tried.add(key)
        try:
            return raw.decode(codec)
        except (LookupError, UnicodeError, ValueError, TypeError):
            continue
    raise ValueError("EPUB 正文编码无法识别或内容无法解码，请将 EPUB 转为 UTF-8 编码后重新导入")


def _parse_epub(path: Path, fallback_size: int) -> ParsedNovel:
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 20000 or sum(e.file_size for e in entries) > MAX_EPUB_BYTES:
            raise ValueError("EPUB 解压后过大，请拆分后导入")
        if "META-INF/encryption.xml" in archive.namelist():
            encryption = ET.fromstring(archive.read("META-INF/encryption.xml"))
            # 字体混淆不影响正文；正文加密明确报错，避免生成空项目。
            for ref in encryption.findall(".//{*}CipherReference"):
                if not ref.get("URI", "").lower().endswith((".ttf", ".otf", ".woff", ".woff2")):
                    raise ValueError("EPUB 正文已加密，无法导入，请提供未加密版本")
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        root = container.find(".//{*}rootfile")
        if root is None:
            raise ValueError("EPUB 缺少阅读包")
        opf_path = _archive_path("", root.get("full-path", ""))
        package = ET.fromstring(archive.read(opf_path))
        title = package.find(".//{*}metadata/{*}title")
        novel = ParsedNovel((title.text or "").strip() if title is not None else path.stem, [])
        manifest = {item.get("id"): item for item in package.findall(".//{*}manifest/{*}item")}
        for ref in package.findall(".//{*}spine/{*}itemref"):
            item = manifest.get(ref.get("idref"))
            if item is None:
                raise ValueError("EPUB 阅读顺序引用了不存在的资源")
            if "nav" in item.get("properties", "").split():
                continue
            if item.get("media-type") not in {"application/xhtml+xml", "text/html"}:
                novel.warnings.append("有非文本阅读资源未转换（图片等），请对照原书核验。")
                continue
            resource = _archive_path(posixpath.dirname(opf_path), item.get("href", ""))
            raw = archive.read(resource)
            # XHTML 的 BOM、XML/meta 编码声明都适用；不以替换字符静默吞掉正文。
            text = _decode_epub_document(raw)
            parser = _HTMLText()
            parser.feed(text)
            text = re.sub(r"\n[ \t]*\n+", "\n\n", "".join(parser.parts)).strip()
            if not text:
                continue
            chapters, fallback = split_chapters(text, fallback_size)
            if fallback and len(chapters) == 1:
                chapters[0].title = "".join(parser.heading).strip() or f"阅读节 {len(novel.chapters) + 1}"
            for chapter in chapters:
                chapter.source = resource
            novel.chapters.extend(chapters)
        novel.warnings = list(dict.fromkeys(novel.warnings))
        novel.warnings.append("EPUB 已按阅读顺序转为纯文本；插图和排版未导入，请核对目录与正文。")
        return novel


def parse_novel(path: Path, encoding: str = "auto", fallback_size: int = 5000) -> ParsedNovel:
    path = Path(path)
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError("文件超过 64 MB，请拆分后导入")
    if fallback_size < 500:
        raise ValueError("分段字数至少为 500")
    raw = path.read_bytes()
    if path.suffix.lower() == ".epub":
        novel = _parse_epub(path, fallback_size)
    elif path.suffix.lower() == ".txt":
        codecs = ([encoding] if encoding != "auto" else
                  ["utf-16"] if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else
                  ["utf-8-sig", "gb18030"])
        for codec in codecs:
            try:
                text = raw.decode(codec)
                break
            except UnicodeError:
                continue
        else:
            raise ValueError("无法识别文本编码，请手动选择编码后重新解析")
        if "\x00" in text:
            raise ValueError("文本包含空字符，请检查文件格式或手动选择 UTF-16 编码")
        chapters, fallback = split_chapters(text, fallback_size)
        novel = ParsedNovel(path.stem, chapters, codec)
        if fallback:
            novel.warnings.append("未识别到章节标题，已按段落分段；这些分段不代表原书章节。")
        if encoding == "auto" and codec == "gb18030":
            novel.warnings.append("已按 GB18030 解码；若预览有乱码，请手动切换编码。")
    else:
        raise ValueError("仅支持 TXT 和 EPUB 文件")
    if not novel.chapters:
        raise ValueError("未找到可导入的小说正文")
    novel.title = novel.title or path.stem
    novel.source_sha256 = hashlib.sha256(raw).hexdigest()
    return novel


def create_imported_project(novel: ParsedNovel, source: Path, projects_dir: Path,
                            title: str) -> Path:
    """先在临时目录写齐，再发布；重名永不覆盖，失败不留下半成品。"""
    title = title.strip()
    if not title or not novel.chapters:
        raise ValueError("书名和正文不能为空")
    source = Path(source)
    if hashlib.sha256(source.read_bytes()).hexdigest() != novel.source_sha256:
        raise ValueError("源文件在预览后发生变化，请重新解析")
    projects_dir = Path(projects_dir).resolve()
    projects_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".novel-import-", dir=projects_dir) as temporary:
        staging = Path(temporary) / "project"
        project = Project(title=title, target_chapters=len(novel.chapters))
        project.set_project_dir(staging)
        project_io.init_project_dir(staging)
        records = []
        for number, imported in enumerate(novel.chapters, 1):
            safe_title = safe_project_dirname(imported.title)
            content_path = project_io.chapter_path(staging, number, safe_title)
            project_io.write_md(content_path, imported.content)
            project.chapters.append(Chapter(number=number, title=safe_title,
                                            status=ChapterStatus.DRAFTED,
                                            _content_path=str(content_path)))
            records.append({"number": number, "original_title": imported.title,
                            "source": imported.source})
        project.target_words = project.total_words()
        project.save()
        original = staging / "source" / ("original" + source.suffix.lower())
        original.parent.mkdir()
        shutil.copyfile(source, original)
        if hashlib.sha256(original.read_bytes()).hexdigest() != novel.source_sha256:
            raise ValueError("源文件在导入期间发生变化，请重新解析")
        project_io.write_json(staging / "source" / "import.json", {
            "filename": source.name, "sha256": novel.source_sha256,
            "encoding": novel.encoding, "warnings": novel.warnings, "chapters": records,
        })
        project_io.generate_toc(staging)
        base = safe_project_dirname(title)
        suffix = 1
        while True:
            target = projects_dir / (base if suffix == 1 else f"{base}_{suffix}")
            if target.exists():
                suffix += 1
                continue
            staging.rename(target)
            return target
