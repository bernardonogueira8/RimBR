"""Extrator completo de strings traduzíveis de mods do RimWorld (Keyed, DefInjected, Strings e Defs)."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import SOURCE_LANGUAGE_FOLDER, TARGET_LANGUAGE_FOLDER
from .discovery import safe_parse_xml
from .models import ModInfo, TranslatableEntry

logger = logging.getLogger(__name__)

# Campos de texto traduzíveis oficiais do RimWorld (DefInjectionPackage / [TranslationHandle])
TRANSLATABLE_LEAF_FIELDS: frozenset[str] = frozenset({
    "label",
    "labelShort",
    "labelShortAdj",
    "labelPlural",
    "labelMale",
    "labelFemale",
    "labelNoun",
    "labelNounPretty",
    "labelMechanoids",
    "labelSocial",
    "labelCap",
    "overrideLabel",
    "customLabel",
    "description",
    "descriptionShort",
    "descriptionExtra",
    "baseDesc",
    "jobString",
    "reportString",
    "gerund",
    "verb",
    "pawnSingular",
    "pawnsPlural",
    "leaderTitle",
    "fixedName",
    "title",
    "titleShort",
    "titleFemale",
    "titleShortFemale",
    "inspectString",
    "letterLabel",
    "letterText",
    "beginLetter",
    "beginLetterLabel",
    "endMessage",
    "discoveredLetterTitle",
    "discoveredLetterText",
    "message",
    "helpText",
    "adjective",
    "stuffAdjective",
    "commandLabel",
    "commandDesc",
    "gizmoLabel",
    "gizmoDesc",
    "disabledReason",
    "fuelLabel",
    "fuelGizmoLabel",
    "outOfFuelMessage",
    "ingestCommandString",
    "ingestReportString",
    "formatString",
    "headerTip",
    "text",
    "deathMessage",
    "destroyedLabel",
    "destroyedOutLabel",
    "labelNoLocation",
    "summary",
    "tipString",
    "categoryLabel",
    "roleLabel",
    "successfullyRemovedHediffMessage",
    "battleLogEntry",
    # Campos extras encontrados em ResearchTabDef e mods da coleção (Vanilla Expanded, DMS, PipeSystem, etc.)
    "generalTitle",
    "generalDescription",
    "labelOverride",
    "labelForFullStatList",
    "blurb",
    "shortDescription",
    "descOverride",
    "satisfiedWhenText",
    "beginLetterContinue",
    "calledOffMessage",
    "finishedMessage",
    "letterTitle",
    "recoveryMessage",
    "baseInspectLine",
    "arrivalTextEnemy",
    "arrivalTextFriendly",
    "textEnemy",
    "textFriendly",
    "textWillArrive",
    "leaderDescription",
    "content",
})

# Listas cujos filhos <li> são strings traduzíveis diretas
TRANSLATABLE_STRING_LIST_FIELDS: frozenset[str] = frozenset({
    "rulesStrings",
    "customEffectDescriptions",
    "helpTexts",
    "descriptions",
    "extraTooltip",
    "tips",
})

# Contêineres onde vale descer recursivamente em busca de campos traduzíveis ou listas indexadas
TRAVERSABLE_CONTAINERS: frozenset[str] = frozenset({
    "stages",
    "degreeDatas",
    "verbs",
    "tools",
    "comps",
    "modExtensions",
    "ingestible",
    "rulePack",
    "questNameRules",
    "questDescriptionRules",
    "questContentRules",
    "properties",
    "roles",
    "upgrades",
    "nodes",
    "options",
    "thoughtStages",
    "hediffGivers",
    "abilities",
    "parts",
    "subParts",
    "attack",
    "recipes",
    "steps",
    "outcomes",
    "triggers",
})

# Padrões de texto que claramente NÃO são linguagem humana (caminhos, números, tipos C#, cores)
RE_PURE_NUMBER = re.compile(r"^[+-]?\d+(?:[.,]\d+)?%?$")
RE_VECTOR_OR_COLOR = re.compile(r"^\(\s*-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?){1,3}\s*\)$")
RE_ASSET_PATH = re.compile(r"^(?:Things|UI|Icons|Sounds|Effects|World|Motes|Textures)/[^\s]+$")
RE_CSHARP_TYPE = re.compile(r"^[A-Z][A-Za-z0-9_]*(?:\.[A-Z][A-Za-z0-9_]*){1,}$")


def is_translatable_text(text: str) -> bool:
    """Filtra valores vazios ou técnicos (números, bools, paths, tipos C#)."""
    s = text.strip()
    if not s:
        return False
    if s.lower() in {"true", "false", "null", "none"}:
        return False
    if RE_PURE_NUMBER.match(s):
        return False
    if RE_VECTOR_OR_COLOR.match(s):
        return False
    if RE_ASSET_PATH.match(s):
        return False
    if RE_CSHARP_TYPE.match(s):
        return False
    # Precisa conter pelo menos uma letra
    if not any(ch.isalpha() for ch in s):
        return False
    return True


def _combine_requirements(req_a: str | None, req_b: str | None) -> str | None:
    parts: list[str] = []
    for raw in (req_a, req_b):
        if not raw:
            continue
        for item in raw.split(","):
            norm = item.strip().lower()
            if norm and norm not in parts:
                parts.append(norm)
    return ",".join(parts) if parts else None


def _extract_language_xml_files(
    mod: ModInfo,
    lang_folder: str,
    subdir: str,
    kind: str,
) -> dict[tuple[str, str, str], TranslatableEntry]:
    """Extrai entradas de Languages/<lang>/<Keyed|DefInjected>/**/*.xml respeitando a ordem dos LoadFolders."""
    entries: dict[tuple[str, str, str], TranslatableEntry] = {}

    for load_dir in mod.active_load_dirs:
        folder_req = mod.load_dir_requirements.get(load_dir)
        base_dir = load_dir / "Languages" / lang_folder / subdir
        if not base_dir.is_dir():
            continue
        for xml_file in sorted(base_dir.rglob("*.xml")):
            root = safe_parse_xml(xml_file)
            if root is None or root.tag != "LanguageData":
                continue
            rel_inside = xml_file.relative_to(base_dir).as_posix()
            rel_file = f"{subdir}/{rel_inside}"
            def_type = xml_file.relative_to(base_dir).parts[0] if kind == "DefInjected" and len(xml_file.relative_to(base_dir).parts) > 1 else None

            for child in root:
                if not isinstance(child.tag, str):
                    continue
                text = child.text or ""
                if not is_translatable_text(text):
                    continue
                key = child.tag.strip()
                entries[(rel_file, key, folder_req or "")] = TranslatableEntry(
                    mod_package_id=mod.package_id,
                    mod_name=mod.name,
                    kind=kind,  # type: ignore[arg-type]
                    rel_file=rel_file,
                    key=key,
                    source_text=text,
                    def_type=def_type,
                    field_name=key.rsplit(".", 1)[-1] if "." in key else key,
                    may_require=folder_req,
                )

    return entries


def _extract_strings_files(
    mod: ModInfo,
    lang_folder: str,
) -> dict[tuple[str, str, str], TranslatableEntry]:
    """Extrai arquivos Languages/<lang>/Strings/**/*.txt linha por linha."""
    entries: dict[tuple[str, str, str], TranslatableEntry] = {}

    for load_dir in mod.active_load_dirs:
        folder_req = mod.load_dir_requirements.get(load_dir)
        base_dir = load_dir / "Languages" / lang_folder / "Strings"
        if not base_dir.is_dir():
            continue
        for txt_file in sorted(base_dir.rglob("*.txt")):
            rel_inside = txt_file.relative_to(base_dir).as_posix()
            rel_file = f"Strings/{rel_inside}"
            try:
                lines = txt_file.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            except OSError as exc:
                logger.warning("Erro lendo Strings %s: %s", txt_file, exc)
                continue

            for idx, line in enumerate(lines):
                if not is_translatable_text(line):
                    continue
                key = f"line:{idx}"
                entries[(rel_file, key, folder_req or "")] = TranslatableEntry(
                    mod_package_id=mod.package_id,
                    mod_name=mod.name,
                    kind="Strings",
                    rel_file=rel_file,
                    key=key,
                    source_text=line,
                    field_name="string_line",
                    may_require=folder_req,
                )

    return entries


def _walk_def_element(
    elem: ET.Element,
    prefix: str,
    collected: list[tuple[str, str, str]],
) -> None:
    """
    Percorre um elemento <Def> extraindo pares (chave_DefInjected, field_name, texto).
    Usa indexação 0-based para listas <li>, padrão oficial do DefInjected do RimWorld.
    """
    for child in elem:
        if not isinstance(child.tag, str):
            continue
        tag = child.tag.strip()
        if tag in {"defName", "thingClass", "workerClass", "driverClass", "texPath", "soundCast", "graphicClass"}:
            continue

        # Caso 1: Lista direta de strings traduzíveis (ex.: rulesStrings, customEffectDescriptions)
        if tag in TRANSLATABLE_STRING_LIST_FIELDS:
            li_idx = 0
            for item in child:
                if item.tag == "li":
                    val = item.text or ""
                    if is_translatable_text(val):
                        collected.append((f"{prefix}.{tag}.{li_idx}", tag, val))
                    li_idx += 1
            continue

        # Caso 2: Campo folha traduzível (sem filhos estruturais)
        if tag in TRANSLATABLE_LEAF_FIELDS and len(child) == 0:
            val = child.text or ""
            if is_translatable_text(val):
                collected.append((f"{prefix}.{tag}", tag, val))
            continue

        # Caso 3: Contêiner conhecido (pode conter <li> ou subcampos)
        if tag in TRAVERSABLE_CONTAINERS and len(child) > 0:
            has_li = any(sub.tag == "li" for sub in child)
            if has_li:
                li_idx = 0
                for sub in child:
                    if sub.tag == "li":
                        if len(sub) == 0:
                            val = sub.text or ""
                            if tag in TRANSLATABLE_STRING_LIST_FIELDS and is_translatable_text(val):
                                collected.append((f"{prefix}.{tag}.{li_idx}", tag, val))
                        else:
                            _walk_def_element(sub, f"{prefix}.{tag}.{li_idx}", collected)
                        li_idx += 1
            else:
                _walk_def_element(child, f"{prefix}.{tag}", collected)


def _extract_defs_as_definjected(mod: ModInfo) -> dict[tuple[str, str, str], TranslatableEntry]:
    """
    Varre Defs/**/*.xml em todas as pastas ativas do mod e gera entradas DefInjected
    exatamente no formato esperado pelo RimWorld.
    Chave de deduplicação: (def_type, key, may_require).
    """
    entries: dict[tuple[str, str, str], TranslatableEntry] = {}

    for load_dir in mod.active_load_dirs:
        folder_req = mod.load_dir_requirements.get(load_dir)
        defs_dir = load_dir / "Defs"
        if not defs_dir.is_dir():
            continue

        for xml_file in sorted(defs_dir.rglob("*.xml")):
            root = safe_parse_xml(xml_file)
            if root is None or root.tag != "Defs":
                continue

            stem_name = xml_file.name
            for def_elem in root:
                if not isinstance(def_elem.tag, str):
                    continue
                # Ignora bases abstratas sem defName (não podem receber DefInjected direto)
                is_abstract = def_elem.attrib.get("Abstract", "").lower() == "true"
                def_name_elem = def_elem.find("defName")
                if def_name_elem is None or not (def_name_elem.text and def_name_elem.text.strip()):
                    if is_abstract:
                        continue
                    continue

                def_name = def_name_elem.text.strip()
                def_type = def_elem.tag.strip()
                may_require = (
                    def_elem.attrib.get("MayRequire")
                    or def_elem.attrib.get("MayRequireAnyOf")
                    or ""
                ).strip()

                # Se a Def requer outro mod/DLC, preserva MayRequire e combina com eventual requisito da pasta (LoadFolders)
                def_req: str | None = None
                if may_require and "MayRequire" in def_elem.attrib:
                    def_req = ",".join(
                        p.strip().lower() for p in may_require.split(",") if p.strip()
                    )
                norm_may_require = _combine_requirements(folder_req, def_req)

                collected: list[tuple[str, str, str]] = []
                _walk_def_element(def_elem, def_name, collected)

                if not collected:
                    continue

                # Captura o label da própria Def como dica de contexto para traduzir description/stages com gênero correto
                def_label = next((val for _, fname, val in collected if fname == "label"), None)
                rel_file = f"DefInjected/{def_type}/{stem_name}"

                for key, field_name, val in collected:
                    ctx = None
                    if def_label and field_name != "label":
                        ctx = f"{def_type} '{def_label}'"
                    entries[(def_type, key, norm_may_require or "")] = TranslatableEntry(
                        mod_package_id=mod.package_id,
                        mod_name=mod.name,
                        kind="DefInjected",
                        rel_file=rel_file,
                        key=key,
                        source_text=val,
                        def_type=def_type,
                        field_name=field_name,
                        may_require=norm_may_require,
                        context_hint=ctx,
                    )

    return entries


def extract_mod_entries(mod: ModInfo) -> list[TranslatableEntry]:
    """
    Extrai todas as entradas traduzíveis de um mod (Keyed + DefInjected + Defs + Strings).
    Se um mod já tiver uma chave em Languages/English/DefInjected, ela sobrescreve a gerada por Defs/.
    """
    keyed = _extract_language_xml_files(mod, SOURCE_LANGUAGE_FOLDER, "Keyed", "Keyed")
    strings = _extract_strings_files(mod, SOURCE_LANGUAGE_FOLDER)

    defs_map = _extract_defs_as_definjected(mod)
    eng_definj = _extract_language_xml_files(mod, SOURCE_LANGUAGE_FOLDER, "DefInjected", "DefInjected")

    # Mescla Defs + Languages/English/DefInjected evitando duplicar a mesma (def_type, key, may_require)
    merged_definj: dict[tuple[str, str, str], TranslatableEntry] = dict(defs_map)
    for (_, key, req), entry in eng_definj.items():
        merged_definj[(entry.def_type or "", key, req)] = entry

    result: list[TranslatableEntry] = []
    result.extend(keyed.values())
    result.extend(merged_definj.values())
    result.extend(strings.values())
    return result


def extract_existing_ptbr_map(mod: ModInfo, lang_folder: str = TARGET_LANGUAGE_FOLDER) -> dict[tuple[str, str, str], str]:
    """
    Extrai traduções PT-BR já existentes dentro do próprio mod (se houver),
    retornando um mapa (kind, rel_file_ou_deftype, key) -> texto_ptbr
    para semear a memória de tradução sem gastar tokens de API.
    """
    existing: dict[tuple[str, str, str], str] = {}
    if not mod.has_native_ptbr:
        return existing

    for (_, key, _), entry in _extract_language_xml_files(mod, lang_folder, "Keyed", "Keyed").items():
        existing[("Keyed", entry.rel_file, key)] = entry.source_text

    for (_, key, _), entry in _extract_language_xml_files(mod, lang_folder, "DefInjected", "DefInjected").items():
        existing[("DefInjected", entry.def_type or "", key)] = entry.source_text

    for (_, key, _), entry in _extract_strings_files(mod, lang_folder).items():
        existing[("Strings", entry.rel_file, key)] = entry.source_text

    return existing
