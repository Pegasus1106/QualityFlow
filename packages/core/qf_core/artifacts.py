"""Immutable artifact storage (local volume or S3).

Keys embed the content SHA-256, so an attempt can never overwrite another attempt's output.
Loads always verify the digest recorded in the database before deserializing. Only trusted
build output produced by the training worker is ever deserialized; user uploads never are.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Protocol

from .canonical import file_sha256
from .settings import get_settings


class ArtifactIntegrityError(Exception):
    pass


class ArtifactStore(Protocol):
    def put_file(self, local_path: str, key: str) -> str: ...
    def fetch(self, uri: str, expected_sha256: str) -> str: ...
    def exists(self, uri: str) -> bool: ...


class LocalArtifactStore:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, uri: str) -> Path:
        if not uri.startswith("local://"):
            raise ArtifactIntegrityError(f"unsupported artifact URI {uri}")
        p = (self.root / uri.removeprefix("local://")).resolve()
        if self.root not in p.parents:
            raise ArtifactIntegrityError("artifact path escapes the artifact root")
        return p

    def put_file(self, local_path: str, key: str) -> str:
        uri = f"local://{key}"
        dest = self._path(uri)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            # Immutable key already written (same content hash): verify, never overwrite.
            if file_sha256(str(dest)) != file_sha256(local_path):
                raise ArtifactIntegrityError(f"immutable key {key} already holds different content")
            return uri
        fd, tmp = tempfile.mkstemp(dir=dest.parent)
        os.close(fd)
        shutil.copyfile(local_path, tmp)
        os.replace(tmp, dest)
        return uri

    def fetch(self, uri: str, expected_sha256: str) -> str:
        p = self._path(uri)
        if not p.exists():
            raise ArtifactIntegrityError(f"artifact missing: {uri}")
        actual = file_sha256(str(p))
        if actual != expected_sha256:
            raise ArtifactIntegrityError(
                f"artifact digest mismatch for {uri}: expected {expected_sha256[:12]}, got {actual[:12]}"
            )
        return str(p)

    def exists(self, uri: str) -> bool:
        try:
            return self._path(uri).exists()
        except ArtifactIntegrityError:
            return False


class S3ArtifactStore:
    def __init__(self, bucket: str, prefix: str, cache_dir: str):
        import boto3  # optional dependency

        self.s3 = boto3.client("s3")
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)

    def put_file(self, local_path: str, key: str) -> str:
        full = f"{self.prefix}/{key}"
        self.s3.upload_file(local_path, self.bucket, full, ExtraArgs={"ServerSideEncryption": "AES256"})
        return f"s3://{self.bucket}/{full}"

    def fetch(self, uri: str, expected_sha256: str) -> str:
        bucket, _, key = uri.removeprefix("s3://").partition("/")
        dest = self.cache / expected_sha256
        if not dest.exists():
            self.s3.download_file(bucket, key, str(dest))
        if file_sha256(str(dest)) != expected_sha256:
            dest.unlink(missing_ok=True)
            raise ArtifactIntegrityError(f"artifact digest mismatch for {uri}")
        return str(dest)

    def exists(self, uri: str) -> bool:
        bucket, _, key = uri.removeprefix("s3://").partition("/")
        try:
            self.s3.head_object(Bucket=bucket, Key=key)
            return True
        except Exception:  # noqa: BLE001 - botocore ClientError without importing botocore here
            return False


def get_store() -> ArtifactStore:
    s = get_settings()
    if s.artifact_backend == "s3":
        if not s.artifact_s3_bucket:
            raise RuntimeError("QF_ARTIFACT_S3_BUCKET is required for the s3 artifact backend")
        return S3ArtifactStore(s.artifact_s3_bucket, s.artifact_s3_prefix, os.path.join(s.artifact_root, "cache"))
    return LocalArtifactStore(s.artifact_root)


def model_key(tenant_id: str, name: str, version: int, sha256: str, suffix: str) -> str:
    return f"tenants/{tenant_id}/models/{name}/v{version}/{sha256}.{suffix}"
