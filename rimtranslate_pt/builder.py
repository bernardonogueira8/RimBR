"""Construtor do mod unificado RimWorld (About.xml, LoadFolders.xml condicional, Steam Workshop assets e BBCode)."""

from __future__ import annotations

import hashlib
import logging
import shutil
import sqlite3
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from .config import PipelineConfig
from .models import ModCoverageStats
from .placeholders import validate_placeholder_parity
from .storage import TranslationStore
from .validator import RE_VALID_XML_TAG

logger = logging.getLogger(__name__)

STEAM_PREVIEW_MAX_BYTES = 1024 * 1024  # Limite oficial de 1 MB da Steam Workshop


@dataclass
class BuildSummary:
    output_dir: Path
    mods_included: int
    conditional_folders: int
    xml_files_written: int
    txt_files_written: int
    entries_written: int
    entries_skipped_invalid: int
    preview_copied: bool = False
    published_file_id: str | None = None
    bbcode_path: Path | None = None


def _safe_folder_name(package_id: str) -> str:
    cleaned = "".join(
        ch if (ch.isalnum() or ch in "._-") else "_"
        for ch in package_id.strip().lower()
    )
    return cleaned.strip(".") or "unknown_mod"


def _sanitize_xml_comment(text: str) -> str:
    """Garante que o comentário XML nunca quebre o parser (sem '--' e sem terminar em '-')."""
    single_line = text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "")
    while "--" in single_line:
        single_line = single_line.replace("--", "- -")
    if single_line.endswith("-"):
        single_line += " "
    return single_line


def _write_language_xml(
    path: Path,
    entries: list[sqlite3.Row],
    include_en_comments: bool = True,
) -> int:
    """Grava um arquivo <LanguageData> UTF-8 limpo, escapado e ordenado."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<LanguageData>",
    ]
    written = 0
    seen_keys: set[str] = set()

    for r in entries:
        key = r["entry_key"].strip()
        if not RE_VALID_XML_TAG.match(key) or key in seen_keys:
            continue
        seen_keys.add(key)

        dst = r["translated_text"] or ""
        src = r["source_text"] or ""

        if include_en_comments:
            comment = _sanitize_xml_comment(src)
            lines.append(f"  <!-- EN: {comment} -->")

        escaped_val = escape(dst)
        lines.append(f"  <{key}>{escaped_val}</{key}>")
        written += 1

    lines.append("</LanguageData>")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return written


def _write_strings_txt(path: Path, entries: list[sqlite3.Row]) -> int:
    """Grava arquivo Strings/**/*.txt preservando a ordem original das linhas."""
    path.parent.mkdir(parents=True, exist_ok=True)

    def _line_index(row: sqlite3.Row) -> int:
        k = row["entry_key"]
        if k.startswith("line:"):
            try:
                return int(k.split(":", 1)[1])
            except ValueError:
                return 0
        return 0

    ordered = sorted(entries, key=_line_index)
    lines = [(r["translated_text"] or "").replace("\r", "").replace("\n", " ") for r in ordered]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(lines)


def _write_about_xml(
    output_dir: Path,
    config: PipelineConfig,
    included_package_ids: list[str],
    entries_written: int,
) -> None:
    about_dir = output_dir / "About"
    about_dir.mkdir(parents=True, exist_ok=True)

    root = ET.Element("ModMetaData")
    ET.SubElement(root, "name").text = config.mod_name
    ET.SubElement(root, "author").text = config.mod_author
    ET.SubElement(root, "packageId").text = config.mod_package_id
    if config.mod_url:
        ET.SubElement(root, "url").text = config.mod_url

    sv = ET.SubElement(root, "supportedVersions")
    for ver in config.supported_versions:
        ET.SubElement(sv, "li").text = ver

    desc = (
        f"{config.mod_name} — Pacote unificado de tradução para Português do Brasil (PT-BR) "
        f"cobrindo {len(included_package_ids)} mods ({entries_written:,} entradas traduzidas).\n\n"
        "Como usar:\n"
        "1. Ative apenas os mods com os quais deseja jogar (não é obrigatório assinar toda a coleção).\n"
        "2. Coloque este mod NO FINAL da sua ordem de carregamento (load order).\n"
        "3. Via LoadFolders.xml condicional (IfModActive), o RimWorld carrega automaticamente apenas as traduções "
        "dos mods ativos no seu jogo."
    )
    ET.SubElement(root, "description").text = desc

    # loadAfter inclui Core + todos os mods traduzidos para que o gerenciador de mods ordene corretamente no fim
    load_after = ET.SubElement(root, "loadAfter")
    ET.SubElement(load_after, "li").text = "Ludeon.RimWorld"
    for pkg in sorted(set(included_package_ids), key=str.lower):
        ET.SubElement(load_after, "li").text = pkg

    ET.indent(root, space="  ")
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    (about_dir / "About.xml").write_bytes(xml_bytes + b"\n")


def _write_load_folders_xml(
    output_dir: Path,
    config: PipelineConfig,
    conditional_entries: list[tuple[str, str]],
) -> None:
    """
    Gera LoadFolders.xml estilo RimTranslate:
    Cada par (if_mod_active_expr, rel_folder) é registrado em cada versão suportada (<v1.5>, <v1.6>, <v1.7>).
    """
    root = ET.Element("loadFolders")

    for ver in config.supported_versions:
        v_node = ET.SubElement(root, f"v{ver}")
        ET.SubElement(v_node, "li").text = "/"
        for if_active, rel_folder in conditional_entries:
            # No RimWorld, IfModActive="A,B" significa OU; IfModActiveAll="A,B" significa E (todos ativos)!
            attr_name = "IfModActiveAll" if "," in if_active else "IfModActive"
            li = ET.SubElement(v_node, "li", attrib={attr_name: if_active})
            li.text = rel_folder

    ET.indent(root, space="  ")
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    (output_dir / "LoadFolders.xml").write_bytes(xml_bytes + b"\n")


def _copy_workshop_assets(
    output_dir: Path,
    assets_dir: Path,
    preserved_pub_id: str | None,
) -> tuple[bool, str | None]:
    """
    Copia assets/Preview.png e preserva PublishedFileId.txt em About/.
    Se um PublishedFileId.txt já existia no build anterior ou em assets/, mantém salvo em ambos.
    """
    about_dir = output_dir / "About"
    about_dir.mkdir(parents=True, exist_ok=True)

    preview_copied = False
    preview_src = assets_dir / "Preview.png"
    if preview_src.is_file():
        size = preview_src.stat().st_size
        if size > STEAM_PREVIEW_MAX_BYTES:
            logger.warning(
                "AVISO: %s tem %.2f MB (acima do limite de 1 MB da Steam Workshop).",
                preview_src,
                size / (1024 * 1024),
            )
        shutil.copy2(preview_src, about_dir / "Preview.png")
        preview_copied = True

    assets_pub_file = assets_dir / "PublishedFileId.txt"
    pub_id = preserved_pub_id
    if not pub_id and assets_pub_file.is_file():
        pub_id = assets_pub_file.read_text(encoding="utf-8").strip() or None

    if pub_id:
        (about_dir / "PublishedFileId.txt").write_text(f"{pub_id}\n", encoding="utf-8")
        assets_dir.mkdir(parents=True, exist_ok=True)
        if not assets_pub_file.is_file():
            assets_pub_file.write_text(f"{pub_id}\n", encoding="utf-8")

    return preview_copied, pub_id


def generate_coverage_markdown(stats: list[ModCoverageStats], output_path: Path) -> None:
    """Gera um relatório Markdown legível com o progresso de tradução de cada mod."""
    total_all = sum(s.total_entries for s in stats)
    trans_all = sum(s.translated_entries for s in stats)
    pend_all = sum(s.pending_entries for s in stats)
    err_all = sum(s.error_entries for s in stats)
    pct_all = (trans_all / total_all * 100.0) if total_all else 100.0

    lines = [
        "# Relatório de Cobertura — RimBR - Pack de traduções",
        "",
        f"- **Mods mapeados:** {len(stats)}",
        f"- **Total de entradas:** {total_all:,}",
        f"- **Traduzidas:** {trans_all:,} ({pct_all:.1f}%)",
        f"- **Pendentes:** {pend_all:,}",
        f"- **Com erro:** {err_all:,}",
        "",
        "| Mod | PackageId | Workshop ID | Traduzidas | Total | Cobertura | Erros |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for s in stats:
        lines.append(
            f"| {s.mod_name} | `{s.package_id}` | {s.workshop_id or '-'} | "
            f"{s.translated_entries:,} | {s.total_entries:,} | {s.coverage_pct:.1f}% | {s.error_entries} |"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def generate_steam_bbcode(
    config: PipelineConfig,
    stats: list[ModCoverageStats],
    output_path: Path,
) -> Path:
    """Gera descrição BBCode pronta para colar na página do mod na Oficina Steam."""
    translated_mods = [s for s in stats if s.translated_entries > 0]
    total_translated = sum(s.translated_entries for s in translated_mods)
    versions_str = " / ".join(config.supported_versions)

    lines = [
        f"Cansado de assinar dezenas de mods de tradução separados e ainda encontrar metade do RimWorld em inglês?",
        "",
        f"[b]{config.mod_name}[/b] reúne em [b]uma única inscrição[/b] traduções para [b]Português do Brasil (PT-BR)[/b] de [b]{len(translated_mods)} mods[/b] ({total_translated:,} entradas traduzidas) da [url=https://steamcommunity.com/sharedfiles/filedetails/?id=3863226092]coleção base[/url].",
        "",
        "[h2]Como usar[/h2]",
        "[list]",
        "[*] Ative normalmente apenas os mods com os quais você quer jogar.",
        f"[*] Coloque [b]{config.mod_name}[/b] [b]no final da sua ordem de carregamento (load order)[/b].",
        "[*] Você [b]não[/b] precisa assinar todos os mods da lista: o pacote usa [code]LoadFolders.xml[/code] condicional ([code]IfModActive[/code]) e carrega apenas as traduções dos mods ativos no seu jogo.",
        f"[*] Compatível com RimWorld [b]{versions_str}[/b] (idioma [b]Português (Brasil)[/b]).",
        "[/list]",
        "",
        "[h2]Sobre a tradução e revisão[/h2]",
        "As traduções foram produzidas com auxílio de IA guiada por um glossário padronizado de termos do RimWorld em PT-BR e validação automática de tags/placeholders ([code]{0}[/code], [code]{PAWN_labelShort}[/code], regras de gramática e XML) para evitar erros no jogo.",
        "",
        "Encontrou algum texto estranho, sem traduzir ou com erro de concordância? [b]Comente aqui na página[/b] informando o nome do mod e o texto original — as correções da comunidade são incorporadas e travadas nas próximas atualizações!",
        "",
        f"[h2]Mods incluídos ({len(translated_mods)})[/h2]",
        "[list]",
    ]

    for s in translated_mods:
        if s.workshop_id:
            url = f"https://steamcommunity.com/sharedfiles/filedetails/?id={s.workshop_id}"
            lines.append(f"[*] [url={url}]{s.mod_name}[/url] ({s.translated_entries:,} entradas • {s.coverage_pct:.0f}%)")
        else:
            lines.append(f"[*] {s.mod_name} ({s.translated_entries:,} entradas • {s.coverage_pct:.0f}%)")

    lines.extend([
        "[/list]",
        "",
        "[h2]Créditos[/h2]",
        "Todos os direitos dos mods originais pertencem exclusivamente aos seus respectivos autores. Este pacote contém apenas arquivos de tradução ([code]Languages/PortugueseBrazilian[/code]) e não redistribui código, texturas ou assets dos mods originais.",
    ])

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


def generate_steamcmd_vdf(
    config: PipelineConfig,
    published_file_id: str | None,
    output_path: Path,
) -> Path:
    """Gera arquivo VDF pronto para atualização automatizada via SteamCMD."""
    pub_id = published_file_id or "0"
    preview_path = (config.output_mod_dir / "About" / "Preview.png").resolve()
    content_path = config.output_mod_dir.resolve()
    vdf = (
        '"workshopitem"\n'
        "{\n"
        '\t"appid"\t\t"294100"\n'
        f'\t"publishedfileid"\t\t"{pub_id}"\n'
        f'\t"contentfolder"\t\t"{content_path}"\n'
        f'\t"previewfile"\t\t"{preview_path}"\n'
        '\t"visibility"\t\t"0"\n'
        f'\t"title"\t\t"{config.mod_name}"\n'
        '\t"changenote"\t\t"Atualização das traduções PT-BR"\n'
        "}\n"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(vdf, encoding="utf-8")
    return output_path


def build_mod(
    store: TranslationStore,
    config: PipelineConfig,
    include_en_comments: bool = True,
    clean_output: bool = True,
    strict_placeholders: bool = True,
) -> BuildSummary:
    """Empacota todas as traduções validadas do SQLite em um mod RimWorld pronto para jogar e publicar."""
    output_dir = config.output_mod_dir

    # Salva PublishedFileId.txt existente antes de limpar a pasta de saída para nunca perder o ID da Steam!
    preserved_pub_id: str | None = None
    existing_pub_file = output_dir / "About" / "PublishedFileId.txt"
    if existing_pub_file.is_file():
        preserved_pub_id = existing_pub_file.read_text(encoding="utf-8").strip() or None

    if clean_output and output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    rows = store.get_all_translated_entries()

    # Agrupa por (mod_package_id, may_require) -> (kind, rel_file) -> lista de rows
    grouped: dict[tuple[str, str], dict[tuple[str, str], list[sqlite3.Row]]] = defaultdict(lambda: defaultdict(list))
    skipped_invalid = 0

    for r in rows:
        if strict_placeholders:
            if validate_placeholder_parity(r["source_text"], r["translated_text"] or ""):
                skipped_invalid += 1
                continue
        pkg = r["mod_package_id"]
        may_req = (r["may_require"] or "").strip()
        grouped[(pkg, may_req)][(r["kind"], r["rel_file"])].append(r)

    conditional_folders: list[tuple[str, str]] = []
    included_packages: set[str] = set()
    xml_count = 0
    txt_count = 0
    entries_written = 0

    for (pkg, may_req), files_map in sorted(grouped.items(), key=lambda item: (item[0][0].lower(), item[0][1])):
        safe_pkg = _safe_folder_name(pkg)
        if may_req:
            req_hash = hashlib.sha1(may_req.encode("utf-8")).hexdigest()[:8]
            folder_name = f"{safe_pkg}__req_{req_hash}"
            parts = [pkg] + [p for p in may_req.split(",") if p and p.lower() != pkg.lower()]
            if_mod_active = ",".join(parts)
        else:
            folder_name = safe_pkg
            if_mod_active = pkg

        rel_mod_folder = f"Mods/{folder_name}"
        lang_root = output_dir / rel_mod_folder / "Languages" / config.language_folder

        wrote_anything_for_folder = False
        for (kind, rel_file), file_rows in sorted(files_map.items()):
            target_path = lang_root / rel_file
            if kind in {"Keyed", "DefInjected"}:
                n = _write_language_xml(target_path, file_rows, include_en_comments=include_en_comments)
                if n > 0:
                    xml_count += 1
                    entries_written += n
                    wrote_anything_for_folder = True
            elif kind == "Strings":
                n = _write_strings_txt(target_path, file_rows)
                if n > 0:
                    txt_count += 1
                    entries_written += n
                    wrote_anything_for_folder = True

        if wrote_anything_for_folder:
            conditional_folders.append((if_mod_active, rel_mod_folder))
            included_packages.add(pkg)

    _write_about_xml(output_dir, config, sorted(included_packages), entries_written)
    _write_load_folders_xml(output_dir, config, conditional_folders)
    preview_copied, pub_id = _copy_workshop_assets(output_dir, config.assets_dir, preserved_pub_id)

    stats = store.get_coverage_stats()
    work_dir = config.db_file.parent
    generate_coverage_markdown(stats, work_dir / "COVERAGE_REPORT.md")
    bbcode_path = generate_steam_bbcode(config, stats, work_dir / "STEAM_DESCRIPTION.bbcode")
    generate_steamcmd_vdf(config, pub_id, work_dir / "workshop_upload.vdf")

    return BuildSummary(
        output_dir=output_dir,
        mods_included=len(included_packages),
        conditional_folders=len(conditional_folders),
        xml_files_written=xml_count,
        txt_files_written=txt_count,
        entries_written=entries_written,
        entries_skipped_invalid=skipped_invalid,
        preview_copied=preview_copied,
        published_file_id=pub_id,
        bbcode_path=bbcode_path,
    )
