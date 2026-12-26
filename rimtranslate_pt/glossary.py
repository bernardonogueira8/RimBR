"""Glossário canônico de RimWorld PT-BR com seleção dinâmica relevante por lote."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .config import DEFAULT_GLOSSARY_FILE


@dataclass
class Glossary:
    language: str
    style_notes: list[str]
    terms: dict[str, str]

    @classmethod
    def load(cls, path: Path = DEFAULT_GLOSSARY_FILE) -> "Glossary":
        if not path.is_file():
            return cls(language="PortugueseBrazilian", style_notes=[], terms={})
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            language=str(data.get("language", "PortugueseBrazilian")),
            style_notes=[str(s) for s in data.get("style_notes", [])],
            terms={str(k): str(v) for k, v in data.get("terms", {}).items()},
        )

    def select_relevant_terms(self, texts: list[str], max_terms: int = 35) -> dict[str, str]:
        """Seleciona os termos do glossário que realmente aparecem no lote atual (economizando tokens)."""
        joined = " ".join(texts).lower()
        matched: dict[str, str] = {}
        for eng, pt in self.terms.items():
            if eng.lower() in joined:
                matched[eng] = pt
                if len(matched) >= max_terms:
                    break
        return matched

    def format_prompt_block(self, texts: list[str]) -> str:
        lines: list[str] = []
        if self.style_notes:
            lines.append("Regras de estilo PT-BR (RimWorld):")
            for note in self.style_notes:
                lines.append(f"- {note}")

        matched = self.select_relevant_terms(texts)
        if matched:
            lines.append("\nGlossário obrigatório para termos encontrados neste lote:")
            for eng, pt in matched.items():
                lines.append(f"- {eng} => {pt}")

        return "\n".join(lines)
