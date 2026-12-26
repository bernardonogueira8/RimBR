"""Configurações centrais do projeto RimBR - Pack de traduções."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
ASSETS_DIR = PROJECT_ROOT / "assets"
WORK_DIR = PROJECT_ROOT / "work"
DIST_DIR = PROJECT_ROOT / "dist"

DEFAULT_COLLECTION_ID = "3863226092"
DEFAULT_COLLECTION_FILE = DATA_DIR / f"collection_{DEFAULT_COLLECTION_ID}.json"
DEFAULT_GLOSSARY_FILE = DATA_DIR / "glossary_ptbr.json"
DEFAULT_DB_FILE = WORK_DIR / "translations.sqlite3"
DEFAULT_OUTPUT_MOD_DIR = DIST_DIR / "RimBR"

# Pasta oficial de idioma do RimWorld para Português do Brasil
TARGET_LANGUAGE_FOLDER = "PortugueseBrazilian"
SOURCE_LANGUAGE_FOLDER = "English"

# Versões suportadas declaradas no mod final gerado
SUPPORTED_RIMWORLD_VERSIONS = ("1.5", "1.6", "1.7")

# Metadados do mod RimWorld gerado
OUTPUT_MOD_NAME = "RimBR - Pack de traduções"
OUTPUT_MOD_AUTHOR = "RimBR"
OUTPUT_MOD_PACKAGE_ID = "rimbr.packdetraducoes"
OUTPUT_MOD_URL = "https://steamcommunity.com/sharedfiles/filedetails/?id=3863226092"

# Mods que são pacotes de tradução por si só e não devem ser re-traduzidos como alvo
KNOWN_TRANSLATION_MOD_IDS = frozenset({
    "3860887426",  # RimTranslate (RU)
    "3061047516",  # Bambino RimPT-BR
    "2975182138",  # Alpha Mechs ua ru pr
    "3197839259",  # Traduções PTBR - Kit's Portuguese Pack
})


def load_dotenv(env_path: Path | None = None) -> None:
    """Carrega variáveis de um arquivo .env sem sobrescrever variáveis já definidas no ambiente."""
    path = env_path or (PROJECT_ROOT / ".env")
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass
class PipelineConfig:
    workshop_dir: Path | None = None
    local_mods_dir: Path | None = None
    collection_file: Path = DEFAULT_COLLECTION_FILE
    glossary_file: Path = DEFAULT_GLOSSARY_FILE
    assets_dir: Path = ASSETS_DIR
    db_file: Path = DEFAULT_DB_FILE
    output_mod_dir: Path = DEFAULT_OUTPUT_MOD_DIR
    target_version: str = "1.6"
    supported_versions: tuple[str, ...] = SUPPORTED_RIMWORLD_VERSIONS
    language_folder: str = TARGET_LANGUAGE_FOLDER
    mod_name: str = OUTPUT_MOD_NAME
    mod_author: str = OUTPUT_MOD_AUTHOR
    mod_package_id: str = OUTPUT_MOD_PACKAGE_ID
    mod_url: str = OUTPUT_MOD_URL
    include_deprecated: bool = False
    extra_workshop_ids: list[str] = field(default_factory=list)

    @classmethod
    def from_env(cls) -> "PipelineConfig":
        load_dotenv()
        ws = os.environ.get("RIMWORLD_WORKSHOP_DIR", "").strip()
        lm = os.environ.get("RIMWORLD_LOCAL_MODS_DIR", "").strip()
        tv = os.environ.get("RIMWORLD_TARGET_VERSION", "1.6").strip() or "1.6"
        return cls(
            workshop_dir=Path(ws) if ws else None,
            local_mods_dir=Path(lm) if lm else None,
            target_version=tv,
            mod_name=os.environ.get("RIMMOD_NAME", "").strip() or OUTPUT_MOD_NAME,
            mod_author=os.environ.get("RIMMOD_AUTHOR", "").strip() or OUTPUT_MOD_AUTHOR,
            mod_package_id=os.environ.get("RIMMOD_PACKAGE_ID", "").strip() or OUTPUT_MOD_PACKAGE_ID,
            mod_url=os.environ.get("RIMMOD_URL", "").strip() or OUTPUT_MOD_URL,
        )
