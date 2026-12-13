"""Storage audit behavior on disposable local data and real lease transitions."""

import os
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from uuid import uuid4

from axiom.database import Database, database_url
from axiom.migrations import upgrade_database
from axiom.models import StudySession, User
from axiom.services import jobs
from axiom.storage import LocalObjectStore, SourceSpool
from axiom.storage_audit import audit_storage


class StorageAuditTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.database = Database(database_url(None, root / "fixture.db"))
        self.addCleanup(self.database.close)
        upgrade_database(self.database.engine)
        self.storage = LocalObjectStore(root / "uploads")
        with self.database.transaction() as db:
            owner = User(username="audit", email="audit@example.test", password="fixture")
            pdf = StudySession(sid=str(uuid4()), user=owner, content_type="pdf")
            audio = StudySession(sid=str(uuid4()), user=owner, content_type="audio")
            self.current = f"{pdf.sid}_{uuid4()}_current.pdf"
            pdf.pdf_filename = self.current
            pdf.figures_filename = None
            self.audio = f"{audio.sid}_recording.wav"
            audio.pdf_filename = self.audio
            db.add_all([pdf, audio])
            db.flush()
            self.sid = pdf.sid
            self.study_id = pdf.id
            self.job_id = str(uuid4())
            jobs.enqueue(db, pdf, self.job_id, "lesson.pdf", "a" * 64, 5)
        self.work = jobs.claim(self.database, self.job_id)
        self.running = f"{self.sid}_{self.work.token}_figures.json"
        self.abandoned = f"{self.sid}_{uuid4()}_old.pdf"
        self.staged = SourceSpool.key(self.job_id)
        for key in (self.current, self.audio, self.running, self.abandoned, self.staged):
            self.write(key)

    def write(self, key, data=b"bytes", *, age=48 * 3600):
        path = self.storage.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        timestamp = time() - age
        os.utime(path, (timestamp, timestamp))

    def audit(self, **options):
        return audit_storage(self.database, self.storage, minimum_age=timedelta(days=1), **options)

    def test_inventory_and_bounded_removal_keep_published_running_and_legacy_objects(self):
        legacy = f"{self.sid}_before-migration.pdf"
        recent = f"{self.sid}_{uuid4()}_new.wav"
        unrelated = f"{self.sid}_{uuid4()}_private.txt"
        other_orphan = f"{uuid4()}_{uuid4()}_old.pdf"
        for key in (legacy, unrelated, other_orphan, "transcript_local.txt", "old/backup.pdf"):
            self.write(key)
        self.write(recent, age=600)
        report = self.audit()
        self.assertEqual((report["media_found"], report["inputs_found"], report["orphan_media"]), (2, 1, 2))
        self.assertEqual(report["integrity_errors"], 0)
        self.assertNotIn("keys", report)
        self.storage.stat(self.abandoned)

        report = self.audit(delete_limit=1, show_keys=True)
        self.assertEqual(report["deleted"], 1)
        self.assertEqual(set(report["keys"]["orphan_media"]), {self.abandoned, other_orphan})
        self.assertEqual(self.audit(delete_limit=10)["deleted"], 1)
        self.assertEqual(self.audit(delete_limit=10)["deleted"], 0)
        for key in (self.current, self.audio, self.running, self.staged, legacy, recent, unrelated,
                    "transcript_local.txt", "old/backup.pdf"):
            self.storage.stat(key)

    def test_missing_references_and_corrupt_staged_size_block_deletion(self):
        self.storage.delete(self.current)
        self.write(self.staged, b"truncated data")
        with self.database.transaction() as db:
            db.get(StudySession, self.study_id).figures_filename = self.running
        self.storage.delete(self.running)
        report = self.audit(delete_limit=5, show_keys=True)
        self.assertEqual(set(report["keys"]["missing_media"]), {self.current, self.running})
        self.assertEqual(report["keys"]["input_size_mismatches"], [self.staged])
        self.assertEqual(report["integrity_errors"], 3)
        self.assertEqual(report["deleted"], 0)
        self.assertTrue(report["deletion_blocked"])
        self.storage.stat(self.abandoned)

    def test_a_new_reference_after_inventory_protects_candidate(self):
        stat = self.storage.stat

        def publish_on_recheck(key):
            if key == self.abandoned:
                with self.database.transaction() as db:
                    db.get(StudySession, self.study_id).pdf_filename = key
            return stat(key)

        with patch.object(self.storage, "stat", side_effect=publish_on_recheck):
            report = self.audit(delete_limit=1)
        self.assertEqual((report["deleted"], report["skipped_on_recheck"]), (0, 1))
        self.storage.stat(self.abandoned)
