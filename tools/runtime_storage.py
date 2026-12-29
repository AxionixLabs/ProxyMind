# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""独立发布进程使用的对象存储适配器。"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
import typing
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from pydantic import (
    Field,
    TypeAdapter,
)

from sidecars.helix.utilities import const as service
from tools.runtime_feed import (
    LIMITS,
    RENEW_BEFORE,
    TARGETS,
    CatalogEntry,
    Channel,
    Document,
    Publisher,
    download_base,
)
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

    def read_document(self, key: str, revision: str) -> bytes:
        """以指定修订读取旧清单。"""
        ...

    def ensure_archive(self, key: str, path: Path, artifact: Member) -> None:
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
            environment.get("PUBLIC_RUNTIME_R2_" + name, "").strip()
            for name in ("ACCOUNT_ID", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
        )
        if not re.fullmatch("[a-f0-9]{32}", account) or not bucket or not access or not secret:
            raise ValueError("Missing or invalid PUBLIC_RUNTIME_R2_* release configuration")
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

    def read_document(self, key: str, revision: str) -> bytes:
        """仅取指定修订的签名清单，限制读取长度。"""
        response = self.client.get_object(Bucket=self.bucket, Key=key, IfMatch=revision)
        with closing(response["Body"]) as stream:
            document = stream.read(65537)
        if not 0 < len(document) <= 65536:
            raise ValueError("Invalid signed catalog size")
        return document

    def ensure_archive(self, key: str, path: Path, artifact: Member) -> None:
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
    manifest: str = Field(pattern=r"^[a-f0-9]{64}$")


STAGED = TypeAdapter(list[Staged])


def manifest_digest(artifact: Artifact) -> str:
    """规范化原有文件列表，与安装器对解压目录的复核一致。"""
    digest = hashlib.sha256()
    for name, file in sorted(artifact.files.items()):
        if any(ord(character) < 32 or 127 <= ord(character) <= 159 for character in name):
            raise ValueError("Invalid control character in runtime path")
        digest.update(f"{file.hash}  {name}\n".encode())
    return digest.hexdigest()


def verify_public(entry: CatalogEntry) -> None:
    """在切换清单前通过无凭据的公开地址复核实际归档。"""
    total = 0
    digest = hashlib.sha256()
    with urlopen(entry.url, timeout=120) as stream:
        if stream.url != entry.url:
            raise ValueError("Unexpected runtime redirect")
        while chunk := stream.read(1024**2):
            total += len(chunk)
            if total > entry.bytes:
                raise ValueError("Unexpected runtime size")
            digest.update(chunk)
    if total != entry.bytes or digest.hexdigest() != entry.sha256:
        raise ValueError("Public archive verification failed")


def stage_archive(bucket: Storage, entry: CatalogEntry, path: Path) -> None:
    """暂存不可变对象，核验公开下载路径，不切换任何清单。"""
    key = urlsplit(entry.url).path.lstrip("/")
    bucket.verify_version(key.rsplit("/", 1)[0], entry.sha256, bind=False)
    bucket.ensure_archive(key, path, Member(size=entry.bytes, hash=entry.sha256))
    verify_public(entry)


def existing(channel: Channel, bucket: Storage, publisher: Publisher, revision: str | None) -> Document | None:
    """按暂存时的修订读取并认证旧清单。"""
    if revision is None:
        return None
    return publisher.authenticate(channel, bucket.read_document(channel.key, revision))


def switch(bucket: Storage, channel: Channel, revision: str | None, signed: bytes) -> None:
    """条件更新成功后对照公开端点，避免缓存错误被视为发版成功。"""
    bucket.activate(channel.key, revision, signed)
    with urlopen(channel.url, timeout=30) as response:
        if response.url != channel.url or response.read(65537) != signed:
            raise ValueError("Public feed readback mismatch")


def stage(releases: list[tuple[Target, Artifact]], bucket: Storage, base: str) -> list[Staged]:
    """写入并读回全部不可变对象，保留切换清单所需的原始修订号。"""
    pending: list[Staged] = []
    for target, artifact in releases:
        if target.name == service.APP_NAME and tuple(map(int, target.version.split("."))) < (0, 2, 0):
            raise ValueError("Cannot publish a legacy tool service")
        channel = Channel(base, target.name, TARGETS[target.station])
        revision = bucket.revision(channel.key)
        manifest = manifest_digest(artifact)
        entry = channel.entry(target.version, artifact.size, artifact.hash, manifest)
        stage_archive(bucket, entry, target.folder / artifact.filename)
        pending.append(Staged(
            service=target.name, station=target.station, version=target.version, revision=revision,
            size=artifact.size, hash=artifact.hash, manifest=manifest,
            notarized=artifact.notarized if isinstance(artifact, SignedDesktopArtifact) else None,
        ))
    return pending


def activate(pending: list[Staged], bucket: Storage, publisher: Publisher) -> None:
    """双端归档、前序签名和修订全数核验后，才逐一提交签名清单。"""
    ready: list[tuple[Channel, str | None, bytes]] = []
    for item in pending:
        channel = Channel(publisher.base, item.service, TARGETS[item.station])
        entry = channel.entry(item.version, item.size, item.hash, item.manifest)
        archive = urlsplit(entry.url).path.lstrip("/")
        if bucket.revision(archive) is None:
            raise ValueError(f"Missing staged archive: {archive}")
        if bucket.revision(channel.key) != item.revision:
            raise ValueError(f"Concurrent release: {channel.key}")
        prior = existing(channel, bucket, publisher, item.revision)
        signed = publisher.issue(channel, entry, prior)
        bucket.verify_version(archive.rsplit("/", 1)[0], item.hash, bind=True)
        ready.append((channel, item.revision, signed))
    for channel, revision, signed in ready:
        switch(bucket, channel, revision, signed)
        print(f"Published {channel.key}", flush=True)


def publish(releases: list[tuple[Target, Artifact]]) -> None:
    """仅显式发布时才读取公开下载桶和签名配置。"""
    publisher = Publisher.production(os.environ)
    bucket = ReleaseBucket(os.environ)
    activate(stage(releases, bucket, publisher.base), bucket, publisher)


def native_targets(station: str) -> tuple[Target, Target]:
    """限定自动发布只能选择当前提交声明的两个组件版本。"""
    return Target(service.APP_NAME, station, service.APP_VERSION), Target("cua", station, CUA_VERSION)


def activate_matrix(results: typing.Mapping[str, str], bucket: Storage, publisher: Publisher) -> None:
    """只接收本次提交内定义的两个平台与组件组合。"""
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
        pending.extend(items)
    activate(pending, bucket, publisher)


def renew(bucket: Storage, publisher: Publisher) -> None:
    """仅延长已验签且即将过期的清单，保留全部原始授权项。"""
    for target in TARGETS.values():
        for component in LIMITS:
            channel = Channel(publisher.base, component, target)
            revision = bucket.revision(channel.key)
            current = existing(channel, bucket, publisher, revision)
            if current is None or current.expiresAt > int(time.time()) + RENEW_BEFORE:
                continue
            for entry in current.catalog.releases:
                archive = urlsplit(entry.url).path.lstrip("/")
                if bucket.revision(archive) is None:
                    raise ValueError(f"Missing archive: {archive}")
                bucket.verify_version(archive.rsplit("/", 1)[0], entry.sha256, bind=False)
                verify_public(entry)
            signed = publisher.issue(channel, current.catalog.releases[0], current)
            switch(bucket, channel, revision, signed)
            print(f"Renewed {channel.key}", flush=True)


def main() -> None:
    """原生任务仅暂存归档，独立签发任务在双端成功后才能发布。"""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("operation", choices=("stage", "activate", "renew"))
    args = parser.parse_args()
    bucket = ReleaseBucket(os.environ)
    if args.operation == "stage":
        output = Path(os.environ["GITHUB_OUTPUT"])
        releases = [(target, validate(target, target.folder)) for target in native_targets(sys.platform)]
        base = download_base(os.environ["PUBLIC_RUNTIME_BASE_URL"])
        data = STAGED.dump_json(stage(releases, bucket, base)).decode("utf-8")
        with output.open("a", encoding="utf-8") as stream:
            stream.write(f"{sys.platform}={data}\n")
    elif args.operation == "activate":
        activate_matrix(
            {key: os.environ[f"STAGED_{key.upper()}"] for key in PLATFORMS},
            bucket, Publisher.production(os.environ),
        )
    else:
        renew(bucket, Publisher.production(os.environ))


if __name__ == '__main__':
    main()
