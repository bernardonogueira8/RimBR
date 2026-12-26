import unittest

from rimtranslate_pt.placeholders import validate_placeholder_parity


class TestPlaceholders(unittest.TestCase):
    def test_valid_complex_rimworld_string(self) -> None:
        src = "<color=#FFAA00>{PAWN_labelShort}</color> dealt {0:F1} damage using [weapon_label]!"
        dst = "<color=#FFAA00>{PAWN_labelShort}</color> causou {0:F1} de dano usando [weapon_label]!"
        self.assertEqual(validate_placeholder_parity(src, dst), [])

    def test_missing_indexed_placeholder_detected(self) -> None:
        src = "Requires {0} steel and {1} components."
        dst = "Requer {0} de aço e componentes."
        errs = validate_placeholder_parity(src, dst)
        self.assertTrue(any("numéricos" in e for e in errs))

    def test_altered_named_placeholder_detected(self) -> None:
        src = "{PAWN_labelShort} is hungry."
        dst = "{COLONO_labelShort} está com fome."
        errs = validate_placeholder_parity(src, dst)
        self.assertTrue(any("nomeados" in e for e in errs))

    def test_altered_grammar_tag_detected(self) -> None:
        src = "r_logentry(p=2)->[INITIATOR_nameDef] struck [RECIPIENT_nameDef]."
        dst = "r_logentry(p=2)->[INITIATOR_nameDef] golpeou [ALVO_nameDef]."
        errs = validate_placeholder_parity(src, dst)
        self.assertTrue(any("gramática" in e for e in errs))

    def test_rulepack_prefix_must_be_preserved(self) -> None:
        src = "r_logentry->[INITIATOR_nameDef] smiled."
        dst = "r_entrada->[INITIATOR_nameDef] sorriu."
        errs = validate_placeholder_parity(src, dst)
        self.assertTrue(any("RulePack" in e for e in errs))

    def test_richtext_mismatch_detected(self) -> None:
        src = "<b>Warning:</b> low fuel."
        dst = "<b>Aviso: combustível baixo."
        errs = validate_placeholder_parity(src, dst)
        self.assertTrue(any("rich-text" in e for e in errs))

    def test_ptbr_may_omit_english_possessive_and_pronoun_tags(self) -> None:
        src = "[PAWN_nameDef] lost [PAWN_possessive] arm while [PAWN_pronoun] fought."
        dst = "[PAWN_nameDef] perdeu o braço enquanto lutava."
        self.assertEqual(validate_placeholder_parity(src, dst), [])

        src2 = "{PAWN_nameDef} misses {PAWN_possessive} home."
        dst2 = "{PAWN_nameDef} sente falta de casa."
        self.assertEqual(validate_placeholder_parity(src2, dst2), [])

    def test_ui_bracket_badge_not_treated_as_grammar_tag(self) -> None:
        self.assertEqual(validate_placeholder_parity("[Default]", "[Padrão]"), [])


if __name__ == "__main__":
    unittest.main()
