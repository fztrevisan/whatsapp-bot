"""Read the knowledge-base Google Docs: one metadata call and one Markdown export each.

Auth is a Google service-account key. Every Doc is shared with the service account as Viewer,
so the bot only ever needs read access. The one-time Google Cloud setup is in the README.

Markdown export keeps headings, lists and tables, but Drive inlines images as base64 `data:`
URIs (or image URLs). Only image embeds/definitions are stripped; prose links and bare URLs
are kept so answers can cite them.

Doc text is never logged: it is returned to `ingest.py` and ends up in the local vector store.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

SCOPES = ("https://www.googleapis.com/auth/drive.readonly",)
GOOGLE_DOC_MIME_TYPE = "application/vnd.google-apps.document"
EXPORT_MIME_TYPE = "text/markdown"
FIELDS = "id,name,modifiedTime,mimeType"
# Drive calls are quick, but a stuck request would hold the refresh lock forever.
TIMEOUT_SECONDS = 60.0

_INLINE_IMAGE_RE = re.compile(r"!\[[^\]]*\]\((?:<[^>]*>|[^)\n]*)\)")
_REF_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\[([^\]]*)\]")
_SHORTCUT_IMAGE_RE = re.compile(r"!\[([^\]]+)\](?![\[(])")
_REF_DEFINITION_RE = re.compile(
    r"^[ \t]*\[([^\]]+)\]:[ \t]*(?:<([^>]*)>|(\S+)).*$", re.MULTILINE
)


class DriveError(RuntimeError):
    """Drive couldn't be reached, or a Doc can't be read as Markdown."""


def _strip_image_embeds(markdown: str) -> str:
    """Drop image embeds and their reference definitions; keep all text links and bare URLs."""
    image_labels: set[str] = set()

    text = _INLINE_IMAGE_RE.sub("", markdown)

    def drop_reference_image(match: re.Match[str]) -> str:
        alt, label = match.group(1), match.group(2)
        image_labels.add((label or alt).strip().lower())
        return ""

    text = _REF_IMAGE_RE.sub(drop_reference_image, text)

    def drop_shortcut_image(match: re.Match[str]) -> str:
        image_labels.add(match.group(1).strip().lower())
        return ""

    text = _SHORTCUT_IMAGE_RE.sub(drop_shortcut_image, text)

    def keep_or_drop_definition(match: re.Match[str]) -> str:
        label = match.group(1).strip().lower()
        target = match.group(2) or match.group(3) or ""
        if label in image_labels or target.lower().startswith("data:image"):
            return ""
        return match.group(0)

    return _REF_DEFINITION_RE.sub(keep_or_drop_definition, text)


@dataclass(frozen=True)
class DocMeta:
    """What we need from a Doc before deciding whether to export it again."""

    file_id: str
    title: str
    modified_time: str


class Drive(Protocol):
    def get_metadata(self, file_id: str) -> DocMeta:
        """Return the Doc's title and modifiedTime. Raise DriveError on failure."""
        ...

    def export_text(self, file_id: str) -> str:
        """Return the Doc as Markdown (image embeds removed, text links kept). Raise DriveError."""
        ...


class GoogleDrive:
    """Drive v3 client, limited to what the knowledge base needs."""

    def __init__(self, credentials_path: str | Path, service: Any | None = None):
        self.credentials_path = Path(credentials_path)
        self._service = service or self._build_service()

    @classmethod
    def from_settings(cls, settings: Any) -> "GoogleDrive":
        if not settings.google_credentials_path:
            raise DriveError(
                "GOOGLE_CREDENTIALS_PATH is not set. Download a service-account key and point to it "
                "(see the README section 'Knowledge base')."
            )
        return cls(settings.google_credentials_path)

    def _build_service(self) -> Any:
        if not self.credentials_path.is_file():
            raise DriveError(
                f"GOOGLE_CREDENTIALS_PATH does not point to a file: {self.credentials_path}. "
                "Download the service-account key again (see the README section 'Knowledge base')."
            )
        try:
            import httplib2
            from google.oauth2 import service_account
            from google_auth_httplib2 import AuthorizedHttp
            from googleapiclient.discovery import build
        except ImportError as exc:  # pragma: no cover - dependencies are in pyproject.toml
            raise DriveError(f"Google client libraries are missing: {exc}. Run: uv sync") from exc

        try:
            credentials = service_account.Credentials.from_service_account_file(
                str(self.credentials_path), scopes=list(SCOPES)
            )
        except (OSError, ValueError) as exc:
            raise DriveError(
                f"Can't read the service-account key at {self.credentials_path}: {exc}. "
                "It must be the JSON key file downloaded from Google Cloud, not an OAuth client file."
            ) from exc
        http = AuthorizedHttp(credentials, http=httplib2.Http(timeout=TIMEOUT_SECONDS))
        return build("drive", "v3", http=http, cache_discovery=False)

    def get_metadata(self, file_id: str) -> DocMeta:
        data = self._execute(self._service.files().get(fileId=file_id, fields=FIELDS))
        if data.get("mimeType") != GOOGLE_DOC_MIME_TYPE:
            raise DriveError(
                f"Drive file {file_id} is not a Google Doc (it is {data.get('mimeType') or 'unknown'}). "
                "GOOGLE_DOC_IDS must point at Google Docs, not uploaded files."
            )
        return DocMeta(
            file_id=data.get("id") or file_id,
            title=data.get("name") or file_id,
            modified_time=data.get("modifiedTime") or "",
        )

    def export_text(self, file_id: str) -> str:
        raw = self._execute(self._service.files().export(fileId=file_id, mimeType=EXPORT_MIME_TYPE))
        if isinstance(raw, bytes):
            text = raw.decode("utf-8", errors="replace")
        else:
            text = str(raw or "")
        text = _strip_image_embeds(text)
        if not text.strip():
            # An emptied Doc is almost always a mistake; keep the old vectors instead of wiping.
            raise DriveError(f"Doc {file_id} is empty, so its old knowledge-base content was kept")
        return text

    @staticmethod
    def _execute(request: Any) -> Any:
        from googleapiclient.errors import HttpError

        try:
            return request.execute(num_retries=2)
        except HttpError as exc:
            status = getattr(exc.resp, "status", "?")
            if status == 404:
                raise DriveError(
                    "Drive returned 404: the Doc was not found, or it is not shared with the service "
                    "account (share it as Viewer and check the Doc id)"
                ) from exc
            if status == 403:
                raise DriveError(
                    "Drive returned 403: the service account has no access, or the Drive API is not "
                    "enabled for this project"
                ) from exc
            reason = getattr(exc, "reason", "") or "no reason given"
            raise DriveError(f"Drive returned HTTP {status}: {reason}") from exc
        except OSError as exc:
            raise DriveError(f"Can't reach Google Drive: {exc}") from exc
