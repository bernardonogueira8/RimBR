"""Descoberta local de mods do RimWorld, leitura de About.xml e resolução de LoadFolders.xml."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import PipelineConfig, TARGET_LANGUAGE_FOLDER
from .models import CollectionMod, ModInfo
from .steam_collection import load_collection_manifest

logger = logging.getLogger(__name__)

# Base + DLCs oficiais do RimWorld (incluídas para extrair camadas condicionais de compatibilidade DLC)
OFFICIAL_RIMWORLD_PACKAGES: frozenset[str] = frozenset({
    "ludeon.rimworld",
    "ludeon.rimworld.royalty",
    "ludeon.rimworld.ideology",
    "ludeon.rimworld.biotech",
    "ludeon.rimworld.anomaly",
    "ludeon.rimworld.odyssey",
})


def safe_parse_xml(path: Path) -> ET.Element | None:
    """Lê um XML do RimWorld com tolerância a BOM e caracteres de controle inválidos."""
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
        # Remove caracteres de controle XML 1.0 ilegais (exceto \t, \n, \r)
        cleaned = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", raw)
        return ET.fromstring(cleaned)
    except ET.ParseError as exc:
        logger.warning("Falha ao parsear XML %s: %s", path, exc)
        return None
    except OSError as exc:
        logger.warning("Erro de I/O lendo %s: %s", path, exc)
        return None


def _child_text_ci(elem: ET.Element, tag_name: str) -> str:
    target = tag_name.lower()
    for child in elem:
        if child.tag.lower() == target and child.text:
            return child.text.strip()
    return ""


def _parse_version_tuple(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", v)
    return tuple(int(n) for n in nums) if nums else (0,)


def parse_about_xml(mod_dir: Path, workshop_id: str | None = None) -> ModInfo | None:
    """Parseia About/About.xml de um mod do RimWorld."""
    about_path = mod_dir / "About" / "About.xml"
    if not about_path.is_file():
        return None

    root = safe_parse_xml(about_path)
    if root is None:
        return None

    name = _child_text_ci(root, "name") or mod_dir.name
    author = _child_text_ci(root, "author") or "Unknown"
    package_id = _child_text_ci(root, "packageId")
    if not package_id:
        # Fallback determinístico para mods antigos sem packageId explícito
        slug = re.sub(r"[^a-z0-9]+", "", name.lower()) or mod_dir.name.lower()
        author_slug = re.sub(r"[^a-z0-9]+", "", author.lower()) or "unknown"
        package_id = f"{author_slug}.{slug}"

    supported_versions: list[str] = []
    for child in root:
        if child.tag.lower() == "supportedversions":
            for li in child:
                if li.tag.lower() == "li" and li.text and li.text.strip():
                    supported_versions.append(li.text.strip())

    return ModInfo(
        workshop_id=workshop_id,
        package_id=package_id.strip(),
        name=name.strip(),
        author=author.strip(),
        root_dir=mod_dir,
        supported_versions=supported_versions,
    )


def resolve_load_folders_with_requirements(
    mod_dir: Path,
    target_version: str = "1.6",
    active_package_ids: set[str] | None = None,
) -> list[tuple[Path, str | None]]:
    """
    Resolve a ordem de pastas carregadas por um mod do RimWorld para a versão alvo,
    retornando pares (caminho_da_pasta, may_require_condicional_ou_None).
    Segue as regras oficiais do RimWorld:
    1. Se LoadFolders.xml existir, escolhe <v{target_version}> ou a versão mais próxima <= target (ou mais recente).
    2. Avalia atributos IfModActive / IfModActiveAll / IfModNotActive quando o conjunto de mods ativos é informado.
    3. Caso não exista LoadFolders.xml, usa o fallback oficial: raiz, Common/, e pasta da versão alvo (ex.: 1.6/).
    """
    active_lower = {p.lower() for p in active_package_ids} if active_package_ids else None
    lf_path = mod_dir / "LoadFolders.xml"
    resolved: list[tuple[Path, str | None]] = []
    seen_paths: set[Path] = set()

    if lf_path.is_file():
        root = safe_parse_xml(lf_path)
        if root is not None:
            version_nodes: dict[str, ET.Element] = {}
            for child in root:
                tag = child.tag.strip()
                if tag.lower().startswith("v") and re.match(r"^v\d+\.\d+", tag, re.IGNORECASE):
                    version_nodes[tag[1:]] = child

            selected_node: ET.Element | None = None
            if target_version in version_nodes:
                selected_node = version_nodes[target_version]
            elif version_nodes:
                target_tuple = _parse_version_tuple(target_version)
                le_versions = [
                    v for v in version_nodes if _parse_version_tuple(v) <= target_tuple
                ]
                chosen_v = (
                    max(le_versions, key=_parse_version_tuple)
                    if le_versions
                    else max(version_nodes, key=_parse_version_tuple)
                )
                selected_node = version_nodes[chosen_v]

            if selected_node is not None:
                for li in selected_node:
                    if li.tag.lower() != "li":
                        continue
                    if_active = li.attrib.get("IfModActive") or li.attrib.get("ifModActive")
                    if_active_all = li.attrib.get("IfModActiveAll") or li.attrib.get("ifModActiveAll")
                    if_not_active = li.attrib.get("IfModNotActive") or li.attrib.get("ifModNotActive")

                    folder_req: str | None = None
                    if if_active_all:
                        required = [x.strip().lower() for x in if_active_all.split(",") if x.strip()]
                        if active_lower is None or not all(r in active_lower for r in required):
                            continue
                        folder_req = ",".join(required)
                    elif if_active:
                        options = [x.strip().lower() for x in if_active.split(",") if x.strip()]
                        if active_lower is None:
                            continue
                        matched = [r for r in options if r in active_lower]
                        if not matched:
                            continue
                        # Se havia 1 único mod em IfModActive (ex.: Ludeon.RimWorld.Biotech), propaga como requisito
                        if len(options) == 1:
                            folder_req = options[0]
                        elif len(matched) == 1:
                            folder_req = matched[0]

                    if if_not_active and active_lower is not None:
                        forbidden = [x.strip().lower() for x in if_not_active.split(",") if x.strip()]
                        # Só bloqueia se o mod proibido NÃO for DLC opcional não-determinada; para mods do pack respeita
                        if any(f in active_lower and f not in OFFICIAL_RIMWORLD_PACKAGES for f in forbidden):
                            continue

                    rel = (li.text or "").strip().strip("/\\")
                    candidate = mod_dir if not rel else (mod_dir / rel)
                    if candidate.is_dir() and candidate not in seen_paths:
                        seen_paths.add(candidate)
                        resolved.append((candidate, folder_req))

    if not resolved:
        candidates = [mod_dir, mod_dir / "Common", mod_dir / target_version]
        if not (mod_dir / target_version).is_dir():
            ver_dirs = [
                p for p in mod_dir.iterdir()
                if p.is_dir() and re.match(r"^\d+\.\d+$", p.name)
            ]
            if ver_dirs:
                target_tuple = _parse_version_tuple(target_version)
                le_dirs = [p for p in ver_dirs if _parse_version_tuple(p.name) <= target_tuple]
                best = (
                    max(le_dirs, key=lambda p: _parse_version_tuple(p.name))
                    if le_dirs
                    else max(ver_dirs, key=lambda p: _parse_version_tuple(p.name))
                )
                candidates.append(best)

        for cand in candidates:
            if cand.is_dir() and cand not in seen_paths:
                seen_paths.add(cand)
                resolved.append((cand, None))

    return resolved


def resolve_load_folders(
    mod_dir: Path,
    target_version: str = "1.6",
    active_package_ids: set[str] | None = None,
) -> list[Path]:
    """Compatibilidade: retorna apenas a lista ordenada de pastas resolvidas."""
    return [p for p, _ in resolve_load_folders_with_requirements(mod_dir, target_version, active_package_ids)]


def discover_mods(
    config: PipelineConfig,
    only_collection: bool = True,
) -> tuple[list[ModInfo], list[CollectionMod]]:
    """
    Localiza os mods instalados no disco e cruza com o manifesto da coleção.
    Retorna: (mods_encontrados, mods_da_colecao_ausentes_no_disco).
    """
    collection_mods: list[CollectionMod] = []
    if config.collection_file.is_file():
        collection_mods = load_collection_manifest(config.collection_file)

    target_collection: list[CollectionMod] = [
        m for m in collection_mods
        if (m.exclude_reason is None) or (config.include_deprecated and m.exclude_reason == "deprecated")
    ]
    target_ids = {m.workshop_id for m in target_collection} | set(config.extra_workshop_ids)

    raw_mods: list[ModInfo] = []
    found_workshop_ids: set[str] = set()

    if config.workshop_dir and config.workshop_dir.is_dir():
        for entry in sorted(config.workshop_dir.iterdir()):
            if not entry.is_dir():
                continue
            wid = entry.name
            if only_collection and target_ids and wid not in target_ids:
                continue
            info = parse_about_xml(entry, workshop_id=wid)
            if info:
                raw_mods.append(info)
                found_workshop_ids.add(wid)

    if config.local_mods_dir and config.local_mods_dir.is_dir() and not only_collection:
        for entry in sorted(config.local_mods_dir.iterdir()):
            if not entry.is_dir():
                continue
            info = parse_about_xml(entry, workshop_id=None)
            if info and info.package_id.lower() != config.mod_package_id.lower():
                raw_mods.append(info)

    # Inclui DLCs oficiais do RimWorld para extrair pastas condicionais de compatibilidade (ex.: Biotech/Ideology/Royalty/Anomaly/Odyssey).
    # Os requisitos IfModActive dessas pastas são propagados para LoadFolders.xml final via IfModActiveAll!
    active_pkg_ids = {m.package_id.lower() for m in raw_mods} | set(OFFICIAL_RIMWORLD_PACKAGES)

    for mod in raw_mods:
        pairs = resolve_load_folders_with_requirements(
            mod.root_dir,
            target_version=config.target_version,
            active_package_ids=active_pkg_ids,
        )
        mod.active_load_dirs = [p for p, _ in pairs]
        mod.load_dir_requirements = {p: req for p, req in pairs}
        mod.has_native_ptbr = any(
            (d / "Languages" / TARGET_LANGUAGE_FOLDER).is_dir()
            for d in mod.active_load_dirs
        )

    missing = [m for m in target_collection if m.workshop_id not in found_workshop_ids]
    return raw_mods, missing
