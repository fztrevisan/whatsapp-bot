"""Refresh the knowledge base from Google Drive, without WhatsApp.

    uv run refresh-kb            # export and re-embed only the Docs whose modifiedTime changed
    uv run refresh-kb --force    # re-export and re-embed every Doc
    uv run refresh-kb -v         # also show info logs (embedding model, Chroma)

Prints one line per Doc and the summary. Doc text is never printed.
"""

from __future__ import annotations

import argparse
import logging
import sys

from bot.config import Settings, env_source
from bot.rag import DocState, RefreshError, RefreshInProgress, refresh_knowledge_base
from bot.rag.drive import DriveError


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh the RAG knowledge base from Google Docs")
    parser.add_argument("--force", action="store_true",
                        help="re-export and re-embed every Doc, even when Drive says it is unchanged")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="show info logs (embedding model, vector store)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(message)s")

    settings = Settings.from_env()  # also loads .env
    print(f"GOOGLE_DOC_IDS from: {env_source('GOOGLE_DOC_IDS')}  |  "
          f"GOOGLE_CREDENTIALS_PATH from: {env_source('GOOGLE_CREDENTIALS_PATH')}  |  "
          f"KB_PERSIST_DIR: {settings.kb_persist_dir}")

    try:
        summary = refresh_knowledge_base(force=args.force, settings=settings)
    except RefreshInProgress as exc:
        print(f"Nothing done: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (RefreshError, DriveError, ValueError) as exc:
        print(f"Refresh failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    for doc in summary.docs:
        detail = ""
        if doc.state is DocState.UPDATED:
            detail = f"{doc.chunks} chunk{'s' if doc.chunks != 1 else ''}"
        elif doc.state is DocState.FAILED:
            detail = doc.reason
        print(f"{doc.category:<10} {doc.state.value:<10} {detail}".rstrip())

    print(f"Done in {summary.duration_s:.1f}s: {summary.updated} updated ({summary.chunks} chunks), "
          f"{summary.unchanged} unchanged, {summary.failed} failed.")
    if summary.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
