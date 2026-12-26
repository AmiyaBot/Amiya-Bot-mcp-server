"""固定路径的原始 JSON 下载，仅允许精确匹配当前清单的文件。"""
import gzip
import io
from collections.abc import Iterator
from datetime import datetime

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from src.adapters.http.common import Current, Snapshot, error
from src.data.models.public_data import PublicFile
from src.data.repository.bundle.public_data import PUBLIC_DIRECTORIES, PUBLIC_ROOT_FILES

router = APIRouter(tags=["原始数据"], responses={
    304: {"description": "文件未变"},
    404: {"description": "文件不在公开清单中"},
    406: {"description": "客户端不接受 gzip 或未压缩的 JSON"},
    503: {"description": "数据尚未就绪"},
})


class FileInfo(BaseModel):
    size: int
    sha256: str


class Manifest(BaseModel):
    version: str
    updatedAt: datetime
    files: dict[str, FileInfo]


def _use_gzip(header: str) -> bool:
    weights = {}
    for part in header.lower().split(","):
        encoding, *params = part.strip().split(";")
        weight = 1.0
        for param in params:
            key, _, value = param.partition("=")
            if key.strip() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0
        weights[encoding.strip()] = weight if 0 <= weight <= 1 else 0
    gzip_weight = weights.get("gzip", weights.get("*", 0))
    identity = weights.get("identity", 0 if weights.get("*") == 0 else 1)
    if gzip_weight <= 0 and identity <= 0:
        raise error(406, "只支持 gzip 和 identity")
    return gzip_weight > 0 and ("identity" not in weights or gzip_weight >= identity)


def _decompressed(file: PublicFile) -> Iterator[bytes]:
    # 大表分块解压，客户端并发读取时无需为每个请求分配整张表的内存。
    with gzip.GzipFile(fileobj=io.BytesIO(file.compressed)) as source:
        while chunk := source.read(128 * 1024):
            yield chunk


def _download(request: Request, snapshot: Snapshot, name: str | None = None) -> Response:
    public = snapshot.bundle.public_data
    if public is None:
        raise error(503, "公开数据尚未就绪")
    file = public.manifest if name is None else public.files.get(name)
    if file is None:
        raise error(404, "文件不在公开清单中")
    return json_file_response(request, snapshot.version, file)


def json_file_response(request: Request, version: str, file: PublicFile, raw: bytes | None = None) -> Response:
    compressed = _use_gzip(request.headers.get("accept-encoding", ""))
    etag = f'"{file.gzip_sha256 if compressed else file.sha256}"'
    headers = {
        "ETag": etag,
        "Vary": "Accept-Encoding",
        "Cache-Control": "public, no-cache",
        "X-Data-Version": version,
    }
    validators = request.headers.get("if-none-match", "").split(",")
    if any(tag.strip().removeprefix("W/") in ("*", etag) for tag in validators):
        return Response(status_code=304, headers=headers)
    if compressed:
        headers["Content-Encoding"] = "gzip"
    headers["Content-Length"] = str(len(file.compressed) if compressed else file.size)
    if request.method == "HEAD" or compressed:
        body = b"" if request.method == "HEAD" else file.compressed
        return Response(body, media_type="application/json", headers=headers)
    if raw is not None:
        return Response(raw, media_type="application/json", headers=headers)
    return StreamingResponse(_decompressed(file), media_type="application/json", headers=headers)


@router.head("/manifest.json", include_in_schema=False)
@router.get("/manifest.json", response_model=Manifest, summary="读取当前版本和文件校验值")
async def manifest(request: Request, snapshot: Current) -> Response:
    return _download(request, snapshot)


def _register_download(prefix: str, *, directory: bool) -> None:
    if directory:
        path = f"/{prefix}/{{filename:path}}"

        async def download(request: Request, snapshot: Current, filename: str) -> Response:
            return _download(request, snapshot, f"{prefix}/{filename}")
    else:
        path = f"/{prefix}"

        async def download(request: Request, snapshot: Current) -> Response:
            return _download(request, snapshot, prefix)

    router.add_api_route(path, download, methods=["GET"], summary=f"下载 {prefix} 原始 JSON")
    router.add_api_route(path, download, methods=["HEAD"], include_in_schema=False)


for folder in PUBLIC_DIRECTORIES:
    _register_download(folder, directory=True)
for filename in PUBLIC_ROOT_FILES:
    _register_download(filename, directory=False)
