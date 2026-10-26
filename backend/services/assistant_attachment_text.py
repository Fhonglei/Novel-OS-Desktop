"""本地解析会话附件；仅提供资料，不写设定或执行文件中的指令。"""
from pathlib import Path
import zipfile
from xml.etree import ElementTree


def read_attachment_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md", ".json", ".csv"}:
        raw = path.read_bytes()
        encodings = ["utf-16"] if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ["utf-8-sig", "gb18030"]
        for encoding in encodings:
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("无法识别文本编码，请另存为 UTF-8 后重新上传。")
    elif suffix == ".docx":
        with zipfile.ZipFile(path) as archive:
            member = archive.getinfo("word/document.xml")
            if member.file_size > 32 * 1024 * 1024:
                raise ValueError("Word 正文过大，请拆分文件后上传。")
            root = ElementTree.fromstring(archive.read(member))
            ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            text = "\n".join("".join(p.itertext()) for p in root.iter(ns + "p"))
    elif suffix == ".pdf":
        from pdfminer.high_level import extract_text
        from pdfminer.pdfpage import PDFPage
        with path.open("rb") as stream:
            if sum(1 for _ in PDFPage.get_pages(stream, maxpages=501)) > 500:
                raise ValueError("PDF 超过 500 页，请拆分后上传。")
        text = extract_text(str(path), maxpages=500)
    else:
        raise ValueError("此文件不能直接分析，请上传 TXT、Markdown、PDF、DOCX、JSON 或 CSV；压缩包请先解压。")
    if not text.strip():
        raise ValueError("文件没有可读取的正文；扫描版 PDF 请先识别为文字后上传。")
    if len(text) > 2_000_000:
        raise ValueError("正文超过 200 万字符，请拆分文件后上传。")
    return text
