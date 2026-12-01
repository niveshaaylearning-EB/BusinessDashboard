import asyncio
import gzip
import threading
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session
from app.database import get_db, SessionLocal
from app.models import User, UploadSession, UploadData, AuditLog
from app.schemas import UploadRequest, DataResponse
from app.auth import get_current_user, require_role

router = APIRouter()

UPLOAD_ROLES = ["admin", "operations", "editor"]
KEEP_UPLOADS = 2   # uploads whose full dataset copy is kept (see upload_data)

# In-memory cache of the gzip-compressed /latest response body, keyed by the
# active session id. Gzip-compressing a 200MB+ dataset is CPU-bound and takes
# 5-10+ seconds on its own — without this, every dashboard load pays that cost
# again even though the data hasn't changed since the last upload. Populated
# eagerly right after upload (see below) so subsequent loads are instant;
# recomputed lazily here too in case the process restarted and lost the cache.
_latest_cache = {"session_id": None, "compressed": None}


def _build_compressed_response(session, rows) -> bytes:
    payload = DataResponse(
        rows=rows,
        file_name=session.file_name,
        uploaded_at=session.uploaded_at.isoformat(),
        row_count=session.row_count,
    )
    body = payload.model_dump_json().encode("utf-8")
    return gzip.compress(body, compresslevel=9)


# With the database on AWS, fetching the ~260MB dataset takes a minute or more,
# longer than the dashboard waits. The app warms this cache in the background
# at startup (main.py); the lock makes a request that arrives meanwhile wait for
# that load instead of starting a second download of its own.
_latest_lock = threading.Lock()


def fill_latest_cache(session_id: str):
    """Load an upload's rows into _latest_cache unless already cached. Returns
    (session, rows) when it had to load them, else None. Blocking — call from
    a worker thread."""
    with _latest_lock:
        if _latest_cache["session_id"] == session_id and _latest_cache["compressed"] is not None:
            return None
        db = SessionLocal()
        try:
            session = db.query(UploadSession).filter(UploadSession.id == session_id).first()
            if session is None:
                return None
            data_rec = db.query(UploadData).filter(UploadData.session_id == session_id).first()
            rows = data_rec.rows_json if data_rec else []
            _latest_cache["session_id"] = session_id
            _latest_cache["compressed"] = _build_compressed_response(session, rows)
            return session, rows
        finally:
            db.close()


@router.post("/upload")
async def upload_data(
    request: Request,
    body: UploadRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UPLOAD_ROLES)),
):
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    if len(body.rows) > 500_000:
        raise HTTPException(400, "Row limit exceeded (max 500,000 rows)")

    # Deactivate all previous sessions
    db.query(UploadSession).filter(UploadSession.is_active == True).update({"is_active": False})

    session = UploadSession(
        user_id=current_user.id,
        file_name=body.file_name,
        row_count=len(body.rows),
        is_active=True,
    )
    db.add(session)
    db.flush()  # get session.id before adding child

    db.add(UploadData(session_id=session.id, rows_json=body.rows))

    db.add(AuditLog(
        user_id=current_user.id,
        action="data_upload",
        details={"file_name": body.file_name, "row_count": len(body.rows)},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    ))
    db.commit()
    db.refresh(session)

    # Keep the stored dataset only for the latest KEEP_UPLOADS uploads. Each
    # upload holds a full copy (~260MB), and since uploads are merged on the
    # client the newest copy already contains every row; older copies only
    # filled up the (shared) database. The small upload_sessions records stay,
    # so the upload history (dates, file names, row counts) is kept.
    keep_ids = [s.id for s in db.query(UploadSession.id)
                .order_by(UploadSession.uploaded_at.desc()).limit(KEEP_UPLOADS)]
    db.query(UploadData).filter(UploadData.session_id.notin_(keep_ids)).delete(synchronize_session=False)
    db.commit()

    # Pay the gzip-compression cost once, now, while the uploader already
    # expects some processing time — not on every dashboard load afterward.
    _latest_cache["session_id"] = str(session.id)
    _latest_cache["compressed"] = _build_compressed_response(session, body.rows)

    return {
        "session_id": str(session.id),
        "row_count": len(body.rows),
        "message": "Data uploaded successfully",
    }


@router.get("/latest")
async def get_latest_data(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    session = (
        db.query(UploadSession)
        .filter(UploadSession.is_active == True)
        .order_by(UploadSession.uploaded_at.desc())
        .first()
    )
    if not session:
        return DataResponse(rows=[], file_name="", uploaded_at=None, row_count=0)

    db.add(AuditLog(
        user_id=current_user.id,
        action="data_access",
        details={"file_name": session.file_name, "row_count": session.row_count},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    ))
    db.commit()

    if _latest_cache["session_id"] != str(session.id) or _latest_cache["compressed"] is None:
        # Cache miss (e.g. process just restarted) — compute once and cache it
        # for every subsequent request until the next upload replaces it. Off
        # the event loop, so other requests (login etc.) aren't stalled meanwhile.
        await asyncio.to_thread(fill_latest_cache, str(session.id))

    return Response(
        content=_latest_cache["compressed"],
        media_type="application/json",
        headers={"Content-Encoding": "gzip"},
    )
