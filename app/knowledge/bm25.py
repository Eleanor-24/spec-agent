"""BM25 关键词检索（零第三方依赖）。

为什么中文用字符 bigram：
  中文没有空格，分词器（jieba 等）会引入一个依赖和一份词典；
  字符 bigram 对「里表温差」「富余系数」这类专业术语的召回已经足够好，
  而且对错别字、简写有一定容错。规范条文号这种强特征更是靠它精准命中。
"""
from __future__ import annotations

import math
import re
from typing import Iterable

K1 = 1.2
B = 0.75
CLEAN_RE = re.compile(r"[^\w\u4e00-\u9fff.\-]+")


def tokenize(text: str) -> list[str]:
    cleaned = CLEAN_RE.sub(" ", text.lower())
    tokens: list[str] = []
    for word in cleaned.split():
        if len(word) <= 1:
            continue
        # 纯英文/数字（含条文号 3.2.1）整体保留
        if re.fullmatch(r"[0-9a-z_.\-]+", word):
            tokens.append(word)
            continue
        for i in range(len(word) - 1):
            tokens.append(word[i : i + 2])
    return tokens


class BM25Index:
    """倒排索引 + BM25 打分。语料在万级 chunk 以内，纯内存足够。"""

    def __init__(self) -> None:
        self.postings: dict[str, dict[str, int]] = {}
        self.doc_len: dict[str, int] = {}
        self.avgdl: float = 0.0
        self.doc_count: int = 0

    def build(self, items: Iterable[tuple[str, str]]) -> "BM25Index":
        postings: dict[str, dict[str, int]] = {}
        doc_len: dict[str, int] = {}
        total = 0
        for chunk_id, text in items:
            tokens = tokenize(text)
            doc_len[chunk_id] = len(tokens)
            total += len(tokens)
            freq: dict[str, int] = {}
            for tok in tokens:
                freq[tok] = freq.get(tok, 0) + 1
            for tok, tf in freq.items():
                postings.setdefault(tok, {})[chunk_id] = tf
        self.postings = postings
        self.doc_len = doc_len
        self.doc_count = len(doc_len)
        self.avgdl = (total / self.doc_count) if self.doc_count else 0.0
        return self

    def search(self, query: str, top_k: int = 10) -> list[tuple[str, float]]:
        if not self.postings or self.doc_count == 0:
            return []
        scores: dict[str, float] = {}
        for tok in tokenize(query):
            plist = self.postings.get(tok)
            if not plist:
                continue
            idf = math.log(1 + (self.doc_count - len(plist) + 0.5) / (len(plist) + 0.5))
            for chunk_id, tf in plist.items():
                dl = self.doc_len.get(chunk_id, self.avgdl) or 1
                denom = tf + K1 * (1 - B + B * dl / (self.avgdl or 1))
                scores[chunk_id] = scores.get(chunk_id, 0.0) + idf * tf * (K1 + 1) / denom
        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        return ranked[:top_k]
