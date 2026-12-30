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
    r"|(?:[^：:]{2,18}(?:探戈|名曲|钢琴曲|神曲|经典|插曲|主题曲))\s*[：:]\s*"
    r")+",
    re.IGNORECASE,
)

_NOISE_SUFFIX_RE = re.compile(
    r"\s*(?:"
    r"【[^】]{1,32}】|\[[^\]]{1,32}\]"
    r"|\((?:[^)]{0,48}(?:piano|cover|ver|version|live|hd|4k|谱|钢琴|完整|纯音乐|插曲|主题曲|原声)[^)]{0,48})\)"
    r"|（(?:[^）]{0,60}(?:插曲|主题曲|片尾曲|片头曲|原声|钢琴|完整|纯音乐|附谱)[^）]{0,60})）"
    r"|[｜|丨]\s*(?:钢琴独奏|钢琴版|钢琴|纯钢琴|完整版|附谱|钢琴谱|Piano\s*Cover|Piano\s*Solo)\b.*"
    r")\s*$",
    re.IGNORECASE,
)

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
        """Format standard sheet-music credit string (e.g. 'Ryuichi Sakamoto · arr. BiBiPiano')."""
        comp = self.composer.strip()
        arr = self.arranger.strip()
        if comp and arr and comp.lower() != arr.lower() and arr.lower() not in comp.lower():
            return f"{comp} · arr. {arr}"
        if comp:
            return comp
        if arr:
            return f"arr. {arr}"
        return "Transcribed by Musix"


def heuristic_clean_sheet_metadata(raw_title: str, channel: str = "") -> NormalizedSheetMetadata:
    """Deterministically strip video-platform clutter from titles and format music-sheet credits."""
    cleaned = (raw_title or "").strip()
    cleaned = _NOISE_PREFIX_RE.sub("", cleaned).strip()
    for _ in range(3):
        next_c = _NOISE_SUFFIX_RE.sub("", cleaned).strip()
        if next_c == cleaned:
            break
        cleaned = next_c

    # Strip surrounding Chinese book-title marks 《...》 if the entire title is wrapped
    if cleaned.startswith("《") and cleaned.endswith("》") and cleaned.count("《") == 1:
        cleaned = cleaned[1:-1].strip()

    composer = ""
    # Handle "Piece - Composer" (e.g. "Summer - 久石让")
    dash_parts = re.split(r"\s+[-—–]\s+", cleaned, maxsplit=1)
    if len(dash_parts) == 2 and dash_parts[0].strip() and dash_parts[1].strip():
        cleaned = dash_parts[0].strip()
        composer = dash_parts[1].strip()

    # If title has English name followed by a Chinese translation (e.g. "Merry Christmas Mr. Lawrence 圣诞快乐，劳伦斯先生"),
    # keep the primary international title cleanly for the engraved header.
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
    fallback = heuristic_clean_sheet_metadata(raw_title, channel)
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
        "1. `title`: The official piece title ONLY (no '钢琴｜', 'Piano Cover', '4K', or duplicate bilingual translation).\n"
        "   Keep the canonical language of the work (e.g. 'Merry Christmas, Mr. Lawrence', '诀别书', 'Nocturne in Bb Minor, Op. 9 No. 1').\n"
        "2. `composer`: The original composer of the music (e.g. 'Ryuichi Sakamoto', '邓垚', 'Frédéric Chopin'). Empty string only if truly unknown.\n"
        "3. `arranger`: The piano arranger / channel name if it is a cover/arrangement distinct from the composer (e.g. 'BiBiPiano'), else empty string.\n"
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
