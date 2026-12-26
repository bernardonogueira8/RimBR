import tempfile
import unittest
from pathlib import Path

from rimtranslate_pt.discovery import parse_about_xml, resolve_load_folders
from rimtranslate_pt.extractor import extract_existing_ptbr_map, extract_mod_entries


def create_sample_mod(mod_dir: Path) -> None:
    (mod_dir / "About").mkdir(parents=True)
    (mod_dir / "About" / "About.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<ModMetaData>
  <name>Sample RimWorld Mod</name>
  <author>Tester</author>
  <packageId>tester.samplemod</packageId>
  <supportedVersions>
    <li>1.5</li>
    <li>1.6</li>
  </supportedVersions>
</ModMetaData>
""",
        encoding="utf-8",
    )

    (mod_dir / "LoadFolders.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<loadFolders>
  <v1.6>
    <li>/</li>
    <li>Common</li>
    <li>1.6</li>
  </v1.6>
</loadFolders>
""",
        encoding="utf-8",
    )

    (mod_dir / "Common" / "Defs").mkdir(parents=True)
    (mod_dir / "Common" / "Defs" / "Weapons.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<Defs>
  <ThingDef Name="BaseSampleGun" Abstract="True">
    <label>abstract base should be skipped</label>
  </ThingDef>

  <ThingDef ParentName="BaseSampleGun">
    <defName>Gun_SampleLaser</defName>
    <label>sample laser rifle</label>
    <description>A high-tech -- experimental rifle &amp; blaster.</description>
    <texPath>Things/Item/Equipment/LaserRifle</texPath>
    <verbs>
      <li>
        <verbClass>Verb_Shoot</verbClass>
        <label>fire laser</label>
      </li>
    </verbs>
    <comps>
      <li Class="CompProperties_Refuelable">
        <fuelLabel>Energy cell</fuelLabel>
      </li>
    </comps>
  </ThingDef>

  <GeneDef MayRequire="Ludeon.RimWorld.Biotech">
    <defName>Gene_LaserEyes</defName>
    <label>laser eyes</label>
    <description>Grants optical beam attacks.</description>
    <customEffectDescriptions>
      <li>Can fire beams at enemies.</li>
    </customEffectDescriptions>
  </GeneDef>

  <RulePackDef>
    <defName>RulePack_LaserCombat</defName>
    <rulePack>
      <rulesStrings>
        <li>r_logentry->[INITIATOR_nameDef] zapped [RECIPIENT_nameDef].</li>
      </rulesStrings>
    </rulePack>
  </RulePackDef>
</Defs>
""",
        encoding="utf-8",
    )

    (mod_dir / "Common" / "Languages" / "English" / "Keyed").mkdir(parents=True)
    (mod_dir / "Common" / "Languages" / "English" / "Keyed" / "UI.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<LanguageData>
  <SampleMod_Title>Old Title</SampleMod_Title>
  <SampleMod_Status>{PAWN_labelShort} has {0} charge left.</SampleMod_Status>
</LanguageData>
""",
        encoding="utf-8",
    )

    # Layer 1.6 sobrescreve SampleMod_Title do Common
    (mod_dir / "1.6" / "Languages" / "English" / "Keyed").mkdir(parents=True)
    (mod_dir / "1.6" / "Languages" / "English" / "Keyed" / "UI.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<LanguageData>
  <SampleMod_Title>Sample Mod 1.6</SampleMod_Title>
</LanguageData>
""",
        encoding="utf-8",
    )

    # Tradução PT-BR parcial nativa
    (mod_dir / "Common" / "Languages" / "PortugueseBrazilian" / "Keyed").mkdir(parents=True)
    (mod_dir / "Common" / "Languages" / "PortugueseBrazilian" / "Keyed" / "UI.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<LanguageData>
  <SampleMod_Title>Mod de Exemplo 1.6</SampleMod_Title>
</LanguageData>
""",
        encoding="utf-8",
    )

    (mod_dir / "Common" / "Languages" / "English" / "Strings" / "Words").mkdir(parents=True)
    (mod_dir / "Common" / "Languages" / "English" / "Strings" / "Words" / "Names.txt").write_text(
        "Starforge\nNovaCore\n",
        encoding="utf-8",
    )


class TestExtractor(unittest.TestCase):
    def test_extracts_defs_keyed_strings_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = Path(tmp) / "123456"
            create_sample_mod(mod_dir)

            mod = parse_about_xml(mod_dir, workshop_id="123456")
            self.assertIsNotNone(mod)
            assert mod is not None
            mod.active_load_dirs = resolve_load_folders(mod_dir, target_version="1.6")
            mod.has_native_ptbr = True

            entries = extract_mod_entries(mod)
            by_key = {(e.kind, e.key): e for e in entries}

            # Layer 1.6 sobrescreveu Common
            self.assertEqual(by_key[("Keyed", "SampleMod_Title")].source_text, "Sample Mod 1.6")
            self.assertIn(("Keyed", "SampleMod_Status"), by_key)

            # Defs extraídas corretamente e Abstract ignorado
            self.assertNotIn(("DefInjected", "BaseSampleGun.label"), by_key)
            self.assertEqual(by_key[("DefInjected", "Gun_SampleLaser.label")].source_text, "sample laser rifle")
            self.assertEqual(by_key[("DefInjected", "Gun_SampleLaser.verbs.0.label")].source_text, "fire laser")
            self.assertEqual(by_key[("DefInjected", "Gun_SampleLaser.comps.0.fuelLabel")].source_text, "Energy cell")
            self.assertNotIn(("DefInjected", "Gun_SampleLaser.texPath"), by_key)

            # MayRequire capturado no GeneDef
            gene = by_key[("DefInjected", "Gene_LaserEyes.label")]
            self.assertEqual(gene.may_require, "ludeon.rimworld.biotech")
            self.assertIn(("DefInjected", "Gene_LaserEyes.customEffectDescriptions.0"), by_key)

            # RulePack extraído
            self.assertIn(("DefInjected", "RulePack_LaserCombat.rulePack.rulesStrings.0"), by_key)

            # Strings extraídas
            self.assertEqual(by_key[("Strings", "line:0")].source_text, "Starforge")

            # PT-BR nativo encontrado
            native = extract_existing_ptbr_map(mod)
            self.assertEqual(native[("Keyed", "Keyed/UI.xml", "SampleMod_Title")], "Mod de Exemplo 1.6")


if __name__ == "__main__":
    unittest.main()
