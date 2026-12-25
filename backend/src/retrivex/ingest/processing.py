"""Background document processing (F-DOC-08): the `document.process` job.

Moves a document pending -> processing -> ready or failed, and never leaves it `processing` once
no job is working on it: every write holds the job's lease (`queue.lock_lease`). Extraction runs in
a capped child process that dies with the job. A deterministic failure (corrupt file, no text layer,
missing stored file, a resource cap) marks the document `failed` with a user-facing `error` and
completes the job; an unexpected exception marks it `failed` and is re-raised so the queue retries.
No model is called, so there is no `provider`; the extractor is recorded as `metadata.extractor`.
Starting (re)processing deletes the document's stored chunks and recomputes the project counters.
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import anyio
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.ingest import storage
from retrivex.ingest.extraction import Extraction, ExtractionError
from retrivex.ingest.isolated import ExtractionKilledError, Limits, extract_isolated
from retrivex.jobs import queue
from retrivex.jobs.worker import JobCancelledError, JobContext, register
from retrivex.services import chunking_service, project_stats, quota

logger = logging.getLogger(__name__)

JOB_KIND = "document.process"
MISSING_FILE_MESSAGE = "The stored file is missing"
UNEXPECTED_MESSAGE = "Processing failed unexpectedly"
SAVE_MESSAGE = "The extracted text could not be saved"
ABANDONED_MESSAGES = {
    "cancelled": "Processing was cancelled",
    "failed": UNEXPECTED_MESSAGE,
    "stalled": "Processing stopped because the worker stopped responding",
}


@queue.on_abandoned(JOB_KIND)
async def _settle_document(
    session: AsyncSession, job_id: uuid.UUID, payload: dict[str, Any], reason: str
) -> None:
    """The job ended without the handler: fail its document unless another job will do it."""
    try:
        document_id = uuid.UUID(str(payload["document_id"]))
    except (KeyError, ValueError):
        return
    if await queue.has_active_job(
        session, JOB_KIND, "document_id", str(document_id), exclude=job_id
    ):
        return
    await session.execute(
        update(Document)
        .where(Document.id == document_id, Document.status.in_(("pending", "processing")))
        .values(
            status="failed",
            is_processed=False,
            error=ABANDONED_MESSAGES[reason],
            updated_at=datetime.now(UTC),
        )
    )


async def _hold_lease(session: AsyncSession, ctx: JobContext) -> None:
    if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
        raise JobCancelledError(str(ctx.job_id))


async def _mark(ctx: JobContext, document_id: uuid.UUID, **values: Any) -> bool:
    """Set columns on the document in a short transaction. False when the document is gone."""
    async with ctx.sessionmaker() as session:
        await _hold_lease(session, ctx)
        document = await session.get(Document, document_id)
        if document is None:
            return False
        for key, value in values.items():
            setattr(document, key, value)
        document.updated_at = datetime.now(UTC)
        await session.commit()
        return True


async def _store(
    ctx: JobContext, document_id: uuid.UUID, extraction: Extraction, metadata: dict[str, Any]
) -> dict[str, Any]:
    """Keep the text and mark the document ready, or failed when the user has no room for it."""
    async with ctx.sessionmaker() as session:
        # The quota lock comes before the lease and the document row (`services.quota`). The text
        # is already extracted, so a job waits longer for it than a request does.
        await quota.lock_documents(session, ctx.owner_id, wait_seconds=60)
        await _hold_lease(session, ctx)
        document = await session.get(Document, document_id, with_for_update={"key_share": True})
        if document is None:
            return {"document_id": str(document_id), "status": "missing"}
        # The text it already has takes no new room. Measured as new text it could be refused
        # and dropped, as stored text is compressed.
        message = None
        if document.extracted_text != extraction.text:
            message = await quota.text_over_limit(
                session, ctx.settings, ctx.owner_id, document_id, extraction.text
            )
        if message is None:
            document.status = "ready"
            document.is_processed = True
            document.extracted_text = extraction.text
            document.page_count = extraction.page_count
            document.doc_metadata = metadata
        else:
            document.status = "failed"
            document.is_processed = False
            document.extracted_text = None
        document.error = message
        document.updated_at = datetime.now(UTC)
        await session.commit()
    if message is not None:
        return {"document_id": str(document_id), "status": "failed", "error": message}
    return {"document_id": str(document_id), "status": "ready", "chars": len(extraction.text)}


async def _fail(ctx: JobContext, document_id: uuid.UUID, message: str) -> dict[str, Any]:
    await _mark(ctx, document_id, status="failed", is_processed=False, error=message)
    return {"document_id": str(document_id), "status": "failed", "error": message}


async def _extract(settings: Settings, document: Document) -> Extraction:
    path = storage.resolve(settings.upload_dir, document.file_path)
    if not await anyio.Path(path).is_file():
        raise FileNotFoundError(document.file_path)
    return await extract_isolated(
        path, document.file_type, document.original_filename, Limits.from_settings(settings)
    )


@register(JOB_KIND)
async def process_document(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{document_id}`. Returns `{document_id, status[, error]}`."""
    try:
        document_id = uuid.UUID(str(ctx.payload["document_id"]))
    except (KeyError, ValueError) as exc:
        raise ValueError("document.process needs a valid document_id") from exc
    await ctx.raise_if_cancelled()
    async with ctx.sessionmaker() as session:
        await _hold_lease(session, ctx)
        document = await session.get(Document, document_id)
        if document is None:
            return {"document_id": str(document_id), "status": "missing"}
        document.status = "processing"
        document.error = None
        document.is_processed = False
        # Reprocessing may change the text: chunks (and their embeddings) are stale (P09).
        removed = await chunking_service.delete_document_chunks(session, document_id)
        if removed and document.project_id is not None:
            await project_stats.recompute(session, document.project_id)
        await session.commit()
        await session.refresh(document)
        session.expunge(document)
    await ctx.set_progress(10, "Extracting text")
    try:
        try:
            extraction = await ctx.abort_on_cancel(_extract(ctx.settings, document))
        except FileNotFoundError:
            return await _fail(ctx, document_id, MISSING_FILE_MESSAGE)
        except ExtractionError as exc:
            return await _fail(ctx, document_id, str(exc))
        except ValueError:  # storage.resolve refused the key
            return await _fail(ctx, document_id, MISSING_FILE_MESSAGE)
    except JobCancelledError:
        raise
    except ExtractionKilledError as exc:
        await _fail(ctx, document_id, str(exc))  # stays if the last attempt ends the same way
        raise
    except Exception:
        await _fail(ctx, document_id, UNEXPECTED_MESSAGE)
        raise
    await ctx.raise_if_cancelled()
    merged = {**document.doc_metadata, **extraction.metadata}
    try:
        outcome = await _store(ctx, document_id, extraction, merged)
    except JobCancelledError:
        raise
    except Exception:
        await _fail(ctx, document_id, SAVE_MESSAGE)
        raise
    await ctx.set_progress(100, "Done")
    if outcome["status"] == "ready":
        logger.info(
            "document processed",
            extra={"document_id": str(document_id), "chars": len(extraction.text)},
        )
    return outcome
