"""文档解析：把 md / docx 变成带结构信息的 Block 列表。

为什么单独一层：切分器应该只关心"这一块是什么类型、属于哪个章节"，
不该关心文件格式。文档一多，格式解析和切分策略各自演化才不会互相纠缠。

Block 的四个字段，就是后面切分与引用的全部依据：
  text         正文（表格已线性化）
  section_path 章节路径，如 "第3章 温控措施 › 3.2 浇筑温度"
  item_no      条文号，如 "3.2.1"（没有就是空串）
  kind         条文 / 段落 / 表格 / 标题
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

CLAUSE_RE = re.compile(r"^(\d+(?:\.\d+){1,3})[ \u3000]*(.*)$")
HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
TABLE_SEP_RE = re.compile(r"^\|[\s:|-]+\|$")
# 「表 8.1.2」「表4.1.1」这类表号：表格本身没有条文号，
# 但表号就是它的身份，抽出来挂在 chunk 上，引用才能溯源到"表 X.X.X"
TABLE_NO_RE = re.compile(r"表\s*([0-9]+(?:[.\-][0-9]+)*)")


@dataclass
class Block:
    text: str
    section_path: str = ""
    item_no: str = ""
    kind: str = "段落"


@dataclass
class Document:
    doc_code: str
    doc_name: str
    doc_type: str
    scope: str = "通用"          # 适用范围：通用 / 一般地区 / 严寒地区 ……
    blocks: list[Block] = field(default_factory=list)


def _split_front_matter(raw: str) -> tuple[dict, str]:
    """解析 `--- key: value ---` 形式的头部元信息。"""
    meta: dict[str, str] = {}
    if not raw.lstrip().startswith("---"):
        return meta, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return meta, raw
    for line in parts[1].strip().splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, parts[2]


def _heading_stack(stack: list[str], level: int, title: str) -> str:
    """维护章节层级，返回 "A › B" 形式的路径。"""
    stack[level - 1:] = [title]
    return " › ".join([s for s in stack if s])


def _linearize_table(rows: list[str]) -> str:
    """把 markdown 表格转成「列名：值」的行文本。

    表格保留成结构化的键值对，模型才读得懂；
    直接塞 `| a | b |` 管线符对 LLM 和 embedding 都是噪声。
    """
    parsed: list[list[str]] = []
    for row in rows:
        if TABLE_SEP_RE.match(row):
            continue
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        if cells:
            parsed.append(cells)
    if not parsed:
        return ""
    header, body = parsed[0], parsed[1:]
    lines = []
    for row in body:
        pairs = [
            f"{header[i]}：{row[i]}"
            for i in range(min(len(header), len(row)))
            if row[i] and row[i] != "-"
        ]
        if pairs:
            lines.append("；".join(pairs))
    return "\n".join(lines)


def parse_markdown(path: Path) -> Document:
    raw = path.read_text(encoding="utf-8")
    meta, body = _split_front_matter(raw)
    doc = Document(
        doc_code=meta.get("doc_code") or path.stem.split("_")[0],
        doc_name=meta.get("doc_name") or path.stem.split("_", 1)[-1],
        doc_type=meta.get("doc_type") or "技术文档",
        scope=meta.get("scope") or "通用",
    )

    stack: list[str] = ["", "", "", ""]
    section = ""
    buf: list[str] = []
    table: list[str] = []
    pending_table_no = ""      # 表前一句话里出现的表号，挂到紧随其后的表格上

    def flush_para() -> None:
        nonlocal buf, pending_table_no
        text = "\n".join(buf).strip()
        buf = []
        if not text:
            return
        m = TABLE_NO_RE.search(text)
        if m:
            pending_table_no = m.group(1)
        m = CLAUSE_RE.match(text)
        if m:
            doc.blocks.append(
                Block(text=m.group(2).strip(), section_path=section,
                      item_no=m.group(1), kind="条文")
            )
        else:
            doc.blocks.append(Block(text=text, section_path=section, kind="段落"))

    def flush_table() -> None:
        nonlocal table, pending_table_no
        if table:
            linear = _linearize_table(table)
            if linear:
                doc.blocks.append(
                    Block(text=linear, section_path=section,
                          item_no=f"表{pending_table_no}" if pending_table_no else "",
                          kind="表格")
                )
            table = []
        pending_table_no = ""

    for line in body.splitlines():
        stripped = line.strip()

        if stripped.startswith("|"):
            flush_para()
            table.append(stripped)
            continue
        if table:
            flush_table()

        heading = HEADING_RE.match(stripped)
        if heading:
            flush_para()
            level = len(heading.group(1))
            section = _heading_stack(stack, level, heading.group(2).strip())
            doc.blocks.append(Block(text=heading.group(2).strip(),
                                    section_path=section, kind="标题"))
            continue

        if not stripped:
            flush_para()
            continue

        buf.append(stripped)

    flush_para()
    flush_table()
    return doc


def parse_docx(path: Path) -> Document:
    """docx 通道：段落与表格按文档真实顺序取出（python-docx 两个列表会丢交错顺序）。"""
    from docx import Document as DocxReader
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(
        doc_code=path.stem.split("_")[0],
        doc_name=path.stem,
        doc_type="技术文档",
    )
    reader = DocxReader(path)
    section = ""
    for child in reader.element.body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, reader)
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name or "").lower()
            if "heading" in style:
                section = text
                doc.blocks.append(Block(text=text, section_path=section, kind="标题"))
                continue
            m = CLAUSE_RE.match(text)
            if m:
                doc.blocks.append(Block(text=m.group(2).strip(), section_path=section,
                                        item_no=m.group(1), kind="条文"))
            else:
                doc.blocks.append(Block(text=text, section_path=section, kind="段落"))
        elif child.tag == qn("w:tbl"):
            table = Table(child, reader)
            rows = []
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                rows.append("| " + " | ".join(cells) + " |")
            linear = _linearize_table(rows)
            if linear:
                doc.blocks.append(Block(text=linear, section_path=section, kind="表格"))
    return doc


def load_document(path: Path) -> Document:
    suffix = path.suffix.lower()
    if suffix == ".md":
        return parse_markdown(path)
    if suffix == ".docx":
        return parse_docx(path)
    raise ValueError(f"不支持的语料格式: {path.suffix}")


def load_corpus(corpus_dir: Path) -> list[Document]:
    docs = []
    for path in sorted(corpus_dir.iterdir()):
        if path.suffix.lower() not in (".md", ".docx"):
            continue
        if path.name.startswith("~$"):   # Word 临时文件
            continue
        docs.append(load_document(path))
    return docs
