"""Account and preference operations."""
import re
import uuid
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from ..ai.providers import get_model
from ..models import Interaction, StudySession, User
from ..schemas import LoginRequest, ProfileRequest, RegisterRequest
from ..storage import discard_objects
from .errors import ServiceError
from .media_sources import StoredMedia


def lock_account(db: Session, user_id: int) -> User | None:
    """Serialize credential verification and session changes for this account."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    return db.scalar(select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True))


def register(db: Session, data: RegisterRequest) -> User:
    email = data.email.lower()
    if len(email) > 120:
        raise ServiceError("Email is too long")
    if db.scalar(select(User.id).where(User.username == data.username)) is not None:
        raise ServiceError("Username already taken", 409)
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise ServiceError("Email already registered", 409)
    user = User(username=data.username, email=email, password=generate_password_hash(data.password),
                full_name=data.full_name, avatar_seed=str(uuid.uuid4()))
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ServiceError("Username or email already registered", 409) from None
    return user


def login_account(db: Session, identifier: str) -> User | None:
    user = db.scalar(select(User).where(User.username == identifier))
    if user is None:
        user = db.scalar(select(User).where(User.email == identifier.lower()))
    return user


def authenticate(user: User | None, data: LoginRequest) -> User:
    if user is None:
        raise ServiceError("Invalid credentials", 401)
    if not user.password:
        raise ServiceError("This account uses Google sign-in. Please click 'Continue with Google'.", 401)
    if not check_password_hash(user.password, data.password):
        raise ServiceError("Invalid credentials", 401)
    return user


def update_profile(user: User, data: ProfileRequest):
    # Verify a requested password change before mutating profile fields.
    if data.new_password:
        if len(data.new_password) < 6:
            raise ServiceError("Password too short")
        if not user.password or not check_password_hash(user.password, data.current_password):
            raise ServiceError("Current password incorrect", 401)
        user.password = generate_password_hash(data.new_password)
    if data.full_name:
        user.full_name = data.full_name


def select_model(db: Session, user: User, model_id: str) -> dict:
    model = get_model(model_id)
    if not model:
        raise ServiceError("Unknown model")
    user.pref_model_id = model["id"]
    db.execute(update(StudySession).where(StudySession.user_id == user.id)
               .values(provider=model["provider"], model=model["model"]))
    return model


def stats(db: Session, user_id):
    sessions = select(StudySession).where(StudySession.user_id == user_id)
    total_sessions = db.scalar(select(func.count()).select_from(StudySession).where(StudySession.user_id == user_id))
    total_interactions = db.scalar(select(func.count()).select_from(Interaction).join(StudySession)
                                   .where(StudySession.user_id == user_id))
    recent = db.scalars(sessions.order_by(StudySession.created_at.desc()).limit(3))
    return {
        "total_sessions": total_sessions,
        "total_interactions": total_interactions,
        "recent": [{"sid": row.sid, "topic": row.topic, "category": row.category, "content_type": row.content_type,
                    "date": row.created_at.strftime("%b %d") if row.created_at else ""} for row in recent],
    }


AVATAR_LIMIT = 5 * 1024 * 1024
_AVATAR_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                 ".gif": "image/gif", ".webp": "image/webp"}
_AVATAR_NAME = re.compile(r"[0-9a-f]{32}\.(?:jpe?g|png|gif|webp)")


def avatar_media(name):
    if not _AVATAR_NAME.fullmatch(name):
        raise ServiceError("Not found", 404)
    return StoredMedia(name, _AVATAR_TYPES[Path(name).suffix])


def save_avatar(db: Session, user: User, storage, filename, stream):
    extension = Path(filename or "").suffix.lower()
    if not filename:
        raise ServiceError("No file selected")
    if extension not in _AVATAR_TYPES:
        raise ServiceError("Only JPG, PNG, GIF, WEBP allowed")
    contents = stream.read(AVATAR_LIMIT + 1)
    if len(contents) > AVATAR_LIMIT:
        raise ServiceError("Avatar must be 5 MB or smaller.", 413)
    signatures = {
        ".jpg": contents.startswith(b"\xff\xd8\xff"),
        ".jpeg": contents.startswith(b"\xff\xd8\xff"),
        ".png": contents.startswith(b"\x89PNG\r\n\x1a\n"),
        ".gif": contents.startswith((b"GIF87a", b"GIF89a")),
        ".webp": contents.startswith(b"RIFF") and contents[8:12] == b"WEBP",
    }
    if not signatures[extension]:
        raise ServiceError("Avatar contents do not match the selected image format.", 415)
    user_id = user.id
    db.rollback()
    name = f"{uuid.uuid4().hex}{extension}"
    with NamedTemporaryFile() as candidate:
        candidate.write(contents)
        candidate.flush()
        storage.put_file(name, Path(candidate.name))
    account = lock_account(db, user_id)
    if account is None:
        db.rollback()
        discard_objects(storage, (name,))
        raise ServiceError("Not authenticated", 401)
    old = account.avatar_url or ""
    url = f"avatars/{name}"
    account.avatar_url = url
    # An uncertain commit may have published the new avatar. Preserve it in that case.
    db.commit()
    previous = old.removeprefix("avatars/")
    if old.startswith("avatars/") and _AVATAR_NAME.fullmatch(previous):
        discard_objects(storage, (previous,))
    return url
