# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""生成和校验安装器的公开发行清单。只有显式发布进程可持有签发密钥。"""

import base64
import json
import re
import time
import typing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)

PREVIEW = "http://127.0.0.1:48761"
TARGETS = {"darwin": "darwin-arm64", "win32": "win32-x64"}
LIMITS = {
    "kernel": 512 * 1024**2, "sky": 512 * 1024**2, "rg": 512 * 1024**2,
    "helix": 2 * 1024**3, "cua": 256 * 1024**2,
}
LIFETIME = 90 * 86400
RENEW_BEFORE = 30 * 86400


class CatalogEntry(BaseModel):
    """按整个归档与解压内容的摘要固定一次发行。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    url: str
    version: str = Field(pattern=r"^(0|[1-9][0-9]{0,17})(\.(0|[1-9][0-9]{0,17})){2}$")
    bytes: int = Field(gt=0, le=2 * 1024**3)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    manifestSha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @property
    def order(self) -> tuple[int, ...]:
        """仅发布稳定版本，按数字比较版本号。"""
        return tuple(map(int, self.version.split(".")))


class Catalog(BaseModel):
    """授权当前版本和至多一个回滚版本。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    format_version: typing.Literal[1] = Field(alias="schema")
    component: typing.Literal["kernel", "sky", "rg", "helix", "cua"]
    target: str
    releases: tuple[CatalogEntry, ...] = Field(min_length=1, max_length=2)


class Document(BaseModel):
    """签名覆盖的原始内容，序号与有效期遵循安装器协议。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    format_version: typing.Literal[1] = Field(alias="schema")
    sequence: int = Field(ge=1, lt=2**53)
    expiresAt: int = Field(ge=1, lt=2**53)
    catalog: Catalog


class Envelope(BaseModel):
    """验证原始字节前不解析清单。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    payload: str
    signature: str


def download_base(configured: str) -> str:
    """线上仅使用无凭据、无查询参数的 HTTPS 公开目录。"""
    base = configured.rstrip("/")
    url = urlsplit(base)
    if (
        not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/[A-Za-z0-9._-]+)*", base)
        or not url.hostname or url.hostname in {"localhost", "127.0.0.1"} or url.port == 0
        or any(part in {".", ".."} for part in url.path.split("/"))
    ):
        raise ValueError("Set PUBLIC_RUNTIME_BASE_URL to a public HTTPS download directory")
    return base


@dataclass(frozen=True)
class Channel:
    """按组件与目标平台隔离稳定清单和不可变归档。"""

    base: str
    component: str
    target: str

    def __post_init__(self) -> None:
        """拒绝非预期的对象路径。"""
        if self.component not in LIMITS or not re.fullmatch(r"(win32-x64|darwin-arm64|linux-x64|linux-arm64)", self.target):
            raise ValueError("Invalid runtime channel")

    @property
    def directory(self) -> str:
        """返回完整下载前缀。"""
        return f"{self.base}/{self.component}/{self.target}"

    @property
    def url(self) -> str:
        """返回安装器固定使用的清单地址。"""
        return self.directory + "/stable.signed.json"

    @property
    def key(self) -> str:
        """以公开地址路径映射存储对象。"""
        return urlsplit(self.url).path.lstrip("/")

    def entry(self, version: str, size: int, digest: str, manifest: str) -> CatalogEntry:
        """将发行元数据绑定到组件的固定下载目录。"""
        return CatalogEntry(
            version=version, bytes=size, sha256=digest, manifestSha256=manifest,
            url=f"{self.directory}/{version}/{digest}.zip",
        )

    def validate(self, catalog: Catalog) -> None:
        """检查签名范围、下载地址、目标平台、回滚顺序和大小限制。"""
        if (catalog.component, catalog.target) != (self.component, self.target):
            raise ValueError("Unexpected signed catalog scope")
        for item in catalog.releases:
            if self.component == "helix" and item.order < (0, 2, 0):
                raise ValueError("Tool service release predates host credential injection")
            if item.bytes > LIMITS[self.component] or item.url != self.entry(
                item.version, item.bytes, item.sha256, item.manifestSha256,
            ).url:
                raise ValueError("Unexpected signed asset")
        if len(catalog.releases) == 2:
            current, previous = catalog.releases
            if current.order <= previous.order or current.manifestSha256 == previous.manifestSha256:
                raise ValueError("Invalid signed rollback release")


@dataclass(frozen=True)
class Publisher:
    """签发和复核公开清单，预演使用一次性内存密钥。"""

    base: str
    key: Ed25519PrivateKey

    @classmethod
    def production(cls, env: typing.Mapping[str, str]) -> "Publisher":
        """只接受专用密钥，并要求与独立配置的可信公钥匹配。"""
        base = download_base(env.get("PUBLIC_RUNTIME_BASE_URL", ""))
        location = env.get("PUBLIC_RUNTIME_SIGNING_KEY")
        pem = env.get("PUBLIC_RUNTIME_SIGNING_PEM")
        if bool(location) == bool(pem):
            raise ValueError("Configure exactly one public runtime signing key source")
        if location:
            path = Path(location)
            if (not path.is_absolute() or path.is_symlink() or not path.is_file()
                    or path.resolve().is_relative_to(Path(__file__).resolve().parents[1]) or path.stat().st_size > 4096):
                raise ValueError("Signing key must be an absolute file outside the repository")
            raw = path.read_bytes()
        else:
            raw = (pem or "").encode("ascii")
        key = serialization.load_pem_private_key(raw, password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("Expected Ed25519 signing key")
        publisher = cls(base, key)
        if publisher.public_key != env.get("PUBLIC_RUNTIME_PUBLIC_KEY", "").strip():
            raise ValueError("Public key mismatch")
        return publisher

    @property
    def public_key(self) -> str:
        """仅将标准 Base64 公钥交给构建步骤。"""
        return base64.b64encode(self.key.public_key().public_bytes_raw()).decode("ascii")

    def authenticate(self, channel: Channel, raw: bytes) -> Document:
        """按原始载荷验签。允许发布者对过期的真实清单续签。"""
        if len(raw) > 65536:
            raise ValueError("Oversized signed catalog")
        envelope = Envelope.model_validate_json(raw)
        payload = base64.b64decode(envelope.payload, validate=True)
        try:
            self.key.public_key().verify(base64.b64decode(envelope.signature, validate=True), payload)
        except InvalidSignature as error:
            raise ValueError("Invalid catalog signature") from error
        document = Document.model_validate_json(payload)
        channel.validate(document.catalog)
        return document

    def issue(self, channel: Channel, entry: CatalogEntry, prior: Document | None) -> bytes:
        """只允许前进或原样续签。重复签发相同版本不会丢失回滚项。"""
        releases = (entry,)
        now = int(time.time())
        if prior:
            channel.validate(prior.catalog)
            current = prior.catalog.releases[0]
            if entry.order < current.order or (entry.version == current.version and entry != current):
                raise ValueError("Immutable runtime version or release regression")
            releases = prior.catalog.releases if entry == current else (entry, current)
        catalog = Catalog.model_validate({
            "schema": 1, "component": channel.component, "target": channel.target, "releases": releases,
        })
        channel.validate(catalog)
        document = Document(
            schema=1, sequence=max(now, prior.sequence + 1 if prior else 1),
            expiresAt=now + LIFETIME, catalog=catalog,
        )
        payload = document.model_dump_json(by_alias=True).encode()
        result = json.dumps({
            "payload": base64.b64encode(payload).decode("ascii"),
            "signature": base64.b64encode(self.key.sign(payload)).decode("ascii"),
        }, separators=(",", ":")).encode()
        if self.authenticate(channel, result) != document:
            raise ValueError("Signed catalog mismatch")
        return result


if __name__ == '__main__':
    pass
