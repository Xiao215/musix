from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass

from services.api.app.ai_proxy import forward_ai_proxy_request
from services.api.app.settings_store import load_settings_raw

_NOISE_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"(?:【[^】]{1,24}】|\[[^\]]{1,24}\])\s*"
    r"|(?:钢琴独奏|钢琴演奏|钢琴翻弹|钢琴版|钢琴|纯钢琴|Piano\s*Cover|Piano\s*Solo|Piano)\s*[｜|丨:：\-—/]\s*"
    r"|(?:(?:世界上)?最[\u4e00-\u9fff]{1,12}|[^：:]{2,14}(?:名曲|钢琴曲|神曲|经典|插曲|主题曲))\s*[：:]\s*"
    r"|(?:[A-Za-z0-9\s]{2,24}\s+OST)\s*[:：]\s*"
    r")+",
    re.IGNORECASE,
)

_NOISE_SUFFIX_RE = re.compile(
    r"\s*(?:"
    r"【[^】]{1,32}】|\[[^\]]{1,32}\]"
    r"|\((?:[^)]{0,64}(?:piano|cover|ver|version|live|hd|4k|ost|bgm|soundtrack|sheet|谱|钢琴|完整|纯音乐|插曲|主题曲|原声)[^)]{0,64})\)"
    r"|（(?:[^）]{0,60}(?:插曲|主题曲|片尾曲|片头曲|原声|钢琴|完整|纯音乐|附谱)[^）]{0,60})）"
    r"|[｜|丨]\s*[^｜|丨]{0,60}(?:钢琴独奏|钢琴版|钢琴|纯钢琴|完整版|附谱|钢琴谱|piano|cover|sheet|sheets|tutorial|synthesia)\b.*"
    r")\s*$",
    re.IGNORECASE,
)

_CLASSICAL_WORK_RE = re.compile(
    r"\b(?:Nocturne|Sonata|Prelude|Waltz|Etude|Ballade|Concerto|Symphony|Impromptu|Mazurka|Polonaise|Intermezzo|Arabesque|Fugue|Op\.|BWV|Hob\.|K\.)\b",
    re.IGNORECASE,
)
_CONTEXT_SUFFIX_RE = re.compile(
    r"\b(?:OST|BGM|Soundtrack|Variations?|Version|Ver\.|Cover|Theme|Arrangement|Medley)\b",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_BILINGUAL_SPLIT_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9\s,.'’\-:&!?()]{4,})\s+([\u4e00-\u9fff][\u4e00-\u9fff\s，。、《》·\-!?()]{1,})$"
)


@dataclass
class NormalizedSheetMetadata:
    title: str
    composer: str
    arranger: str = ""

    @property
    def credit_line(self) -> str:
        """Format standard sheet-music credit string (e.g. 'Composer · arr. Arranger')."""
        comp = self.composer.strip()
        arr = self.arranger.strip()
        if comp and arr and comp.lower() != arr.lower() and arr.lower() not in comp.lower():
            return f"{comp} · arr. {arr}"
        if comp:
            return comp
        if arr:
            return f"arr. {arr}"
        return "Transcribed by Musix"


def heuristic_clean_sheet_metadata(
    raw_title: str, channel: str = "", platform: str = ""
) -> NormalizedSheetMetadata:
    """Deterministically strip video-platform clutter from titles and format music-sheet credits."""
    cleaned = (raw_title or "").strip()
    cleaned = _NOISE_PREFIX_RE.sub("", cleaned).strip()
    for _ in range(4):
        next_c = _NOISE_SUFFIX_RE.sub("", cleaned).strip()
        if next_c == cleaned:
            break
        cleaned = next_c

    # Strip surrounding Chinese book-title marks 《...》 or matching quotes '...' / "..."
    if cleaned.startswith("《") and cleaned.endswith("》") and cleaned.count("《") == 1:
        cleaned = cleaned[1:-1].strip()
    m_lead_quote = re.match(r"^['\"‘“]([^'\"’”]{2,80})['\"’”](?:\s+.*)?$", cleaned)
    if m_lead_quote and (
        len(m_lead_quote.group(1)) == len(cleaned) - 2
        or _CONTEXT_SUFFIX_RE.search(cleaned[m_lead_quote.end(1) :])
    ):
        cleaned = m_lead_quote.group(1).strip()

    composer = ""
    # Handle "Artist - Song" (standard YouTube pop/cover convention) vs "Piece - Composer"
    dash_parts = re.split(r"\s+[-—–]\s+", cleaned, maxsplit=1)
    if len(dash_parts) == 2 and dash_parts[0].strip() and dash_parts[1].strip():
        left_p, right_p = dash_parts[0].strip(), dash_parts[1].strip()
        if _CONTEXT_SUFFIX_RE.search(right_p):
            # e.g. "Title - Game OST" or "Title - Variations" -> keep title, drop context noise
            cleaned = left_p
        elif _CLASSICAL_WORK_RE.search(left_p) or (
            _CJK_RE.search(right_p) and not _CJK_RE.search(left_p)
        ):
            # e.g. "Summer - 久石让" or "Nocturne Op. 9 No. 1 - Chopin"
            cleaned = left_p
            composer = right_p
        elif platform == "youtube" or (
            len(left_p.split()) <= 2 and not _CJK_RE.search(left_p) and not _CJK_RE.search(right_p)
        ):
            # e.g. "Artist - Song Title"
            composer = left_p
            cleaned = right_p
        else:
            cleaned = left_p
            composer = right_p

    # If a remaining pipe separates a primary title from an alternate title, keep the first clean segment
    if "|" in cleaned:
        pipe_left = cleaned.split("|", 1)[0].strip()
        if len(pipe_left) >= 3:
            cleaned = pipe_left

    # If title has a Latin-script title followed by a duplicate CJK translation,
    # keep the primary title cleanly for the engraved header.
    m_bi = _BILINGUAL_SPLIT_RE.match(cleaned)
    if m_bi:
        cleaned = m_bi.group(1).strip()

    cleaned = re.sub(r"\s*[-—–]\s*$", "", cleaned).strip()
    title = cleaned or (raw_title or "").strip() or "Untitled Piano Piece"
    arranger = (channel or "").strip()
    return NormalizedSheetMetadata(title=title, composer=composer, arranger=arranger)


def _parse_ai_json(text: str) -> dict | None:
    raw = (text or "").strip()
    if not raw:
        return None
    # Strip markdown code fences if present
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw).strip()
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


async def normalize_sheet_metadata_with_ai(
    raw_title: str,
    channel: str = "",
    platform: str = "video",
) -> NormalizedSheetMetadata:
    """Use the user's configured AI model (with fast heuristic fallback) to produce engraved sheet metadata."""
    fallback = heuristic_clean_sheet_metadata(raw_title, channel, platform=platform)
    settings = load_settings_raw()
    ai_cfg = settings.get("ai") if isinstance(settings, dict) else None
    if not isinstance(ai_cfg, dict):
        return fallback

    base_url = str(ai_cfg.get("baseUrl") or "").strip().rstrip("/")
    model = str(
        ai_cfg.get("coachModel") or ai_cfg.get("model") or ai_cfg.get("visionModel") or ""
    ).strip()
    protocol = str(ai_cfg.get("protocol") or "openai_compat").strip().lower()
    if not base_url or not model:
        return fallback

    prompt = (
        "Extract proper engraved piano sheet music header metadata from this video title and channel.\n"
        f"Video title: {raw_title}\n"
        f"Uploader/Channel: {channel}\n"
        f"Platform: {platform}\n\n"
        "Rules:\n"
        "1. `title`: The official piece title ONLY — strip instrument/format prefixes, clickbait lead-ins, "
        "resolution tags, soundtrack parentheticals, and duplicate bilingual translations. "
        "Preserve the canonical language and punctuation of the original work.\n"
        "2. `composer`: The original composer of the music, or empty string if truly unknown.\n"
        "3. `arranger`: The piano arranger or uploader/channel name if it is a cover or arrangement "
        "distinct from the original composer, else empty string.\n"
        "Return ONLY valid JSON: {\"title\": \"...\", \"composer\": \"...\", \"arranger\": \"...\"}"
    )

    if protocol == "anthropic":
        target_url = f"{base_url}/messages"
        req_payload = {
            "model": model,
            "max_tokens": 180,
            "temperature": 0.1,
            "system": "You format sheet music header metadata as strict JSON.",
            "messages": [{"role": "user", "content": prompt}],
        }
    else:
        target_url = f"{base_url}/chat/completions"
        req_payload = {
            "model": model,
            "max_tokens": 180,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": "You format sheet music header metadata as strict JSON."},
                {"role": "user", "content": prompt},
            ],
        }

    proxy_body = {
        "url": target_url,
        "method": "POST",
        "protocol": protocol,
        "payload": req_payload,
    }

    try:
        status_code, data = await asyncio.wait_for(forward_ai_proxy_request(proxy_body), timeout=12.0)
        if status_code != 200 or not isinstance(data, dict):
            return fallback
        content = ""
        if isinstance(data.get("choices"), list) and data["choices"]:
            msg = data["choices"][0].get("message") if isinstance(data["choices"][0], dict) else None
            if isinstance(msg, dict):
                content = str(msg.get("content") or "").strip()
        elif isinstance(data.get("content"), list) and data["content"]:
            content = "".join(
                str(b.get("text") or "") for b in data["content"] if isinstance(b, dict)
            ).strip()
        else:
            content = str(data.get("content") or data.get("text") or "").strip()
        parsed = _parse_ai_json(content)
        if not parsed:
            return fallback

        ai_title = str(parsed.get("title") or "").strip()
        ai_composer = str(parsed.get("composer") or "").strip()
        ai_arranger = str(parsed.get("arranger") or "").strip()
        if not ai_title:
            return fallback
        return NormalizedSheetMetadata(
            title=ai_title[:120],
            composer=ai_composer[:90],
            arranger=ai_arranger[:70],
        )
    except Exception:
        return fallback
