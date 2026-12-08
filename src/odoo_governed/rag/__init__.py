"""Hybrid RAG: pgvector + FTS + RRF + RBAC pre-filter + CitationVerifier."""

from odoo_governed.rag.chunking import Chunk, chunk_document
from odoo_governed.rag.citations import CitationVerifier, RagAnswer
from odoo_governed.rag.embeddings import DeterministicFakeEmbedding, EmbeddingProvider
from odoo_governed.rag.retrieval import (
    FTS_SQL,
    VECTOR_SQL,
    RetrievedChunk,
    reciprocal_rank_fusion,
)

__all__ = [
    "FTS_SQL",
    "VECTOR_SQL",
    "Chunk",
    "CitationVerifier",
    "DeterministicFakeEmbedding",
    "EmbeddingProvider",
    "RagAnswer",
    "RetrievedChunk",
    "chunk_document",
    "reciprocal_rank_fusion",
]
