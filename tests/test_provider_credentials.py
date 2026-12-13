"""Verify transcript credential isolation and unreadable-key behavior with fixture data."""

import base64
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cryptography.exceptions import InvalidTag

from axiom.database import Database, database_url
from axiom.migrations import upgrade_database
from axiom.models import SupadataCredential, User
from axiom.services.errors import ServiceError
from axiom.services.provider_credentials import ProviderCredentials, stored_supadata_key


class ProviderCredentialTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.database = Database(database_url(None, root / "fixture.db"))
        self.addCleanup(self.database.close)
        upgrade_database(self.database.engine)
        self.key = base64.urlsafe_b64encode(b"a" * 32).decode()
        self.service = ProviderCredentials(self.key)
        with self.database.transaction() as db:
            self.users = [User(username=f"fixture-{index}", email=f"learner-{index}@example.test", password="fixture")
                          for index in range(2)]
            db.add_all(self.users)

    def test_replacing_key_uses_fresh_ciphertext_bound_to_the_owner(self):
        owner, other = self.users
        with self.database.session() as db:
            self.service.save_supadata(db, owner, {"key": "fixture-secret"})
            first = db.get(SupadataCredential, owner.id).ciphertext
            self.service.save_supadata(db, owner, {"key": "fixture-secret"})
            second = db.get(SupadataCredential, owner.id).ciphertext
            self.assertNotIn(b"fixture-secret", second)
            self.assertNotEqual(first, second)
            self.assertEqual(self.service.read_supadata(owner, second), "fixture-secret")
            with self.assertRaises(InvalidTag):
                self.service.read_supadata(other, second)
            self.assertIsNone(stored_supadata_key(db, other))

    def test_missing_or_wrong_cipher_key_fails_without_exposing_the_credential(self):
        owner = self.users[0]
        with self.database.session() as db:
            with self.assertRaises(ServiceError) as disabled:
                ProviderCredentials("").save_supadata(db, owner, {"key": "fixture-secret"})
            self.assertEqual(disabled.exception.status, 503)
            self.assertIsNone(db.get(SupadataCredential, owner.id))
            self.service.save_supadata(db, owner, {"key": "fixture-secret"})
            wrong = base64.urlsafe_b64encode(b"b" * 32).decode()
            for key in (wrong, ""):
                with patch.dict(os.environ, {"AXIOM_CREDENTIAL_KEY": key}), self.assertRaises(ServiceError) as error:
                    stored_supadata_key(db, owner)
                self.assertEqual(error.exception.code, "USER_KEY_INVALID")
                self.assertNotIn("fixture-secret", str(error.exception))
