"""Phase 3: Google Drive access. The Google client is faked; no network, no credentials needed."""

from __future__ import annotations

import httplib2
import pytest
from googleapiclient.errors import HttpError

from bot.rag.drive import GOOGLE_DOC_MIME_TYPE, DriveError, GoogleDrive

FILE_ID = "1AbC-doc-id"
METADATA = {
    "id": FILE_ID,
    "name": "Taxi guide",
    "modifiedTime": "2026-01-02T03:04:05.000Z",
    "mimeType": GOOGLE_DOC_MIME_TYPE,
}


class FakeRequest:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.calls: list[dict] = []

    def execute(self, num_retries: int = 0):
        if self.error is not None:
            raise self.error
        return self.result


class FakeFiles:
    def __init__(self, metadata: dict | None = None, text: bytes = b"", error: Exception | None = None):
        self.metadata = metadata if metadata is not None else METADATA
        self.text = text
        self.error = error
        self.get_kwargs: dict = {}
        self.export_kwargs: dict = {}

    def get(self, **kwargs) -> FakeRequest:
        self.get_kwargs = kwargs
        return FakeRequest(self.metadata, self.error)

    def export(self, **kwargs) -> FakeRequest:
        self.export_kwargs = kwargs
        return FakeRequest(self.text, self.error)


class FakeService:
    def __init__(self, **kwargs):
        self.files_api = FakeFiles(**kwargs)

    def files(self) -> FakeFiles:
        return self.files_api


def http_error(status: int) -> HttpError:
    return HttpError(httplib2.Response({"status": status}), b'{"error": {"message": "nope"}}')


def test_metadata_returns_title_and_modified_time():
    service = FakeService()
    drive = GoogleDrive("unused.json", service=service)

    meta = drive.get_metadata(FILE_ID)

    assert (meta.file_id, meta.title, meta.modified_time) == (
        FILE_ID, "Taxi guide", "2026-01-02T03:04:05.000Z"
    )
    assert service.files_api.get_kwargs["fileId"] == FILE_ID
    assert "modifiedTime" in service.files_api.get_kwargs["fields"]


def test_export_returns_markdown_and_strips_only_images():
    markdown = (
        "# Doctor referrals\n\n"
        "Trusted doctors: see the [clinic website](https://clinic.example/doctors) "
        "or https://agency.example/rooms.\n\n"
        "| Name | Phone |\n| --- | --- |\n| Ana | 555-0100 |\n\n"
        "![clinic photo][image1]\n"
        "![clinic photo][linked image]\n"
        "![logo](https://cdn.example/logo.png)\n\n"
        "[image1]: <data:image/png;base64,AAAA>\n"
        "[linked image]: <https://cdn.example/photo.png>\n"
        "[agency]: https://agency.example/rooms\n"
    )
    service = FakeService(text=markdown.encode("utf-8"))
    drive = GoogleDrive("unused.json", service=service)

    text = drive.export_text(FILE_ID)

    assert "# Doctor referrals" in text
    assert "| Ana | 555-0100 |" in text
    # links in the text are kept for chunks, the LLM and the group reply
    assert "[clinic website](https://clinic.example/doctors)" in text
    assert "https://agency.example/rooms" in text
    assert "[agency]: https://agency.example/rooms" in text
    # images and their definitions are gone, including base64 data URIs
    assert "![clinic photo][image1]" not in text
    assert "![clinic photo][linked image]" not in text
    assert "![logo](https://cdn.example/logo.png)" not in text
    assert "data:image" not in text
    assert "[image1]:" not in text
    assert "[linked image]:" not in text
    assert "cdn.example/photo.png" not in text
    assert service.files_api.export_kwargs == {"fileId": FILE_ID, "mimeType": "text/markdown"}


def test_doc_with_only_images_is_treated_as_empty():
    markdown = b"![photo][image1]\n\n[image1]: <data:image/png;base64,AAAA>\n"
    drive = GoogleDrive("unused.json", service=FakeService(text=markdown))

    with pytest.raises(DriveError, match="empty"):
        drive.export_text(FILE_ID)


def test_empty_doc_is_an_error_so_the_old_chunks_are_kept():
    drive = GoogleDrive("unused.json", service=FakeService(text=b"  \n\t"))

    with pytest.raises(DriveError, match="empty"):
        drive.export_text(FILE_ID)


def test_uploaded_file_is_rejected_with_a_clear_message():
    metadata = dict(METADATA, mimeType="application/pdf")
    drive = GoogleDrive("unused.json", service=FakeService(metadata=metadata))

    with pytest.raises(DriveError, match="not a Google Doc"):
        drive.get_metadata(FILE_ID)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(404, "404"), (403, "403"), (500, "500")],
)
def test_drive_http_errors_become_drive_errors(status, expected):
    drive = GoogleDrive("unused.json", service=FakeService(error=http_error(status)))

    with pytest.raises(DriveError, match=expected):
        drive.get_metadata(FILE_ID)


def test_missing_credentials_file_fails_before_any_network_call(tmp_path):
    with pytest.raises(DriveError, match="does not point to a file"):
        GoogleDrive(tmp_path / "does-not-exist.json")


def test_from_settings_requires_google_credentials_path(tmp_path):
    class Settings:
        google_credentials_path = ""

    with pytest.raises(DriveError, match="GOOGLE_CREDENTIALS_PATH"):
        GoogleDrive.from_settings(Settings())
