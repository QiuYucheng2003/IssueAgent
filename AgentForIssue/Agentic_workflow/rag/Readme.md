rag/ init .py RAG 模块入口，导出核心类 
rag/chunker.py 文档分片器，支持 JSON 案例、规则、纯文本 
rag/vectorizer.py 向量化和 FAISS 向量存储，支持持久化 
rag/retriever.py 混合检索器（BM25 + FAISS）