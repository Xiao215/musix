from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

ALLOWED_VIDEO_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "bilibili.com",
    "www.bilibili.com",
    "m.bilibili.com",
    "b23.tv",
}

MAX_VIDEO_AUDIO_SECONDS = 300


@dataclass
class ExtractedVideoAudio:
    wav_bytes: bytes
    title: str
    channel: str
    platform: str
    duration_sec: float


def validate_video_url(raw_url: str) -> tuple[str, str]:
    """Strictly allow HTTPS YouTube or Bilibili video URLs and reject SSRF/other hosts."""
    url = raw_url.strip()
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError("Video URL must start with https:// (YouTube or Bilibili).")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_VIDEO_HOSTS:
        raise ValueError(
            "Only YouTube (youtube.com, youtu.be) and Bilibili (bilibili.com, b23.tv) URLs are supported."
        )
    platform = "bilibili" if ("bilibili" in host or host == "b23.tv") else "youtube"
    path_lower = (parsed.path or "").strip().lower()
    if platform == "youtube":
        # Reject channel/artist/handle/playlist-only pages upfront instead of letting yt-dlp scrape a channel
        if (
            path_lower in ("", "/")
            or path_lower.startswith(("/@", "/channel/", "/c/", "/user/", "/browse/", "/playlist"))
        ):
            raise ValueError(
                "Please paste a link to a single song or video (not a channel, artist, or playlist page)."
            )
    elif platform == "bilibili":
        if host.startswith("space.") or path_lower in ("", "/") or path_lower.startswith("/opus/"):
            raise ValueError(
                "Please paste a link to a single Bilibili video (e.g., bilibili.com/video/BV...)."
            )
    # Strip noisy Bilibili tracking query params (keep p= part number if present)
    if platform == "bilibili" and host != "b23.tv" and parsed.query:
        from urllib.parse import parse_qs, urlencode, urlunparse

        qs = parse_qs(parsed.query)
        kept = {k: v for k, v in qs.items() if k in ("p", "t")}
        url = urlunparse(parsed._replace(query=urlencode(kept, doseq=True)))
    return url, platform


def _find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for fallback in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}", f"/usr/bin/{name}"):
        if Path(fallback).exists():
            return fallback
    return None


def extract_video_piano_audio(raw_url: str, max_seconds: int = MAX_VIDEO_AUDIO_SECONDS) -> ExtractedVideoAudio:
    """Download audio-only track from YouTube or Bilibili via yt-dlp + ffmpeg as 22.05kHz mono WAV."""
    url, platform = validate_video_url(raw_url)
    yt_dlp = _find_binary("yt-dlp")
    ffmpeg = _find_binary("ffmpeg")
    if not yt_dlp:
        raise RuntimeError(
            "yt-dlp is not installed on this machine. Install it with `brew install yt-dlp` (macOS) or `pip install yt-dlp`."
        )
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is not installed on this machine. Install it with `brew install ffmpeg`."
        )

    capped_sec = max(15, min(int(max_seconds), 360))

    with tempfile.TemporaryDirectory(prefix="musix-vid-") as tmpdir:
        tmp = Path(tmpdir)
        out_tmpl = str(tmp / "track.%(ext)s")
        browser_ua = (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        )
        # Bilibili load-balances between bilivideo.com and akamaized.net mirrors (the latter can
        # intermittently return 403/567); rotating individual audio formats recovers cleanly.
        format_attempts = (
            ["30232", "30216", "30280", "bestaudio[ext=m4a]/bestaudio/best"]
            if platform == "bilibili"
            else ["bestaudio[ext=m4a]/bestaudio/best"]
        )

        last_err = "yt-dlp failed to download audio."
        succeeded = False
        for fmt in format_attempts:
            cmd = [
                yt_dlp,
                "--no-playlist",
                "--no-warnings",
                "--retries",
                "3",
                "--user-agent",
                browser_ua,
                "--max-filesize",
                "60M",
                "--format",
                fmt,
                "--download-sections",
                f"*0:00-{capped_sec}",
                "--extract-audio",
                "--audio-format",
                "wav",
                "--ffmpeg-location",
                str(Path(ffmpeg).parent),
                "--postprocessor-args",
                f"ffmpeg:-ac 1 -ar 22050 -t {capped_sec}",
                "--write-info-json",
                "-o",
                out_tmpl,
            ]
            if platform == "bilibili":
                cmd.extend(["--referer", "https://www.bilibili.com/"])
            cmd.append(url)
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("Video audio extraction timed out after 90 seconds.") from exc

            if proc.returncode == 0 and list(tmp.glob("*.wav")):
                succeeded = True
                break
            err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            if err_tail:
                last_err = err_tail[-1]

        if not succeeded:
            raise RuntimeError(f"Could not extract audio from {platform}: {last_err}")

        wav_files = list(tmp.glob("*.wav"))
        if not wav_files:
            raise RuntimeError("Audio extraction completed, but no WAV output was produced.")
        wav_bytes = wav_files[0].read_bytes()
        if len(wav_bytes) < 4096:
            raise RuntimeError("Extracted audio track is empty or too short.")

        title = ""
        channel = ""
        duration_sec = 0.0
        info_files = list(tmp.glob("*.info.json"))
        if info_files:
            try:
                info = json.loads(info_files[0].read_text(encoding="utf-8", errors="replace"))
                title = str(info.get("title") or "").strip()
                channel = str(info.get("uploader") or info.get("channel") or "").strip()
                duration_sec = float(info.get("duration") or 0.0)
            except Exception:
                pass

        return ExtractedVideoAudio(
            wav_bytes=wav_bytes,
            title=title or f"{platform.capitalize()} Piano Extraction",
            channel=channel or f"{platform.capitalize()} Creator",
            platform=platform,
            duration_sec=duration_sec,
        )
