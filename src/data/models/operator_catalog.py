"""程序查询索引。只引用本次加载的领域对象、游戏表行和素材文件名。"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from unicodedata import normalize

from src.data.models._operator_impl import OperatorImpl
from src.domain.models.operator import Operator


def exact_key(value: str) -> str:
    return normalize("NFKC", value).strip().casefold()


@dataclass(frozen=True, slots=True)
class OperatorEntry:
    op: Operator
    raw: dict
    kind: str
    base_id: str
    form_ids: tuple[str, ...]
    related_ids: tuple[str, ...]
    default_skin_id: str | None

    @property
    def playable(self) -> bool:
        return self.kind == "operator"


@dataclass(frozen=True, slots=True)
class OperatorCatalog:
    entries: dict[str, OperatorEntry]
    names: dict[str, list[str]]
    exact: dict[str, list[str]]
    images: dict[tuple[str, str], str]
    voice_words: dict[str, list[tuple[str, dict]]]
    voice_packs: dict[str, list[str]]


def _image_index(assets: Path) -> dict[tuple[str, str], str]:
    images = {}
    for directory in ("avatar", "portrait", "skill", "item", "building_skill", "profession",
                      "sub_profession", "nation", "group", "team", "rarity"):
        folder = assets / directory
        if folder.is_symlink() or not folder.is_dir():
            continue
        with os.scandir(folder) as files:
            for file in files:
                stem, _, suffix = file.name.rpartition(".")
                if (suffix.lower() in {"png", "webp", "jpg", "jpeg"} and stem
                        and file.is_file(follow_symlinks=False)):
                    key = (directory, stem)
                    images[key] = min(images.get(key, file.name), file.name)
    return images


def build_catalog(assets: Path, tables: dict, operators: dict[str, Operator]) -> OperatorCatalog:
    game = tables["gamedata"]
    patches = game["char_patch_table"]
    forms = {form: base for base, info in (patches.get("infos") or {}).items()
             for form in info["tmplIds"] if base in operators and form in patches.get("patchChars", {})}
    groups = {member: tuple(group) for group in (game["char_meta_table"].get("spCharGroups") or {}).values()
              for member in group}
    skins = game["skin_table"]
    entries, names, exact = {}, {}, {}
    for oid in sorted(set(operators) | set(forms)):
        base = forms.get(oid, oid)
        if oid != base:
            raw = patches["patchChars"][oid]
            op = OperatorImpl(oid, raw, tables)
            original = operators[base]
            op.sex, op.birthday, op.race = original.sex, original.birthday, original.race
            op.nation, op.nation_id = original.nation, original.nation_id
            op.group, op.group_id = original.group, original.group_id
            op.team, op.team_id = original.team, original.team_id
            op.drawer = op.drawer or original.drawer
            kind = "form"
            default_skin = (skins.get("buildinPatchMap") or {}).get(base, {}).get(oid)
        else:
            raw = game["character_table"][oid]
            op = operators[oid]
            kind = "operator"
            if raw.get("isNotObtainable"):
                kind = "reserve" if op.name.startswith("预备干员") else "temporary"
            default_skin = (skins.get("buildinEvolveMap") or {}).get(oid, {}).get("0")
        form_ids = (base, *(key for key, owner in forms.items() if owner == base and key != base))
        entries[oid] = OperatorEntry(op, raw, kind, base, form_ids, groups.get(base, (base,)), default_skin)
        if kind == "operator":
            names.setdefault(op.name, []).append(oid)
            keys = (oid, op.name, op.number, op.en_name)
        elif kind == "form":
            keys = (oid, op.name + op.classes)
        else:
            continue
        for key in {exact_key(key) for key in keys if key}:
            exact.setdefault(key, []).append(oid)

    voices = game["charword_table"]
    words, packs = {}, {}
    for collection in ("charWords", "charExtraWords"):
        for key, word in (voices.get(collection) or {}).items():
            words.setdefault(word["wordKey"], []).append((key, word))
    for key, pack in (voices.get("voiceLangDict") or {}).items():
        packs.setdefault(pack["charId"], []).append(key)
    for owner, keys in packs.items():
        keys.sort(key=lambda key: (key != owner, key))
    return OperatorCatalog(entries, names, exact, _image_index(assets), words, packs)
