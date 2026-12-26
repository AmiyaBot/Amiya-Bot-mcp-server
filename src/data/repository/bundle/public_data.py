"""从当前解包目录生成公共文件清单，不扫描资源仓库、脚本或运行时目录。"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from src.data.models.public_data import PublicData, PublicFile


PUBLIC_DIRECTORIES = (
    "excel", "levels", "battle", "building", "art", "story", "levelscripts", "bakemuzzledata",
)
PUBLIC_ROOT_FILES = ("buff_table.json",)


def _json_paths(directory: Path, *, root: bool = False) -> Iterator[Path]:
    # 跟随符号链接可能把快照外的内容带入公开索引。
    with os.scandir(directory) as entries:
        for entry in entries:
            name = entry.name
            if name.startswith(".") or "\\" in name or entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if not root or name in PUBLIC_DIRECTORIES:
                    yield from _json_paths(Path(entry.path))
            elif entry.is_file(follow_symlinks=False) and name.endswith(".json"):
                if not root or name in PUBLIC_ROOT_FILES:
                    yield Path(entry.path)


def _invalid_constant(value: str) -> None:
    # Python 默许的 NaN / Infinity 无法由浏览器的 JSON.parse 读取。
    raise ValueError(f"非法 JSON 常量: {value}")


def _read_file(path: Path) -> tuple[PublicFile, float]:
    with path.open("rb") as source:
        raw = source.read()
        modified = os.fstat(source.fileno()).st_mtime
    try:
        json.loads(raw.decode("utf-8-sig"), parse_constant=_invalid_constant)
    except ValueError as error:
        raise ValueError(f"公开数据不是有效 JSON: {path}") from error
    return PublicFile.from_bytes(raw), modified


def build_public_data(game_root: Path, version: str | None) -> PublicData:
    if game_root.is_symlink():
        raise ValueError("公开数据根目录不能是符号链接")
    paths = sorted(_json_paths(game_root, root=True))
    if not paths:
        raise ValueError("没有可发布的 JSON 文件")
    files = {}
    latest = 0.0
    # 在 Bundle 加载线程或更新子进程内完成。压缩内容随快照回收，无需清理独立缓存。
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="public-json") as pool:
        for path, (file, modified) in zip(paths, pool.map(_read_file, paths)):
            files[path.relative_to(game_root).as_posix()] = file
            latest = max(latest, modified)
    manifest = {
        "version": version or "local",
        "updatedAt": datetime.fromtimestamp(latest, timezone.utc).isoformat(timespec="seconds"),
        "files": {
            name: {"size": file.size, "sha256": file.sha256}
            for name, file in files.items()
        },
    }
    raw = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
    return PublicData(manifest=PublicFile.from_bytes(raw), files=files)
