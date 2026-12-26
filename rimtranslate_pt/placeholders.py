"""Extração e validação de placeholders, tags de gramática e formatação do RimWorld."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

# C# string.Format: {0}, {1:F1}, {0:#,##0%}
RE_INDEXED_PLACEHOLDER = re.compile(r"\{\d+(?::[^{}]+)?\}")

# RimWorld NamedArguments: {PAWN_labelShort}, {0_labelDef}, {SUBJECT_pronoun}, {PAWN_nameFull}
RE_NAMED_PLACEHOLDER = re.compile(r"\{[A-Za-z0-9_]+(?:_[A-Za-z0-9_]+)+\}")

# RimWorld GrammarResolver tags: [r_logentry], [INITIATOR_nameDef], [weapon_label], [qty]
RE_GRAMMAR_TAG = re.compile(r"\[[A-Za-z0-9_.\-]+\]")

# Unity Rich Text tags usadas em strings do RimWorld: <color=#FFAA00>, </color>, <b>, </b>, <i>, </i>, <size=14>, </size>
RE_RICHTEXT_TAG = re.compile(r"</?(?:color(?:=[^>]+)?|b|i|size(?:=[^>]+)?)>", re.IGNORECASE)

# Prefixo de RulePack do RimWorld: "r_logentry->Texto..." ou "rule_name(p=2)->Texto..."
RE_RULEPACK_PREFIX = re.compile(r"^([A-Za-z0-9_.\-]+(?:\([^)]*\))?)\s*->\s*(.*)$", re.DOTALL)


@dataclass(frozen=True)
class PlaceholderSignature:
    indexed: Counter[str]
    named: Counter[str]
    grammar: Counter[str]
    richtext: Counter[str]
    rulepack_lhs: str | None


def extract_signature(text: str) -> PlaceholderSignature:
    """Extrai a assinatura estrutural de tokens protegidos de uma string do RimWorld."""
    lhs: str | None = None
    body = text
    m = RE_RULEPACK_PREFIX.match(text)
    if m:
        lhs = m.group(1)
        body = m.group(2)

    indexed = Counter(RE_INDEXED_PLACEHOLDER.findall(body))
    # Evita contar {0} duas vezes caso também casasse com outro padrão
    named = Counter(RE_NAMED_PLACEHOLDER.findall(body))
    grammar = Counter(RE_GRAMMAR_TAG.findall(body))
    richtext = Counter(t.lower() for t in RE_RICHTEXT_TAG.findall(body))

    return PlaceholderSignature(
        indexed=indexed,
        named=named,
        grammar=grammar,
        richtext=richtext,
        rulepack_lhs=lhs,
    )


def validate_placeholder_parity(source: str, translated: str) -> list[str]:
    """
    Compara a assinatura estrutural do texto original e traduzido.
    Retorna lista de erros (vazia se 100% compatível).
    """
    errors: list[str] = []
    src_sig = extract_signature(source)
    dst_sig = extract_signature(translated)

    if src_sig.rulepack_lhs is not None:
        if dst_sig.rulepack_lhs != src_sig.rulepack_lhs:
            errors.append(
                f"Prefixo RulePack alterado: esperado '{src_sig.rulepack_lhs}->' mas veio '{dst_sig.rulepack_lhs}'"
            )

    if src_sig.indexed != dst_sig.indexed:
        errors.append(
            f"Placeholders numéricos divergentes: origem={dict(src_sig.indexed)} vs tradução={dict(dst_sig.indexed)}"
        )

    if src_sig.named != dst_sig.named:
        errors.append(
            f"Placeholders nomeados divergentes: origem={dict(src_sig.named)} vs tradução={dict(dst_sig.named)}"
        )

    if src_sig.grammar != dst_sig.grammar:
        errors.append(
            f"Tags de gramática [tag] divergentes: origem={dict(src_sig.grammar)} vs tradução={dict(dst_sig.grammar)}"
        )

    if src_sig.richtext != dst_sig.richtext:
        errors.append(
            f"Tags rich-text (<color>/<b>/<i>) divergentes: origem={dict(src_sig.richtext)} vs tradução={dict(dst_sig.richtext)}"
        )

    # Verifica chaves desbalanceadas introduzidas por erro de tradução
    if translated.count("{") != translated.count("}"):
        errors.append("Chaves '{' e '}' desbalanceadas na tradução.")

    return errors


def split_rulepack_line(text: str) -> tuple[str | None, str]:
    """Separa 'keyword->conteúdo' caso seja uma linha de RulePack."""
    m = RE_RULEPACK_PREFIX.match(text)
    if m:
        return m.group(1), m.group(2)
    return None, text
