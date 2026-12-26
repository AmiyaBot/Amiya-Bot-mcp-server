"""与 DataBundle 一起切换的公开 JSON 快照，只保留一份预压缩内容。"""
from __future__ import annotations

import gzip
import hashlib
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class PublicFile:
    size: int
    sha256: str
    gzip_sha256: str
    compressed: bytes = field(repr=False)

    @classmethod
    def from_bytes(cls, raw: bytes) -> PublicFile:
        compressed = gzip.compress(raw, compresslevel=6, mtime=0)
        return cls(
            size=len(raw),
            sha256=hashlib.sha256(raw).hexdigest(),
            gzip_sha256=hashlib.sha256(compressed).hexdigest(),
            compressed=compressed,
        )


@dataclass(frozen=True, slots=True)
class PublicData:
    manifest: PublicFile
    files: dict[str, PublicFile] = field(repr=False)
