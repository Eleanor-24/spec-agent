"""切分器测试：条文级切分是检索质量的地基，必须逐条锁住。"""
from __future__ import annotations

from app.knowledge.parser import Block, Document
from app.knowledge.splitter import split_document


def _doc(blocks: list[Block]) -> Document:
    return Document(doc_code="T-1", doc_name="测试规范", doc_type="施工规范", blocks=blocks)


def test_one_clause_one_chunk() -> None:
    doc = _doc([
        Block(text="混凝土浇筑温度不宜超过 28℃。", section_path="3.1", item_no="3.1.1", kind="条文"),
        Block(text="高温季节应缩短运输时间并加遮盖。" * 2, section_path="3.2", item_no="3.2.1", kind="条文"),
    ])
    chunks = split_document(doc)
    assert len(chunks) == 2
    assert chunks[0].item_no == "3.1.1"
    assert chunks[1].item_no == "3.2.1"


def test_short_clauses_in_same_section_are_merged() -> None:
    text = "本条内容较短，用于验证合并。" * 2
    doc = _doc([
        Block(text=text, section_path="4.1", item_no="4.1.1", kind="条文"),
        Block(text=text, section_path="4.1", item_no="4.1.2", kind="条文"),
    ])
    chunks = split_document(doc)
    assert len(chunks) == 1
    assert "4.1.1" in chunks[0].item_no      # 合并块保留首条条文号


def test_short_clauses_in_different_sections_are_not_merged() -> None:
    text = "内容较短。" * 3
    doc = _doc([
        Block(text=text, section_path="5.1", item_no="5.1.1", kind="条文"),
        Block(text=text, section_path="5.2", item_no="5.2.1", kind="条文"),
    ])
    assert len(split_document(doc)) == 2


def test_long_clause_is_split_by_sentence() -> None:
    long_text = "混凝土浇筑应连续进行。".replace("。", "。") * 80   # 约 880 字
    doc = _doc([Block(text=long_text, section_path="6.1", item_no="6.1.1", kind="条文")])
    chunks = split_document(doc)
    assert len(chunks) > 1
    assert chunks[1].text.endswith("（续）")
    assert all(len(c.text) <= 620 for c in chunks)


def test_table_becomes_its_own_chunk() -> None:
    doc = _doc([
        Block(text="里表温差：20；单位：℃", section_path="7.1", kind="表格"),
        Block(text="本条说明表格的适用条件与检测频次要求。", section_path="7.1", item_no="7.1.1", kind="条文"),
    ])
    chunks = split_document(doc)
    assert any(c.kind == "表格" for c in chunks)
    assert any(c.kind == "条文" for c in chunks)


def test_embed_text_carries_document_and_clause_context() -> None:
    """向量化文本必须带上下文，否则"不应大于 20℃"这种孤立句子没有语义。"""
    doc = _doc([Block(text="里表温差不应大于 20℃。", section_path="3.2 温控",
                      item_no="3.2.1", kind="条文")])
    chunk = split_document(doc)[0]
    assert "测试规范" in chunk.embed_text
    assert "3.2.1" in chunk.embed_text
    assert "里表温差" in chunk.embed_text


def test_chunk_ids_are_unique_and_ordered() -> None:
    doc = _doc([
        Block(text=f"第 {i} 条内容，需要足够长以独立成块。" * 3,
              section_path="8.1", item_no=f"8.1.{i}", kind="条文")
        for i in range(1, 6)
    ])
    chunks = split_document(doc)
    ids = [c.chunk_id for c in chunks]
    assert len(ids) == len(set(ids))
    assert ids[0].endswith("0001")
