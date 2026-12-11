"""Transport-independent validated request contracts."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .services.errors import ServiceError


def validate_payload(model, payload):
    try:
        return model.model_validate(payload)
    except ValidationError as error:
        # Return field names only because raw validation errors can contain secrets.
        fields = ", ".join(str(item["loc"][0]) for item in error.errors(include_input=False, include_context=False)
                           if item["loc"])
        raise ServiceError(f"Invalid request fields: {fields}" if fields else "Invalid JSON request") from None


class InputModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Email = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Password = Annotated[str, StringConstraints(min_length=6, max_length=1024)]
LoginPassword = Annotated[str, StringConstraints(min_length=1, max_length=1024)]


class RegisterRequest(InputModel):
    username: Name
    email: Email
    password: Password
    full_name: DisplayName = ""


class LoginRequest(InputModel):
    identifier: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    password: LoginPassword


class ProfileRequest(InputModel):
    full_name: DisplayName = ""
    new_password: Annotated[str, StringConstraints(max_length=1024)] = ""
    current_password: Annotated[str, StringConstraints(max_length=1024)] = ""


class ModelRequest(InputModel):
    model_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class SessionCreateRequest(InputModel):
    topic: Annotated[str, StringConstraints(max_length=200)] = ""
    category: Annotated[str, StringConstraints(max_length=80)] = ""
    knowledge_level: Annotated[str, StringConstraints(max_length=80)] = ""
    learning_goal: str = ""
    time_available: Annotated[str, StringConstraints(max_length=120)] = ""
    learning_style: Annotated[str, StringConstraints(max_length=80)] = ""
    provider: Annotated[str, StringConstraints(max_length=40)] | None = None
    model: Annotated[str, StringConstraints(max_length=80)] | None = None
    content_type: Literal["topic", "chat", "pdf", "text", "audio", "youtube"] = "topic"


class NotesRequest(InputModel):
    notes: str


class ThreadHistory(InputModel):
    role: Literal["user", "assistant"]
    content: str


class ThreadChatRequest(InputModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    thread_name: Annotated[str, StringConstraints(max_length=200)] = "New Chat"
    history: list[ThreadHistory] = Field(default_factory=list)


class ThreadRenameRequest(InputModel):
    name: Annotated[str, StringConstraints(max_length=120)] = "New Chat"
