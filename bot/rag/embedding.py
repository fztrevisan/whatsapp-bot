"""Ollama embeddings for the knowledge base: one model, one prefix convention.

`nomic-embed-text` expects `search_document: ` in front of the chunks and `search_query: ` in
front of a question. Getting those wrong quietly hurts retrieval scores, so ingestion and
retrieval (Phase 4) both take the prefixes from here.

The 274 MB embedding model is small enough to keep loaded between refreshes, hence keep_alive=-1.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # avoids importing the heavy LlamaIndex stack at module import time
    from ..config import Settings

DOCUMENT_PREFIX = "search_document: "
QUERY_PREFIX = "search_query: "
KEEP_ALIVE = -1


def build_embed_model(settings: "Settings") -> Any:
    """The OllamaEmbedding the ingestion pipeline and retrieval both use."""
    from llama_index.embeddings.ollama import OllamaEmbedding

    return OllamaEmbedding(
        model_name=settings.embed_model,
        base_url=settings.ollama_host,
        text_instruction=DOCUMENT_PREFIX,
        query_instruction=QUERY_PREFIX,
        keep_alive=KEEP_ALIVE,
    )
