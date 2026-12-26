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
# Nota: exige letras minúsculas ou underscore para não confundir badges de UI como "[Default]" ou "[Undiscovered]"
RE_GRAMMAR_TAG = re.compile(r"\[(?:[a-z][A-Za-z0-9_.\-]*|[A-Za-z0-9]+_[A-Za-z0-9_.\-]+)\]")

# Sufixos pronominais do inglês que em PT-BR podem ser omitidos ou reduzidos naturalmente
# (ex.: "[PAWN_possessive] arm" -> "o braço" / "seu braço", sem quebrar o RimWorld)
OPTIONAL_PRONOUN_SUFFIXES = ("_possessive", "_pronoun", "_objective", "_gender")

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


def _is_optional_pronoun_token(token: str) -> bool:
    inner = token[1:-1].lower()
    return any(inner.endswith(suffix) for suffix in OPTIONAL_PRONOUN_SUFFIXES)


def _compare_token_counters(
    src: Counter[str],
    dst: Counter[str],
    label: str,
) -> list[str]:
    """
    Valida paridade de placeholders/tags:
    - Qualquer token INVENTADO/ALTERADO (presente em dst e ausente em src) é sempre erro.
    - Tokens não pronominais (ex.: {PAWN_nameDef}, [INITIATOR_nameDef]) precisam manter contagem exata.
    - Tokens pronominais do inglês (*_possessive, *_pronoun, *_objective, *_gender) podem ser
      omitidos ou ter contagem menor em PT-BR (português usa 'seu/sua' e sujeito oculto).
    """
    invented = {k: v for k, v in dst.items() if k not in src}
    if invented:
        return [f"{label} inventados/alterados: origem={dict(src)} vs tradução={dict(dst)}"]

    mismatched_required = {}
    for k, src_count in src.items():
        dst_count = dst.get(k, 0)
        if dst_count == src_count:
            continue
        if _is_optional_pronoun_token(k) and dst_count <= src_count:
            continue
        mismatched_required[k] = (src_count, dst_count)

    if mismatched_required:
        return [f"{label} divergentes: origem={dict(src)} vs tradução={dict(dst)}"]
    return []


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

    errors.extend(_compare_token_counters(src_sig.named, dst_sig.named, "Placeholders nomeados"))
    errors.extend(_compare_token_counters(src_sig.grammar, dst_sig.grammar, "Tags de gramática [tag]"))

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
