import json
import os
import faiss
import numpy as np
from sentence_transformers import SentenceTransformer
from typing import List, Optional

from .chunker import Chunk


class VectorStore:
    def __init__(
        self,
        model_name: str = "BAAI/bge-base-en-v1.5",
        index_path: str = None,
        chunks_path: str = None,
        device: str = "cpu"
    ):
        self.model_name = model_name
        self.device = device
        self.model = None
        self.index = None
        self.chunks: List[Chunk] = []

        if index_path is None:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            self.index_path = os.path.join(base_dir, "knowledge_store", "faiss_index.bin")
            self.chunks_path = os.path.join(base_dir, "knowledge_store", "chunks.json")
        else:
            self.index_path = index_path
            self.chunks_path = chunks_path

        self._load_model()

    def _load_model(self):
        print(f"📥 加载 embedding 模型: {self.model_name}")
        self.model = SentenceTransformer(self.model_name, device=self.device)
        print(f"✅ 模型加载完成")

    def encode(self, texts: List[str]) -> np.ndarray:
        if not texts:
            return np.array([])
        embeddings = self.model.encode(texts, convert_to_numpy=True)
        return embeddings.astype(np.float32)

    def build_index(self, chunks: List[Chunk]):
        if not chunks:
            return

        self.chunks = chunks
        texts = [chunk.text for chunk in chunks]
        print(f"🔄 向量化 {len(texts)} 个 chunk...")
        embeddings = self.encode(texts)

        if embeddings.size == 0:
            return

        dimension = embeddings.shape[1]
        self.index = faiss.IndexFlatL2(dimension)
        self.index.add(embeddings)
        print(f"✅ FAISS 索引构建完成，共 {self.index.ntotal} 个向量")

        self.save()

    def add_chunks(self, chunks: List[Chunk]):
        if not chunks:
            return

        texts = [chunk.text for chunk in chunks]
        embeddings = self.encode(texts)

        if embeddings.size == 0:
            return

        if self.index is None:
            dimension = embeddings.shape[1]
            self.index = faiss.IndexFlatL2(dimension)

        self.chunks.extend(chunks)
        self.index.add(embeddings)
        print(f"✅ 添加了 {len(chunks)} 个 chunk，当前索引共 {self.index.ntotal} 个向量")

        self.save()

    def save(self):
        os.makedirs(os.path.dirname(self.index_path), exist_ok=True)

        if self.index is not None:
            faiss.write_index(self.index, self.index_path)
            print(f"💾 FAISS 索引已保存到: {self.index_path}")

        chunks_data = [chunk.__dict__ for chunk in self.chunks]
        with open(self.chunks_path, "w", encoding="utf-8") as f:
            json.dump(chunks_data, f, ensure_ascii=False, indent=2)
        print(f"💾 Chunks 数据已保存到: {self.chunks_path}")

    def load(self) -> bool:
        if not os.path.exists(self.index_path) or not os.path.exists(self.chunks_path):
            return False

        print(f"📥 加载 FAISS 索引: {self.index_path}")
        self.index = faiss.read_index(self.index_path)
        print(f"✅ 索引加载完成，共 {self.index.ntotal} 个向量")

        print(f"📥 加载 chunks 数据: {self.chunks_path}")
        with open(self.chunks_path, "r", encoding="utf-8") as f:
            chunks_data = json.load(f)
        self.chunks = [Chunk(**data) for data in chunks_data]
        print(f"✅ Chunks 加载完成，共 {len(self.chunks)} 个")

        return True

    def search(self, query: str, top_k: int = 5) -> List[dict]:
        if self.index is None or self.index.ntotal == 0:
            return []

        query_embedding = self.encode([query])
        if query_embedding.size == 0:
            return []

        distances, indices = self.index.search(query_embedding, top_k)

        results = []
        for i, idx in enumerate(indices[0]):
            if idx < len(self.chunks):
                chunk = self.chunks[idx]
                results.append({
                    "text": chunk.text,
                    "source": chunk.source,
                    "source_type": chunk.source_type,
                    "chunk_id": chunk.chunk_id,
                    "metadata": chunk.metadata,
                    "score": float(1.0 / (1.0 + distances[0][i])),
                    "distance": float(distances[0][i]),
                })

        return results

    def has_index(self) -> bool:
        return self.index is not None and self.index.ntotal > 0

    def get_chunk_count(self) -> int:
        return len(self.chunks)