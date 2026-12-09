"""Hybrid RAG: pgvector + FTS + RRF + RBAC pre-filter + CitationVerifier."""

from odoo_governed.rag.chunking import Chunk, chunk_document
from odoo_governed.rag.citations import CitationVerifier, RagAnswer
from odoo_governed.rag.embeddings import (
    DeterministicFakeEmbedding,
    EmbeddingProvider,
    build_embedding_provider,
)
from odoo_governed.rag.retrieval import (
    FTS_SQL,
    VECTOR_SQL,
    RagContext,
    RetrievedChunk,
    reciprocal_rank_fusion,
)
from odoo_governed.rag.service import RagService
from odoo_governed.rag.store import InMemoryRagStore, RagDocMeta, RagDocRecord, RagStore

__all__ = [
    "FTS_SQL",
    "VECTOR_SQL",
    "Chunk",
    "CitationVerifier",
    "DeterministicFakeEmbedding",
    "EmbeddingProvider",
    "InMemoryRagStore",
    "RagAnswer",
    "RagContext",
    "RagDocMeta",
    "RagDocRecord",
    "RagService",
    "RagStore",
    "RetrievedChunk",
    "build_embedding_provider",
    "chunk_document",
    "reciprocal_rank_fusion",
]
