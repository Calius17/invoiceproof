"""Backfill 768-dimension embeddings for existing extracted records in PostgreSQL."""

from __future__ import annotations

import argparse
import logging

from app.config import get_settings
from app.db import get_session_factory
from app.extraction.client import GoogleGenAIClient
from app.search.embeddings import backfill_missing_embeddings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill 768-dim record embeddings via Gemini.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-embed all extracted records even if an embedding already exists.",
    )
    args = parser.parse_args()

    settings = get_settings()
    client = GoogleGenAIClient(settings)
    session_factory = get_session_factory()
    session = session_factory()
    try:
        updated = backfill_missing_embeddings(session, client, settings, force=args.force)
        print(f"Backfilled {updated} record(s) with {settings.embedding_dimensions}-dim embeddings.")
    finally:
        session.close()


if __name__ == "__main__":
    main()
