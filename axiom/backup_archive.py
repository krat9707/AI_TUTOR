"""Publish and retrieve sealed Axiom archives in a dedicated backup bucket."""

import argparse
import hashlib
import os
import re
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from uuid import uuid4


_ARCHIVE_KEY = re.compile(r"snapshots/axiom-\d{8}T\d{6}Z-[0-9a-f]{32}\.tar\.age")


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def upload(client, bucket, archive):
    with archive.open("rb") as stream:
        if stream.readline(64) != b"age-encryption.org/v1\n":
            raise ValueError("Expected an age-encrypted archive")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    key = f"snapshots/axiom-{stamp}-{uuid4().hex}.tar.age"
    digest = checksum(archive)
    client.upload_file(str(archive), bucket, key,
                       ExtraArgs={"ContentType": "application/octet-stream", "Metadata": {"sha256": digest}})
    stored = client.head_object(Bucket=bucket, Key=key)
    if stored["ContentLength"] != archive.stat().st_size or stored["Metadata"].get("sha256") != digest:
        raise ValueError("Backup metadata or size did not match the uploaded archive")
    return key


def download(client, bucket, key, destination):
    if not _ARCHIVE_KEY.fullmatch(key):
        raise ValueError("Invalid backup object key")
    stored = client.head_object(Bucket=bucket, Key=key)
    expected = stored.get("Metadata", {}).get("sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Backup object has no valid checksum")
    with NamedTemporaryFile(dir=destination.parent) as temporary:
        version = {"VersionId": stored["VersionId"]} if stored.get("VersionId") else None
        client.download_fileobj(bucket, key, temporary, ExtraArgs=version)
        temporary.flush()
        path = Path(temporary.name)
        if path.stat().st_size != stored["ContentLength"] or checksum(path) != expected:
            raise ValueError("Downloaded archive failed the checksum or size check")
        os.link(path, destination)


def main():
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    publish = commands.add_parser("upload")
    publish.add_argument("archive", type=Path)
    fetch = commands.add_parser("download")
    fetch.add_argument("key")
    fetch.add_argument("destination", type=Path)
    commands.add_parser("check")
    args = parser.parse_args()
    bucket = os.getenv("B2_BACKUP_BUCKET", "")
    endpoint = os.getenv("B2_BACKUP_ENDPOINT", "")
    region = os.getenv("AWS_DEFAULT_REGION", "")
    endpoint_url = urlsplit(endpoint)
    if not region and endpoint_url.hostname and endpoint_url.hostname.endswith(".backblazeb2.com"):
        region = endpoint_url.hostname.split(".")[1]
    if (not bucket or endpoint_url.scheme != "https" or not endpoint_url.hostname or not region
            or not os.getenv("AWS_ACCESS_KEY_ID") or not os.getenv("AWS_SECRET_ACCESS_KEY")):
        parser.error("Supply a dedicated backup bucket, HTTPS endpoint, region, and explicit credentials")
    try:
        with closing(boto3.client(
            "s3", endpoint_url=endpoint, region_name=region,
            config=Config(s3={"addressing_style": "path"}, request_checksum_calculation="when_required",
                          response_checksum_validation="when_required"),
        )) as client:
            if args.action == "check":
                client.head_bucket(Bucket=bucket)
            elif args.action == "upload":
                print(upload(client, bucket, args.archive))
            else:
                download(client, bucket, args.key, args.destination)
    except (BotoCoreError, ClientError, OSError, ValueError) as error:
        # SDK messages can include infrastructure details; log only the error category.
        parser.exit(1, f"Backup storage operation failed ({type(error).__name__}).\n")


if __name__ == "__main__":
    main()
