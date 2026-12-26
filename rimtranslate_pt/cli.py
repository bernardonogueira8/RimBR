"""Interface de linha de comando (CLI) do pipeline RimTranslate PT-BR."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .builder import build_mod, generate_coverage_markdown
from .config import DEFAULT_COLLECTION_ID, PipelineConfig, load_dotenv
from .discovery import discover_mods
from .extractor import extract_existing_ptbr_map, extract_mod_entries
from .glossary import Glossary
from .steam_collection import sync_collection
from .storage import TranslationStore
from .translator import FatalAPIError, build_backend, run_translation
from .validator import validate_built_mod, validate_store


def _configure_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


def _config_from_args(args: argparse.Namespace) -> PipelineConfig:
    cfg = PipelineConfig.from_env()
    if getattr(args, "workshop_dir", None):
        cfg.workshop_dir = Path(args.workshop_dir)
    if getattr(args, "local_mods_dir", None):
        cfg.local_mods_dir = Path(args.local_mods_dir)
    if getattr(args, "db", None):
        cfg.db_file = Path(args.db)
    if getattr(args, "output_dir", None):
        cfg.output_mod_dir = Path(args.output_dir)
    if getattr(args, "target_version", None):
        cfg.target_version = args.target_version
    if getattr(args, "include_deprecated", False):
        cfg.include_deprecated = True
    return cfg


def cmd_sync_collection(args: argparse.Namespace) -> int:
    cfg = _config_from_args(args)
    manifest = sync_collection(collection_id=args.collection_id, output_path=cfg.collection_file)
    print(f"Coleção sincronizada: {manifest['collection_title']} (ID {manifest['collection_id']})")
    print(f"  Total de itens:   {manifest['total_items']}")
    print(f"  Mods-alvo:        {manifest['target_mods_count']}")
    print(f"  Excluídos auto:   {manifest['excluded_mods_count']} (mods de tradução / deprecated)")
    print(f"  Manifesto salvo:  {cfg.collection_file}")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    cfg = _config_from_args(args)
    if not cfg.workshop_dir or not cfg.workshop_dir.is_dir():
        print(
            "ERRO: Pasta de mods da Workshop não encontrada.\n"
            "Informe via --workshop-dir \"C:\\Program Files (x86)\\Steam\\steamapps\\workshop\\content\\294100\" "
            "ou configure RIMWORLD_WORKSHOP_DIR no arquivo .env.",
            file=sys.stderr,
        )
        return 2

    mods, missing = discover_mods(cfg, only_collection=not args.all_installed)
    print(f"Pasta analisada:  {cfg.workshop_dir}")
    print(f"Versão alvo:      {cfg.target_version}")
    print(f"Mods encontrados: {len(mods)}")
    print(f"Com PT-BR nativo: {sum(1 for m in mods if m.has_native_ptbr)}")
    print(f"Ausentes no disco:{len(missing)}")

    if missing:
        print("\nMods da coleção ainda não baixados localmente (primeiros 25):")
        for m in missing[:25]:
            print(f"  - [{m.workshop_id}] {m.title}")
        if len(missing) > 25:
            print(f"  ... e mais {len(missing) - 25} mods.")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    cfg = _config_from_args(args)
    if not cfg.workshop_dir or not cfg.workshop_dir.is_dir():
        print(
            "ERRO: Informe --workshop-dir ou configure RIMWORLD_WORKSHOP_DIR no .env.",
            file=sys.stderr,
        )
        return 2

    mods, missing = discover_mods(cfg, only_collection=not args.all_installed)
    if not mods:
        print("Nenhum mod encontrado na pasta informada.", file=sys.stderr)
        return 1

    total_entries = 0
    total_inserted = 0
    total_changed = 0
    total_seeded = 0

    with TranslationStore(cfg.db_file) as store:
        for mod in mods:
            store.upsert_mod(mod)
            entries = extract_mod_entries(mod)
            stats = store.upsert_entries(mod.package_id, entries)
            total_entries += len(entries)
            total_inserted += stats["inserted"]
            total_changed += stats["updated_changed"]

            if args.seed_native_ptbr and mod.has_native_ptbr:
                native_map = extract_existing_ptbr_map(mod, lang_folder=cfg.language_folder)
                seeded = store.seed_native_ptbr(mod.package_id, native_map)
                total_seeded += seeded

            print(
                f"  [{mod.workshop_id or 'local'}] {mod.name} ({mod.package_id}): "
                f"{len(entries)} entradas (+{stats['inserted']} novas, {stats['updated_changed']} alteradas)"
            )

    print("\nResumo da extração:")
    print(f"  Mods processados:     {len(mods)} (ausentes da coleção: {len(missing)})")
    print(f"  Total extraído:       {total_entries:,}")
    print(f"  Novas no banco:       {total_inserted:,}")
    print(f"  Alteradas (retrad.):  {total_changed:,}")
    if args.seed_native_ptbr:
        print(f"  Semeado PT-BR nativo: {total_seeded:,}")
    print(f"  Banco SQLite:         {cfg.db_file}")
    return 0


def cmd_translate(args: argparse.Namespace) -> int:
    load_dotenv()
    cfg = _config_from_args(args)
    provider = args.provider or os.environ.get("RIMTRANSLATE_PROVIDER", "gemini")
    backend = build_backend(
        provider=provider,
        model=args.model,
        api_key=args.api_key,
        base_url=args.base_url,
    )
    glossary = Glossary.load(cfg.glossary_file)

    with TranslationStore(cfg.db_file) as store:
        try:
            summary = run_translation(
                store=store,
                backend=backend,
                glossary=glossary,
                mod_package_id=args.mod,
                include_errors=args.retry_errors,
                batch_size=args.batch_size,
                max_chars=args.max_chars,
                pack_mods=not args.no_pack_mods,
                max_batches=args.max_batches,
                reuse_tm=not args.no_tm_reuse,
                delay_seconds=args.delay,
                rpm=args.rpm,
            )
        except FatalAPIError as exc:
            print(f"\nERRO FATAL DA API ({backend.provider_name}/{backend.model_name}):\n  {exc}", file=sys.stderr)
            print("Corrija o modelo ou a chave de API no .env e rode novamente (use --retry-errors se houver falhas anteriores).", file=sys.stderr)
            return 2

    print("\nResumo da tradução:")
    print(f"  Provedor / Modelo: {backend.provider_name} / {backend.model_name}")
    print(f"  Lotes concluídos:  {summary.batches}")
    print(f"  Traduzidas:        {summary.translated:,} (auto-reparadas: {summary.repaired:,})")
    print(f"  Falhas:            {summary.failed:,}")
    print(f"  Tokens (in/out):   {summary.input_tokens:,} / {summary.output_tokens:,}")
    return 0 if summary.failed == 0 else 1


def cmd_build(args: argparse.Namespace) -> int:
    cfg = _config_from_args(args)
    with TranslationStore(cfg.db_file) as store:
        summary = build_mod(
            store=store,
            config=cfg,
            include_en_comments=not args.no_comments,
            clean_output=not args.no_clean,
        )

    print(f"\nMod '{cfg.mod_name}' gerado com sucesso!")
    print(f"  Pasta de saída:       {summary.output_dir}")
    print(f"  Mods incluídos:       {summary.mods_included}")
    print(f"  Pastas IfModActive:   {summary.conditional_folders}")
    print(f"  Arquivos XML gerados: {summary.xml_files_written}")
    print(f"  Arquivos TXT gerados: {summary.txt_files_written}")
    print(f"  Entradas gravadas:    {summary.entries_written:,}")
    print(f"  Preview.png copiado:  {'Sim' if summary.preview_copied else 'Não (coloque em assets/Preview.png)'}")
    print(f"  PublishedFileId:      {summary.published_file_id or 'Novo (será criado no 1o upload pela Steam)'}")
    if summary.bbcode_path:
        print(f"  Descrição Steam:      {summary.bbcode_path}")
    if summary.entries_skipped_invalid:
        print(f"  Ignoradas (inválidas):{summary.entries_skipped_invalid}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    cfg = _config_from_args(args)
    store_issues = []
    if cfg.db_file.is_file():
        with TranslationStore(cfg.db_file) as store:
            store_issues = validate_store(store, mod_package_id=args.mod)

    mod_issues = []
    if cfg.output_mod_dir.is_dir():
        mod_issues = validate_built_mod(cfg.output_mod_dir)

    all_issues = store_issues + mod_issues
    errors = [i for i in all_issues if i.severity == "error"]
    warnings = [i for i in all_issues if i.severity == "warning"]

    print(f"Validação concluída: {len(errors)} erros, {len(warnings)} avisos.")
    for issue in errors[:30]:
        print(f"  [ERRO] {issue.code} | {issue.mod_package_id} | {issue.rel_file} | {issue.key}: {issue.message}")
    if len(errors) > 30:
        print(f"  ... e mais {len(errors) - 30} erros.")
    for issue in warnings[:15]:
        print(f"  [AVISO] {issue.code} | {issue.mod_package_id} | {issue.rel_file} | {issue.key}: {issue.message}")
    if len(warnings) > 15:
        print(f"  ... e mais {len(warnings) - 15} avisos.")

    return 0 if not errors else 1


def cmd_requeue_untranslated(args: argparse.Namespace) -> int:
    cfg = _config_from_args(args)
    if not cfg.db_file.is_file():
        print(f"Banco SQLite não encontrado em {cfg.db_file}.", file=sys.stderr)
        return 1
    with TranslationStore(cfg.db_file) as store:
        count = store.requeue_untranslated_long_entries(min_words=args.min_words)
    print(f"Entradas longas não traduzidas recolocadas na fila ('pending'): {count:,}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    cfg = _config_from_args(args)
    if not cfg.db_file.is_file():
        print(f"Banco SQLite ainda não existe em {cfg.db_file}. Rode 'extract' primeiro.", file=sys.stderr)
        return 1

    with TranslationStore(cfg.db_file) as store:
        stats = store.get_coverage_stats()

    report_path = cfg.db_file.parent / "COVERAGE_REPORT.md"
    generate_coverage_markdown(stats, report_path)

    total = sum(s.total_entries for s in stats)
    done = sum(s.translated_entries for s in stats)
    pend = sum(s.pending_entries for s in stats)
    err = sum(s.error_entries for s in stats)
    pct = (done / total * 100.0) if total else 100.0

    print(f"Cobertura geral: {done:,}/{total:,} ({pct:.1f}%) | Pendentes: {pend:,} | Erros: {err:,}")
    print(f"Relatório completo salvo em: {report_path}")
    return 0


def cmd_run_all(args: argparse.Namespace) -> int:
    if cmd_extract(args) != 0:
        return 1
    cmd_translate(args)
    if cmd_build(args) != 0:
        return 1
    return cmd_validate(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rimtranslate-pt",
        description="Pipeline de engenharia de software para criar um mod unificado de tradução PT-BR para RimWorld (estilo RimTranslate).",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Habilita logs detalhados.")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workshop-dir", help="Pasta steamapps/workshop/content/294100")
    common.add_argument("--local-mods-dir", help="Pasta opcional RimWorld/Mods")
    common.add_argument("--db", help="Caminho do banco SQLite (padrão: work/translations.sqlite3)")
    common.add_argument("--output-dir", help="Pasta de saída do mod gerado (padrão: dist/RimTranslate_PTBR)")
    common.add_argument("--target-version", default=None, help="Versão alvo do RimWorld para extração (padrão: 1.6)")
    common.add_argument("--include-deprecated", action="store_true", help="Inclui mods marcados como deprecated.")

    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync-collection", parents=[common], help="Sincroniza lista de mods da coleção Steam.")
    p_sync.add_argument("--collection-id", default=DEFAULT_COLLECTION_ID, help=f"ID da coleção Steam (padrão: {DEFAULT_COLLECTION_ID})")
    p_sync.set_defaults(func=cmd_sync_collection)

    p_scan = sub.add_parser("scan", parents=[common], help="Verifica quais mods da coleção estão instalados no disco.")
    p_scan.add_argument("--all-installed", action="store_true", help="Inclui todos os mods da pasta, não apenas a coleção.")
    p_scan.set_defaults(func=cmd_scan)

    p_ext = sub.add_parser("extract", parents=[common], help="Extrai strings traduzíveis (Keyed, DefInjected, Defs, Strings) para o SQLite.")
    p_ext.add_argument("--all-installed", action="store_true", help="Extrai todos os mods da pasta, não apenas a coleção.")
    p_ext.add_argument("--seed-native-ptbr", action="store_true", help="Reaproveita traduções PT-BR já existentes nos mods-fonte.")
    p_ext.set_defaults(func=cmd_extract)

    p_tr = sub.add_parser("translate", parents=[common], help="Traduz entradas pendentes usando LLM (com suporte a failover automático).")
    p_tr.add_argument(
        "--provider",
        default=None,
        help="Provedor LLM: auto, gemini, groq, openrouter, ollama, openai, mock ou lista (ex.: gemini,groq,openrouter).",
    )
    p_tr.add_argument("--model", default=None, help="Nome do modelo (ex.: gemini-2.5-flash, gpt-4o-mini).")
    p_tr.add_argument("--api-key", default=None, help="Chave de API (opcional se definida no .env).")
    p_tr.add_argument("--base-url", default=None, help="Base URL para API compatível com OpenAI (ex.: http://localhost:11434/v1).")
    p_tr.add_argument("--mod", default=None, help="Traduz apenas um mod específico (packageId).")
    p_tr.add_argument("--batch-size", type=int, default=120, help="Entradas por lote (padrão: 120).")
    p_tr.add_argument("--max-chars", type=int, default=24000, help="Máximo de caracteres por lote (padrão: 24000).")
    p_tr.add_argument("--no-pack-mods", action="store_true", help="Separa lotes estritamente por mod/tipo (usa mais requisições).")
    p_tr.add_argument("--max-batches", type=int, default=None, help="Limita quantidade de lotes nesta execução (útil para testar custo).")
    p_tr.add_argument("--retry-errors", action="store_true", help="Tenta traduzir novamente entradas com status=error.")
    p_tr.add_argument("--no-tm-reuse", action="store_true", help="Não reaproveita traduções idênticas da memória de tradução.")
    p_tr.add_argument("--delay", type=float, default=0.0, help="Pausa fixa mínima em segundos entre lotes.")
    p_tr.add_argument("--rpm", type=float, default=None, help="Limite máximo de requisições por minuto (ex.: 12 para Flash Lite, 4 para Flash/Helium).")
    p_tr.set_defaults(func=cmd_translate)

    p_build = sub.add_parser("build", parents=[common], help="Gera o mod RimWorld pronto (About.xml + LoadFolders.xml + PortugueseBrazilian).")
    p_build.add_argument("--no-comments", action="store_true", help="Não inclui comentários <!-- EN: ... --> nos XMLs gerados.")
    p_build.add_argument("--no-clean", action="store_true", help="Não limpa a pasta de saída antes de gravar.")
    p_build.set_defaults(func=cmd_build)

    p_val = sub.add_parser("validate", parents=[common], help="Audita integridade de placeholders, XMLs e LoadFolders.")
    p_val.add_argument("--mod", default=None, help="Valida apenas um mod específico no SQLite.")
    p_val.set_defaults(func=cmd_validate)

    p_req = sub.add_parser("requeue-untranslated", parents=[common], help="Recoloca na fila frases longas devolvidas idênticas ao inglês.")
    p_req.add_argument("--min-words", type=int, default=4, help="Mínimo de palavras para considerar frase não traduzida (padrão: 4).")
    p_req.set_defaults(func=cmd_requeue_untranslated)

    p_rep = sub.add_parser("report", parents=[common], help="Mostra estatísticas e gera work/COVERAGE_REPORT.md.")
    p_rep.set_defaults(func=cmd_report)

    p_all = sub.add_parser("run-all", parents=[common], help="Executa o fluxo completo: extract -> translate -> build -> validate.")
    p_all.add_argument("--all-installed", action="store_true")
    p_all.add_argument("--seed-native-ptbr", action="store_true")
    p_all.add_argument("--provider", default=None)
    p_all.add_argument("--model", default=None)
    p_all.add_argument("--api-key", default=None)
    p_all.add_argument("--base-url", default=None)
    p_all.add_argument("--mod", default=None)
    p_all.add_argument("--batch-size", type=int, default=120)
    p_all.add_argument("--max-chars", type=int, default=24000)
    p_all.add_argument("--no-pack-mods", action="store_true")
    p_all.add_argument("--max-batches", type=int, default=None)
    p_all.add_argument("--retry-errors", action="store_true")
    p_all.add_argument("--no-tm-reuse", action="store_true")
    p_all.add_argument("--delay", type=float, default=0.0)
    p_all.add_argument("--rpm", type=float, default=None)
    p_all.add_argument("--no-comments", action="store_true")
    p_all.add_argument("--no-clean", action="store_true")
    p_all.set_defaults(func=cmd_run_all)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    return int(args.func(args))
