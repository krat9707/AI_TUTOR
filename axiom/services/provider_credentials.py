"""Encrypt learner-supplied Supadata keys for the owning account."""

import base64
import binascii
import os
import re
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.dialects import postgresql, sqlite

from ..models import SupadataCredential
from .errors import ServiceError

_KEY_PATTERN = re.compile(r"[!-~]{1,200}\Z")
_VERSION = b"\x01"
_NONCE_SIZE = 12


def _account(user):
    return f"axiom:supadata:v1:{user.id}:{user.uid or ''}".encode()


class ProviderCredentials:
    def __init__(self, encoded_key):
        self.cipher = None
        if encoded_key:
            try:
                key = base64.b64decode(encoded_key, altchars=b"-_", validate=True)
            except (ValueError, binascii.Error):
                raise ValueError("AXIOM_CREDENTIAL_KEY must encode 32 random bytes") from None
            if len(key) != 32:
                raise ValueError("AXIOM_CREDENTIAL_KEY must encode 32 random bytes")
            self.cipher = AESGCM(key)

    def save_supadata(self, db, user, data):
        key = data.get("key") if isinstance(data, dict) else None
        if not isinstance(key, str) or not _KEY_PATTERN.fullmatch(key.strip()):
            raise ServiceError("Enter a Supadata API key between 1 and 200 characters with no spaces.")
        if self.cipher is None:
            raise ServiceError("Saving a personal transcript key is unavailable on this deployment.", 503)

        nonce = secrets.token_bytes(_NONCE_SIZE)
        ciphertext = _VERSION + nonce + self.cipher.encrypt(nonce, key.strip().encode("ascii"), _account(user))
        insert = postgresql.insert if db.get_bind().dialect.name == "postgresql" else sqlite.insert
        query = insert(SupadataCredential).values(user_id=user.id, ciphertext=ciphertext)
        db.execute(query.on_conflict_do_update(index_elements=[SupadataCredential.user_id],
                                               set_={"ciphertext": query.excluded.ciphertext}))
        db.commit()

    def read_supadata(self, user, credential):
        if self.cipher is None or not credential.startswith(_VERSION) or len(credential) <= _NONCE_SIZE + 1:
            raise InvalidTag
        end = _NONCE_SIZE + 1
        return self.cipher.decrypt(credential[1:end], credential[end:], _account(user)).decode("ascii")


def stored_supadata_key(db, user):
    row = db.get(SupadataCredential, user.id)
    if row is None:
        return None
    try:
        return ProviderCredentials(os.getenv("AXIOM_CREDENTIAL_KEY", "")).read_supadata(user, row.ciphertext)
    except (InvalidTag, ValueError):
        raise ServiceError("The saved Supadata key is unavailable. Save it again and retry.", 422, code="USER_KEY_INVALID") from None
