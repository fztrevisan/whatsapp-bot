"""Phase 3: knowledge base ingestion. Fake Drive and fake embedder; no network, no Ollama."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass

import chromadb
import pytest
from chromadb.config import Settings as ChromaSettings
from llama_index.core.embeddings.mock_embed_model import MockEmbedding
from pydantic import Field

from bot.config import Settings, parse_doc_ids
from bot.rag import DocState, RefreshInProgress, is_refreshing, refresh_knowledge_base
from bot.rag.drive import DocMeta, DriveError
from bot.rag.store import CHROMA_DIRNAME, COLLECTION_NAME, open_store

CATEGORIES = ("taxi", "doctors", "housing", "sports")


@dataclass
class FakeDoc:
    title: str
    modified_time: str
    text: str

    def edited(self, text: str, modified_time: str) -> "FakeDoc":
        return FakeDoc(self.title, modified_time, text)


def make_docs() -> dict[str, FakeDoc]:
    """Realistically long Docs, so a single Doc produces several chunks."""
    return {
        "taxi": FakeDoc("Taxi guide", "2026-01-01T10:00:00Z",
                        "Taxi: call 555-0100 or wait at the main square. " * 120),
        "doctors": FakeDoc("Doctors and clinics", "2026-01-01T10:00:00Z",
                           "Doctors: clinic A takes walk-ins until 8pm. " * 120),
        "housing": FakeDoc("Housing guide", "2026-01-01T10:00:00Z",
                           "Housing: a two-bed near the centre rents for around 900. " * 120),
        "sports": FakeDoc("Sports", "2026-01-01T10:00:00Z",
                          "Sports: five-a-side pitch behind the school, 5 per player. " * 120),
    }


class FakeDrive:
    def __init__(self, docs: dict[str, FakeDoc], fail_export: dict[str, str] | None = None):
        self.docs = docs
        self.fail_export = fail_export or {}
        self.metadata_calls: list[str] = []
        self.export_calls: list[str] = []

    def get_metadata(self, file_id: str) -> DocMeta:
        self.metadata_calls.append(file_id)
        doc = self.docs[file_id.removeprefix("doc-")]
        return DocMeta(file_id=file_id, title=doc.title, modified_time=doc.modified_time)

    def export_text(self, file_id: str) -> str:
        self.export_calls.append(file_id)
        category = file_id.removeprefix("doc-")
        if category in self.fail_export:
            raise DriveError(self.fail_export[category])
        return self.docs[category].text


class CountingEmbedding(MockEmbedding):
    """MockEmbedding that records which chunk texts were embedded."""

    embedded: list[str] = Field(default_factory=list)

    def __init__(self) -> None:
        super().__init__(embed_dim=8)

    def _get_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        self.embedded.extend(texts)
        return [self._get_vector() for _ in texts]

    def _get_text_embedding(self, text: str) -> list[float]:
        self.embedded.append(text)
        return self._get_vector()


def make_settings(tmp_path, docs: dict[str, FakeDoc]) -> Settings:
    return Settings(
        openwa_url="http://localhost:2785",
        api_key="test-key",
        session_id="test-session",
        group_id="123@g.us",
        webhook_secret="0123456789abcdef",
        reply_to_self=False,
        embed_model="fake-embed",
        ollama_host="http://localhost:11434",
        kb_persist_dir=str(tmp_path / "kb"),
        google_credentials_path=str(tmp_path / "service-account.json"),
        google_doc_ids=json.dumps({category: f"doc-{category}" for category in docs}),
    )


def refresh(tmp_path, docs, *, force=False, drive=None, embed=None, settings=None):
    drive = drive or FakeDrive(docs)
    embed = embed or CountingEmbedding()
    summary = refresh_knowledge_base(
        force=force,
        settings=settings or make_settings(tmp_path, docs),
        drive=drive,
        embed_model=embed,
    )
    return summary, drive, embed


def stored_chunks(tmp_path, category: str | None = None) -> list[tuple[str, dict]]:
    """(text, metadata) of every chunk in Chroma, optionally for one category."""
    client = chromadb.PersistentClient(
        path=str(tmp_path / "kb" / CHROMA_DIRNAME),
        settings=ChromaSettings(anonymized_telemetry=False),
    )
    collection = client.get_collection(COLLECTION_NAME, embedding_function=None)
    got = collection.get(
        where={"category": category} if category else None,
        include=["documents", "metadatas"],
    )
    return list(zip(got["documents"], got["metadatas"]))


# --- first run and the unchanged path -------------------------------------------------------------

def test_first_run_ingests_every_doc(tmp_path):
    summary, drive, embed = refresh(tmp_path, make_docs())

    assert len(summary.docs) == 4
    assert [doc.state for doc in summary.docs] == [DocState.UPDATED] * 4
    assert set(drive.export_calls) == {f"doc-{category}" for category in CATEGORIES}
    assert summary.updated == 4 and summary.failed == 0 and summary.chunks > 0

    chunks = stored_chunks(tmp_path)
    assert {meta["category"] for _, meta in chunks} == set(CATEGORIES)
    assert summary.chunks == len(chunks)
    # the Doc title travels with every chunk, for the answer prompt in Phase 4
    assert all(meta["title"] for _, meta in chunks)
    # nomic-embed-text needs the document prefix on chunks
    assert embed.embedded and all(text for text in embed.embedded)


def test_unchanged_doc_is_not_exported_or_embedded_again(tmp_path):
    refresh(tmp_path, make_docs())
    before = len(stored_chunks(tmp_path))

    summary, drive, embed = refresh(tmp_path, make_docs())

    assert [doc.state for doc in summary.docs] == [DocState.UNCHANGED] * 4
    assert drive.export_calls == []  # only the cheap modifiedTime call happens
    assert embed.embedded == []
    assert summary.chunks == 0
    assert len(stored_chunks(tmp_path)) == before  # no duplicate chunks


def test_force_reembeds_unchanged_docs(tmp_path):
    refresh(tmp_path, make_docs())

    summary, drive, embed = refresh(tmp_path, make_docs(), force=True)

    assert [doc.state for doc in summary.docs] == [DocState.UPDATED] * 4
    assert set(drive.export_calls) == {f"doc-{category}" for category in CATEGORIES}
    assert embed.embedded
    assert summary.chunks == len(stored_chunks(tmp_path))  # replaced, not duplicated


# --- edited and removed Docs ----------------------------------------------------------------------

def test_editing_one_doc_replaces_only_that_docs_chunks(tmp_path):
    refresh(tmp_path, make_docs())
    before = len(stored_chunks(tmp_path, "taxi"))
    assert before > 1  # otherwise "no stale chunks" would be trivially true

    docs = make_docs()
    docs["taxi"] = docs["taxi"].edited(
        "Taxi: the new app RideNow is cheaper after 10pm. " * 60, "2026-02-02T10:00:00Z"
    )
    summary, drive, embed = refresh(tmp_path, docs)

    states = {doc.category: doc.state for doc in summary.docs}
    assert states == {"taxi": DocState.UPDATED, "doctors": DocState.UNCHANGED,
                      "housing": DocState.UNCHANGED, "sports": DocState.UNCHANGED}
    assert drive.export_calls == ["doc-taxi"]
    assert embed.embedded and all("RideNow" in text for text in embed.embedded)

    taxi_chunks = stored_chunks(tmp_path, "taxi")
    assert taxi_chunks
    assert all("555-0100" not in text for text, _ in taxi_chunks)  # stale chunks are gone
    assert all("RideNow" in text for text, _ in taxi_chunks)
    assert len(taxi_chunks) == summary.docs[0].chunks


def test_removing_a_doc_deletes_its_chunks(tmp_path):
    refresh(tmp_path, make_docs())
    assert stored_chunks(tmp_path, "doctors")

    docs = make_docs()
    del docs["doctors"]
    summary, _, _ = refresh(tmp_path, docs)

    assert {doc.category for doc in summary.docs} == {"taxi", "housing", "sports"}
    assert stored_chunks(tmp_path, "doctors") == []
    store = open_store(tmp_path / "kb")
    assert store.docstore.get_document("doc-doctors", raise_error=False) is None


# --- failure isolation ----------------------------------------------------------------------------

def test_one_failing_doc_keeps_its_old_chunks_and_others_update(tmp_path):
    refresh(tmp_path, make_docs())
    old_doctors = stored_chunks(tmp_path, "doctors")

    docs = make_docs()
    docs["taxi"] = docs["taxi"].edited("Taxi: RideNow app. " * 60, "2026-02-02T10:00:00Z")
    docs["doctors"] = docs["doctors"].edited("Doctors: never reaches the embedder. " * 60,
                                             "2026-02-02T10:00:00Z")
    drive = FakeDrive(docs, fail_export={"doctors": "Drive returned 503"})

    summary, _, embed = refresh(tmp_path, docs, drive=drive)

    states = {doc.category: doc.state for doc in summary.docs}
    assert states["taxi"] is DocState.UPDATED
    assert states["doctors"] is DocState.FAILED
    assert states["housing"] is DocState.UNCHANGED
    assert summary.failed_docs[0].reason == "Drive returned 503"
    assert stored_chunks(tmp_path, "doctors") == old_doctors  # old content still answerable
    assert all("RideNow" in text for text in embed.embedded)  # the failed Doc never reached it
    assert "Failures: doctors: Drive returned 503" in summary.describe()


def test_failed_doc_on_first_run_does_not_block_the_others(tmp_path):
    docs = make_docs()
    drive = FakeDrive(docs, fail_export={"sports": "Doc is empty"})

    summary, _, _ = refresh(tmp_path, docs, drive=drive)

    assert {doc.category: doc.state for doc in summary.docs}["sports"] is DocState.FAILED
    assert summary.updated == 3
    assert stored_chunks(tmp_path, "sports") == []
    assert {meta["category"] for _, meta in stored_chunks(tmp_path)} == {"taxi", "doctors", "housing"}


# --- one refresh at a time -------------------------------------------------------------------------

def test_second_refresh_while_one_is_running_is_refused(tmp_path):
    started, release = threading.Event(), threading.Event()

    class BlockingDrive(FakeDrive):
        def get_metadata(self, file_id: str) -> DocMeta:
            started.set()
            assert release.wait(5)
            return super().get_metadata(file_id)

    docs = make_docs()
    settings = make_settings(tmp_path, docs)
    results: list = []

    def first_refresh() -> None:
        results.append(refresh_knowledge_base(
            settings=settings, drive=BlockingDrive(docs), embed_model=CountingEmbedding()
        ))

    worker = threading.Thread(target=first_refresh)
    worker.start()
    try:
        assert started.wait(5)
        with pytest.raises(RefreshInProgress):
            refresh_knowledge_base(settings=settings, drive=FakeDrive(docs),
                                   embed_model=CountingEmbedding())
        assert is_refreshing()
    finally:
        release.set()
        worker.join(10)

    assert not worker.is_alive()
    assert not is_refreshing()
    assert results[0].updated == 4


# --- GOOGLE_DOC_IDS parsing -----------------------------------------------------------------------

def test_parse_doc_ids_accepts_the_documented_shape():
    ids = parse_doc_ids('{"taxi": "abc123", "sports": "def456"}')
    assert ids == {"taxi": "abc123", "sports": "def456"}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "not json",
        "[]",
        "\"doc-id\"",
        "{}",
        '{"tax": "abc"}',  # typo in the category
        '{"taxi": ""}',
        '{"taxi": 42}',
    ],
)
def test_parse_doc_ids_rejects_bad_config(raw):
    with pytest.raises(ValueError):
        parse_doc_ids(raw)
