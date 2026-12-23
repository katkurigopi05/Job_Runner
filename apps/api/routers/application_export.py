"""One application as the files of a folder. It reads, and writes nothing.

The caller writes the folder, so the API never takes a path from a request.
Loopback only, as every route is (`apps/api/middleware.py`).
"""

from __future__ import annotations

import asyncio
import uuid
from base64 import b64encode

from fastapi import APIRouter, Response

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.core.enums import ErrorCode
from packages.core.models import Application
from packages.core.schemas import ApplicationExportOut, ExportedFileOut
from packages.export.job_folder import load, render
from packages.export.redaction import ExportRefused

router = APIRouter(prefix="/applications", tags=["applications"])


@router.get("/{application_id}/export", response_model=ApplicationExportOut)
async def export_application(
    application_id: uuid.UUID,
    session: SessionDep,
    response: Response,
    include_private: bool = False,
) -> ApplicationExportOut:
    """The files of an export, without the owner's private details unless asked."""
    # Postgres itself refuses a write in this transaction.
    await session.connection(execution_options={"postgresql_readonly": True})
    if await session.get(Application, application_id) is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")
    folder = await load(session, application_id)
    try:
        files = await asyncio.to_thread(render, folder, include_private=include_private)
    except ExportRefused as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    return ApplicationExportOut(
        application_id=application_id,
        include_private=include_private,
        files=[
            ExportedFileOut(name=name, content_base64=b64encode(data).decode())
            for name, data in files.items()
        ],
    )
