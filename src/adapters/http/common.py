"""公共数据 API 的请求快照。每次请求只读取一次活动 Bundle。"""
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response

from src.app.context import AppContext
from src.data.models.bundle import DataBundle
from src.data.repository.data_repository import DataNotReadyError


@dataclass(frozen=True, slots=True)
class Snapshot:
    context: AppContext
    bundle: DataBundle
    root_path: str = ""

    @property
    def version(self) -> str:
        return self.bundle.version or "local"


def error(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code, detail, headers={"Cache-Control": "no-store"})


async def current_snapshot(request: Request, response: Response) -> Snapshot:
    context = getattr(request.app.state, "ctx", None)
    repository = getattr(context, "data_repository", None)
    if repository is None or not repository.is_ready():
        raise error(503, "游戏数据尚未就绪")
    try:
        snapshot = Snapshot(context, repository.get_bundle(), request.scope.get("root_path", "").rstrip("/"))
    except DataNotReadyError:
        raise error(503, "游戏数据尚未就绪") from None
    response.headers["X-Data-Version"] = snapshot.version
    response.headers["Cache-Control"] = "no-store"
    return snapshot


Current = Annotated[Snapshot, Depends(current_snapshot)]
