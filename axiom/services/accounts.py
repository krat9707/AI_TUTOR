"""Account and preference operations."""
import uuid
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from ..ai.providers import get_model
from ..models import Interaction, StudySession, User
from ..schemas import LoginRequest, ProfileRequest, RegisterRequest
from ..storage import write_bytes_atomically
from .errors import ServiceError


def lookup_account(db: Session, user_id):
    return db.get(User, user_id) if type(user_id) is int and user_id > 0 else None


def account_from_session(db: Session, login_state):
    user_id = login_state.get("user_id")
    if user_id is None:
        return None
    user = lookup_account(db, user_id)
    if user is None:
        login_state.clear()
    return user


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


def sign_in(login_state, user_id):
    login_state.clear()
    login_state["_permanent"] = True
    login_state["user_id"] = user_id


def save_provider_key(db: Session, user: User, data):
    key = data.get("key") if isinstance(data, dict) else None
    if not isinstance(key, str) or not key.strip():
        raise ServiceError("Key cannot be empty")
    if len(key.strip()) > 200:
        raise ServiceError("Key is too long")
    user.supadata_key = key.strip()
    db.commit()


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


def save_avatar(db: Session, user: User, avatar_dir, filename, stream):
    extension = Path(filename or "").suffix.lower()
    if not filename:
        raise ServiceError("No file selected")
    if extension not in {".jpg", ".jpeg", ".png", ".gif", ".webp"}:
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
    directory = Path(avatar_dir)
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{extension}"
    old = db.scalar(select(User.avatar_url).where(User.id == user.id).with_for_update())
    write_bytes_atomically(directory / name, contents)
    user.avatar_url = f"avatars/{name}"
    db.commit()
    if old and old.startswith("avatars/") and old == f"avatars/{Path(old).name}":
        try:
            (directory / Path(old).name).unlink(missing_ok=True)
        except OSError:
            pass
    return user.avatar_url
