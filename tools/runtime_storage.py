# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""独立发布进程使用的对象存储适配器。"""

import argparse
import hashlib
import json
import os
import re
import sys
import typing
from contextlib import closing
from datetime import (
    datetime,
    timezone,
)
from pathlib import Path

from pydantic import (
    Field,
    TypeAdapter,
)

from metadata import const
from sidecars.helix.utilities import const as service
from tools.runtime_release import (
    CUA_VERSION,
    PLATFORMS,
    Artifact,
    Member,
    SignedDesktopArtifact,
    Target,
    validate,
)


class Storage(typing.Protocol):
    """一次发布共享的存储能力，适配器必须校验远端内容并拒绝覆盖并发更新。"""

    def revision(self, key: str) -> str | None:
        """获取当前对象修订标记，仅在对象不存在时返回空值。"""
        ...

    def ensure_archive(self, key: str, path: Path, artifact: Artifact) -> None:
        """写入不可变对象，完整读回并核对字节数及摘要。"""
        ...

    def verify_version(self, prefix: str, digest: str, *, bind: bool) -> None:
        """核对版本目录已有归档，在切换稳定清单前以条件写入绑定唯一摘要。"""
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
            raise RuntimeError("Install requirements.txt to upload runtime artifacts") from error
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

    def verify_version(self, prefix: str, digest: str, *, bind: bool) -> None:
        """保护已有版本目录，并用原子创建的记录阻止并发发布替换内容。"""
        key = f"{prefix}/version.json"
        if self.revision(key) is not None:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            with closing(response["Body"]) as stream:
                if json.loads(stream.read(1024)) != {"sha256": digest}:
                    raise ValueError(f"Immutable runtime version: {prefix}")
            return
        # 尚无版本记录的历史发布也必须匹配原归档，不能直接绑定新内容。
        existing = self.client.list_objects_v2(Bucket=self.bucket, Prefix=f"{prefix}/", MaxKeys=2)
        allowed = {key, f"{prefix}/{digest}.zip"}
        if existing.get("IsTruncated") or any(item["Key"] not in allowed for item in existing.get("Contents", [])):
            raise ValueError(f"Immutable runtime version: {prefix}")
        if bind:
            self.activate(key, None, json.dumps({"sha256": digest}).encode())

    def activate(self, key: str, revision: str | None, document: bytes) -> None:
        """按读取时的版本条件提交清单，冲突交由发布者检查。"""
        condition = {"IfNoneMatch": "*"} if revision is None else {"IfMatch": revision}
        self.client.put_object(
            Bucket=self.bucket, Key=key, Body=document, ContentType="application/json",
            CacheControl="no-store", **condition,
        )


class Staged(Member):
    """跨任务只传递已读回归档的摘要和清单修订号，存储路径由当前源码决定。"""

    service: str
    station: str
    version: str
    size: int = Field(gt=0, le=2 * 1024**3)
    revision: str | None
    notarized: bool | None


STAGED = TypeAdapter(list[Staged])


def stage(releases: list[tuple[Target, Artifact]], bucket: Storage) -> list[Staged]:
    """写入并读回全部不可变对象，保留切换清单所需的原始修订号。"""
    pending: list[Staged] = []
    for target, artifact in releases:
        prefix = f"runtimes/{target.name}/{target.platform}"
        revision = bucket.revision(f"{prefix}/stable.json")
        bucket.verify_version(f"{prefix}/{target.version}", artifact.hash, bind=False)
        archive = f"{prefix}/{target.version}/{artifact.hash}.zip"
        bucket.ensure_archive(archive, target.folder / artifact.filename, artifact)
        pending.append(Staged(
            service=target.name, station=target.station, version=target.version, revision=revision,
            size=artifact.size, hash=artifact.hash,
            notarized=artifact.notarized if isinstance(artifact, SignedDesktopArtifact) else None,
        ))
    return pending


def activate(pending: list[Staged], bucket: Storage) -> None:
    """整批版本绑定成功后，才用每份清单的原修订号做条件写入。"""
    for item in pending:
        target = Target(item.service, item.station, item.version)
        bucket.verify_version(f"runtimes/{target.name}/{target.platform}/{target.version}", item.hash, bind=True)
    for item in pending:
        target = Target(item.service, item.station, item.version)
        key = f"runtimes/{target.name}/{target.platform}/stable.json"
        notes = "On-demand desktop runtime" if target.name == "cua" else "On-demand tool runtime"
        if item.notarized is not None:
            notes += " (notarized)" if item.notarized else " (ad-hoc, not notarized)"
        document = json.dumps({
            "host": const.SERVICE_NAME, "service": target.name, "station": target.station,
            "arch": target.platform.split("-")[1], "version": target.version, "size": item.size, "hash": item.hash,
            "published_at": datetime.now(timezone.utc).isoformat(), "notes": notes,
        }, separators=(",", ":")).encode()
        bucket.activate(key, item.revision, document)
        print(f"Published {key}", flush=True)


def publish(releases: list[tuple[Target, Artifact]], storage: Storage | None = None) -> None:
    """本地发布在同一进程完成归档验证和清单切换。"""
    bucket = storage if storage is not None else ReleaseBucket(os.environ)
    activate(stage(releases, bucket), bucket)


def native_targets(station: str) -> tuple[Target, Target]:
    """限定自动发布只能选择当前提交声明的两个组件版本。"""
    return Target(service.APP_NAME, station, service.APP_VERSION), Target("cua", station, CUA_VERSION)


def activate_matrix(results: typing.Mapping[str, str], bucket: Storage) -> None:
    """先核对双端任务结果和所有远端修订号，再逐份切换稳定版本。"""
    pending: list[Staged] = []
    for station in PLATFORMS:
        items = STAGED.validate_json(results[station])
        targets = native_targets(station)
        if tuple(Target(item.service, item.station, item.version) for item in items) != targets:
            raise ValueError(f"Incomplete or unexpected runtime batch: {station}")
        for target, item in zip(targets, items, strict=True):
            signed = target.station == "darwin" and target.name == "cua"
            if signed != (item.notarized is not None):
                raise ValueError("Inconsistent desktop signing status")
            prefix = f"runtimes/{target.name}/{target.platform}"
            if bucket.revision(f"{prefix}/{target.version}/{item.hash}.zip") is None:
                raise ValueError(f"Missing staged archive: {prefix}")
            if bucket.revision(f"{prefix}/stable.json") != item.revision:
                raise ValueError(f"Concurrent release: {prefix}")
        pending.extend(items)
    activate(pending, bucket)


def main() -> None:
    """原生任务仅暂存归档，汇总任务在双端全部成功后才能发布。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("stage", "activate"))
    args = parser.parse_args()
    bucket = ReleaseBucket(os.environ)
    if args.operation == "stage":
        output = Path(os.environ["GITHUB_OUTPUT"])
        releases = [(target, validate(target, target.folder)) for target in native_targets(sys.platform)]
        data = STAGED.dump_json(stage(releases, bucket)).decode("utf-8")
        with output.open("a", encoding="utf-8") as stream:
            stream.write(f"{sys.platform}={data}\n")
    else:
        activate_matrix({key: os.environ[f"STAGED_{key.upper()}"] for key in PLATFORMS}, bucket)


if __name__ == '__main__':
    main()
