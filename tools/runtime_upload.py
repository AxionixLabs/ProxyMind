# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""仅在本地显式启用时，将两个已验收的可选组件发布到 R2。"""

import contextlib
import hashlib
import json
import re
import time
import typing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
)
from botocore.session import get_session
from dotenv import dotenv_values

from infrastructure.errors import AppError
from tools import runtime_export
from tools.runtime_export import Prepared
from tools.runtime_feed import (
    TARGETS,
    Publisher,
)


@dataclass(frozen=True, repr=False)
class UploadConfig:
    """仅供本次发布使用，不写入进程环境、构建参数或日志。"""

    account: str
    bucket: str
    access_key: str
    secret_key: str


def read_config(path: Path) -> UploadConfig | None:
    """只读取指定的本机文件，禁止从上级目录或进程环境补全发布开关和密钥。"""
    if path.is_symlink():
        raise AppError(".env 不能是符号链接")
    if not path.exists():
        return None
    if not path.is_file():
        raise AppError(".env 必须是普通文件")
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
    enabled = (values.get("RUNTIME_R2_AUTO_UPLOAD", "false") or "").strip().lower()
    if enabled == "false":
        return None
    if enabled != "true":
        raise AppError(".env 中 RUNTIME_R2_AUTO_UPLOAD 只能为 true 或 false")

    def required(key: str) -> str:
        """只报告无效字段名，不回显用户提供的内容。"""
        name = "RUNTIME_R2_" + key
        value = (values.get(name) or "").strip()
        if not re.fullmatch(r"[!-~]+", value):
            raise AppError(f"请在 .env 中正确填写 {name}")
        return value

    account = required("ACCOUNT_ID")
    bucket = required("BUCKET")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", account):
        raise AppError("RUNTIME_R2_ACCOUNT_ID 应为 32 位十六进制账户 ID")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
        raise AppError("RUNTIME_R2_BUCKET 格式无效")
    return UploadConfig(account, bucket, required("ACCESS_KEY_ID"), required("SECRET_ACCESS_KEY"))


class R2Bucket:
    """封装本次构建专用的 S3 客户端，使用条件写入保护已有对象。"""

    def __init__(self, config: UploadConfig) -> None:
        """凭据只交给固定的账户端点，公开下载另走无鉴权请求。"""
        self.bucket = config.bucket
        self.client = get_session().create_client(
            "s3", region_name="auto", endpoint_url=f"https://{config.account}.r2.cloudflarestorage.com",
            aws_access_key_id=config.access_key, aws_secret_access_key=config.secret_key,
            config=Config(
                signature_version="s3v4", s3={"addressing_style": "path"},
                request_checksum_calculation="when_required", response_checksum_validation="when_required",
                connect_timeout=10, read_timeout=120, retries={"mode": "standard", "total_max_attempts": 3},
            ),
        )

    def close(self) -> None:
        """关闭本次发布使用的连接池。"""
        self.client.close()

    def prior_etag(self, publisher: Publisher, asset: Prepared) -> str | None:
        """将存储端真实清单与签发依据比对，保留原始 ETag 供最后一次条件写入。"""
        channel = asset.channel
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=channel.key)
        except ClientError as error:
            if error.response["Error"]["Code"] == "NoSuchKey" and asset.prior is None:
                return None
            raise
        with contextlib.closing(response["Body"]) as body:
            document = publisher.authenticate(channel, body.read(65537))
        etag = response.get("ETag")
        if document != asset.prior or not isinstance(etag, str) or not etag:
            raise AppError(f"R2 清单与签发依据不一致，停止发布 {channel.key}")
        return etag

    def put(
        self, key: str, body: bytes | typing.BinaryIO, *, stable: bool = False, etag: str | None = None,
    ) -> None:
        """版本对象只允许新建，重复上传必须通过后续读回，稳定清单冲突直接停止。"""
        archive = key.endswith(".zip")
        condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        try:
            self.client.put_object(
                Bucket=self.bucket, Key=key, Body=body,
                ContentType="application/zip" if archive else "application/json",
                CacheControl="public, max-age=31536000, immutable" if archive else "no-store",
                **condition,
            )
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                raise
            if stable:
                raise AppError(f"稳定清单已被其他发布更新，未覆盖 {key}") from None


def verify_download(asset: Prepared) -> None:
    """从安装器使用的公开地址按流校验实际可下载的 ZIP，限制接收大小。"""
    entry = asset.entry
    digest = hashlib.sha256()
    size = 0
    with httpx.stream("GET", entry.url, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"},
                      follow_redirects=False, timeout=90) as response:
        if response.status_code != 200:
            raise AppError(f"公开下载验证失败 HTTP {response.status_code} {entry.url}")
        for chunk in response.iter_bytes(1024 * 1024):
            size += len(chunk)
            if size > entry.bytes:
                raise AppError(f"公开下载超过清单大小 {entry.url}")
            digest.update(chunk)
    if size != entry.bytes or digest.hexdigest() != entry.sha256:
        raise AppError(f"公开下载大小或 SHA-256 不匹配 {entry.url}")


def publish_batch(bucket: R2Bucket, folder: Path, publisher: Publisher, assets: tuple[Prepared, ...]) -> None:
    """两组不可变对象全部可下载后，再按组件独立切换稳定清单。"""
    if (len(assets) != 2 or {a.channel.component for a in assets} != {"helix", "cua"}
            or len({a.channel.target for a in assets}) != 1 or assets[0].channel.target not in TARGETS.values()):
        raise AppError("自动上传仅支持同平台的 Helix 和 CUA")
    for asset in assets:
        document = publisher.authenticate(asset.channel, asset.signed)
        if (asset.channel.base != publisher.base or document.catalog.releases[0] != asset.entry
                or document.sequence != asset.sequence or document.expiresAt <= time.time()):
            raise AppError("待上传内容与签名清单不一致")
    etags = [bucket.prior_etag(publisher, asset) for asset in assets]
    for asset in assets:
        entry = asset.entry
        key = urlsplit(entry.url).path.lstrip("/")
        archive = folder / key
        print(f"上传并核验 {key}", flush=True)
        if archive.is_symlink() or not archive.is_file() or not archive.resolve().is_relative_to(folder.resolve()):
            raise AppError(f"归档路径无效 {key}")
        with archive.open("rb") as stream:
            if archive.stat().st_size != entry.bytes or hashlib.file_digest(stream, "sha256").hexdigest() != entry.sha256:
                raise AppError(f"本地归档已改变 {key}")
            stream.seek(0)
            bucket.put(key, stream)
        verify_download(asset)
        binding = {"sha256": entry.sha256}
        url = f"{asset.channel.directory}/{entry.version}/version.json"
        bucket.put(urlsplit(url).path.lstrip("/"), json.dumps(binding).encode("ascii"))
        record = runtime_export.read_public(url)
        if record is None or json.loads(record) != binding:
            raise AppError(f"公开版本记录不匹配，禁止覆盖已有版本 {url}")

    for asset, etag in zip(assets, etags, strict=True):
        channel = asset.channel
        print(f"切换并核验 {channel.key}", flush=True)
        bucket.put(channel.key, asset.signed, stable=True, etag=etag)
        if runtime_export.read_public(channel.url) != asset.signed:
            raise AppError(f"稳定清单已写入，公开读回不一致 {channel.url}")
        print(f"发布完成 {channel.component} {channel.target} {asset.entry.version}", flush=True)


def publish(config: UploadConfig, folder: Path, publisher: Publisher, assets: tuple[Prepared, ...]) -> None:
    """在构建结束后打开发布连接，失败时只报告无凭据的诊断并保留导出目录。"""
    try:
        with contextlib.closing(R2Bucket(config)) as bucket:
            publish_batch(bucket, folder, publisher, assets)
    except ClientError as error:
        status = error.response["ResponseMetadata"]["HTTPStatusCode"]
        raise AppError(f"R2 请求失败 HTTP {status}，请检查桶、凭据和对象读写权限") from None
    except (BotoCoreError, httpx.HTTPError, OSError, ValueError) as error:
        raise AppError(f"运行库发布失败 ({type(error).__name__})，已保留 {folder}") from None


if __name__ == '__main__':
    pass
