"""Where the knowledge base lives on disk: a Chroma collection plus a LlamaIndex docstore.

Chroma is the vector store (Phase 4 queries it); the docstore is what makes a refresh cheap and
stale-free. It keeps the content hash of every ingested Doc, so the ingestion pipeline can skip
unchanged Docs and replace the chunks of a changed one without leaving old chunks behind.

Both live under KB_PERSIST_DIR (default ./data/kb), which is gitignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

COLLECTION_NAME = "knowledge_base"
CHROMA_DIRNAME = "chroma"
DOCSTORE_FILENAME = "docstore.json"


@dataclass(frozen=True)
class KnowledgeStore:
    """The two stores a refresh needs, opened together so they stay in sync."""

    persist_dir: Path
    vector_store: Any  # llama_index.vector_stores.chroma.ChromaVectorStore
    docstore: Any  # llama_index.core.storage.docstore.SimpleDocumentStore

    def persist(self) -> None:
        """Write the docstore to disk. Chroma persists itself on every write."""
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.docstore.persist(str(self.persist_dir / DOCSTORE_FILENAME))


def open_store(persist_dir: str | Path) -> KnowledgeStore:
    """Open (or create) the KB stores. Safe to call on the very first run: both are empty."""
    from llama_index.core.storage.docstore import SimpleDocumentStore

    persist_dir = Path(persist_dir)
    chroma_dir = persist_dir / CHROMA_DIRNAME
    chroma_dir.mkdir(parents=True, exist_ok=True)

    import chromadb
    from chromadb.config import Settings as ChromaSettings
    from llama_index.vector_stores.chroma import ChromaVectorStore

    # embedding_function=None: every vector here comes from Ollama, and Chroma's default would
    # otherwise pull in its own ONNX model just to be unused.
    client = chromadb.PersistentClient(
        path=str(chroma_dir),
        settings=ChromaSettings(anonymized_telemetry=False),
    )
    collection = client.get_or_create_collection(name=COLLECTION_NAME, embedding_function=None)
    vector_store = ChromaVectorStore(chroma_collection=collection)

    docstore_path = persist_dir / DOCSTORE_FILENAME
    docstore = (
        SimpleDocumentStore.from_persist_path(str(docstore_path))
        if docstore_path.exists()
        else SimpleDocumentStore()
    )
    return KnowledgeStore(
        persist_dir=persist_dir,
        vector_store=vector_store,
        docstore=docstore,
    )
