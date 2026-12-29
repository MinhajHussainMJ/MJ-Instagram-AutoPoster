from __future__ import annotations

import hmac
import secrets
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import (
    InstagramAccount as InstagramAccountRow,
    Post,
    PublishingSettings,
    SessionLocal,
    User,
    engine,
    get_db,
    init_db,
    media_path,
)
from app.domain import parse_captions, prepare_jpeg, retry_delay_seconds, token_needs_refresh, validate_queue_order
from app.instagram import InstagramAccount, InstagramError, MetaGraphClient
from app.scheduling import PAKISTAN_TZ, PostStatus, next_scheduled_at, scheduled_at_utc
from app.security import create_access_token, current_user, decrypt_token, hash_password, verify_password


settings = get_settings()
app = FastAPI(title="MJ Instagram AutoPoster API", version="1.0.0")
allowed_origins = [origin.strip().rstrip("/") for origin in settings.frontend_origin.split(",") if origin.strip()]
for origin in tuple(allowed_origins):
    parsed_origin = urlsplit(origin)
    if parsed_origin.scheme == "http" and parsed_origin.hostname in {"localhost", "127.0.0.1"}:
        local_alias = "127.0.0.1" if parsed_origin.hostname == "localhost" else "localhost"
        host = f"{local_alias}:{parsed_origin.port}" if parsed_origin.port else local_alias
        allowed_origins.append(f"http://{host}")
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Cron-Secret"],
)
app.mount("/media", StaticFiles(directory=str(media_path)), name="media")


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=200)


class SettingsUpdate(BaseModel):
    total_posts: int = Field(ge=0)
    frequency: Literal["daily", "custom"] = "daily"
    interval_days: int = Field(default=1, ge=1, le=365)
    publishing_time: time = time(8, 0)
    first_date: date
    end_date: date | None = None
    enabled: bool = False

    @model_validator(mode="after")
    def validate_dates(self) -> SettingsUpdate:
        if self.end_date is not None and self.end_date < self.first_date:
            raise ValueError("End date must be on or after the first publishing date")
        if self.frequency == "daily":
            self.interval_days = 1
        return self


class CaptionUpdate(BaseModel):
    caption: str = Field(max_length=2200)


class QueueOrder(BaseModel):
    post_ids: list[str]


@app.on_event("startup")
def startup() -> None:
    init_db()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    aware = _aware(value)
    return aware.isoformat() if aware else None


def _get_settings(db: Session, user_id: str) -> PublishingSettings:
    row = db.get(PublishingSettings, user_id)
    if row:
        return row
    row = PublishingSettings(
        user_id=user_id,
        first_date=datetime.now(PAKISTAN_TZ).date() + timedelta(days=1),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _settings_dict(row: PublishingSettings) -> dict:
    return {
        "enabled": row.enabled,
        "total_posts": row.total_posts,
        "frequency": row.frequency,
        "interval_days": row.interval_days,
        "publishing_time": row.publishing_time.strftime("%H:%M"),
        "first_date": row.first_date.isoformat(),
        "end_date": row.end_date.isoformat() if row.end_date else None,
        "published_count": row.published_count,
        "next_run_at": _iso(row.next_run_at),
    }


def _post_dict(row: Post) -> dict:
    return {
        "id": row.id,
        "storage_path": row.storage_path,
        "image_url": row.image_url,
        "caption": row.caption,
        "queue_position": row.queue_position,
        "scheduled_at": _iso(row.scheduled_at),
        "status": row.status,
        "instagram_media_id": row.instagram_media_id,
        "published_at": _iso(row.published_at),
        "error_details": row.error_details,
        "retry_blocked": row.retry_blocked,
        "attempt_count": row.attempt_count,
        "next_retry_at": _iso(row.next_retry_at),
        "created_at": _iso(row.created_at),
    }


def _schedule_datetime(first_date: date, publishing_time: time, index: int, interval_days: int) -> datetime:
    scheduled = next_scheduled_at(first_date, publishing_time, index, interval_days)
    if scheduled is None:
        raise ValueError("Unable to calculate scheduled time")
    return scheduled


def _schedule_queue(db: Session, user_id: str, config: PublishingSettings) -> None:
    rows = db.scalars(
        select(Post).where(Post.user_id == user_id).order_by(Post.queue_position)
    ).all()
    upcoming_index = config.published_count
    for row in rows:
        if row.status == PostStatus.PUBLISHED:
            continue
        scheduled = _schedule_datetime(config.first_date, config.publishing_time, upcoming_index, config.interval_days)
        if row.status in (PostStatus.PENDING, PostStatus.SCHEDULED, PostStatus.FAILED):
            row.scheduled_at = scheduled_at_utc(scheduled)
            if row.status == PostStatus.PENDING:
                row.status = PostStatus.SCHEDULED
            row.updated_at = _now()
        upcoming_index += 1


def _schedule_index(first_date: date, publishing_time: time, post_number: int, interval_days: int) -> datetime:
    return _schedule_datetime(first_date, publishing_time, post_number, interval_days)


def _safe_media_path(storage_path: str) -> Path:
    root = media_path.resolve()
    target = (root / storage_path).resolve()
    if root not in target.parents:
        raise ValueError("Invalid media path")
    return target


def _pause_if_queue_empty(db: Session, user_id: str) -> None:
    remaining = db.scalar(select(func.count(Post.id)).where(
        Post.user_id == user_id,
        Post.status != PostStatus.PUBLISHED,
    )) or 0
    if remaining == 0:
        config = _get_settings(db, user_id)
        config.enabled = False
        config.next_run_at = None
        config.updated_at = _now()


def _token_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.oauth_state_secret, salt="meta-instagram-oauth")


def _graph_client() -> MetaGraphClient:
    if not settings.meta_app_id or not settings.meta_app_secret:
        raise HTTPException(status_code=503, detail="Meta app credentials are not configured")
    return MetaGraphClient(settings.meta_app_id, settings.meta_app_secret, settings.meta_api_version)


def _auth_response(user: User) -> dict:
    return {
        "access_token": create_access_token(user.id),
        "token_type": "bearer",
        "expires_in": 43200,
        "user": {"id": user.id, "email": user.email},
    }


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/auth/register", status_code=201)
def register(body: Credentials, db: Session = Depends(get_db)) -> dict:
    if not settings.signup_enabled:
        raise HTTPException(status_code=403, detail="New account registration is disabled")
    email = body.email.strip().lower()
    if "@" not in email or email.startswith("@") or email.endswith("@"):
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    user = User(email=email, password_hash=hash_password(body.password))
    db.add(user)
    try:
        db.flush()
        db.add(PublishingSettings(
            user_id=user.id,
            first_date=datetime.now(PAKISTAN_TZ).date() + timedelta(days=1),
        ))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="An account with this email already exists") from None
    db.refresh(user)
    return _auth_response(user)


@app.post("/api/auth/login")
def login(body: Credentials, db: Session = Depends(get_db)) -> dict:
    email = body.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Email or password is incorrect")
    return _auth_response(user)


@app.get("/api/auth/me")
def auth_me(user: Annotated[User, Depends(current_user)]) -> dict:
    return {"id": user.id, "email": user.email}


@app.get("/api/dashboard")
def dashboard(user: Annotated[User, Depends(current_user)], db: Session = Depends(get_db)) -> dict:
    config = _get_settings(db, user.id)
    posts = db.scalars(select(Post).where(Post.user_id == user.id)).all()
    account = db.get(InstagramAccountRow, user.id)
    published = sum(post.status == PostStatus.PUBLISHED for post in posts)
    upcoming = sorted(
        (post for post in posts if post.status in (PostStatus.PENDING, PostStatus.SCHEDULED)),
        key=lambda post: _aware(post.scheduled_at),
    )
    return {
        "uploaded_count": len(posts),
        "published_count": published,
        "pending_count": sum(post.status in (PostStatus.PENDING, PostStatus.SCHEDULED) for post in posts),
        "failed_count": sum(post.status == PostStatus.FAILED for post in posts),
        "remaining_count": max(0, config.total_posts - published),
        "next_scheduled_at": _iso(upcoming[0].scheduled_at) if upcoming else None,
        "automation_enabled": config.enabled,
        "settings": _settings_dict(config),
        "instagram_account": {
            "instagram_user_id": account.instagram_user_id,
            "username": account.username,
            "token_expires_at": _iso(account.token_expires_at),
        } if account else None,
    }


@app.get("/api/posts")
def list_posts(user: Annotated[User, Depends(current_user)], db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(
        select(Post).where(Post.user_id == user.id).order_by(Post.queue_position)
    ).all()
    return [_post_dict(row) for row in rows]


@app.patch("/api/settings")
def update_settings(
    body: SettingsUpdate,
    user: Annotated[User, Depends(current_user)],
    db: Session = Depends(get_db),
) -> dict:
    config = _get_settings(db, user.id)
    account = db.get(InstagramAccountRow, user.id)
    if body.enabled and account is None:
        raise HTTPException(status_code=409, detail="Connect an Instagram Business account before enabling automation")
    published = config.published_count
    interval_days = body.interval_days if body.frequency == "custom" else 1
    next_run = next_scheduled_at(body.first_date, body.publishing_time, published, interval_days, body.end_date)
    enabled = body.enabled and body.total_posts > published and next_run is not None
    if enabled and scheduled_at_utc(next_run) <= _now():
        raise HTTPException(status_code=422, detail="Choose a first publishing time in the future; uploads never publish immediately")
    config.enabled = enabled
    config.total_posts = body.total_posts
    config.frequency = body.frequency
    config.interval_days = interval_days
    config.publishing_time = body.publishing_time
    config.first_date = body.first_date
    config.end_date = body.end_date
    config.next_run_at = scheduled_at_utc(next_run) if enabled and next_run else None
    config.updated_at = _now()
    _schedule_queue(db, user.id, config)
    db.commit()
    db.refresh(config)
    return _settings_dict(config)


async def _jpeg_bytes(upload: UploadFile) -> bytes:
    maximum = settings.max_image_size_mb * 1024 * 1024
    raw = await upload.read(maximum + 1)
    if not raw or len(raw) > maximum:
        raise HTTPException(status_code=413, detail=f"Each image must be under {settings.max_image_size_mb} MB")
    try:
        return prepare_jpeg(raw, maximum)
    except ValueError as error:
        raise HTTPException(status_code=415, detail=str(error)) from error


@app.post("/api/posts/upload", status_code=201)
async def upload_posts(
    user: Annotated[User, Depends(current_user)],
    db: Session = Depends(get_db),
    files: Annotated[list[UploadFile], File()] = [],
    captions: Annotated[str, Form()] = "[]",
) -> list[dict]:
    if not files:
        raise HTTPException(status_code=400, detail="Select at least one image")
    try:
        caption_list = parse_captions(captions, len(files))
        converted = [await _jpeg_bytes(upload) for upload in files]
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    config = _get_settings(db, user.id)
    maximum_position = db.scalar(select(func.max(Post.queue_position)).where(Post.user_id == user.id)) or 0
    active_count = db.scalar(
        select(func.count(Post.id)).where(Post.user_id == user.id, Post.status != PostStatus.PUBLISHED)
    ) or 0
    created: list[Post] = []
    paths: list[Path] = []
    try:
        for index, (image_data, caption) in enumerate(zip(converted, caption_list, strict=True)):
            post_id = str(uuid4())
            storage_path = f"{user.id}/{post_id}.jpg"
            target = _safe_media_path(storage_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(image_data)
            paths.append(target)
            scheduled = _schedule_index(
                config.first_date,
                config.publishing_time,
                config.published_count + active_count + index,
                config.interval_days,
            )
            row = Post(
                id=post_id,
                user_id=user.id,
                storage_path=storage_path,
                image_url=f"{settings.public_api_url.rstrip('/')}/media/{storage_path}",
                caption=caption,
                queue_position=maximum_position + index + 1,
                scheduled_at=scheduled_at_utc(scheduled),
                status=PostStatus.SCHEDULED if config.total_posts else PostStatus.PENDING,
            )
            db.add(row)
            created.append(row)
        db.commit()
    except Exception as error:
        db.rollback()
        for path in paths:
            path.unlink(missing_ok=True)
        if isinstance(error, HTTPException):
            raise
        raise HTTPException(status_code=500, detail="Could not save the complete upload batch") from error
    for row in created:
        db.refresh(row)
    return [_post_dict(row) for row in created]


@app.patch("/api/posts/{post_id}")
def update_caption(
    post_id: str,
    body: CaptionUpdate,
    user: Annotated[User, Depends(current_user)],
    db: Session = Depends(get_db),
) -> dict:
    row = db.scalar(select(Post).where(
        Post.id == post_id,
        Post.user_id == user.id,
        Post.status.in_([PostStatus.PENDING, PostStatus.SCHEDULED, PostStatus.FAILED]),
    ))
    if row is None:
        raise HTTPException(status_code=404, detail="Editable post not found")
    row.caption = body.caption
    row.updated_at = _now()
    db.commit()
    db.refresh(row)
    return _post_dict(row)


@app.delete("/api/posts/{post_id}", status_code=204, response_class=Response)
def delete_post(
    post_id: str,
    user: Annotated[User, Depends(current_user)],
    db: Session = Depends(get_db),
) -> Response:
    row = db.scalar(select(Post).where(Post.id == post_id, Post.user_id == user.id))
    if row is None or row.status in (PostStatus.PUBLISHED, PostStatus.PUBLISHING):
        raise HTTPException(status_code=404, detail="Deletable post not found")
    file_path = _safe_media_path(row.storage_path)
    db.delete(row)
    _pause_if_queue_empty(db, user.id)
    db.commit()
    file_path.unlink(missing_ok=True)
    return Response(status_code=204)


@app.put("/api/posts/order")
def reorder_posts(
    body: QueueOrder,
    user: Annotated[User, Depends(current_user)],
    db: Session = Depends(get_db),
) -> list[dict]:
    rows = db.scalars(select(Post).where(Post.user_id == user.id).order_by(Post.queue_position)).all()
    existing_ids = [row.id for row in rows]
    if not validate_queue_order(existing_ids, body.post_ids):
        raise HTTPException(status_code=422, detail="Queue order must include every post exactly once")
    by_id = {row.id: row for row in rows}
    for index, row in enumerate(rows, start=1):
        row.queue_position = -index
    db.flush()
    ordered = [by_id[post_id] for post_id in body.post_ids]
    for index, row in enumerate(ordered, start=1):
        row.queue_position = index
    _schedule_queue(db, user.id, _get_settings(db, user.id))
    db.commit()
    return [_post_dict(row) for row in ordered]


@app.post("/api/posts/{post_id}/retry")
def retry_post(
    post_id: str,
    user: Annotated[User, Depends(current_user)],
    db: Session = Depends(get_db),
) -> dict:
    row = db.scalar(select(Post).where(Post.id == post_id, Post.user_id == user.id))
    if row is None or row.status != PostStatus.FAILED or row.retry_blocked:
        raise HTTPException(status_code=409, detail="This post cannot be retried safely")
    row.status = PostStatus.SCHEDULED
    row.error_details = None
    row.next_retry_at = None
    row.retry_blocked = False
    row.attempt_count = 0
    row.updated_at = _now()
    config = db.get(PublishingSettings, user.id)
    if config and config.next_run_at and _aware(config.next_run_at) <= _now():
        config.last_claimed_local_date = None
    db.commit()
    db.refresh(row)
    return _post_dict(row)


@app.get("/api/instagram/connect")
def instagram_connect(user: Annotated[User, Depends(current_user)]) -> dict[str, str]:
    if not settings.meta_app_id or not settings.meta_redirect_uri:
        raise HTTPException(status_code=503, detail="Meta OAuth is not configured")
    state = _token_serializer().dumps({"user_id": user.id, "nonce": secrets.token_urlsafe(16)})
    scopes = ",".join(MetaGraphClient.required_scopes)
    authorization_url = f"https://www.facebook.com/{settings.meta_api_version}/dialog/oauth"
    params = httpx.QueryParams({
        "client_id": settings.meta_app_id,
        "redirect_uri": settings.meta_redirect_uri,
        "response_type": "code",
        "scope": scopes,
        "state": state,
    })
    return {"authorization_url": f"{authorization_url}?{params}"}


@app.get("/api/instagram/callback")
async def instagram_callback(code: str, state: str, db: Session = Depends(get_db)) -> RedirectResponse:
    if not settings.meta_redirect_uri:
        raise HTTPException(status_code=503, detail="Meta OAuth is not configured")
    try:
        identity = _token_serializer().loads(state, max_age=600)
    except BadSignature:
        raise HTTPException(status_code=400, detail="OAuth state is invalid or expired") from None
    user = db.get(User, identity.get("user_id"))
    if user is None:
        raise HTTPException(status_code=400, detail="OAuth account is no longer available")
    graph = _graph_client()
    short_token, _ = await graph.exchange_code(code, settings.meta_redirect_uri)
    long_token, expires_in = await graph.exchange_long_lived_token(short_token)
    account = await graph.discover_business_account(long_token, expires_in)
    row = db.get(InstagramAccountRow, user.id) or InstagramAccountRow(user_id=user.id)
    row.instagram_user_id = account.instagram_user_id
    row.username = account.username
    row.page_id = account.page_id
    row.encrypted_access_token = encrypt_token(account.access_token)
    row.encrypted_user_access_token = encrypt_token(long_token)
    row.token_expires_at = account.expires_at
    row.updated_at = _now()
    db.add(row)
    db.commit()
    return RedirectResponse(f"{settings.frontend_origin}/settings?instagram=connected", status_code=303)


async def _refresh_account(db: Session, row: InstagramAccountRow, graph: MetaGraphClient) -> InstagramAccountRow:
    expiry = _aware(row.token_expires_at)
    if not token_needs_refresh(expiry):
        return row
    try:
        new_user_token, expires_in = await graph.exchange_long_lived_token(decrypt_token(row.encrypted_user_access_token))
        refreshed = await graph.discover_business_account(new_user_token, expires_in)
    except InstagramError as error:
        raise InstagramError("Instagram authorization expired; reconnect the account before publishing") from error
    row.encrypted_access_token = encrypt_token(refreshed.access_token)
    row.encrypted_user_access_token = encrypt_token(new_user_token)
    row.token_expires_at = refreshed.expires_at
    row.updated_at = _now()
    db.commit()
    return row


def _claim_next_post(now: datetime) -> dict | None:
    local_today = now.astimezone(PAKISTAN_TZ).date().isoformat()
    now_text = now.isoformat()
    with engine.connect() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        claimed = connection.execute(text("""
            SELECT p.id, p.user_id, p.image_url, p.caption, p.attempt_count,
                   p.next_retry_at, p.status AS previous_status,
                   s.last_claimed_local_date AS previous_claimed_date
              FROM posts AS p
              JOIN publishing_settings AS s ON s.user_id = p.user_id
              JOIN instagram_accounts AS a ON a.user_id = p.user_id
             WHERE s.enabled = 1
               AND s.total_posts > s.published_count
               AND (s.end_date IS NULL OR s.end_date >= :today)
               AND s.next_run_at IS NOT NULL
               AND julianday(s.next_run_at) <= julianday(:now)
               AND (
                    (p.status = 'scheduled' AND julianday(p.scheduled_at) <= julianday(:now))
                    OR (p.status = 'failed' AND p.retry_blocked = 0 AND p.attempt_count < 5
                        AND p.next_retry_at IS NOT NULL AND julianday(p.next_retry_at) <= julianday(:now))
               )
               AND (s.last_claimed_local_date IS NULL OR s.last_claimed_local_date != :today OR p.status = 'failed')
             ORDER BY s.next_run_at, p.queue_position
             LIMIT 1
        """), {"today": local_today, "now": now_text}).mappings().first()
        if claimed is None:
            connection.execute(text("""
                UPDATE publishing_settings SET enabled = 0, next_run_at = NULL
                 WHERE enabled = 1 AND end_date IS NOT NULL AND end_date < :today
            """), {"today": local_today})
            connection.execute(text("""
                UPDATE publishing_settings SET enabled = 0, next_run_at = NULL
                 WHERE enabled = 1 AND NOT EXISTS (
                    SELECT 1 FROM posts AS queued
                     WHERE queued.user_id = publishing_settings.user_id
                       AND queued.status != 'published'
                 )
            """))
            connection.commit()
            return None
        claim = dict(claimed)
        connection.execute(text("""
            UPDATE posts SET status = 'publishing', attempt_count = attempt_count + 1,
                   claimed_at = :now, next_retry_at = NULL, updated_at = :now
             WHERE id = :post_id
        """), {"now": now_text, "post_id": claim["id"]})
        connection.execute(text("""
            UPDATE publishing_settings SET last_claimed_local_date = :today, updated_at = :now
             WHERE user_id = :user_id
        """), {"today": local_today, "now": now_text, "user_id": claim["user_id"]})
        connection.commit()
        return claim


def _release_dry_run(claim: dict) -> None:
    with engine.begin() as connection:
        connection.execute(text("""
            UPDATE posts SET status = :status, attempt_count = :attempts,
                next_retry_at = :retry_at, claimed_at = NULL
             WHERE id = :post_id
        """), {
            "status": claim["previous_status"],
            "attempts": claim["attempt_count"],
            "retry_at": claim["next_retry_at"],
            "post_id": claim["id"],
        })
        connection.execute(text("""
            UPDATE publishing_settings SET last_claimed_local_date = :claimed_date
             WHERE user_id = :user_id
        """), {"claimed_date": claim["previous_claimed_date"], "user_id": claim["user_id"]})


async def _notify_failure(post_id: str, error_details: str) -> None:
    if not settings.resend_api_key or not settings.resend_from_email or not settings.notification_email:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {settings.resend_api_key}"},
                json={
                    "from": settings.resend_from_email,
                    "to": [settings.notification_email],
                    "subject": "MJ Instagram AutoPoster: publishing failed",
                    "text": f"Post {post_id} failed. Review the publishing history.\n\n{error_details}",
                },
            )
    except httpx.HTTPError:
        return


@app.post("/internal/cron/publish")
async def run_publishing_cron(
    x_cron_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not x_cron_secret or not hmac.compare_digest(x_cron_secret, settings.cron_secret):
        raise HTTPException(status_code=401, detail="Unauthorized cron request")
    now = _now()
    claim = _claim_next_post(now)
    if claim is None:
        return {"result": "nothing_due"}
    if settings.instagram_test_mode:
        _release_dry_run(claim)
        return {"result": "dry_run", "post_id": claim["id"]}

    db = SessionLocal()
    try:
        account_row = db.get(InstagramAccountRow, claim["user_id"])
        if account_row is None:
            raise InstagramError("Instagram account is disconnected")
        graph = _graph_client()
        account_row = await _refresh_account(db, account_row, graph)
        account = InstagramAccount(
            instagram_user_id=account_row.instagram_user_id,
            username=account_row.username,
            page_id=account_row.page_id,
            access_token=decrypt_token(account_row.encrypted_access_token),
            expires_at=_aware(account_row.token_expires_at),
        )
        result = await graph.publish(account, claim["image_url"], claim["caption"])
        post = db.get(Post, claim["id"])
        config = db.get(PublishingSettings, claim["user_id"])
        if post is None or config is None:
            raise RuntimeError("Claimed post or settings disappeared")
        published_at = _now()
        post.status = PostStatus.PUBLISHED
        post.instagram_media_id = result["media_id"]
        post.published_at = published_at
        post.error_details = None
        post.retry_blocked = False
        post.updated_at = published_at
        config.published_count += 1
        next_run = next_scheduled_at(
            config.first_date,
            config.publishing_time,
            config.published_count,
            config.interval_days,
            config.end_date,
        )
        config.enabled = config.enabled and config.published_count < config.total_posts and next_run is not None
        config.next_run_at = scheduled_at_utc(next_run) if config.enabled and next_run else None
        config.updated_at = published_at
        db.commit()
        return {"result": "published", "post_id": post.id, "media_id": result["media_id"]}
    except InstagramError as error:
        db.rollback()
        post = db.get(Post, claim["id"])
        if post:
            post.status = PostStatus.FAILED
            post.error_details = str(error)
            post.retry_blocked = error.ambiguous
            post.next_retry_at = _now() + timedelta(seconds=retry_delay_seconds(max(post.attempt_count, 1))) if error.retryable and not error.ambiguous else None
            post.updated_at = _now()
            db.commit()
            await _notify_failure(post.id, post.error_details)
        return {"result": "failed", "post_id": claim["id"], "retry_blocked": error.ambiguous}
    except Exception as error:
        db.rollback()
        post = db.get(Post, claim["id"])
        if post:
            post.status = PostStatus.FAILED
            post.error_details = f"Unexpected publishing error: {error}"
            post.retry_blocked = True
            post.next_retry_at = None
            post.updated_at = _now()
            db.commit()
            await _notify_failure(post.id, post.error_details)
        return {"result": "failed", "post_id": claim["id"], "retry_blocked": True}
    finally:
        db.close()
