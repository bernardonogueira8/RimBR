"""Armazenamento persistente em SQLite (Translation Memory incremental e retomável)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import ModCoverageStats, ModInfo, TranslatableEntry


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TranslationStore:
    """Gerencia o banco SQLite de mods, entradas extraídas e memória de tradução."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "TranslationStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS mods (
                package_id TEXT PRIMARY KEY,
                workshop_id TEXT,
                name TEXT NOT NULL,
                author TEXT NOT NULL,
                supported_versions TEXT NOT NULL,
                has_native_ptbr INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS entries (
                unique_id TEXT PRIMARY KEY,
                mod_package_id TEXT NOT NULL,
                mod_name TEXT NOT NULL,
                kind TEXT NOT NULL,
                rel_file TEXT NOT NULL,
                entry_key TEXT NOT NULL,
                def_type TEXT,
                field_name TEXT,
                may_require TEXT,
                context_hint TEXT,
                source_text TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                translated_text TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                provider TEXT,
                model TEXT,
                error_message TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (mod_package_id) REFERENCES mods(package_id)
            );

            CREATE INDEX IF NOT EXISTS idx_entries_mod_status
                ON entries(mod_package_id, status, active);

            CREATE INDEX IF NOT EXISTS idx_entries_source_hash
                ON entries(source_hash, status);

            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                translated_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        self.conn.commit()

    def upsert_mod(self, mod: ModInfo) -> None:
        self.conn.execute(
            """
            INSERT INTO mods (package_id, workshop_id, name, author, supported_versions, has_native_ptbr, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(package_id) DO UPDATE SET
                workshop_id = COALESCE(excluded.workshop_id, mods.workshop_id),
                name = excluded.name,
                author = excluded.author,
                supported_versions = excluded.supported_versions,
                has_native_ptbr = excluded.has_native_ptbr,
                updated_at = excluded.updated_at
            """,
            (
                mod.package_id,
                mod.workshop_id,
                mod.name,
                mod.author,
                json.dumps(mod.supported_versions),
                1 if mod.has_native_ptbr else 0,
                _utc_now(),
            ),
        )
        self.conn.commit()

    def upsert_entries(self, mod_package_id: str, entries: list[TranslatableEntry]) -> dict[str, int]:
        """
        Sincroniza entradas extraídas de um mod de forma incremental:
        - Se source_hash não mudou, preserva a tradução existente!
        - Se source_hash mudou, volta status para 'pending' para retraduzir.
        - Entradas removidas em versões novas do mod são marcadas active=0.
        """
        now = _utc_now()
        existing_rows = {
            row["unique_id"]: (row["source_hash"], row["status"], row["translated_text"])
            for row in self.conn.execute(
                "SELECT unique_id, source_hash, status, translated_text FROM entries WHERE mod_package_id = ?",
                (mod_package_id,),
            )
        }

        stats = {"inserted": 0, "updated_changed": 0, "unchanged": 0, "deactivated": 0}
        seen_ids: set[str] = set()

        with self.conn:
            for e in entries:
                uid = e.unique_id
                seen_ids.add(uid)
                prev = existing_rows.get(uid)

                if prev is None:
                    self.conn.execute(
                        """
                        INSERT INTO entries (
                            unique_id, mod_package_id, mod_name, kind, rel_file, entry_key,
                            def_type, field_name, may_require, context_hint,
                            source_text, source_hash, status, active, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 1, ?)
                        """,
                        (
                            uid,
                            e.mod_package_id,
                            e.mod_name,
                            e.kind,
                            e.rel_file,
                            e.key,
                            e.def_type,
                            e.field_name,
                            e.may_require,
                            e.context_hint,
                            e.source_text,
                            e.source_hash,
                            now,
                        ),
                    )
                    stats["inserted"] += 1
                else:
                    prev_hash, prev_status, prev_trans = prev
                    if prev_hash == e.source_hash:
                        self.conn.execute(
                            """
                            UPDATE entries
                            SET mod_name = ?, context_hint = ?, active = 1, updated_at = ?
                            WHERE unique_id = ?
                            """,
                            (e.mod_name, e.context_hint, now, uid),
                        )
                        stats["unchanged"] += 1
                    else:
                        self.conn.execute(
                            """
                            UPDATE entries
                            SET mod_name = ?, source_text = ?, source_hash = ?,
                                context_hint = ?, translated_text = NULL,
                                status = 'pending', error_message = NULL,
                                active = 1, updated_at = ?
                            WHERE unique_id = ?
                            """,
                            (e.mod_name, e.source_text, e.source_hash, e.context_hint, now, uid),
                        )
                        stats["updated_changed"] += 1

            # Marca como inativas entradas que deixaram de existir no mod
            for old_uid in existing_rows:
                if old_uid not in seen_ids:
                    self.conn.execute(
                        "UPDATE entries SET active = 0, updated_at = ? WHERE unique_id = ?",
                        (now, old_uid),
                    )
                    stats["deactivated"] += 1

        return stats

    def seed_native_ptbr(
        self,
        mod_package_id: str,
        native_map: dict[tuple[str, str, str], str],
    ) -> int:
        """
        Preenche entradas pendentes com traduções PT-BR já existentes no próprio mod.
        Só aplica quando status='pending' para nunca sobrescrever revisões feitas.
        """
        if not native_map:
            return 0
        now = _utc_now()
        seeded = 0
        rows = self.conn.execute(
            """
            SELECT unique_id, kind, rel_file, def_type, entry_key, source_text
            FROM entries
            WHERE mod_package_id = ? AND status = 'pending' AND active = 1
            """,
            (mod_package_id,),
        ).fetchall()

        with self.conn:
            for r in rows:
                lookup_bucket = r["def_type"] or "" if r["kind"] == "DefInjected" else r["rel_file"]
                pt_text = native_map.get((r["kind"], lookup_bucket, r["entry_key"]))
                if pt_text and pt_text.strip() and pt_text.strip() != r["source_text"].strip():
                    self.conn.execute(
                        """
                        UPDATE entries
                        SET translated_text = ?, status = 'seeded_native',
                            provider = 'native_mod', model = 'native_ptbr',
                            error_message = NULL, updated_at = ?
                        WHERE unique_id = ?
                        """,
                        (pt_text, now, r["unique_id"]),
                    )
                    seeded += 1
        return seeded

    def reuse_exact_tm_matches(self) -> int:
        """
        Reaproveita traduções já validadas de textos em inglês idênticos (mesmo source_hash e field_name)
        para reduzir chamadas de API em strings repetidas entre mods (ex.: 'Steel', 'Options', 'Melee').
        """
        now = _utc_now()
        cur = self.conn.execute(
            """
            UPDATE entries
            SET translated_text = (
                    SELECT src.translated_text
                    FROM entries AS src
                    WHERE src.source_hash = entries.source_hash
                      AND COALESCE(src.field_name, '') = COALESCE(entries.field_name, '')
                      AND src.status IN ('translated', 'seeded_native', 'reviewed')
                      AND src.translated_text IS NOT NULL
                    LIMIT 1
                ),
                status = 'translated',
                provider = 'tm_cache',
                model = 'exact_hash',
                updated_at = ?
            WHERE status = 'pending'
              AND active = 1
              AND EXISTS (
                    SELECT 1
                    FROM entries AS src
                    WHERE src.source_hash = entries.source_hash
                      AND COALESCE(src.field_name, '') = COALESCE(entries.field_name, '')
                      AND src.status IN ('translated', 'seeded_native', 'reviewed')
                      AND src.translated_text IS NOT NULL
              )
            """,
            (now,),
        )
        self.conn.commit()
        return cur.rowcount

    def get_pending_entries(
        self,
        mod_package_id: str | None = None,
        include_errors: bool = False,
        limit: int | None = None,
    ) -> list[sqlite3.Row]:
        statuses = ("pending", "error") if include_errors else ("pending",)
        placeholders = ",".join("?" for _ in statuses)
        params: list[Any] = list(statuses)
        sql = f"""
            SELECT *
            FROM entries
            WHERE active = 1 AND status IN ({placeholders})
        """
        if mod_package_id:
            sql += " AND lower(mod_package_id) = lower(?)"
            params.append(mod_package_id)
        sql += " ORDER BY mod_package_id, kind, def_type, rel_file, entry_key"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return self.conn.execute(sql, params).fetchall()

    def save_translations(
        self,
        results: list[tuple[str, str]],
        provider: str,
        model: str,
    ) -> None:
        now = _utc_now()
        with self.conn:
            self.conn.executemany(
                """
                UPDATE entries
                SET translated_text = ?, status = 'translated',
                    provider = ?, model = ?, error_message = NULL, updated_at = ?
                WHERE unique_id = ?
                """,
                [(txt, provider, model, now, uid) for uid, txt in results],
            )

    def mark_errors(self, errors: list[tuple[str, str]], provider: str, model: str) -> None:
        now = _utc_now()
        with self.conn:
            self.conn.executemany(
                """
                UPDATE entries
                SET status = 'error', provider = ?, model = ?, error_message = ?, updated_at = ?
                WHERE unique_id = ?
                """,
                [(provider, model, msg, now, uid) for uid, msg in errors],
            )

    def record_run(
        self,
        provider: str,
        model: str,
        translated_count: int,
        failed_count: int,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO runs (started_at, provider, model, translated_count, failed_count, input_tokens, output_tokens)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (_utc_now(), provider, model, translated_count, failed_count, input_tokens, output_tokens),
            )

    def get_all_translated_entries(self, mod_package_id: str | None = None) -> list[sqlite3.Row]:
        params: list[Any] = []
        sql = """
            SELECT *
            FROM entries
            WHERE active = 1
              AND status IN ('translated', 'seeded_native', 'reviewed')
              AND translated_text IS NOT NULL
        """
        if mod_package_id:
            sql += " AND lower(mod_package_id) = lower(?)"
            params.append(mod_package_id)
        sql += " ORDER BY mod_package_id, may_require, kind, rel_file, entry_key"
        return self.conn.execute(sql, params).fetchall()

    def requeue_untranslated_long_entries(self, min_words: int = 4) -> int:
        """
        Recoloca na fila ('pending') entradas longas (>= min_words palavras) que o modelo devolveu
        idênticas ao inglês original (ex.: frases inteiras ignoradas pela IA), ignorando regras
        técnicas de RulePack sem frase e nomes de configuração.
        """
        now = _utc_now()
        rows = self.conn.execute(
            """
            SELECT unique_id, source_text, translated_text, field_name
            FROM entries
            WHERE active = 1
              AND status = 'translated'
              AND translated_text IS NOT NULL
              AND trim(source_text) = trim(translated_text)
              AND length(trim(source_text)) >= 15
            """
        ).fetchall()

        to_reset: list[str] = []
        for r in rows:
            src = r["source_text"].strip()
            # Pula nomes próprios de categorias de config ou linhas técnicas puras de RulePack
            if (r["field_name"] or "").lower() in {"settingscategory", "setting"}:
                continue
            if "->" in src:
                rhs = src.split("->", 1)[1].strip()
                if len(rhs.split()) < min_words:
                    continue
            elif len(src.split()) < min_words:
                continue
            to_reset.append(r["unique_id"])

        if not to_reset:
            return 0

        with self.conn:
            self.conn.executemany(
                """
                UPDATE entries
                SET status = 'pending', translated_text = NULL, error_message = NULL, updated_at = ?
                WHERE unique_id = ?
                """,
                [(now, uid) for uid in to_reset],
            )
        return len(to_reset)

    def get_mods(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM mods ORDER BY lower(package_id)").fetchall()

    def get_coverage_stats(self) -> list[ModCoverageStats]:
        rows = self.conn.execute(
            """
            SELECT
                m.package_id,
                m.name,
                m.workshop_id,
                COUNT(e.unique_id) AS total_entries,
                SUM(CASE WHEN e.status IN ('translated', 'seeded_native', 'reviewed') THEN 1 ELSE 0 END) AS translated_entries,
                SUM(CASE WHEN e.status = 'pending' THEN 1 ELSE 0 END) AS pending_entries,
                SUM(CASE WHEN e.status = 'error' THEN 1 ELSE 0 END) AS error_entries
            FROM mods m
            LEFT JOIN entries e ON e.mod_package_id = m.package_id AND e.active = 1
            GROUP BY m.package_id
            ORDER BY lower(m.name)
            """
        ).fetchall()
        return [
            ModCoverageStats(
                package_id=r["package_id"],
                mod_name=r["name"],
                workshop_id=r["workshop_id"],
                total_entries=r["total_entries"] or 0,
                translated_entries=r["translated_entries"] or 0,
                pending_entries=r["pending_entries"] or 0,
                error_entries=r["error_entries"] or 0,
            )
            for r in rows
        ]
