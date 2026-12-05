"""The knowledge base: Google Docs -> LlamaIndex -> Chroma.

`refresh_knowledge_base()` is the one entry point. Phase 6 adds the daily scheduler and the
`POST /admin/refresh` endpoint; both call it and share its lock.
"""

from __future__ import annotations

from .drive import DocMeta, Drive, DriveError, GoogleDrive
from .ingest import (
    DocState,
    DocStatus,
    RefreshError,
    RefreshInProgress,
    RefreshSummary,
    is_refreshing,
    refresh_knowledge_base,
)
from .store import KnowledgeStore, open_store

__all__ = [
    "DocMeta",
    "DocState",
    "DocStatus",
    "Drive",
    "DriveError",
    "GoogleDrive",
    "KnowledgeStore",
    "RefreshError",
    "RefreshInProgress",
    "RefreshSummary",
    "is_refreshing",
    "open_store",
    "refresh_knowledge_base",
]
