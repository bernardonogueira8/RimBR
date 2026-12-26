import json
import tempfile
import unittest
from pathlib import Path

from rimtranslate_pt.glossary import Glossary
from rimtranslate_pt.models import ModInfo, TranslatableEntry
from rimtranslate_pt.storage import TranslationStore
from rimtranslate_pt.translator import (
    BatchUsage,
    FailoverBackend,
    FatalAPIError,
    MockTranslatorBackend,
    QuotaExhaustedError,
    TranslatorBackend,
    run_translation,
)


class FailingQuotaBackend(TranslatorBackend):
    def __init__(self, provider_name: str, model_name: str, exc: Exception) -> None:
        self.provider_name = provider_name
        self.model_name = model_name
        self._exc = exc
        self.calls = 0

    def translate_json(self, system_prompt: str, user_prompt: str) -> tuple[dict[str, str], BatchUsage]:
        self.calls += 1
        raise self._exc


class TestFailoverBackend(unittest.TestCase):
    def test_failover_switches_automatically_on_quota_exhausted(self) -> None:
        b1 = FailingQuotaBackend("gemini", "gemini-3.5-flash-lite", QuotaExhaustedError("HTTP 429 daily quota"))
        b2 = FailingQuotaBackend("groq", "llama-3.3-70b", FatalAPIError("HTTP 401 invalid key"))
        b3 = MockTranslatorBackend()

        chain = FailoverBackend([b1, b2, b3])

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.sqlite3"
            with TranslationStore(db) as store:
                mod = ModInfo(None, "test.mod", "Test Mod", "Author", Path(tmp))
                store.upsert_mod(mod)
                store.upsert_entries(
                    mod.package_id,
                    [
                        TranslatableEntry(
                            mod_package_id=mod.package_id,
                            mod_name=mod.name,
                            kind="Keyed",
                            rel_file="Keyed/UI.xml",
                            key="HelloKey",
                            source_text="Hello colony!",
                        )
                    ],
                )
                summary = run_translation(store, chain, Glossary.load(), batch_size=10)
                self.assertEqual(summary.translated, 1)
                self.assertEqual(summary.failed, 0)
                self.assertEqual(b1.calls, 1)
                self.assertEqual(b2.calls, 1)

                rows = store.get_all_translated_entries()
                self.assertEqual(rows[0]["provider"], "mock")
                self.assertEqual(rows[0]["translated_text"], "PT: Hello colony!")

    def test_failover_raises_when_all_providers_fail(self) -> None:
        b1 = FailingQuotaBackend("gemini", "gemini-3.5-flash-lite", QuotaExhaustedError("429"))
        b2 = FailingQuotaBackend("groq", "llama-3.3-70b", QuotaExhaustedError("429"))
        chain = FailoverBackend([b1, b2])

        with self.assertRaises(FatalAPIError) as ctx:
            chain.translate_json("sys", "usr")
        self.assertIn("gemini", str(ctx.exception))
        self.assertIn("groq", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
