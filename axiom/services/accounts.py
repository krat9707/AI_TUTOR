"""Account and preference operations without Flask request globals."""
import uuid

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from ..ai.providers import get_model
from ..models import StudySession, User
from ..schemas import LoginRequest, ProfileRequest, RegisterRequest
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


def authenticate(db: Session, data: LoginRequest) -> User:
    user = db.scalar(select(User).where(User.username == data.identifier))
    if user is None:
        user = db.scalar(select(User).where(User.email == data.identifier.lower()))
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
