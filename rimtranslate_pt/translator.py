"""Motor de tradução por LLM (Gemini API nativa + OpenAI/compatível + Mock) com loteamento, retry e auto-reparo."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from .glossary import Glossary
from .placeholders import validate_placeholder_parity
from .storage import TranslationStore

logger = logging.getLogger(__name__)


@dataclass
class BatchUsage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class TranslationRunSummary:
    translated: int = 0
    repaired: int = 0
    failed: int = 0
    batches: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


SYSTEM_PROMPT = """Você é um tradutor profissional especializado em localização de jogos para Português do Brasil (PT-BR), com domínio profundo de RimWorld (Core, Royalty, Ideology, Biotech, Anomaly, Odyssey e mods da coleção Vanilla Expanded / Vehicle Framework / Dead Man's Switch).

Sua tarefa: traduzir o array JSON de entradas em inglês para Português do Brasil mantendo 100% de compatibilidade técnica com o motor XML/C# do RimWorld.

REGRAS TÉCNICAS INVIOLÁVEIS:
1. Retorne APENAS um objeto JSON válido no formato: {"translations": {"<id>": "<texto traduzido>", ...}} contendo EXATAMENTE todos os IDs recebidos.
2. NUNCA altere, traduza ou remova placeholders: {0}, {1}, {0:F1}, {PAWN_labelShort}, {0_labelDef}, [r_logentry], [INITIATOR_nameDef], etc.
3. NUNCA altere tags de formatação: <color=#...>, </color>, <b>, </b>, <i>, </i>, <size=...>, </size>.
4. Preserve sequências literais de quebra de linha \\n exatamente como funcionam no RimWorld.
5. Em regras de RulePack (formato "chave->texto"), mantenha a parte antes de "->" (incluindo o "->") IDÊNTICA caractere por caractere; traduza apenas o texto após "->".
6. Respeite a convenção de maiúsculas/minúsculas do RimWorld: labels de itens, móveis, armas, peças e genes em inglês minúsculo (ex.: "steel helmet") devem permanecer em minúsculo ("capacete de aço"), salvo nomes próprios ou siglas.
7. Traduza de forma natural e fluente em PT-BR (evite traduções literais robóticas)."""


class TranslatorBackend(ABC):
    provider_name: str
    model_name: str

    @abstractmethod
    def translate_json(self, system_prompt: str, user_prompt: str) -> tuple[dict[str, str], BatchUsage]:
        """Envia o prompt ao modelo e retorna (mapa id -> texto_ptbr, tokens usados)."""


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Resposta JSON do modelo não é um objeto.")
    if "translations" in data and isinstance(data["translations"], dict):
        return {str(k): str(v) for k, v in data["translations"].items()}
    # Fallback caso o modelo retorne diretamente {id: texto}
    return {str(k): str(v) for k, v in data.items()}


class FatalAPIError(RuntimeError):
    """Erro não recuperável de configuração/modelo/autenticação (HTTP 400/401/403/404) que deve interromper o provedor."""


class QuotaExhaustedError(RuntimeError):
    """Erro de cota/rate limit esgotado (HTTP 429) que aciona failover imediato para o próximo provedor."""


def _is_daily_quota_error(err_body: str) -> bool:
    low = err_body.lower()
    return any(
        marker in low
        for marker in (
            "perday",
            "per_day",
            "daily",
            "insufficient_quota",
            "quota exceeded",
            "billing",
            "tokens per day",
            "requests per day",
        )
    )


def _http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: int = 180,
    max_retries: int = 3,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    last_error: Exception | None = None

    req_headers = {
        "User-Agent": "RimBR-Translator/1.0 (compatible; OpenAI-Python)",
        **headers,
    }
    for attempt in range(max_retries):
        req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:400]
            if exc.code in {400, 401, 403, 404}:
                raise FatalAPIError(f"HTTP {exc.code}: {err_body}") from exc
            if exc.code == 429:
                if _is_daily_quota_error(err_body):
                    raise QuotaExhaustedError(f"HTTP 429 (cota diária esgotada): {err_body}") from exc
                last_error = QuotaExhaustedError(f"HTTP 429: {err_body}")
                if attempt < max_retries - 1:
                    sleep_s = min(30.0, (2 ** attempt) * 3.0)
                    logger.warning("Rate limit (429). Aguardando %.1fs...", sleep_s)
                    time.sleep(sleep_s)
                    continue
                raise last_error from exc
            last_error = RuntimeError(f"HTTP {exc.code}: {err_body}")
            if exc.code in {500, 502, 503, 504} and attempt < max_retries - 1:
                sleep_s = min(30.0, (2 ** attempt) * 2.5)
                logger.warning("Erro temporário (%s). Aguardando %.1fs...", exc.code, sleep_s)
                time.sleep(sleep_s)
                continue
            raise last_error from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            if attempt < max_retries - 1:
                sleep_s = (2 ** attempt) * 2.0
                logger.warning("Erro de rede (%s). Tentando novamente em %.1fs...", exc, sleep_s)
                time.sleep(sleep_s)
                continue
            raise

    assert last_error is not None
    raise last_error


class GeminiBackend(TranslatorBackend):
    """Cliente nativo sem dependências externas para Google Gemini API (generateContent JSON)."""

    provider_name = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> None:
        self.api_key = (api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY não configurada. Defina no .env ou passe --api-key.")
        self.model_name = (model or os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
        self.temperature = temperature

    def translate_json(self, system_prompt: str, user_prompt: str) -> tuple[dict[str, str], BatchUsage]:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model_name}:generateContent?key={self.api_key}"
        )
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": self.temperature,
                "responseMimeType": "application/json",
            },
        }
        data = _http_post_json(url, payload, headers={"Content-Type": "application/json"})

        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"Gemini retornou resposta vazia: {data}")
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts)
        usage_meta = data.get("usageMetadata") or {}
        usage = BatchUsage(
            input_tokens=int(usage_meta.get("promptTokenCount") or 0),
            output_tokens=int(usage_meta.get("candidatesTokenCount") or 0),
        )
        return _extract_json_object(text), usage


class OpenAICompatibleBackend(TranslatorBackend):
    """Cliente para OpenAI API e qualquer servidor compatível (Groq, OpenRouter, DeepSeek, Ollama, LM Studio)."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        temperature: float = 0.2,
        provider_name: str = "openai",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.provider_name = provider_name
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = (api_key or os.environ.get("OPENAI_API_KEY") or "").strip()
        # Ollama/LM Studio locais aceitam chave dummy
        if not self.api_key:
            if "localhost" in self.base_url or "127.0.0.1" in self.base_url:
                self.api_key = "local-llm"
            else:
                raise ValueError(
                    f"Chave de API não configurada para o provedor '{provider_name}'. "
                    "Defina no .env ou passe --api-key."
                )
        self.model_name = (model or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini").strip()
        self.temperature = temperature
        self.extra_headers = extra_headers or {}

    def translate_json(self, system_prompt: str, user_prompt: str) -> tuple[dict[str, str], BatchUsage]:
        url = f"{self.base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model_name,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            **self.extra_headers,
        }
        try:
            data = _http_post_json(url, payload, headers=headers)
        except FatalAPIError as exc:
            # Alguns modelos gratuitos (ex.: OpenRouter :free) não aceitam response_format=json_object
            if "response_format" in str(exc).lower() or "json_object" in str(exc).lower():
                logger.warning("Modelo %s não suporta response_format=json_object; repetindo sem o parâmetro.", self.model_name)
                payload.pop("response_format", None)
                data = _http_post_json(url, payload, headers=headers)
            else:
                raise
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"{self.provider_name} retornou resposta vazia: {data}")
        content = choices[0].get("message", {}).get("content", "")
        usage_meta = data.get("usage") or {}
        usage = BatchUsage(
            input_tokens=int(usage_meta.get("prompt_tokens") or 0),
            output_tokens=int(usage_meta.get("completion_tokens") or 0),
        )
        return _extract_json_object(content), usage


class MockTranslatorBackend(TranslatorBackend):
    """Backend determinístico offline para testes automatizados e validação de pipeline sem custo."""

    provider_name = "mock"
    model_name = "mock-ptbr-v1"

    def translate_json(self, system_prompt: str, user_prompt: str) -> tuple[dict[str, str], BatchUsage]:
        # Extrai o JSON de entrada enviado no user_prompt
        marker = "ENTRIES_JSON:\n"
        idx = user_prompt.find(marker)
        if idx == -1:
            raise ValueError("Prompt inesperado no MockTranslatorBackend")
        items = json.loads(user_prompt[idx + len(marker) :])
        result: dict[str, str] = {}
        for item in items:
            src = item["text"]
            if "->" in src:
                lhs, rhs = src.split("->", 1)
                result[item["id"]] = f"{lhs}->PT: {rhs}"
            else:
                result[item["id"]] = f"PT: {src}"
        return result, BatchUsage(input_tokens=len(user_prompt) // 4, output_tokens=len(result) * 12)


class FailoverBackend(TranslatorBackend):
    """
    Orquestrador de failover automático entre múltiplos provedores LLM.
    Se o provedor ativo cair (cota esgotada 429, chave/modelo inválido, rede fora do ar),
    promove automaticamente o próximo provedor da cadeia e reexecuta o mesmo lote sem perda.
    """

    def __init__(self, backends: list[TranslatorBackend]) -> None:
        if not backends:
            raise ValueError(
                "Nenhum provedor configurado na cadeia de fallback. "
                "Preencha pelo menos uma chave no .env (GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY ou Ollama)."
            )
        self.backends = list(backends)
        self.active_index = 0

    @property
    def _current(self) -> TranslatorBackend:
        return self.backends[self.active_index]

    @property
    def provider_name(self) -> str:
        return self._current.provider_name

    @property
    def model_name(self) -> str:
        return self._current.model_name

    def chain_description(self) -> str:
        return " -> ".join(f"{b.provider_name}({b.model_name})" for b in self.backends)

    def translate_json(self, system_prompt: str, user_prompt: str) -> tuple[dict[str, str], BatchUsage]:
        errors: list[str] = []
        while self.active_index < len(self.backends):
            backend = self.backends[self.active_index]
            try:
                return backend.translate_json(system_prompt, user_prompt)
            except (QuotaExhaustedError, FatalAPIError, urllib.error.URLError, TimeoutError, RuntimeError) as exc:
                errors.append(f"{backend.provider_name}/{backend.model_name}: {exc}")
                if self.active_index + 1 < len(self.backends):
                    nxt = self.backends[self.active_index + 1]
                    logger.warning(
                        "Provedor '%s' (%s) falhou (%s). Fazendo failover automático para '%s' (%s)!",
                        backend.provider_name,
                        backend.model_name,
                        str(exc)[:180],
                        nxt.provider_name,
                        nxt.model_name,
                    )
                    self.active_index += 1
                    continue
                raise FatalAPIError(
                    "Todos os provedores da cadeia de failover falharam:\n  - " + "\n  - ".join(errors)
                ) from exc

        raise FatalAPIError("Cadeia de failover esgotada.")


def _build_single_backend(
    provider: str,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> TranslatorBackend:
    p = provider.strip().lower()
    if p == "gemini":
        return GeminiBackend(api_key=api_key, model=model)
    if p == "groq":
        return OpenAICompatibleBackend(
            api_key=api_key or os.environ.get("GROQ_API_KEY"),
            base_url=base_url or os.environ.get("GROQ_BASE_URL") or "https://api.groq.com/openai/v1",
            model=model or os.environ.get("GROQ_MODEL") or "qwen/qwen3.8-27b",
            provider_name="groq",
        )
    if p == "openrouter":
        return OpenAICompatibleBackend(
            api_key=api_key or os.environ.get("OPENROUTER_API_KEY"),
            base_url=base_url or os.environ.get("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1",
            model=model or os.environ.get("OPENROUTER_MODEL") or "nvidia/nemotron-3.5-lightning:free",
            provider_name="openrouter",
            extra_headers={
                "HTTP-Referer": "https://steamcommunity.com/sharedfiles/filedetails/?id=3863226092",
                "X-Title": "RimBR - Pack de traducoes",
            },
        )
    if p == "nvidia":
        return OpenAICompatibleBackend(
            api_key=api_key or os.environ.get("NVIDIA_API_KEY"),
            base_url=base_url or os.environ.get("NVIDIA_BASE_URL") or "https://integrate.api.nvidia.com/v1",
            model=model or os.environ.get("NVIDIA_MODEL") or "qwen/qwen4-35b-a3b",
            provider_name="nvidia",
        )
    if p == "ollama":
        return OpenAICompatibleBackend(
            api_key=api_key or "ollama",
            base_url=base_url or os.environ.get("OLLAMA_BASE_URL") or "http://localhost:11434/v1",
            model=model or os.environ.get("OLLAMA_MODEL") or "qwen2.5:3b",
            provider_name="ollama",
        )
    if p in {"openai", "openai-compatible"}:
        return OpenAICompatibleBackend(api_key=api_key, base_url=base_url, model=model, provider_name="openai")
    if p == "mock":
        return MockTranslatorBackend()
    raise ValueError(
        f"Provedor desconhecido: '{provider}'. Use: auto, gemini, groq, openrouter, ollama, openai, mock "
        "ou uma lista separada por vírgula (ex.: gemini,groq,openrouter)."
    )


def build_backend(
    provider: str,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> TranslatorBackend:
    p = provider.strip().lower()

    # Modo failover automático: "auto" (usa RIMTRANSLATE_FALLBACK_ORDER) ou lista "gemini,groq,openrouter"
    if p == "auto" or "," in p:
        raw_order = (
            os.environ.get("RIMTRANSLATE_FALLBACK_ORDER", "gemini,groq,openrouter,ollama")
            if p == "auto"
            else p
        )
        names = [item.strip().lower() for item in raw_order.split(",") if item.strip()]
        backends: list[TranslatorBackend] = []
        skipped: list[str] = []
        for entry in names:
            if ":" in entry:
                prov_name, model_override = entry.split(":", 1)
                prov_name, model_override = prov_name.strip(), model_override.strip() or None
            else:
                prov_name, model_override = entry, None
            try:
                backends.append(_build_single_backend(prov_name, model=model_override))
            except ValueError as exc:
                skipped.append(f"{entry} ({exc})")
        if not backends:
            raise ValueError(
                "Nenhum provedor da cadeia de fallback está configurado no .env. "
                f"Ignorados: {'; '.join(skipped)}"
            )
        if skipped:
            logger.info("Provedores ignorados no fallback (sem chave no .env): %s", ", ".join(s.split(" ")[0] for s in skipped))
        chain = FailoverBackend(backends)
        logger.info("Cadeia de failover ativa: %s", chain.chain_description())
        return chain

    return _build_single_backend(p, model=model, api_key=api_key, base_url=base_url)


def _group_into_batches(
    rows: list[sqlite3.Row],
    batch_size: int = 100,
    max_chars: int = 24000,
    pack_mods: bool = True,
) -> list[list[sqlite3.Row]]:
    """
    Agrupa entradas em lotes otimizados para maximizar TPM e economizar RPD (requisições/dia).
    Quando pack_mods=True, combina mods pequenos no mesmo lote mantendo o contexto por item.
    """
    batches: list[list[sqlite3.Row]] = []
    current: list[sqlite3.Row] = []
    current_chars = 0
    current_group: tuple[str, str] | None = None

    for row in rows:
        grp = (row["mod_package_id"], row["kind"])
        row_len = len(row["source_text"]) + len(row["entry_key"]) + 40
        group_changed = (not pack_mods) and (grp != current_group)
        if current and (
            group_changed
            or len(current) >= batch_size
            or (current_chars + row_len) > max_chars
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(row)
        current_chars += row_len
        current_group = grp

    if current:
        batches.append(current)
    return batches


def _build_user_prompt(
    batch: list[sqlite3.Row],
    glossary: Glossary,
    repair_feedback: dict[str, list[str]] | None = None,
) -> str:
    mod_names = sorted({r["mod_name"] for r in batch})
    kinds = sorted({r["kind"] for r in batch})
    multi_mod = len(mod_names) > 1
    multi_kind = len(kinds) > 1
    glossary_block = glossary.format_prompt_block([r["source_text"] for r in batch])

    items = []
    for idx, r in enumerate(batch):
        item: dict[str, Any] = {
            "id": str(idx),
            "key": r["entry_key"],
            "field": r["field_name"] or "",
            "text": r["source_text"],
        }
        if multi_mod:
            item["mod"] = r["mod_name"]
        if multi_kind:
            item["kind"] = r["kind"]
        if r["def_type"]:
            item["defType"] = r["def_type"]
        if r["context_hint"]:
            item["context"] = r["context_hint"]
        if repair_feedback and str(idx) in repair_feedback:
            item["fix_errors"] = repair_feedback[str(idx)]
        items.append(item)

    mod_header = ", ".join(mod_names[:5]) + (f" (+{len(mod_names) - 5} mods)" if len(mod_names) > 5 else "")
    kind_header = ", ".join(kinds)
    header = (
        f"Mod(s): {mod_header}\n"
        f"Tipo de arquivo RimWorld: {kind_header}\n"
        f"{glossary_block}\n\n"
        'Retorne JSON no formato {"translations": {"0": "...", "1": "..."}}.\n'
        "ENTRIES_JSON:\n"
    )
    return header + json.dumps(items, ensure_ascii=False, separators=(",", ":"))


def run_translation(
    store: TranslationStore,
    backend: TranslatorBackend,
    glossary: Glossary,
    mod_package_id: str | None = None,
    include_errors: bool = False,
    batch_size: int = 100,
    max_chars: int = 24000,
    pack_mods: bool = True,
    max_batches: int | None = None,
    reuse_tm: bool = True,
    delay_seconds: float = 0.0,
    rpm: float | None = None,
) -> TranslationRunSummary:
    """Executa tradução incremental em lotes, salvando no SQLite a cada lote com auto-reparo e controle de RPM."""
    if reuse_tm:
        reused = store.reuse_exact_tm_matches()
        if reused:
            logger.info("Reaproveitadas %d traduções idênticas da memória de tradução (TM).", reused)

    pending = store.get_pending_entries(mod_package_id=mod_package_id, include_errors=include_errors)
    if not pending:
        logger.info("Nenhuma entrada pendente para traduzir.")
        return TranslationRunSummary()

    batches = _group_into_batches(pending, batch_size=batch_size, max_chars=max_chars, pack_mods=pack_mods)
    if max_batches is not None:
        batches = batches[:max_batches]

    min_interval = (60.0 / rpm) if (rpm and rpm > 0) else 0.0
    summary = TranslationRunSummary()

    # Fila dinâmica: permite dividir (auto-split) um lote grande ao meio caso a LLM devolva JSON malformado!
    queue: list[list[sqlite3.Row]] = list(batches)
    b_idx = 0

    while queue:
        batch = queue.pop(0)
        b_idx += 1
        total_est = b_idx + len(queue)
        req_started = time.monotonic()
        mod_names = sorted({r["mod_name"] for r in batch})
        mod_label = mod_names[0] if len(mod_names) == 1 else f"{mod_names[0]} (+{len(mod_names) - 1} mods)"
        logger.info(
            "Lote %d/%d | %s | %d itens (~%d chars)",
            b_idx,
            total_est,
            mod_label,
            len(batch),
            sum(len(r["source_text"]) for r in batch),
        )

        prompt = _build_user_prompt(batch, glossary)
        try:
            translated_map, usage = backend.translate_json(SYSTEM_PROMPT, prompt)
            summary.input_tokens += usage.input_tokens
            summary.output_tokens += usage.output_tokens
        except FatalAPIError as exc:
            logger.error("Erro fatal de API/modelo no lote %d: %s — interrompendo execução para não corromper a fila.", b_idx, exc)
            raise
        except (json.JSONDecodeError, ValueError) as exc:
            if len(batch) >= 8:
                mid = len(batch) // 2
                logger.warning(
                    "JSON malformado no lote %d (%d itens: %s). Dividindo automaticamente em 2 sub-lotes (%d + %d).",
                    b_idx,
                    len(batch),
                    str(exc)[:100],
                    mid,
                    len(batch) - mid,
                )
                queue.insert(0, batch[mid:])
                queue.insert(0, batch[:mid])
                continue
            logger.error("Falha de JSON no lote %d (%s): %s", b_idx, mod_label, exc)
            store.mark_errors(
                [(r["unique_id"], f"Erro de JSON no lote: {exc}") for r in batch],
                backend.provider_name,
                backend.model_name,
            )
            summary.failed += len(batch)
            continue
        except Exception as exc:
            logger.error("Falha no lote %d (%s): %s", b_idx, mod_label, exc)
            store.mark_errors(
                [(r["unique_id"], f"Erro de API no lote: {exc}") for r in batch],
                backend.provider_name,
                backend.model_name,
            )
            summary.failed += len(batch)
            continue

        ok_pairs: list[tuple[str, str]] = []
        to_repair: list[sqlite3.Row] = []
        repair_reasons: dict[str, list[str]] = {}

        for idx, row in enumerate(batch):
            key_id = str(idx)
            val = translated_map.get(key_id)
            if val is None or not str(val).strip():
                to_repair.append(row)
                repair_reasons[str(len(to_repair) - 1)] = ["Tradução ausente ou vazia na resposta anterior."]
                continue

            val_str = str(val)
            issues = validate_placeholder_parity(row["source_text"], val_str)
            if issues:
                to_repair.append(row)
                repair_reasons[str(len(to_repair) - 1)] = issues
            else:
                ok_pairs.append((row["unique_id"], val_str))

        # Auto-reparo automático apenas para itens com divergência de placeholder/formatação
        if to_repair:
            logger.warning("Lote %d: %d itens com erro de placeholder/ausentes. Executando auto-reparo...", b_idx, len(to_repair))
            repair_prompt = _build_user_prompt(to_repair, glossary, repair_feedback=repair_reasons)
            try:
                repaired_map, rep_usage = backend.translate_json(SYSTEM_PROMPT, repair_prompt)
                summary.input_tokens += rep_usage.input_tokens
                summary.output_tokens += rep_usage.output_tokens
                still_failed: list[tuple[str, str]] = []
                for idx, row in enumerate(to_repair):
                    val = repaired_map.get(str(idx))
                    if val and str(val).strip():
                        issues = validate_placeholder_parity(row["source_text"], str(val))
                        if not issues:
                            ok_pairs.append((row["unique_id"], str(val)))
                            summary.repaired += 1
                            continue
                        still_failed.append((row["unique_id"], "; ".join(issues)))
                    else:
                        still_failed.append((row["unique_id"], "Ausente após tentativa de auto-reparo."))
                if still_failed:
                    store.mark_errors(still_failed, backend.provider_name, backend.model_name)
                    summary.failed += len(still_failed)
            except Exception as exc:
                store.mark_errors(
                    [(r["unique_id"], f"Falha no auto-reparo: {exc}") for r in to_repair],
                    backend.provider_name,
                    backend.model_name,
                )
                summary.failed += len(to_repair)

        if ok_pairs:
            store.save_translations(ok_pairs, backend.provider_name, backend.model_name)
            summary.translated += len(ok_pairs)

        summary.batches += 1
        if queue:
            elapsed = time.monotonic() - req_started
            wait_rpm = max(0.0, min_interval - elapsed)
            sleep_for = max(delay_seconds, wait_rpm)
            if sleep_for > 0:
                time.sleep(sleep_for)

    store.record_run(
        provider=backend.provider_name,
        model=backend.model_name,
        translated_count=summary.translated,
        failed_count=summary.failed,
        input_tokens=summary.input_tokens,
        output_tokens=summary.output_tokens,
    )
    return summary
