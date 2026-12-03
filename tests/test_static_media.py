from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from src.app import static_media
from src.app.static_media import (
    ERROR_CACHE_CONTROL,
    IMMUTABLE_CACHE_CONTROL,
    REVALIDATE_CACHE_CONTROL,
    StaticCacheControlMiddleware,
    StaticCachePolicy,
    install_static_mime_types,
)


def _headers_of(messages: list[dict]) -> dict[bytes, bytes]:
    start = next(m for m in messages if m["type"] == "http.response.start")
    return dict(start["headers"])


def _call_middleware(
    middleware: StaticCacheControlMiddleware,
    *,
    scope_path: str,
) -> list[dict]:
    sent: list[dict] = []

    async def receiver() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def sender(message: dict) -> None:
        sent.append(message)

    scope = {"type": "http", "path": scope_path, "method": "GET", "headers": []}
    asyncio.run(middleware(scope, receiver, sender))
    return sent


def _status_app(status: int, headers: list[tuple[bytes, bytes]] | None = None):
    async def app(scope, receive, send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": headers or [],
            }
        )
        await send({"type": "http.response.body", "body": b"payload"})

    return app


def test_install_static_mime_types_registers_webp_without_system_mime_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = mimetypes.MimeTypes(filenames=[])
    database.types_map[True].pop(".webp", None)
    monkeypatch.setattr(mimetypes, "_db", database)
    monkeypatch.setattr(static_media, "_installed", False)
    assert mimetypes.guess_type("char_1035_wisdel#1.webp")[0] is None

    install_static_mime_types()

    assert mimetypes.guess_type("char_1035_wisdel#1.webp")[0] == "image/webp"


def test_file_response_uses_image_webp_for_webp_suffix(tmp_path: Path) -> None:
    install_static_mime_types()
    skin = tmp_path / "char_1035_wisdel#1.webp"
    skin.write_bytes(b"RIFF....WEBP")

    response = FileResponse(skin)

    assert response.media_type == "image/webp"


def test_card_mount_gets_immutable_cache_control() -> None:
    middleware = StaticCacheControlMiddleware(
        _status_app(200, [(b"content-type", b"image/png")])
    )

    messages = _call_middleware(
        middleware,
        scope_path="/cards/operator_info/operator:char_1:ade7aa2:card-v21/artifact.png",
    )

    assert _headers_of(messages)[b"cache-control"] == IMMUTABLE_CACHE_CONTROL.encode()


@pytest.mark.parametrize("path", [
    "/char-skins/char_002_amiya#1.webp",
    "/integrated-strategy-collectible-icons/rogue_1_relic_001.png",
    "/game-assets/chararts/a.png",
    "/cards/search_selection/r_" + "a" * 64 + "/artifact.png",
])
def test_unversioned_mounts_require_revalidation(path: str) -> None:
    middleware = StaticCacheControlMiddleware(_status_app(200))

    messages = _call_middleware(middleware, scope_path=path)

    assert _headers_of(messages)[b"cache-control"] == b"public, no-cache"


@pytest.mark.parametrize(("mount_path", "resource_path"), [
    ("/game-assets", "avatar.png"),
    ("/cards", "search_selection/r_" + "a" * 64 + "/artifact.png"),
])
def test_static_file_revalidation_detects_replaced_resource(
    tmp_path: Path,
    mount_path: str,
    resource_path: str,
) -> None:
    asset = tmp_path / resource_path
    asset.parent.mkdir(parents=True, exist_ok=True)
    asset.write_bytes(b"first-release-image")
    app = FastAPI()
    app.add_middleware(StaticCacheControlMiddleware)
    app.mount(mount_path, StaticFiles(directory=tmp_path))
    url = f"{mount_path}/{resource_path}"

    with TestClient(app) as client:
        first = client.get(url)
        assert first.status_code == 200
        assert first.headers["cache-control"] == REVALIDATE_CACHE_CONTROL

        headers = {"If-None-Match": first.headers["etag"]}
        unchanged = client.get(url, headers=headers)
        assert unchanged.status_code == 304
        assert unchanged.headers["cache-control"] == REVALIDATE_CACHE_CONTROL
        assert unchanged.content == b""

        asset.write_bytes(b"updated-release-image-with-a-new-size")
        updated = client.get(url, headers=headers)
        assert updated.status_code == 200
        assert updated.headers["etag"] != first.headers["etag"]
        assert updated.headers["cache-control"] == REVALIDATE_CACHE_CONTROL
        assert updated.content == asset.read_bytes()


def test_missing_static_file_explicitly_disables_caching(tmp_path: Path) -> None:
    app = FastAPI()
    app.add_middleware(StaticCacheControlMiddleware)
    app.mount("/cards", StaticFiles(directory=tmp_path))

    with TestClient(app) as client:
        response = client.get("/cards/missing.png")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("status", [400, 405, 416, 500, 503])
def test_static_error_responses_are_not_stored(status: int) -> None:
    middleware = StaticCacheControlMiddleware(_status_app(status))

    messages = _call_middleware(middleware, scope_path="/cards/a/b/artifact.png")

    assert _headers_of(messages)[b"cache-control"] == ERROR_CACHE_CONTROL.encode()


def test_unrelated_paths_keep_their_headers() -> None:
    middleware = StaticCacheControlMiddleware(_status_app(200))

    messages = _call_middleware(middleware, scope_path="/mcp")

    assert b"cache-control" not in _headers_of(messages)


@pytest.mark.parametrize("status", [200, 304, 404, 500])
def test_existing_cache_control_is_preserved(status: int) -> None:
    middleware = StaticCacheControlMiddleware(
        _status_app(status, [(b"cache-control", b"private, max-age=0")])
    )

    messages = _call_middleware(middleware, scope_path="/cards/a/b/artifact.png")

    assert _headers_of(messages)[b"cache-control"] == b"private, max-age=0"


def test_custom_policies_override_defaults() -> None:
    middleware = StaticCacheControlMiddleware(
        _status_app(200),
        policies=[StaticCachePolicy("/cards", "no-store")],
    )

    messages = _call_middleware(middleware, scope_path="/cards/a/b/artifact.png")

    assert _headers_of(messages)[b"cache-control"] == b"no-store"
