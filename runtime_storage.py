# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""独立发布进程使用的对象存储适配器。"""

import hashlib
import json
import os
import re
import typing
from contextlib import closing
from datetime import (
    datetime,
    timezone,
)
from pathlib import Path

from metadata import const
from runtime_release import (
    Artifact,
    SignedDesktopArtifact,
    Target,
)


class Storage(typing.Protocol):
    """一次发布共享的存储能力，适配器必须校验远端内容并拒绝覆盖并发更新。"""

    def revision(self, key: str) -> str | None:
        """获取当前对象修订标记，仅在对象不存在时返回空值。"""
        ...

    def ensure_archive(self, key: str, path: Path, artifact: Artifact) -> None:
        """写入不可变对象，完整读回并核对字节数及摘要。"""
        ...

    def activate(self, key: str, revision: str | None, document: bytes) -> None:
        """仅在清单未变化时切换稳定版本。"""
        ...


class ReleaseBucket:
    """只使用独立发布凭据，不读取客户端账户或默认云凭据。"""

    def __init__(self, environment: typing.Mapping[str, str]) -> None:
        """限制请求目的地，缺少专用配置时在访问网络前失败。"""
        account, bucket, access, secret = (
            environment.get("RUNTIME_R2_" + name, "").strip()
            for name in ("ACCOUNT_ID", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
        )
        if not re.fullmatch("[a-f0-9]{32}", account) or not bucket or not access or not secret:
            raise ValueError("Missing or invalid RUNTIME_R2_* release configuration")
        try:
            import boto3
            from botocore.config import Config
        except ImportError as error:
            raise RuntimeError("Install requirements-release.txt to upload runtime artifacts") from error
        self.bucket = bucket
        self.client = boto3.client(
            "s3", endpoint_url=f"https://{account}.r2.cloudflarestorage.com", region_name="auto",
            aws_access_key_id=access, aws_secret_access_key=secret,
            config=Config(signature_version="s3v4", request_checksum_calculation="when_required"),
        )

    def revision(self, key: str) -> str | None:
        """只将明确的对象缺失解释为首次发布。"""
        from botocore.exceptions import ClientError

        try:
            result = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        etag = result.get("ETag")
        if not isinstance(etag, str) or not etag:
            raise ValueError("Missing remote revision")
        return etag

    def ensure_archive(self, key: str, path: Path, artifact: Artifact) -> None:
        """首次写入禁止覆盖，重试与首次上传均验证远端实际内容。"""
        if self.revision(key) is None:
            with path.open("rb") as stream:
                self.client.put_object(
                    Bucket=self.bucket, Key=key, Body=stream, ContentLength=artifact.size,
                    ContentType="application/zip", IfNoneMatch="*",
                )
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        sha = hashlib.sha256()
        total = 0
        with closing(response["Body"]) as stream:
            while chunk := stream.read(1024**2):
                total += len(chunk)
                if total > artifact.size:
                    raise ValueError(f"Unexpected archive size: {key}")
                sha.update(chunk)
        if total != artifact.size or sha.hexdigest() != artifact.hash:
            raise ValueError(f"Remote archive verification failed: {key}")

    def activate(self, key: str, revision: str | None, document: bytes) -> None:
        """按读取时的版本条件提交清单，冲突交由发布者检查。"""
        condition = {"IfNoneMatch": "*"} if revision is None else {"IfMatch": revision}
        self.client.put_object(
            Bucket=self.bucket, Key=key, Body=document, ContentType="application/json",
            CacheControl="no-store", **condition,
        )


def publish(releases: list[tuple[Target, Artifact]], storage: Storage | None = None) -> None:
    """整批归档验证成功后，逐个按组件和平台切换清单。"""
    bucket = storage if storage is not None else ReleaseBucket(os.environ)
    pending: list[tuple[str, str | None, bytes]] = []
    for target, artifact in releases:
        prefix = f"runtimes/{target.name}/{target.platform}"
        key = f"{prefix}/stable.json"
        revision = bucket.revision(key)
        archive = f"{prefix}/{target.version}/{artifact.hash}.zip"
        bucket.ensure_archive(archive, target.folder / artifact.filename, artifact)
        notes = "On-demand desktop runtime" if target.name == "cua" else "On-demand tool runtime"
        if isinstance(artifact, SignedDesktopArtifact):
            notes += " (notarized)" if artifact.notarized else " (ad-hoc, not notarized)"
        document = json.dumps({
            "host": const.SERVICE_NAME, "service": target.name, "station": target.station, "arch": artifact.arch,
            "version": target.version, "size": artifact.size, "hash": artifact.hash,
            "published_at": datetime.now(timezone.utc).isoformat(), "notes": notes,
        }, separators=(",", ":")).encode()
        pending.append((key, revision, document))
    for key, revision, document in pending:
        bucket.activate(key, revision, document)
        print(f"Published {key}", flush=True)


if __name__ == '__main__':
    pass
