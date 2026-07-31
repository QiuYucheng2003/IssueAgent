import json
import os
from typing import List, Optional

from rank_bm25 import BM25Okapi
import numpy as np

from .chunker import Chunk
from .vectorizer import VectorStore


class HybridRetriever:
    def __init__(
        self,
        vector_store: VectorStore = None,
        bm25_k1: float = 1.5,
        bm25_b: float = 0.75,
        top_k: int = 5,
        rerank_top_k: int = 5,
    ):
        self.vector_store = vector_store
        self.bm25_k1 = bm25_k1
        self.bm25_b = bm25_b
        self.top_k = top_k
        self.rerank_top_k = rerank_top_k
        self.bm25 = None
        self.bm25_chunks: List[Chunk] = []

    def _tokenize(self, text: str) -> List[str]:
        return text.lower().split()

    def build_bm25(self, chunks: List[Chunk]):
        if not chunks:
            return

        self.bm25_chunks = chunks
        tokenized_corpus = [self._tokenize(chunk.text) for chunk in chunks]
        self.bm25 = BM25Okapi(tokenized_corpus, k1=self.bm25_k1, b=self.bm25_b)
        print(f"✅ BM25 索引构建完成，共 {len(chunks)} 个文档")

    def search_bm25(self, query: str, top_k: int = 5) -> List[dict]:
        if self.bm25 is None or not self.bm25_chunks:
            return []

        tokenized_query = self._tokenize(query)
        scores = self.bm25.get_scores(tokenized_query)
        top_n = np.argsort(scores)[::-1][:top_k]

        results = []
        for idx in top_n:
            chunk = self.bm25_chunks[idx]
            results.append({
                "text": chunk.text,
                "source": chunk.source,
                "source_type": chunk.source_type,
                "chunk_id": chunk.chunk_id,
                "metadata": chunk.metadata,
                "score": float(scores[idx]),
                "retrieval_type": "bm25",
            })

        return results

    def search_vector(self, query: str, top_k: int = 5) -> List[dict]:
        if self.vector_store is None:
            return []
        results = self.vector_store.search(query, top_k)
        for r in results:
            r["retrieval_type"] = "vector"
        return results

    def search(self, query: str, top_k: Optional[int] = None) -> List[dict]:
        if top_k is None:
            top_k = self.top_k

        bm25_results = self.search_bm25(query, top_k * 2)
        vector_results = self.search_vector(query, top_k * 2)

        merged = {}
        for result in bm25_results + vector_results:
            chunk_id = result["chunk_id"]
            if chunk_id not in merged:
                merged[chunk_id] = result
            else:
                current = merged[chunk_id]
                if result["retrieval_type"] == "bm25" and "bm25_score" not in current:
                    current["bm25_score"] = result["score"]
                elif result["retrieval_type"] == "vector" and "vector_score" not in current:
                    current["vector_score"] = result["score"]

        for chunk_id in merged:
            result = merged[chunk_id]
            bm25_score = result.get("bm25_score", result.get("score", 0))
            vector_score = result.get("vector_score", result.get("score", 0))
            result["combined_score"] = (bm25_score * 0.3) + (vector_score * 0.7)

        sorted_results = sorted(merged.values(), key=lambda x: x["combined_score"], reverse=True)
        return sorted_results[:top_k]

    def load_bm25(self, chunks_path: str) -> bool:
        if not os.path.exists(chunks_path):
            return False

        print(f"📥 加载 BM25 chunks 数据: {chunks_path}")
        with open(chunks_path, "r", encoding="utf-8") as f:
            chunks_data = json.load(f)
        chunks = [Chunk(**data) for data in chunks_data]
        self.build_bm25(chunks)
        return True

    def get_chunk_count(self) -> int:
        return len(self.bm25_chunks)