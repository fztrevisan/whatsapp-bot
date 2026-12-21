"""Refresh the knowledge base from Google Docs, one Doc at a time.

Drive's `modifiedTime` decides whether a Doc is exported again; the docstore's content hash is
the second check, so a Doc whose text did not change is never re-embedded. LlamaIndex's
UPSERTS_AND_DELETE strategy keeps the vector store in step with the docstore: a changed Doc's old
chunks are deleted before the new ones are added, and a Doc dropped from GOOGLE_DOC_IDS is
deleted from both stores.

A failed Doc does not break the others, and keeps its old chunks: it is reported as `failed` and
the next successful refresh fixes it.

One refresh at a time. The lock is module-level because the CLI, the daily scheduler and the
admin endpoint (Phase 6) must share it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, Sequence

from llama_index.core import Document
from llama_index.core.ingestion import DocstoreStrategy, IngestionPipeline
from llama_index.core.node_parser import SentenceSplitter

from ..config import Settings, parse_doc_ids
from .drive import Drive, DriveError, GoogleDrive
from .embedding import build_embed_model
from .store import KnowledgeStore, open_store

log = logging.getLogger("openwa-bot")

CHUNK_SIZE = 512  # tokens; about 1.5-2k characters of Doc text
CHUNK_OVERLAP = 50
_LOCK = threading.Lock()


class RefreshInProgress(RuntimeError):
    """Another refresh is running. The caller should report it and try again later."""


class RefreshError(RuntimeError):
    """The refresh itself failed (embedder, Ollama or the vector store)."""


class DocState(StrEnum):
    UPDATED = "updated"  # exported and re-embedded
    UNCHANGED = "unchanged"  # modifiedTime and content hash both unchanged
    FAILED = "failed"  # Drive or export problem; old chunks kept


@dataclass(frozen=True)
class DocStatus:
    """What happened to one category's Doc in this refresh."""

    category: str
    title: str
    state: DocState
    reason: str = ""
    chunks: int | None = None  # chunks written by this run; only set for an update


@dataclass(frozen=True)
class RefreshSummary:
    """The result of one refresh, for logs, the CLI and (Phase 6) GET /admin/refresh/status."""

    docs: tuple[DocStatus, ...] = ()
    duration_s: float = 0.0
    chunks: int = 0  # chunks written across all Docs by this run

    @property
    def updated(self) -> int:
        return sum(1 for doc in self.docs if doc.state is DocState.UPDATED)

    @property
    def unchanged(self) -> int:
        return sum(1 for doc in self.docs if doc.state is DocState.UNCHANGED)

    @property
    def failed(self) -> int:
        return sum(1 for doc in self.docs if doc.state is DocState.FAILED)

    @property
    def failed_docs(self) -> tuple[DocStatus, ...]:
        return tuple(doc for doc in self.docs if doc.state is DocState.FAILED)

    def describe(self) -> str:
        """One line, safe for logs: Doc titles and Drive ids only, never Doc text."""
        line = (
            f"{len(self.docs)} Docs in {self.duration_s:.1f}s: "
            f"{self.updated} updated ({self.chunks} chunks), "
            f"{self.unchanged} unchanged, {self.failed} failed"
        )
        if self.failed:
            line += ". Failures: " + "; ".join(f"{doc.category}: {doc.reason}" for doc in self.failed_docs)
        return line


def is_refreshing() -> bool:
    """Is a refresh running right now? (Phase 6 answers 409 with this.)"""
    return _LOCK.locked()


def refresh_knowledge_base(
    force: bool = False,
    *,
    settings: Settings | None = None,
    drive: Drive | None = None,
    embed_model: Any | None = None,
    store: KnowledgeStore | None = None,
) -> RefreshSummary:
    """Bring the local knowledge base in line with the configured Google Docs.

    `force` re-exports and re-embeds every Doc even when Drive says it is unchanged.
    The keyword arguments exist so tests can fake Drive, Ollama and the store; production code
    calls this with just `force`.

    Raises RefreshInProgress if another refresh is running, RefreshError if embedding or storage
    fails, and ValueError if GOOGLE_DOC_IDS is missing or malformed.
    """
    if not _LOCK.acquire(blocking=False):
        raise RefreshInProgress("A knowledge base refresh is already running")
    try:
        started = time.monotonic()
        settings = settings or Settings.from_env()
        doc_ids = parse_doc_ids(settings.google_doc_ids)
        drive = drive or GoogleDrive.from_settings(settings)
        store = store or open_store(settings.kb_persist_dir)
        embed_model = embed_model or build_embed_model(settings)

        documents, statuses = _collect(drive, store, doc_ids, force)
        if force:
            # The pipeline skips a Doc whose content hash is unchanged, even when we want a
            # re-embed. Forgetting the Doc first (hash + vectors) makes --force mean what it says.
            _forget_docs(
                store,
                [doc_ids[status.category] for status in statuses if status.state is DocState.UPDATED],
            )
        nodes = _run_pipeline(store, embed_model, documents) if documents else []
        store.persist()

        chunks_by_doc = Counter(node.ref_doc_id for node in nodes)
        docs = tuple(
            replace(status, chunks=chunks_by_doc.get(doc_ids[status.category], 0))
            if status.state is DocState.UPDATED
            else status
            for status in statuses
        )
        summary = RefreshSummary(
            docs=docs,
            duration_s=time.monotonic() - started,
            chunks=len(nodes),
        )
        log.info("Knowledge base refreshed: %s", summary.describe())
        return summary
    finally:
        _LOCK.release()


def _collect(
    drive: Drive,
    store: KnowledgeStore,
    doc_ids: dict[str, str],
    force: bool,
) -> tuple[list[Document], list[DocStatus]]:
    """Decide per Doc: export it, reuse the stored copy, or report a failure.

    Reusing the stored Document matters: the pipeline deletes everything missing from the batch,
    so an unchanged or temporarily unreadable Doc must still be passed in unchanged to keep its
    chunks in place.
    """
    documents: list[Document] = []
    statuses: list[DocStatus] = []
    for category, file_id in doc_ids.items():
        stored = store.docstore.get_document(file_id, raise_error=False)
        title = (stored.metadata.get("title") if stored is not None else "") or file_id

        try:
            meta = drive.get_metadata(file_id)
        except DriveError as exc:
            statuses.append(DocStatus(category, title, DocState.FAILED, str(exc)))
            if stored is not None:
                documents.append(stored)
            continue

        if (
            stored is not None
            and not force
            and stored.metadata.get("modified_time") == meta.modified_time
        ):
            statuses.append(DocStatus(category, meta.title, DocState.UNCHANGED))
            documents.append(stored)
            continue

        try:
            text = drive.export_text(file_id)
        except DriveError as exc:
            statuses.append(DocStatus(category, meta.title, DocState.FAILED, str(exc)))
            if stored is not None:
                documents.append(stored)
            continue

        documents.append(
            Document(
                id_=file_id,
                text=text,
                metadata={
                    "category": category,
                    "title": meta.title,
                    "modified_time": meta.modified_time,
                },
            )
        )
        statuses.append(DocStatus(category, meta.title, DocState.UPDATED))

    return documents, statuses


def _forget_docs(store: KnowledgeStore, file_ids: Sequence[str]) -> None:
    """Drop a Doc's stored hash and vectors, so the pipeline re-embeds it instead of skipping it."""
    for file_id in file_ids:
        # delete_document (not delete_ref_doc): the docstore holds the Doc itself, keyed by its id.
        store.docstore.delete_document(file_id, raise_error=False)
        store.vector_store.delete(file_id)


def _run_pipeline(
    store: KnowledgeStore,
    embed_model: Any,
    documents: Sequence[Document],
) -> list[Any]:
    pipeline = IngestionPipeline(
        transformations=[SentenceSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP), embed_model],
        docstore=store.docstore,
        vector_store=store.vector_store,
        docstore_strategy=DocstoreStrategy.UPSERTS_AND_DELETE,
    )
    try:
        return list(pipeline.run(documents=list(documents), show_progress=False))
    except Exception as exc:
        raise RefreshError(f"Embedding the Docs failed: {exc}") from exc
