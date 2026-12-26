from __future__ import annotations

import asyncio
from collections import Counter
from email import policy
from email.parser import BytesParser
import io
import multiprocessing
import os
from pathlib import Path
import threading

import pytest
from PIL import Image

from src.app import image_transform
from src.app.image_transform import (
    DEFAULT_QUALITY,
    TransformableStaticFiles,
    parse_transform_params,
)


def _scope(
    path: str,
    query: bytes = b"",
    method: str = "GET",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> dict:
    return {
        "type": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query,
        "method": method,
        "headers": headers or [],
        "root_path": "",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("testclient", 12345),
    }


async def _collect(app, scope: dict) -> list[dict]:
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    await app(scope, receive, send)
    return sent


def _body(sent: list[dict]) -> bytes:
    return b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def _start(sent: list[dict]) -> dict:
    return next(m for m in sent if m["type"] == "http.response.start")


def _write_png(path: Path, size: tuple[int, int] = (1600, 900)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (20, 120, 220)).save(path, format="PNG")


def _cache_files(app: TransformableStaticFiles) -> list[Path]:
    return list(app.cache_directory.glob("*.webp"))


def _request(app: TransformableStaticFiles, width: int, **kwargs) -> list[dict]:
    return asyncio.run(_collect(app, _scope("/a/artifact.png", f"w={width}".encode(), **kwargs)))


def _record_renders(monkeypatch: pytest.MonkeyPatch) -> Counter:
    renders = Counter()
    original = image_transform._render_resized

    def render(source: str, target: Path, width: int, quality: int) -> None:
        renders[width] += 1
        original(source, target, width, quality)

    monkeypatch.setattr(image_transform, "_render_resized", render)
    return renders


def _process_render_worker(source: str, target: str, barrier, results) -> None:
    """Finish both encodes before publishing, exposing reuse of one temporary file."""
    save = Image.Image.save

    def synchronized_save(image, filename, format=None, **params):
        save(image, filename, format=format, **params)
        if format == "WEBP":
            barrier.wait(timeout=15)

    Image.Image.save = synchronized_save
    try:
        image_transform._render_resized(source, Path(target), 64, DEFAULT_QUALITY)
        results.put({"ok": True})
    except Exception as exc:
        results.put({"ok": False, "error": repr(exc)})
    finally:
        Image.Image.save = save


def _process_http_worker(directory: str, cache: str, barrier, results) -> None:
    renders = 0
    original = image_transform._render_resized

    def render(*args):
        nonlocal renders
        renders += 1
        return original(*args)

    image_transform._render_resized = render
    try:
        app = TransformableStaticFiles(directory=directory, cache_directory=Path(cache))
        barrier.wait(timeout=15)
        sent = _request(app, 400)
        start = _start(sent)
        results.put({
            "ok": True,
            "status": start["status"],
            "content_type": dict(start["headers"])[b"content-type"],
            "body": _body(sent),
            "renders": renders,
        })
    except Exception as exc:
        results.put({"ok": False, "error": repr(exc)})


def _run_process_pair(worker, *args) -> list[dict]:
    # spawn ensures the workers do not accidentally share asyncio locks or memory.
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    results = context.Queue()
    processes = [context.Process(target=worker, args=(*args, barrier, results)) for _ in range(2)]
    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=20)
            assert not process.is_alive(), "Image-cache worker did not finish"
            assert process.exitcode == 0
        responses = [results.get(timeout=5) for _ in processes]
        assert all(result["ok"] for result in responses), responses
        return responses
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        results.close()


@pytest.fixture()
def mount(tmp_path: Path) -> TransformableStaticFiles:
    root = tmp_path / "cards"
    _write_png(root / "a" / "artifact.png")
    return TransformableStaticFiles(
        directory=str(root),
        cache_directory=tmp_path / "thumbs",
        html=False,
    )


def test_parse_width_and_quality() -> None:
    assert parse_transform_params(b"w=1080&q=85") == (1080, 85)


def test_parse_without_width_is_noop() -> None:
    assert parse_transform_params(b"") is None
    assert parse_transform_params(b"q=80") is None


def test_parse_invalid_width_is_noop() -> None:
    assert parse_transform_params(b"w=abc") is None


def test_parse_clamps_out_of_range_values() -> None:
    assert parse_transform_params(b"w=99999&q=0") == (2048, 1)
    assert parse_transform_params(b"w=1") == (16, DEFAULT_QUALITY)


def test_quality_defaults_when_omitted() -> None:
    assert parse_transform_params(b"w=800") == (800, DEFAULT_QUALITY)


def test_no_query_serves_original(mount: TransformableStaticFiles) -> None:
    sent = asyncio.run(_collect(mount, _scope("/a/artifact.png")))

    start = _start(sent)
    assert start["status"] == 200
    assert dict(start["headers"])[b"content-type"] == b"image/png"


def test_width_query_returns_downscaled_webp(mount: TransformableStaticFiles) -> None:
    sent = asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=400")))

    start = _start(sent)
    assert start["status"] == 200
    headers = dict(start["headers"])
    assert headers[b"content-type"] == b"image/webp"

    with Image.open(io.BytesIO(_body(sent))) as image:
        assert image.format == "WEBP"
        assert image.width == 400
        assert image.height == 225


def test_width_query_reuses_cached_transformation(mount: TransformableStaticFiles) -> None:
    first = asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=400")))
    second = asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=400")))

    assert _body(first) == _body(second)
    assert len(list(mount.cache_directory.glob("*.webp"))) == 1


def test_width_query_never_upscales(mount: TransformableStaticFiles) -> None:
    sent = asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=2048")))

    with Image.open(io.BytesIO(_body(sent))) as image:
        assert image.width == 1600


def test_missing_file_still_returns_404(mount: TransformableStaticFiles) -> None:
    with pytest.raises(Exception) as excinfo:
        asyncio.run(_collect(mount, _scope("/a/missing.png", b"w=400")))

    assert getattr(excinfo.value, "status_code", None) == 404


def test_post_is_rejected(mount: TransformableStaticFiles) -> None:
    with pytest.raises(Exception) as excinfo:
        asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=400", method="POST")))

    assert getattr(excinfo.value, "status_code", None) == 405


def test_missing_pillow_falls_back_to_original(
    mount: TransformableStaticFiles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(image_transform, "_PILImage", None)

    sent = asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=400")))

    start = _start(sent)
    assert start["status"] == 200
    assert dict(start["headers"])[b"content-type"] == b"image/png"
    assert dict(start["headers"])[b"cache-control"] == b"no-store"


def test_missing_pillow_warning_is_emitted_once(
    mount: TransformableStaticFiles,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(image_transform, "_PILImage", None)
    monkeypatch.setattr(image_transform, "_pillow_warning_emitted", False)

    with caplog.at_level("ERROR", logger=image_transform.__name__):
        asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=400")))
        asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=400")))
        asyncio.run(_collect(mount, _scope("/a/artifact.png", b"w=400")))

    assert len([r for r in caplog.records if "Pillow" in r.message]) == 1


def test_upscale_requests_share_one_cached_representation(
    mount: TransformableStaticFiles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renders = _record_renders(monkeypatch)
    responses = [_request(mount, width) for width in (1600, 1700, 1900, 2048, 99999)]

    assert all(_start(response)["status"] == 200 for response in responses)
    assert all(_body(response) == _body(responses[0]) for response in responses)
    assert len({dict(_start(response)["headers"])[b"etag"] for response in responses}) == 1
    assert sum(renders.values()) == 1
    assert len(_cache_files(mount)) == 1


def test_cache_entry_limit_uses_lru_without_changing_validators(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "cards"
    _write_png(root / "a" / "artifact.png")
    app = TransformableStaticFiles(directory=str(root), cache_directory=tmp_path / "thumbs", max_entries=2)
    renders = _record_renders(monkeypatch)

    first = _request(app, 200)
    _request(app, 300)
    touched = _request(app, 200)
    first_headers = dict(_start(first)["headers"])
    touched_headers = dict(_start(touched)["headers"])
    assert touched_headers[b"etag"] == first_headers[b"etag"]
    assert touched_headers[b"last-modified"] == first_headers[b"last-modified"]

    _request(app, 400)
    assert len(_cache_files(app)) <= 2
    still_cached = _request(app, 200)
    assert renders[200] == 1
    assert dict(_start(still_cached)["headers"])[b"etag"] == first_headers[b"etag"]
    _request(app, 300)
    assert renders[300] == 2, "The least recently accessed representation should have been evicted"
    assert len(_cache_files(app)) <= 2


def test_cache_byte_limit_evicts_files_and_reuses_the_survivor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "cards"
    _write_png(root / "a" / "artifact.png")
    probe = TransformableStaticFiles(directory=str(root), cache_directory=tmp_path / "probe")
    sizes = [len(_body(_request(probe, width))) for width in (400, 600)]
    budget = max(sizes)
    app = TransformableStaticFiles(
        directory=str(root), cache_directory=tmp_path / "bounded", max_entries=10, max_bytes=budget,
    )
    renders = _record_renders(monkeypatch)

    for width in (400, 600, 600, 400):
        response = _request(app, width)
        assert dict(_start(response)["headers"])[b"content-type"] == b"image/webp"
        assert sum(path.stat().st_size for path in _cache_files(app)) <= budget

    assert renders == {400: 2, 600: 1}


def test_eviction_after_response_starts_keeps_complete_thumbnail(tmp_path: Path) -> None:
    root = tmp_path / "cards"
    _write_png(root / "a" / "artifact.png")
    app = TransformableStaticFiles(directory=str(root), cache_directory=tmp_path / "thumbs", max_entries=1)

    async def requests():
        sent = []
        scope = _scope("/a/artifact.png", b"w=200")

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.start":
                first_file = _cache_files(app)[0]
                await _collect(app, _scope("/a/artifact.png", b"w=400"))
                assert not first_file.exists(), "Evict the first file after its headers, before its body"

        await app(scope, receive, send)
        return sent

    response = asyncio.run(requests())
    assert _start(response)["status"] == 200
    assert dict(_start(response)["headers"])[b"content-type"] == b"image/webp"
    with Image.open(io.BytesIO(_body(response))) as image:
        image.load()
        assert image.width == 200


def test_oversized_representation_falls_back_without_leaving_cache_files(tmp_path: Path) -> None:
    root = tmp_path / "cards"
    source = root / "a" / "artifact.png"
    _write_png(source)
    app = TransformableStaticFiles(
        directory=str(root), cache_directory=tmp_path / "thumbs", max_entry_bytes=1,
    )

    response = _request(app, 400)
    assert _start(response)["status"] == 200
    assert dict(_start(response)["headers"])[b"content-type"] == b"image/png"
    assert _body(response) == source.read_bytes()
    assert not _cache_files(app)
    assert not list(app.cache_directory.glob("*.tmp"))


def test_distinct_requests_do_not_grow_the_lock_registry(tmp_path: Path) -> None:
    root = tmp_path / "cards"
    _write_png(root / "a" / "artifact.png", size=(128, 96))
    app = TransformableStaticFiles(directory=str(root), cache_directory=tmp_path / "thumbs", max_entries=3)
    lock_count = len(app._entry_locks)
    assert 0 < lock_count <= 64

    for width in range(16, 96):
        response = _request(app, width)
        assert dict(_start(response)["headers"])[b"content-type"] == b"image/webp"

    assert len(app._entry_locks) == lock_count
    assert len(_cache_files(app)) <= 3
    # Persistent process-lock files must also be bounded by the stripe count.
    assert len(list((app.cache_directory / ".locks").glob("*"))) <= lock_count + 1


@pytest.mark.parametrize("header,validator", [
    (b"if-none-match", b"etag"),
    (b"if-modified-since", b"last-modified"),
])
def test_conditional_get_returns_304_for_the_thumbnail(
    mount: TransformableStaticFiles,
    header: bytes,
    validator: bytes,
) -> None:
    first = _request(mount, 400)
    first_headers = dict(_start(first)["headers"])
    response = _request(mount, 400, headers=[(header, first_headers[validator])])

    assert _start(response)["status"] == 304
    assert _body(response) == b""
    assert dict(_start(response)["headers"])[b"etag"] == first_headers[b"etag"]


@pytest.mark.parametrize("etag,status", [(b'"outdated"', 200), (b"*", 304)])
def test_if_none_match_takes_precedence_over_modification_date(
    mount: TransformableStaticFiles,
    etag: bytes,
    status: int,
) -> None:
    first = _request(mount, 400)
    first_headers = dict(_start(first)["headers"])
    response = _request(mount, 400, headers=[
        (b"if-none-match", etag),
        (b"if-modified-since", first_headers[b"last-modified"]),
    ])

    assert _start(response)["status"] == status
    assert _body(response) == (_body(first) if status == 200 else b"")


def test_source_replacement_invalidates_thumbnail_and_old_etag(tmp_path: Path) -> None:
    root = tmp_path / "cards"
    source = root / "a" / "artifact.png"
    _write_png(source)
    app = TransformableStaticFiles(directory=str(root), cache_directory=tmp_path / "thumbs")
    first = _request(app, 400)
    old_etag = dict(_start(first)["headers"])[b"etag"]
    previous = source.stat()
    _write_png(source, size=(480, 240))
    os.utime(source, ns=(previous.st_atime_ns, previous.st_mtime_ns + 2_000_000_000))

    response = _request(app, 400, headers=[(b"if-none-match", old_etag)])

    assert _start(response)["status"] == 200
    assert dict(_start(response)["headers"])[b"etag"] != old_etag
    assert _body(response) != _body(first)
    with Image.open(io.BytesIO(_body(response))) as image:
        image.load()
        assert image.size == (400, 200)


def test_head_has_thumbnail_headers_and_no_body(mount: TransformableStaticFiles) -> None:
    get = _request(mount, 400)
    head = _request(mount, 400, method="HEAD")
    get_headers = dict(_start(get)["headers"])
    head_headers = dict(_start(head)["headers"])

    assert _start(head)["status"] == 200
    assert _body(head) == b""
    for name in (b"content-type", b"content-length", b"etag", b"last-modified"):
        assert head_headers[name] == get_headers[name]
    assert int(head_headers[b"content-length"]) == len(_body(get))


def test_range_and_if_range_refer_to_the_thumbnail(mount: TransformableStaticFiles) -> None:
    full = _request(mount, 400)
    body = _body(full)
    headers = dict(_start(full)["headers"])
    partial = _request(mount, 400, headers=[(b"range", b"bytes=0-15"), (b"if-range", headers[b"etag"])])
    partial_headers = dict(_start(partial)["headers"])

    assert _start(partial)["status"] == 206
    assert _body(partial) == body[:16]
    assert partial_headers[b"content-range"] == f"bytes 0-15/{len(body)}".encode()
    assert partial_headers[b"content-length"] == b"16"
    assert partial_headers[b"content-type"] == b"image/webp"
    assert partial_headers[b"etag"] == headers[b"etag"]

    stale = _request(mount, 400, headers=[(b"range", b"bytes=0-15"), (b"if-range", b'"outdated"')])
    assert _start(stale)["status"] == 200
    assert _body(stale) == body

    unsatisfied = _request(mount, 400, headers=[(b"range", f"bytes={len(body)}-".encode())])
    assert _start(unsatisfied)["status"] == 416
    assert dict(_start(unsatisfied)["headers"])[b"content-range"] == f"*/{len(body)}".encode()


def test_multipart_range_and_head_use_thumbnail_bytes(mount: TransformableStaticFiles) -> None:
    full = _request(mount, 400)
    body = _body(full)
    response = _request(mount, 400, headers=[(b"range", b"bytes=0-7,32-47")])
    headers = dict(_start(response)["headers"])

    assert _start(response)["status"] == 206
    assert int(headers[b"content-length"]) == len(_body(response))
    assert headers[b"etag"] == dict(_start(full)["headers"])[b"etag"]
    # Starlette 0.47 uses Content-Range for the multipart descriptor; also accept
    # the standard Content-Type location if a later release corrects it.
    multipart_type = next(
        value for name, value in headers.items()
        if name in (b"content-type", b"content-range") and value.startswith(b"multipart/byteranges")
    )
    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + multipart_type + b"\nMIME-Version: 1.0\n\n" + _body(response)
    )
    parts = list(message.iter_parts())
    assert len(parts) == 2
    for part, (start, end) in zip(parts, ((0, 8), (32, 48))):
        assert part.get_content_type() == "image/webp"
        assert part["Content-Range"] == f"bytes {start}-{end - 1}/{len(body)}"
        assert part.get_payload(decode=True) == body[start:end]

    head = _request(mount, 400, method="HEAD", headers=[(b"range", b"bytes=0-7,32-47")])
    assert _start(head)["status"] == 206
    assert _body(head) == b""
    assert dict(_start(head)["headers"])[b"content-length"] == headers[b"content-length"]


def test_same_key_concurrent_requests_render_only_once(
    mount: TransformableStaticFiles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = image_transform._render_resized
    started = threading.Event()
    release = threading.Event()
    calls = []

    def render(*args) -> None:
        calls.append(args)
        started.set()
        assert release.wait(timeout=10), "Test did not release the renderer"
        original(*args)

    monkeypatch.setattr(image_transform, "_render_resized", render)

    async def requests():
        pending = asyncio.gather(*(_collect(mount, _scope("/a/artifact.png", b"w=400")) for _ in range(8)))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            # Keep the first encode in progress while other HTTP requests arrive.
            await asyncio.sleep(0.05)
        finally:
            release.set()
        return await asyncio.wait_for(pending, timeout=10)

    responses = asyncio.run(requests())
    assert len(calls) == 1
    assert all(_start(response)["status"] == 200 for response in responses)
    assert all(_body(response) == _body(responses[0]) for response in responses)


def test_distinct_key_rendering_respects_the_concurrency_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "cards"
    _write_png(root / "a" / "artifact.png")
    app = TransformableStaticFiles(
        directory=str(root), cache_directory=tmp_path / "thumbs", render_concurrency=2,
    )
    original = image_transform._render_resized
    guard = threading.Lock()
    release = threading.Event()
    two_running = threading.Event()
    active = maximum = 0

    def render(*args) -> None:
        nonlocal active, maximum
        with guard:
            active += 1
            maximum = max(maximum, active)
            if active >= 2:
                two_running.set()
        try:
            assert release.wait(timeout=10), "Test did not release the renderers"
            original(*args)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(image_transform, "_render_resized", render)

    async def requests():
        pending = asyncio.gather(*(
            _collect(app, _scope("/a/artifact.png", f"w={width}".encode()))
            for width in (200, 300, 400, 500, 600, 700)
        ))
        try:
            assert await asyncio.to_thread(two_running.wait, 5), "Independent transformations should overlap"
            await asyncio.sleep(0.05)
        finally:
            release.set()
        return await asyncio.wait_for(pending, timeout=10)

    responses = asyncio.run(requests())
    assert maximum == 2
    assert all(dict(_start(response)["headers"])[b"content-type"] == b"image/webp" for response in responses)


def test_independent_render_processes_publish_without_temporary_file_collisions(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    target = tmp_path / "shared.webp"
    _write_png(source, size=(128, 96))

    _run_process_pair(_process_render_worker, str(source), str(target))

    with Image.open(target) as image:
        image.load()
        assert image.format == "WEBP"
        assert image.size == (64, 48)
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.skipif(image_transform.os.name != "posix", reason="Shared-cache file locking requires POSIX")
def test_independent_http_processes_share_one_cached_render(tmp_path: Path) -> None:
    root = tmp_path / "cards"
    cache = tmp_path / "thumbs"
    _write_png(root / "a" / "artifact.png")

    responses = _run_process_pair(_process_http_worker, str(root), str(cache))

    assert all(response["status"] == 200 for response in responses)
    assert all(response["content_type"] == b"image/webp" for response in responses)
    assert responses[0]["body"] == responses[1]["body"]
    assert sum(response["renders"] for response in responses) == 1
    assert len(list(cache.glob("*.webp"))) == 1
    assert not list(cache.glob("*.tmp"))
