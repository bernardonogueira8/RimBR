"""Sincronizador de coleções da Oficina Steam (HTML + Steam Web API)."""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .config import DEFAULT_COLLECTION_FILE, DEFAULT_COLLECTION_ID, KNOWN_TRANSLATION_MOD_IDS
from .models import CollectionMod

STEAM_ITEM_URL = "https://steamcommunity.com/sharedfiles/filedetails/?id={item_id}"
STEAM_DETAILS_API = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"


def _fetch_html(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) RimTranslatePT/0.1",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _fetch_published_details(workshop_ids: list[str], timeout: int = 25) -> dict[str, dict[str, Any]]:
    details: dict[str, dict[str, Any]] = {}
    for start in range(0, len(workshop_ids), 50):
        chunk = workshop_ids[start : start + 50]
        payload: dict[str, Any] = {"itemcount": len(chunk)}
        for idx, wid in enumerate(chunk):
            payload[f"publishedfileids[{idx}]"] = wid
        encoded = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(STEAM_DETAILS_API, data=encoded, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for item in data.get("response", {}).get("publishedfiledetails", []):
            fid = str(item.get("publishedfileid", ""))
            if fid:
                details[fid] = item
    return details


def _classify_exclusion(workshop_id: str, title: str, tags: list[str]) -> str | None:
    lower_title = title.lower()
    if workshop_id in KNOWN_TRANSLATION_MOD_IDS:
        return "translation_mod"
    if "Translation" in tags and not any(t in tags for t in ("Mod", "1.5", "1.6", "1.7")):
        return "translation_mod"
    if any(marker in lower_title for marker in ("traduções ptbr", "rimpt-br", "ua ru pr", "translation")):
        if "Translation" in tags or workshop_id in KNOWN_TRANSLATION_MOD_IDS:
            return "translation_mod"
    if "(deprecated)" in lower_title:
        return "deprecated"
    return None


def sync_collection(
    collection_id: str = DEFAULT_COLLECTION_ID,
    output_path: Path = DEFAULT_COLLECTION_FILE,
) -> dict[str, Any]:
    """Lê a coleção na Oficina Steam, consulta metadados oficiais e grava o manifesto JSON."""
    url = STEAM_ITEM_URL.format(item_id=collection_id)
    page = _fetch_html(url)

    title_match = re.search(r"<title>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)
    collection_title = html.unescape(title_match.group(1)).replace("Steam Workshop::", "").strip() if title_match else collection_id

    pairs = re.findall(
        r'id="sharedfile_(\d+)"[\s\S]{0,2000}?<div class="workshopItemTitle">([^<]+)</div>',
        page,
    )
    seen: set[str] = set()
    ordered_raw: list[tuple[str, str]] = []
    for wid, raw_title in pairs:
        if wid not in seen:
            seen.add(wid)
            ordered_raw.append((wid, html.unescape(raw_title).strip()))

    if not ordered_raw:
        raise RuntimeError(
            f"Nenhum mod encontrado na coleção {collection_id}. Verifique se o link está público ou não listado."
        )

    details = _fetch_published_details([wid for wid, _ in ordered_raw])

    mods: list[dict[str, Any]] = []
    for wid, fallback_title in ordered_raw:
        info = details.get(wid, {})
        tags = [str(t.get("tag")) for t in info.get("tags", []) if isinstance(t, dict) and t.get("tag")]
        title = str(info.get("title") or fallback_title).strip()
        exclude_reason = _classify_exclusion(wid, title, tags)
        mods.append(
            {
                "workshop_id": wid,
                "title": title,
                "tags": tags,
                "file_size": int(info.get("file_size") or 0),
                "time_updated": int(info.get("time_updated") or 0),
                "exclude_reason": exclude_reason,
            }
        )

    manifest = {
        "collection_id": str(collection_id),
        "collection_url": url,
        "collection_title": collection_title,
        "reference_mod_id": "3860887426",
        "total_items": len(mods),
        "target_mods_count": sum(1 for m in mods if not m["exclude_reason"]),
        "excluded_mods_count": sum(1 for m in mods if m["exclude_reason"]),
        "mods": mods,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def load_collection_manifest(manifest_path: Path = DEFAULT_COLLECTION_FILE) -> list[CollectionMod]:
    """Carrega o manifesto salvo em disco como lista tipada de CollectionMod."""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return [
        CollectionMod(
            workshop_id=str(m["workshop_id"]),
            title=str(m["title"]),
            tags=list(m.get("tags", [])),
            file_size=int(m.get("file_size", 0)),
            time_updated=int(m.get("time_updated", 0)),
            exclude_reason=m.get("exclude_reason"),
        )
        for m in data.get("mods", [])
    ]
