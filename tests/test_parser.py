"""解析器测试：纯本地、零网络。"""
from __future__ import annotations

from pathlib import Path

from app.knowledge.parser import load_document, parse_markdown

SAMPLE = """---
doc_code: TEST-001
doc_name: 测试规范
doc_type: 施工规范
---

# 测试规范

## 第3章 温控措施

### 3.1 浇筑温度

3.1.1 混凝土浇筑温度不宜超过 28℃。

3.1.2 高温季节浇筑应采取预冷骨料措施。

| 项目 | 限值 | 单位 |
|---|---|---|
| 里表温差 | 20 | ℃ |
| 降温速率 | 1.5 | ℃/d |
"""


def _write(tmp_path: Path) -> Path:
    p = tmp_path / "01_测试规范.md"
    p.write_text(SAMPLE, encoding="utf-8")
    return p


def test_front_matter_is_parsed(tmp_path: Path) -> None:
    doc = parse_markdown(_write(tmp_path))
    assert doc.doc_code == "TEST-001"
    assert doc.doc_name == "测试规范"
    assert doc.doc_type == "施工规范"


def test_heading_builds_section_path(tmp_path: Path) -> None:
    doc = parse_markdown(_write(tmp_path))
    clause = next(b for b in doc.blocks if b.item_no == "3.1.1")
    assert "第3章 温控措施" in clause.section_path
    assert "3.1 浇筑温度" in clause.section_path


def test_clause_number_and_text_split(tmp_path: Path) -> None:
    doc = parse_markdown(_write(tmp_path))
    clause = next(b for b in doc.blocks if b.item_no == "3.1.2")
    assert clause.kind == "条文"
    # 条文号必须从正文里剥掉，否则会污染检索文本
    assert clause.text.startswith("高温季节")
    assert "3.1.2" not in clause.text


def test_table_is_linearized(tmp_path: Path) -> None:
    doc = parse_markdown(_write(tmp_path))
    table = next(b for b in doc.blocks if b.kind == "表格")
    assert "里表温差" in table.text
    assert "限值：20" in table.text
    assert "|" not in table.text      # 管线符不能留到检索文本里


def test_load_document_dispatch(tmp_path: Path) -> None:
    doc = load_document(_write(tmp_path))
    assert doc.blocks


CAPTIONED = """---
doc_code: T-2
doc_name: 表号测试
---

## 1 目的

温控标准应符合表 1.1.1 的规定。

| 项目 | 限值 |
|---|---|
| 里表温差 | 20 |
"""


def test_table_number_is_captured_from_previous_line(tmp_path: Path) -> None:
    """表格本身没有条文号，但表号就是它的身份——不抽取就无法引用到「表 X.X.X」。"""
    p = tmp_path / "02_表号测试.md"
    p.write_text(CAPTIONED, encoding="utf-8")
    doc = parse_markdown(p)
    table = next(b for b in doc.blocks if b.kind == "表格")
    assert table.item_no == "表1.1.1"
