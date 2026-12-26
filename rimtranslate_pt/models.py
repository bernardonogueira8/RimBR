"""Modelos de dados fortemente tipados para o pipeline de tradução RimWorld."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

EntryKind = Literal["Keyed", "DefInjected", "Strings"]


@dataclass
class CollectionMod:
    workshop_id: str
    title: str
    tags: list[str] = field(default_factory=list)
    file_size: int = 0
    time_updated: int = 0
    exclude_reason: str | None = None


@dataclass
class ModInfo:
    workshop_id: str | None
    package_id: str
    name: str
    author: str
    root_dir: Path
    supported_versions: list[str] = field(default_factory=list)
    active_load_dirs: list[Path] = field(default_factory=list)
    load_dir_requirements: dict[Path, str | None] = field(default_factory=dict)
    has_native_ptbr: bool = False

    @property
    def safe_folder_name(self) -> str:
        """Nome de diretório determinístico e seguro no Windows/Linux baseado no packageId."""
        cleaned = "".join(
            ch if (ch.isalnum() or ch in "._-") else "_"
            for ch in self.package_id.strip().lower()
        )
        return cleaned.strip(".") or "unknown_mod"


@dataclass
class TranslatableEntry:
    """Uma unidade atômica de tradução pertencente a um mod do RimWorld."""

    mod_package_id: str
    mod_name: str
    kind: EntryKind
    rel_file: str            # Ex.: "Keyed/Menus.xml", "DefInjected/ThingDef/Weapons.xml", "Strings/Words/Nouns/Test.txt"
    key: str                 # Chave XML (Keyed/DefInjected) ou índice de linha ("line:0") para Strings
    source_text: str         # Texto original em inglês
    def_type: str | None = None
    field_name: str | None = None
    may_require: str | None = None     # Condição extra (ex.: "ludeon.rimworld.biotech") para evitar erro vermelho
    context_hint: str | None = None    # Contexto auxiliar (ex.: label irmã da mesma Def)

    @property
    def source_hash(self) -> str:
        return hashlib.sha256(self.source_text.encode("utf-8")).hexdigest()[:16]

    @property
    def unique_id(self) -> str:
        raw = f"{self.mod_package_id.lower()}|{self.kind}|{self.rel_file}|{self.key}|{self.may_require or ''}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


@dataclass
class ValidationIssue:
    severity: Literal["error", "warning"]
    code: str
    message: str
    mod_package_id: str
    rel_file: str
    key: str


@dataclass
class ModCoverageStats:
    package_id: str
    mod_name: str
    workshop_id: str | None
    total_entries: int
    translated_entries: int
    pending_entries: int
    error_entries: int

    @property
    def coverage_pct(self) -> float:
        if self.total_entries == 0:
            return 100.0
        return (self.translated_entries / self.total_entries) * 100.0
