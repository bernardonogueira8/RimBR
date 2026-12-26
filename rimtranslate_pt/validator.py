"""Validador de qualidade (QA) para traduções no SQLite e para o mod RimWorld gerado em disco."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .models import ValidationIssue
from .placeholders import validate_placeholder_parity
from .storage import TranslationStore

# Tag XML válida no RimWorld (permite ponto em DefInjected, ex.: Gun_Pistol.verbs.0.label)
RE_VALID_XML_TAG = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")


def validate_store(store: TranslationStore, mod_package_id: str | None = None) -> list[ValidationIssue]:
    """Valida todas as entradas traduzidas salvas no banco SQLite."""
    issues: list[ValidationIssue] = []
    rows = store.get_all_translated_entries(mod_package_id=mod_package_id)

    seen_keys: set[tuple[str, str, str, str]] = set()

    for r in rows:
        pkg = r["mod_package_id"]
        rel_file = r["rel_file"]
        key = r["entry_key"]
        kind = r["kind"]
        may_req = r["may_require"] or ""
        src = r["source_text"]
        dst = r["translated_text"] or ""

        if not dst.strip():
            issues.append(
                ValidationIssue("error", "EMPTY_TRANSLATION", "Tradução vazia.", pkg, rel_file, key)
            )
            continue

        if kind in {"Keyed", "DefInjected"} and not RE_VALID_XML_TAG.match(key):
            issues.append(
                ValidationIssue(
                    "error",
                    "INVALID_XML_TAG",
                    f"Chave '{key}' não é um nome de tag XML válido.",
                    pkg,
                    rel_file,
                    key,
                )
            )

        dup_sig = (pkg.lower(), may_req, rel_file, key)
        if dup_sig in seen_keys:
            issues.append(
                ValidationIssue("warning", "DUPLICATE_KEY", f"Chave duplicada no arquivo {rel_file}.", pkg, rel_file, key)
            )
        seen_keys.add(dup_sig)

        for err in validate_placeholder_parity(src, dst):
            issues.append(ValidationIssue("error", "PLACEHOLDER_MISMATCH", err, pkg, rel_file, key))

        # Aviso suave se uma frase longa (>4 palavras) permaneceu idêntica ao inglês
        if len(src.split()) >= 5 and src.strip() == dst.strip():
            issues.append(
                ValidationIssue(
                    "warning",
                    "POSSIBLY_UNTRANSLATED",
                    "Texto longo idêntico ao original em inglês (verifique se faltou traduzir).",
                    pkg,
                    rel_file,
                    key,
                )
            )

    return issues


def validate_built_mod(mod_dir: Path) -> list[ValidationIssue]:
    """
    Audita o mod final gerado em disco:
    - About/About.xml válido e com campos obrigatórios
    - LoadFolders.xml válido e todas as pastas referenciadas existentes
    - Todos os XMLs de tradução bem-formados com <LanguageData> e sem chaves duplicadas
    """
    issues: list[ValidationIssue] = []

    about_path = mod_dir / "About" / "About.xml"
    if not about_path.is_file():
        issues.append(ValidationIssue("error", "MISSING_ABOUT", "About/About.xml não encontrado.", "", "About/About.xml", ""))
    else:
        try:
            about_root = ET.fromstring(about_path.read_text(encoding="utf-8"))
            for req_tag in ("name", "author", "packageId", "supportedVersions"):
                if about_root.find(req_tag) is None:
                    issues.append(
                        ValidationIssue("error", "ABOUT_MISSING_FIELD", f"Tag <{req_tag}> ausente em About.xml.", "", "About/About.xml", req_tag)
                    )
        except ET.ParseError as exc:
            issues.append(ValidationIssue("error", "INVALID_ABOUT_XML", f"XML inválido em About.xml: {exc}", "", "About/About.xml", ""))

    preview_path = mod_dir / "About" / "Preview.png"
    if not preview_path.is_file():
        issues.append(
            ValidationIssue("warning", "MISSING_PREVIEW", "About/Preview.png ausente (necessário para publicar na Steam Workshop).", "", "About/Preview.png", "")
        )
    elif preview_path.stat().st_size > 1024 * 1024:
        issues.append(
            ValidationIssue("error", "PREVIEW_TOO_LARGE", "About/Preview.png excede o limite de 1 MB da Steam Workshop.", "", "About/Preview.png", "")
        )

    lf_path = mod_dir / "LoadFolders.xml"
    if not lf_path.is_file():
        issues.append(ValidationIssue("error", "MISSING_LOADFOLDERS", "LoadFolders.xml não encontrado.", "", "LoadFolders.xml", ""))
    else:
        try:
            lf_root = ET.fromstring(lf_path.read_text(encoding="utf-8"))
            for ver_node in lf_root:
                for li in ver_node:
                    if li.tag != "li":
                        continue
                    rel = (li.text or "").strip().strip("/\\")
                    if rel and not (mod_dir / rel).is_dir():
                        issues.append(
                            ValidationIssue(
                                "error",
                                "MISSING_LOADFOLDER_TARGET",
                                f"Pasta '{rel}' referenciada em LoadFolders.xml não existe.",
                                li.attrib.get("IfModActive") or li.attrib.get("IfModActiveAll") or "",
                                "LoadFolders.xml",
                                rel,
                            )
                        )
        except ET.ParseError as exc:
            issues.append(ValidationIssue("error", "INVALID_LOADFOLDERS_XML", f"XML inválido em LoadFolders.xml: {exc}", "", "LoadFolders.xml", ""))

    mods_root = mod_dir / "Mods"
    if mods_root.is_dir():
        for xml_file in sorted(mods_root.rglob("*.xml")):
            rel_posix = xml_file.relative_to(mod_dir).as_posix()
            try:
                root = ET.fromstring(xml_file.read_text(encoding="utf-8"))
            except ET.ParseError as exc:
                issues.append(ValidationIssue("error", "INVALID_TRANSLATION_XML", f"XML malformado: {exc}", "", rel_posix, ""))
                continue

            if root.tag != "LanguageData":
                issues.append(
                    ValidationIssue("error", "WRONG_ROOT_TAG", f"Raiz esperada <LanguageData>, encontrada <{root.tag}>.", "", rel_posix, "")
                )
                continue

            local_seen: set[str] = set()
            for child in root:
                if child.tag in local_seen:
                    issues.append(
                        ValidationIssue("error", "DUPLICATE_XML_KEY", f"Tag <{child.tag}> duplicada no mesmo arquivo.", "", rel_posix, child.tag)
                    )
                local_seen.add(child.tag)

    return issues
