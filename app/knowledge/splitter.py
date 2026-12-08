"""条文级切分。

为什么不用固定 512 token 滑窗：
  规范文档的检索单位是「条」，不是「字」。滑窗会把 3.2.1 条切成两半，
  一半没有条文号、一半没有前提条件，检索命中后模型无法引用，答非所问。
  所以切分的锚点是条文号，不是长度。

四条规则（按顺序执行）：
  1. 条文独占一块，元数据挂条文号 —— 引用能精确到"《规范》3.2 节 › 3.2.1 条"；
  2. 短条合并：同一章节内连续短条（< 80 字）合成一块，避免碎片化；
  3. 长条再切：> 600 字按句切分，续块保留原条文号并标注"（续）"；
  4. 表格整表一块（> 900 字按行切），表格线性化已在 parser 完成。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.knowledge.parser import Document

MIN_CLAUSE_CHARS = 80      # 短于此值尝试与同章节下一条合并
MAX_CHUNK_CHARS = 600      # 单块上限
MAX_TABLE_CHARS = 900      # 表格上限
SENTENCE_RE = re.compile(r"(?<=[。；！？])")


@dataclass
class Chunk:
    chunk_id: str
    doc_code: str
    doc_name: str
    doc_type: str
    section_path: str
    item_no: str
    kind: str
    text: str
    scope: str = "通用"
    embed_text: str = ""
    embed: list[float] | None = None   # 灌库时填充，入库后不再需要


def split_text(text: str, max_chars: int) -> list[str]:
    """按句切分，保证每块不超过 max_chars。"""
    if len(text) <= max_chars:
        return [text]
    pieces: list[str] = []
    buf = ""
    for sentence in SENTENCE_RE.split(text):
        if not sentence:
            continue
        if buf and len(buf) + len(sentence) > max_chars:
            pieces.append(buf)
            buf = sentence
        else:
            buf += sentence
    if buf:
        pieces.append(buf)
    return pieces


def _build_embed_text(doc: Document, section: str, item_no: str, text: str) -> str:
    """向量化用的文本：把「文档名 + 章节 + 条文号」拼进去。

    这是最便宜的一次召回提升——同一个 chunk，带上下文和不带上下文，
    向量表达的含义完全不同（"不应大于 20℃" 单独看毫无意义）。
    """
    prefix = f"《{doc.doc_name}》"
    if section:
        prefix += section
    if item_no:
        prefix += f" {item_no}条"
    return f"{prefix}\n{text}"


def split_document(doc: Document) -> list[Chunk]:
    chunks: list[Chunk] = []
    seq = 0

    def add(section: str, item_no: str, kind: str, text: str) -> None:
        nonlocal seq
        seq += 1
        chunks.append(
            Chunk(
                chunk_id=f"{doc.doc_code}#{seq:04d}",
                doc_code=doc.doc_code,
                doc_name=doc.doc_name,
                doc_type=doc.doc_type,
                section_path=section,
                item_no=item_no,
                kind=kind,
                text=text,
                scope=doc.scope,
                embed_text=_build_embed_text(doc, section, item_no, text),
            )
        )

    i = 0
    blocks = doc.blocks
    while i < len(blocks):
        block = blocks[i]

        if block.kind == "标题":
            i += 1
            continue

        if block.kind == "表格":
            for piece in split_text(block.text, MAX_TABLE_CHARS):
                add(block.section_path, block.item_no, "表格", piece)
            i += 1
            continue

        text = block.text
        item_no = block.item_no

        # 规则 2：短条向后合并（只合并同章节、同类型的相邻块，且不跨标题）
        if (
            block.kind in ("条文", "段落")
            and len(text) < MIN_CLAUSE_CHARS
            and i + 1 < len(blocks)
            and blocks[i + 1].kind in ("条文", "段落")
            and blocks[i + 1].section_path == block.section_path
        ):
            nxt = blocks[i + 1]
            # 合并块用区间表示条文号：引用时能看出"这一段覆盖 5.1.3～5.1.4"，
            # 比只留首条更诚实（否则 5.1.4 的内容标成了 5.1.3）
            if item_no and nxt.item_no and nxt.item_no != item_no:
                merged_no = f"{item_no}～{nxt.item_no}"
            else:
                merged_no = item_no or nxt.item_no
            merged_text = f"{text}\n{nxt.text}"
            # 合并后如果仍超长，交给规则 3 处理
            if len(merged_text) <= MAX_CHUNK_CHARS:
                i += 2
                for piece in split_text(merged_text, MAX_CHUNK_CHARS):
                    add(block.section_path, merged_no, block.kind, piece)
                continue

        # 规则 3：长条再切，续块标注（续）
        pieces = split_text(text, MAX_CHUNK_CHARS)
        for idx, piece in enumerate(pieces):
            suffix = "" if idx == 0 else "（续）"
            add(block.section_path, item_no, block.kind, piece + suffix)
        i += 1

    return chunks


def split_corpus(docs: list[Document]) -> list[Chunk]:
    out: list[Chunk] = []
    for doc in docs:
        out.extend(split_document(doc))
    return out
