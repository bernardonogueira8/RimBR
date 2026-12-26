import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from rimtranslate_pt.builder import build_mod
from rimtranslate_pt.cli import main as cli_main
from rimtranslate_pt.config import PipelineConfig
from rimtranslate_pt.glossary import Glossary
from rimtranslate_pt.storage import TranslationStore
from rimtranslate_pt.translator import BatchUsage, TranslatorBackend, run_translation
from rimtranslate_pt.validator import validate_built_mod, validate_store
from tests.test_extractor import create_sample_mod


class FlakyThenGoodBackend(TranslatorBackend):
    """Simula uma LLM que erra um placeholder na primeira chamada e acerta no auto-reparo."""

    provider_name = "flaky-test"
    model_name = "test-model"

    def __init__(self) -> None:
        self.broken_once = False

    def translate_json(self, system_prompt: str, user_prompt: str) -> tuple[dict[str, str], BatchUsage]:
        marker = "ENTRIES_JSON:\n"
        items = json.loads(user_prompt[user_prompt.find(marker) + len(marker) :])
        out: dict[str, str] = {}
        for item in items:
            src = item["text"]
            if not self.broken_once and "{0}" in src:
                # Quebra propositalmente o placeholder {0} na 1a tentativa
                self.broken_once = True
                out[item["id"]] = "Texto quebrado sem placeholder"
            else:
                if "->" in src:
                    lhs, rhs = src.split("->", 1)
                    out[item["id"]] = f"{lhs}->PT: {rhs}"
                else:
                    out[item["id"]] = f"PT: {src}"
        return out, BatchUsage(input_tokens=100, output_tokens=50)


class TestEndToEndPipeline(unittest.TestCase):
    def test_full_cli_and_auto_repair_and_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws_dir = tmp_path / "workshop"
            # Usa um ID real da coleção 3863226092 (2023507013 = Vanilla Expanded Framework)
            mod_dir = ws_dir / "2023507013"
            create_sample_mod(mod_dir)

            db_path = tmp_path / "work" / "translations.sqlite3"
            out_dir = tmp_path / "dist" / "RimTranslate_PTBR"

            # 1. Extração via CLI com seeding PT-BR nativo
            rc = cli_main([
                "extract",
                "--workshop-dir", str(ws_dir),
                "--db", str(db_path),
                "--seed-native-ptbr",
            ])
            self.assertEqual(rc, 0)

            # 2. Tradução usando backend que erra na 1a tentativa para validar auto-reparo
            glossary = Glossary.load()
            backend = FlakyThenGoodBackend()
            with TranslationStore(db_path) as store:
                summary = run_translation(store, backend, glossary, batch_size=20)
                self.assertEqual(summary.failed, 0)
                self.assertGreaterEqual(summary.repaired, 1)
                self.assertGreater(summary.translated, 5)

                # Verifica que o seeding PT-BR nativo foi mantido
                rows = {r["entry_key"]: r for r in store.get_all_translated_entries()}
                self.assertEqual(rows["SampleMod_Title"]["translated_text"], "Mod de Exemplo 1.6")
                self.assertEqual(rows["SampleMod_Title"]["status"], "seeded_native")

                # 3. Build do mod final com assets (Preview.png e preservação de PublishedFileId.txt)
                assets_dir = tmp_path / "assets"
                assets_dir.mkdir(parents=True)
                (assets_dir / "Preview.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
                (out_dir / "About").mkdir(parents=True)
                (out_dir / "About" / "PublishedFileId.txt").write_text("9999999999\n", encoding="utf-8")

                cfg = PipelineConfig(
                    workshop_dir=ws_dir,
                    assets_dir=assets_dir,
                    db_file=db_path,
                    output_mod_dir=out_dir,
                )
                build_summary = build_mod(store, cfg)
                self.assertEqual(build_summary.mods_included, 1)
                # Deve gerar 2 pastas condicionais: 1 principal + 1 para o GeneDef com MayRequire=biotech
                self.assertEqual(build_summary.conditional_folders, 2)
                self.assertEqual(build_summary.entries_skipped_invalid, 0)
                self.assertTrue(build_summary.preview_copied)
                self.assertEqual(build_summary.published_file_id, "9999999999")
                self.assertEqual((out_dir / "About" / "PublishedFileId.txt").read_text(encoding="utf-8").strip(), "9999999999")
                self.assertEqual((assets_dir / "PublishedFileId.txt").read_text(encoding="utf-8").strip(), "9999999999")
                self.assertTrue((db_path.parent / "STEAM_DESCRIPTION.bbcode").is_file())
                self.assertTrue((db_path.parent / "workshop_upload.vdf").is_file())
                bbcode = (db_path.parent / "STEAM_DESCRIPTION.bbcode").read_text(encoding="utf-8")
                self.assertIn("RimBR - Pack de traduções", bbcode)
                self.assertIn("2023507013", bbcode)

                # 4. Validação do store e do mod construído em disco
                store_issues = [i for i in validate_store(store) if i.severity == "error"]
                self.assertEqual(store_issues, [])

            built_issues = [i for i in validate_built_mod(out_dir) if i.severity == "error"]
            self.assertEqual(built_issues, [])

            # Verifica LoadFolders.xml gerado com IfModActive (1 mod) + IfModActiveAll (mod + DLC)
            lf_root = ET.fromstring((out_dir / "LoadFolders.xml").read_text(encoding="utf-8"))
            v16 = lf_root.find("v1.6")
            self.assertIsNotNone(v16)
            assert v16 is not None
            if_actives = [li.attrib.get("IfModActive") for li in v16.findall("li") if "IfModActive" in li.attrib]
            if_actives_all = [li.attrib.get("IfModActiveAll") for li in v16.findall("li") if "IfModActiveAll" in li.attrib]
            self.assertIn("tester.samplemod", if_actives)
            self.assertIn("tester.samplemod,ludeon.rimworld.biotech", if_actives_all)

            # Verifica About.xml com loadAfter
            about_root = ET.fromstring((out_dir / "About" / "About.xml").read_text(encoding="utf-8"))
            load_after = [li.text for li in about_root.findall("./loadAfter/li")]
            self.assertIn("tester.samplemod", load_after)

            # Verifica relatório gerado
            self.assertTrue((db_path.parent / "COVERAGE_REPORT.md").is_file())

    def test_incremental_update_preserves_unchanged_and_flags_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws_dir = tmp_path / "workshop"
            mod_dir = ws_dir / "2023507013"
            create_sample_mod(mod_dir)

            db_path = tmp_path / "work" / "translations.sqlite3"
            out_dir = tmp_path / "dist" / "RimTranslate_PTBR"

            # Roda fluxo completo com mock
            rc = cli_main([
                "run-all",
                "--workshop-dir", str(ws_dir),
                "--db", str(db_path),
                "--output-dir", str(out_dir),
                "--provider", "mock",
            ])
            self.assertEqual(rc, 0)

            # Simula atualização de apenas 1 string no mod-fonte
            ui_16 = mod_dir / "1.6" / "Languages" / "English" / "Keyed" / "UI.xml"
            ui_16.write_text(
                """<?xml version="1.0" encoding="utf-8"?>
<LanguageData>
  <SampleMod_Title>Sample Mod 1.6 UPDATED</SampleMod_Title>
</LanguageData>
""",
                encoding="utf-8",
            )

            # Re-extrai: deve preservar as 11 traduções inalteradas e marcar só 1 como pendente
            rc2 = cli_main([
                "extract",
                "--workshop-dir", str(ws_dir),
                "--db", str(db_path),
            ])
            self.assertEqual(rc2, 0)

            with TranslationStore(db_path) as store:
                pending = store.get_pending_entries()
                self.assertEqual(len(pending), 1)
                self.assertEqual(pending[0]["entry_key"], "SampleMod_Title")
                translated = store.get_all_translated_entries()
                self.assertEqual(len(translated), 11)


if __name__ == "__main__":
    unittest.main()
