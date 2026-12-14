"""S3-compatible implementation of Axiom's private object store."""

import hashlib

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .storage import ObjectInfo, StorageUnavailable, _key


class _ObjectBody:
    def __init__(self, body, errors):
        self.body = body
        self.errors = errors

    def read(self, size=None):
        try:
            return self.body.read(size)
        except self.errors:
            raise StorageUnavailable("S3 download interrupted") from None

    def close(self):
        self.body.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class S3ObjectStore:
    def __init__(self, bucket, *, prefix, endpoint_url=None, client=None, write_engine=None):
        try:
            import boto3
            from botocore.config import Config
            from botocore.exceptions import BotoCoreError, ClientError
        except ImportError:
            raise RuntimeError("Install the S3 extra with poetry install -E s3") from None
        self.bucket = bucket
        self.prefix = _key(prefix.strip("/")) + "/"
        if write_engine is not None and write_engine.dialect.name != "postgresql":
            raise RuntimeError("PostgreSQL-coordinated bucket writes require PostgreSQL")
        self.write_engine = write_engine
        self._client_errors = (BotoCoreError, ClientError)
        self.client = client if client is not None else boto3.client(
            "s3", endpoint_url=endpoint_url, config=Config(
                connect_timeout=5, read_timeout=30, retries={"mode": "standard", "total_max_attempts": 3},
                s3={"addressing_style": "path"} if endpoint_url else None,
            ),
        )

    def _location(self, key):
        return {"Bucket": self.bucket, "Key": self.prefix + _key(key)}

    def _call(self, method, **kwargs):
        try:
            return method(**kwargs)
        except self._client_errors as error:
            response = getattr(error, "response", None) or {}
            code = response.get("Error", {}).get("Code")
            if code in {"404", "NotFound", "NoSuchKey"}:
                raise FileNotFoundError(kwargs.get("Key", "")) from None
            if code in {"412", "PreconditionFailed"} and kwargs.get("IfNoneMatch") == "*":
                raise FileExistsError(kwargs["Key"]) from None
            raise StorageUnavailable("S3 request failed") from None

    def local_path(self, key):
        return None

    def put_file(self, key, source):
        if self.write_engine is not None:
            self._put_with_database_lock(key, source)
            return
        with source.open("rb") as body:
            self._call(self.client.put_object, **self._location(key), Body=body,
                       ContentLength=source.stat().st_size, IfNoneMatch="*")

    def _put_with_database_lock(self, key, source):
        # Every writer for this bucket prefix must share the same PostgreSQL database.
        object_key = self._location(key)["Key"]
        identity = f"axiom:bucket-write:{self.bucket}/{object_key}".encode()
        lock_id = int.from_bytes(hashlib.sha256(identity).digest()[:8], "big", signed=True)
        try:
            with self.write_engine.begin() as connection:
                locked = connection.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock_id})
                if not locked:
                    raise StorageUnavailable("Another writer is publishing this object")
                try:
                    self.stat(key)
                except FileNotFoundError:
                    pass
                else:
                    raise FileExistsError(object_key)
                with source.open("rb") as body:
                    self._call(self.client.put_object, **self._location(key), Body=body,
                               ContentLength=source.stat().st_size)
        except SQLAlchemyError:
            raise StorageUnavailable("Could not coordinate bucket write") from None

    def stat(self, key):
        result = self._call(self.client.head_object, **self._location(key))
        return ObjectInfo(result["ContentLength"], result["LastModified"], result.get("ETag", ""))

    def open(self, key, *, byte_range=None, etag=""):
        options = self._location(key)
        if byte_range is not None:
            options["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        if etag:
            options["IfMatch"] = etag
        result = self._call(self.client.get_object, **options)
        body = _ObjectBody(result["Body"], self._client_errors)
        if byte_range is not None:
            first, last = byte_range
            if (result.get("ContentLength") != last - first + 1
                    or not result.get("ContentRange", "").startswith(f"bytes {first}-{last}/")):
                body.close()
                raise StorageUnavailable("S3 returned an unexpected byte range")
        return body

    def delete(self, key):
        self._call(self.client.delete_object, **self._location(key))

    def listed(self, prefix):
        folder = self.prefix + _key(prefix.rstrip("/")) + "/" if prefix else self.prefix
        options = {"Bucket": self.bucket, "Prefix": folder, "MaxKeys": 200}
        if not prefix:
            options["Delimiter"] = "/"
        while True:
            result = self._call(self.client.list_objects_v2, **options)
            for obj in result.get("Contents", []):
                yield obj["Key"].removeprefix(self.prefix), obj["LastModified"]
            if not result.get("IsTruncated"):
                return
            options["ContinuationToken"] = result["NextContinuationToken"]

    def close(self):
        self.client.close()
