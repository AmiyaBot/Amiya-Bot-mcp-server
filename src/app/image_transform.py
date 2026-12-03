# src/app/image_transform.py
"""静态图片的按需缩放（REQ-mcp-image-serving P1-1）。

?w=1080&q=85 保留精确宽度和质量参数，只缩小不放大。无有效宽度时，
完全委托 StaticFiles；有效参数的 GET、HEAD、Range 都指向同一 WEBP 表示。
缩略图采用有界磁盘 LRU，访问记录不修改图片 mtime，支持条件 GET。
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager, suppress
import hashlib
import logging
import os
from pathlib import Path
import re
from secrets import token_hex
import stat as stat_module
import tempfile
import time
from urllib.parse import parse_qs

import anyio
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse
from starlette.staticfiles import NotModifiedResponse, StaticFiles

from src.app.cache_permissions import CACHE_FILE_MODE

logger = logging.getLogger(__name__)

TRANSFORM_CACHE_DIRNAME = Path("cache") / "image_thumbs"
DEFAULT_MAX_WIDTH = 2048
DEFAULT_QUALITY = 85
MIN_WIDTH = 16
OUTPUT_MEDIA_TYPE = "image/webp"
DEFAULT_CACHE_MAX_ENTRIES = 256
DEFAULT_CACHE_MAX_BYTES = 128 * 1024 * 1024
DEFAULT_CACHE_MAX_ENTRY_BYTES = 8 * 1024 * 1024
DEFAULT_RENDER_CONCURRENCY = 2
# 在完整解码前检查，避免极大的源图占满工作进程内存；超限仍可获取原图。
MAX_SOURCE_PIXELS = 32 * 1024 * 1024
_LOCK_STRIPES = 64
_CACHE_FILE_RE = re.compile(r"^[0-9a-f]{40}\.webp$")
_PENDING_FILE_RE = re.compile(r"^\.+pending-([0-9a-f]{40})-")
_LEGACY_TEMP_RE = re.compile(r"^\.([0-9a-f]{40})\.webp\.tmp$")

try:  # pragma: no cover - 依赖安装状态
    from PIL import Image as _PILImage
except ModuleNotFoundError:  # pragma: no cover
    _PILImage = None

_pillow_warning_emitted = False


def _warn_pillow_missing_once() -> None:
    global _pillow_warning_emitted
    if _pillow_warning_emitted:
        return
    _pillow_warning_emitted = True
    logger.error(
        "图像缩放不可用：缺少 Pillow，?w=/ ?q= 参数将被忽略并直接返回原图。"
        "请安装 pillow（requirements.txt 已声明）。"
    )


def _clamp(value: int, lower: int, upper: int) -> int:
    return max(lower, min(upper, value))


def parse_transform_params(query_string: bytes) -> tuple[int, int] | None:
    """解析 ?w=&q=；保留原有整数范围钳制和无有效 w 时的原图回退。"""
    if not query_string:
        return None
    params = parse_qs(query_string.decode("latin-1"), keep_blank_values=False)
    raw_width = params.get("w", [None])[0]
    if not raw_width:
        return None
    try:
        width = int(raw_width)
    except (TypeError, ValueError):
        return None
    raw_quality = params.get("q", [None])[0]
    try:
        quality = int(raw_quality) if raw_quality else DEFAULT_QUALITY
    except (TypeError, ValueError):
        quality = DEFAULT_QUALITY
    return _clamp(width, MIN_WIDTH, DEFAULT_MAX_WIDTH), _clamp(quality, 1, 100)


def _source_signature(stat_result: os.stat_result) -> tuple[int, int, int, int]:
    return (
        stat_result.st_dev, stat_result.st_ino,
        stat_result.st_mtime_ns, stat_result.st_size,
    )


def _effective_width(source_path: str, expected_stat: os.stat_result, width: int) -> int:
    """只读图片头；超过原宽度的不同请求共用同一缓存键。"""
    with _PILImage.open(source_path) as image:
        if image.width * image.height > MAX_SOURCE_PIXELS:
            raise ValueError("源图片像素数超过缩放上限")
        actual_width = min(width, image.width)
    if _source_signature(os.stat(source_path)) != _source_signature(expected_stat):
        raise OSError("读取图片头时源文件已变化")
    return actual_width


def _transform_cache_key(
    source_path: str,
    stat_result: os.stat_result,
    width: int,
    quality: int,
) -> str:
    raw = (
        f"v2|{source_path}|{stat_result.st_mtime_ns}|{stat_result.st_size}|"
        f"{width}|{quality}"
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


@contextmanager
def _file_lock(path: Path, *, blocking: bool = True):
    """固定条带锁文件不会随参数增长；目录锁协调多进程发布、读取和淘汰。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        with suppress(OSError):
            os.chmod(path, CACHE_FILE_MODE)
        try:
            import fcntl
        except ImportError:  # pragma: no cover - Windows 开发环境
            import msvcrt

            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            msvcrt.locking(handle.fileno(), mode, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
            fcntl.flock(handle.fileno(), flags)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _render_resized(source_path: str, target_path: Path, width: int, quality: int) -> None:
    """同步解码、缩放、编码；唯一临时文件避免独立进程相互覆盖。"""
    Image = _PILImage
    if Image is None:  # pragma: no cover - get_response 已提前拦截
        raise RuntimeError("Pillow 不可用，无法缩放图片")

    fd, temporary = tempfile.mkstemp(prefix=f".{target_path.name}.", suffix=".tmp", dir=target_path.parent)
    os.close(fd)
    temp_path = Path(temporary)
    try:
        with Image.open(source_path) as image:
            if image.width * image.height > MAX_SOURCE_PIXELS:
                raise ValueError("源图片像素数超过缩放上限")
            image.load()
            if image.mode not in ("RGB", "RGBA"):
                has_alpha = "A" in image.getbands() or "transparency" in image.info
                image = image.convert("RGBA" if has_alpha else "RGB")
            if image.width > width:
                height = max(1, round(image.height * width / image.width))
                image = image.resize((width, height), Image.LANCZOS)
            image.save(temp_path, format="WEBP", quality=quality, method=4)
        temp_path.chmod(CACHE_FILE_MODE)
        os.replace(temp_path, target_path)
    finally:
        temp_path.unlink(missing_ok=True)


class _SnapshotFileResponse(FileResponse):
    """发送有大小上限的内容快照，淘汰磁盘条目不影响已创建的响应。

    兼容点：项目 FastAPI 0.116.x 使用的 Starlette 0.40–0.47 的 FileResponse
    负责解析 Range、If-Range、HEAD。覆写读取方法并按实际响应头校验 If-Range；
    升级 Starlette 时需运行单范围、多范围、If-Range、HEAD 的回归测试。
    """

    def __init__(self, path: Path, content: bytes, stat_result: os.stat_result) -> None:
        super().__init__(path, media_type=OUTPUT_MEDIA_TYPE, stat_result=stat_result)
        self._content = content
        # 同一内容被淘汰后重建，ETag 仍稳定；LRU 只更新独立访问文件。
        self.headers["etag"] = f'"{hashlib.sha256(content).hexdigest()}"'

    def _should_use_range(self, http_if_range: str, stat_result: os.stat_result | None = None) -> bool:
        # Starlette 0.40 会传入 stat 并自行计算 ETag；这里必须匹配快照的内容 ETag。
        return http_if_range == self.headers["last-modified"] or http_if_range == self.headers["etag"]

    async def _send_content(self, send, start: int, end: int, *, final: bool) -> None:
        if start == end:
            await send({"type": "http.response.body", "body": b"", "more_body": not final})
        while start < end:
            chunk = self._content[start:min(start + self.chunk_size, end)]
            start += len(chunk)
            await send({"type": "http.response.body", "body": chunk, "more_body": start < end or not final})

    async def _handle_simple(self, send, send_header_only: bool, send_pathsend: bool = False) -> None:
        await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
        # 即使服务器支持 pathsend，也必须使用已固定的快照。
        await self._send_content(send, 0, 0 if send_header_only else len(self._content), final=True)

    async def _handle_single_range(self, send, start: int, end: int, file_size: int, send_header_only: bool) -> None:
        self.headers["content-range"] = f"bytes {start}-{end - 1}/{file_size}"
        self.headers["content-length"] = str(end - start)
        await send({"type": "http.response.start", "status": 206, "headers": self.raw_headers})
        await self._send_content(send, start, start if send_header_only else end, final=True)

    async def _handle_multiple_ranges(self, send, ranges, file_size: int, send_header_only: bool) -> None:
        boundary = token_hex(13)
        length, header = self.generate_multipart(ranges, boundary, file_size, self.headers["content-type"])
        self.headers["content-type"] = f"multipart/byteranges; boundary={boundary}"
        self.headers["content-length"] = str(length)
        await send({"type": "http.response.start", "status": 206, "headers": self.raw_headers})
        if send_header_only:
            await self._send_content(send, 0, 0, final=True)
            return
        for start, end in ranges:
            await send({"type": "http.response.body", "body": header(start, end), "more_body": True})
            await self._send_content(send, start, end, final=False)
            await send({"type": "http.response.body", "body": b"\n", "more_body": True})
        await send({"type": "http.response.body", "body": f"--{boundary}--\n".encode("latin-1"), "more_body": False})


class TransformableStaticFiles(StaticFiles):
    """保留原静态文件接口，给可缩放图片增加有界缓存和一致的 HTTP 语义。"""

    def __init__(
        self,
        *,
        directory: str,
        cache_directory: Path,
        max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
        max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
        max_entry_bytes: int = DEFAULT_CACHE_MAX_ENTRY_BYTES,
        render_concurrency: int = DEFAULT_RENDER_CONCURRENCY,
        **kwargs,
    ) -> None:
        super().__init__(directory=directory, **kwargs)
        if min(max_entries, max_bytes, max_entry_bytes, render_concurrency) < 1:
            raise ValueError("图片缓存容量和渲染并发数必须大于零")
        self.cache_directory = Path(cache_directory)
        self.lock_root = self.cache_directory / ".locks"
        self.max_entries = int(max_entries)
        self.max_bytes = int(max_bytes)
        self.max_entry_bytes = min(int(max_entry_bytes), self.max_bytes)
        self.render_concurrency = int(render_concurrency)
        self._entry_locks = [asyncio.Lock() for _ in range(_LOCK_STRIPES)]
        self._render_limiter = anyio.CapacityLimiter(self.render_concurrency)

    def _entry_lock_path(self, cache_key: str) -> Path:
        return self.lock_root / f"entry-{int(cache_key[:8], 16) % _LOCK_STRIPES:02d}.lock"

    def _remove_entry(self, path: Path) -> None:
        path.unlink(missing_ok=True)
        path.with_suffix(".access").unlink(missing_ok=True)

    def _prune_locked(self, *, exclude: str | None = None, held_stripe: int | None = None) -> None:
        """调用方持有目录锁；访问文件、遗留临时文件与图片一并回收。"""
        entries = []
        for path in self.cache_directory.iterdir():
            if _CACHE_FILE_RE.fullmatch(path.name):
                if path.is_symlink():
                    self._remove_entry(path)
                    continue
                info = path.stat()
                if info.st_size <= 0 or info.st_size > self.max_entry_bytes:
                    self._remove_entry(path)
                    continue
                access = path.with_suffix(".access")
                accessed = access.stat().st_mtime_ns if access.is_file() else info.st_mtime_ns
                entries.append((path, accessed, info.st_size))
            elif re.fullmatch(r"[0-9a-f]{40}\.access", path.name):
                if not path.with_suffix(".webp").exists():
                    path.unlink(missing_ok=True)
            else:
                match = _PENDING_FILE_RE.match(path.name) or _LEGACY_TEMP_RE.fullmatch(path.name)
                if match:
                    if int(match.group(1)[:8], 16) % _LOCK_STRIPES == held_stripe:
                        # 调用点位于渲染开始前或原子发布后，本请求尚无待发布文件。
                        # 已持有此条带，旧进程留在同一条带的临时文件也可立即清理。
                        path.unlink(missing_ok=True)
                        continue
                    # 活跃渲染持有条带锁；仅清理已无持有者的崩溃残留，不能阻塞等待。
                    try:
                        with _file_lock(self._entry_lock_path(match.group(1)), blocking=False):
                            path.unlink(missing_ok=True)
                    except OSError:
                        pass
        total = sum(size for _path, _access, size in entries)
        count = len(entries)
        for path, _access, size in sorted(entries, key=lambda item: (item[1], item[0].name)):
            if count <= self.max_entries and total <= self.max_bytes:
                break
            if path.stem == exclude:
                continue
            self._remove_entry(path)
            count -= 1
            total -= size

    def _read_cached_locked(self, path: Path):
        """读取快照时持有目录锁，禁止另一个请求在 stat/read 之间淘汰文件。"""
        if path.is_symlink():
            self._remove_entry(path)
            return None
        try:
            with path.open("rb") as file:
                info = os.fstat(file.fileno())
                if not 0 < info.st_size <= self.max_entry_bytes:
                    self._remove_entry(path)
                    return None
                content = file.read(self.max_entry_bytes + 1)
        except FileNotFoundError:
            return None
        if len(content) != info.st_size:
            raise OSError("读取图片缓存时文件大小发生变化")
        access = path.with_suffix(".access")
        access.touch()
        # 显式纳秒时间避免文件系统 UTIME_NOW 的粗粒度让连续访问并列。
        accessed_ns = time.time_ns()
        os.utime(access, ns=(accessed_ns, accessed_ns))
        self._prune_locked(exclude=path.stem, held_stripe=int(path.stem[:8], 16) % _LOCK_STRIPES)
        return content, info

    def _load_or_render(self, cache_key: str, source_path: str, source_stat: os.stat_result, width: int, quality: int):
        self.cache_directory.mkdir(parents=True, exist_ok=True)
        path = self.cache_directory / f"{cache_key}.webp"
        with _file_lock(self._entry_lock_path(cache_key)):
            with _file_lock(self.lock_root / "cache.lock"):
                cached = self._read_cached_locked(path)
                if cached is not None:
                    return cached
                self._prune_locked(held_stripe=int(cache_key[:8], 16) % _LOCK_STRIPES)

            fd, temporary = tempfile.mkstemp(prefix=f".pending-{cache_key}-", suffix=".webp", dir=self.cache_directory)
            os.close(fd)
            pending = Path(temporary)
            try:
                _render_resized(source_path, pending, width, quality)
                if not 0 < pending.stat().st_size <= self.max_entry_bytes:
                    raise ValueError("缩略图超过单项缓存上限")
                if _source_signature(os.stat(source_path)) != _source_signature(source_stat):
                    raise OSError("生成缩略图期间源文件已变化")
                with _file_lock(self.lock_root / "cache.lock"):
                    os.replace(pending, path)
                    cached = self._read_cached_locked(path)
                    if cached is None:
                        raise OSError("缩略图发布后不可读")
                    return cached
            finally:
                pending.unlink(missing_ok=True)

    async def _original_fallback(self, path: str, scope):
        response = await super().get_response(path, scope)
        # 临时编码失败不应把原图长期缓存成这个缩略图 URL 的固定表示。
        response.headers["cache-control"] = "no-store"
        return response

    async def get_response(self, path: str, scope):
        params = parse_transform_params(scope.get("query_string", b""))
        if params is None or scope.get("method") not in ("GET", "HEAD"):
            return await super().get_response(path, scope)
        if _PILImage is None:
            _warn_pillow_missing_once()
            return await self._original_fallback(path, scope)

        try:
            full_path, source_stat = await anyio.to_thread.run_sync(self.lookup_path, path)
        except PermissionError:
            raise HTTPException(status_code=401)
        except OSError:
            return await super().get_response(path, scope)
        if not source_stat or not stat_module.S_ISREG(source_stat.st_mode):
            return await super().get_response(path, scope)

        width, quality = params
        try:
            width = await anyio.to_thread.run_sync(_effective_width, full_path, source_stat, width)
            cache_key = _transform_cache_key(full_path, source_stat, width, quality)
            async with self._entry_locks[int(cache_key[:8], 16) % _LOCK_STRIPES]:
                content, cached_stat = await anyio.to_thread.run_sync(
                    self._load_or_render, cache_key, full_path, source_stat, width, quality,
                    limiter=self._render_limiter,
                )
            response = _SnapshotFileResponse(self.cache_directory / f"{cache_key}.webp", content, cached_stat)
            request_headers = Headers(scope=scope)
            if "if-none-match" in request_headers:
                # If-None-Match 优先于 If-Modified-Since，并支持已存在表示的通配符。
                matched = request_headers["if-none-match"].strip() == "*" or self.is_not_modified(
                    response.headers, Headers({"if-none-match": request_headers["if-none-match"]})
                )
            else:
                matched = self.is_not_modified(response.headers, request_headers)
            if matched:
                return NotModifiedResponse(response.headers)
            return response
        except Exception:
            logger.warning("图片缩放失败，回退原图: %s", full_path, exc_info=True)
            return await self._original_fallback(path, scope)
