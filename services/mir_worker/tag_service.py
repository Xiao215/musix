from __future__ import annotations

import hashlib
import json
import re
from typing import Any

TAG_HUES: tuple[int, ...] = (0, 22, 40, 58, 95, 140, 168, 192, 212, 235, 262, 290, 318)
TAG_NAME_MAX = 30


def normalize_tag_name(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", (raw or "").strip())
    if not cleaned:
        raise ValueError("Tag name cannot be empty.")
    if len(cleaned) > TAG_NAME_MAX:
        cleaned = cleaned[:TAG_NAME_MAX].strip()
    return cleaned


def _hue_gap(a: int, b: int) -> int:
    d = abs(((a - b) % 360 + 360) % 360)
    return min(d, 360 - d)


def _hue_from_string(name: str) -> int:
    digest = hashlib.sha256(name.lower().encode("utf-8")).digest()
    idx = int.from_bytes(digest[:2], "big") % len(TAG_HUES)
    return TAG_HUES[idx]


def new_tag_hue(name: str, hue: int | None = None, in_use: list[int] | None = None) -> int:
    """Pick the offered hue farthest from all hues currently in use (faithful to selfmp3's newTagHue)."""
    if hue is not None:
        return int(hue) % 360
    own = _hue_from_string(name)
    used = list(in_use or [])
    if not used:
        return own

    def room(candidate: int) -> int:
        return min(_hue_gap(candidate, u) for u in used)

    best = TAG_HUES[0]
    for candidate in TAG_HUES:
        more = room(candidate) - room(best)
        if more > 0 or (more == 0 and _hue_gap(candidate, own) < _hue_gap(best, own)):
            best = candidate
    return best


def _deterministic_tags_for_work(work: dict[str, Any], existing_names: list[str]) -> tuple[list[str], str]:
    """Fallback music-knowledge tagger when no BYOK LLM is configured."""
    title = str(work.get("title") or "")
    composer = str(work.get("composer") or "")
    key_sig = str(work.get("keySignature") or "")
    time_sig = str(work.get("timeSignature") or "")
    tempo = float(work.get("tempoBpm") or 96)
    hay = f"{title} {composer}".lower()

    proposed: list[str] = []

    def add(label: str):
        # Reuse existing user spelling if case-insensitive match exists
        for ex in existing_names:
            if ex.lower() == label.lower():
                label = ex
                break
        if all(p.lower() != label.lower() for p in proposed):
            proposed.append(label)

    # Era / Composer knowledge
    if any(k in hay for k in ("chopin", "liszt", "schubert", "brahms", "schumann", "rachmaninoff")):
        add("Romantic")
    elif any(k in hay for k in ("debussy", "ravel", "satie")):
        add("Impressionist")
    elif any(k in hay for k in ("bach", "pachelbel", "handel", "scarlatti", "petzold")):
        add("Baroque")
    elif any(k in hay for k in ("mozart", "beethoven", "haydn")):
        add("Classical")
    elif any(k in hay for k in ("joplin", "ragtime", "jazz")):
        add("Ragtime")
    elif any(k in hay for k in ("ghibli", "anime", "acg", "soundtrack", "film", "ost", "pop")):
        add("Anime & Film")

    # Standard musical forms
    for kw, tag in (
        ("nocturne", "Nocturne"),
        ("waltz", "Waltz"),
        ("prelude", "Prelude"),
        ("sonata", "Sonata"),
        ("ballade", "Ballade"),
        ("etude", "Etude"),
        ("minuet", "Minuet"),
        ("arabesque", "Arabesque"),
        ("gymnopedie", "Gymnopédie"),
        ("gnossienne", "Gnossienne"),
        ("canon", "Baroque"),
        ("tango", "Tango"),
        ("impromptu", "Impromptu"),
        ("fantasia", "Fantasia"),
        ("rhapsody", "Rhapsody"),
        ("barcarolle", "Barcarolle"),
        ("intermezzo", "Intermezzo"),
    ):
        if kw in hay:
            add(tag)

    # Mood / tempo hint
    if len(proposed) < 3:
        if "minor" in key_sig.lower() and tempo <= 116:
            add("Expressive")
        elif tempo <= 78:
            add("Calm")
        elif tempo >= 126:
            add("Energetic")
        elif time_sig == "3/4":
            add("Waltz")

    if not proposed:
        add("Piano Solo")

    return proposed[:4], "Tagged from composer, form, and musical character."


async def suggest_tags_for_works(
    works_meta: list[dict[str, Any]],
    existing_tags: list[dict[str, Any]],
    proxy_fn: Any = None,
    ai_settings: dict[str, Any] | None = None,
) -> tuple[dict[str, tuple[list[str], str]], str]:
    """
    Ask the connected BYOK/CLI Bridge LLM to tag sheets based on what it knows about each piece
    (reusing existing library tag vocabulary first, inspired by selfmp3's tagReview), with clean
    deterministic fallback if no AI is configured.
    Returns: ({ workId: (tags, reason) }, source: "byok_llm" | "deterministic")
    """
    existing_names = [str(t["name"]) for t in existing_tags if t.get("name")]

    if proxy_fn and ai_settings:
        base_url = str(ai_settings.get("baseUrl") or "").strip().rstrip("/")
        model = str(ai_settings.get("coachModel") or "").strip()
        api_key = str(ai_settings.get("apiKey") or "").strip()
        preset = str(ai_settings.get("providerPreset") or "custom").strip().lower()
        protocol = "anthropic" if preset == "anthropic" else "openai_compat"
        needs_key = preset in ("gemini", "anthropic", "openai", "openrouter")
        if base_url and model and (not needs_key or api_key):
            system_prompt = (
                "You organize a pianist's sheet music library with a flat, concise tag vocabulary. "
                "Reuse the user's existing tags whenever they fit, and add "
                "new short tags (1-2 words, <=24 chars) only when helpful. Use what you know about "
                "each composer and piece: musical era (Romantic, Impressionist, Baroque, Classical), "
                "genre/scene (Anime, Film, Jazz, Ragtime), form (Nocturne, Waltz, Prelude, Sonata, "
                "Ballade, Etude), mood (Late Night, Melancholic, Lyrical, Virtuoso, Calm). "
                "Do NOT create a tag that is just the composer's own name (composer is already a field). "
                "Return strict JSON only: {\"items\":[{\"workId\":\"...\",\"tags\":[\"Tag1\",\"Tag2\"],\"reason\":\"<=12 plain words\"}]}."
            )
            user_payload = {
                "existingTags": existing_names,
                "sheets": [
                    {
                        "workId": w["id"],
                        "title": w["title"],
                        "composer": w["composer"],
                        "key": w.get("keySignature", ""),
                        "time": w.get("timeSignature", ""),
                        "bpm": w.get("tempoBpm", 96),
                        "bars": w.get("measureCount", 0),
                        "currentTags": w.get("currentTags", []),
                    }
                    for w in works_meta
                ],
            }
            endpoint = (
                f"{base_url}/messages"
                if protocol == "anthropic"
                else f"{base_url}/chat/completions"
            )
            if protocol == "anthropic":
                req_payload: dict[str, Any] = {
                    "model": model,
                    "max_tokens": 900,
                    "temperature": 0.2,
                    "system": system_prompt,
                    "messages": [
                        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)}
                    ],
                }
            else:
                req_payload = {
                    "model": model,
                    "temperature": 0.2,
                    "max_tokens": 900,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
                    ],
                }
            try:
                status, data = await proxy_fn(
                    {
                        "url": endpoint,
                        "method": "POST",
                        "protocol": protocol,
                        "apiKey": api_key,
                        "payload": req_payload,
                    }
                )
                if status == 200 and isinstance(data, dict):
                    raw_text = ""
                    if "choices" in data and data["choices"]:
                        raw_text = str(data["choices"][0].get("message", {}).get("content") or "")
                    elif "content" in data and isinstance(data["content"], list):
                        raw_text = "".join(
                            str(b.get("text") or "") for b in data["content"] if isinstance(b, dict)
                        )
                    elif isinstance(data.get("text"), str):
                        raw_text = data["text"]

                    # Extract JSON object even if fenced in ```json
                    m = re.search(r"\{[\s\S]*\}", raw_text)
                    if m:
                        parsed = json.loads(m.group(0))
                        items = parsed.get("items") if isinstance(parsed, dict) else None
                        if isinstance(items, list) and items:
                            out: dict[str, tuple[list[str], str]] = {}
                            valid_ids = {w["id"] for w in works_meta}
                            for item in items:
                                wid = str(item.get("workId") or "")
                                if wid not in valid_ids:
                                    continue
                                raw_tags = item.get("tags") or []
                                clean_tags: list[str] = []
                                for rt in raw_tags[:4]:
                                    try:
                                        nt = normalize_tag_name(str(rt))
                                    except ValueError:
                                        continue
                                    # Match existing casing when already in library
                                    for ex in existing_names:
                                        if ex.lower() == nt.lower():
                                            nt = ex
                                            break
                                    if all(c.lower() != nt.lower() for c in clean_tags):
                                        clean_tags.append(nt)
                                if clean_tags:
                                    reason = str(item.get("reason") or "Tagged by Musix AI.")[:140]
                                    out[wid] = (clean_tags, reason)
                            if out:
                                # Fill any missed works with fallback
                                for w in works_meta:
                                    if w["id"] not in out:
                                        out[w["id"]] = _deterministic_tags_for_work(w, existing_names)
                                return out, "byok_llm"
            except Exception:
                pass

    out = {w["id"]: _deterministic_tags_for_work(w, existing_names) for w in works_meta}
    return out, "deterministic"
