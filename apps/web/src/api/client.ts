import {
  sanitizeAppSettings,
  type AppSettings,
  type PracticeSessionSummary,
  type ScoreOverlayLayer,
  type WorkWithEditions,
} from "@musix/music-core";

async function parseJsonOrThrow<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const err = (await res.json()) as { detail?: string; error?: string };
      msg = err.detail || err.error || msg;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export interface StorageInfo {
  provider: string;
  bucket: string;
  region: string;
  cdnConfigured: string;
}

export async function fetchSettings(): Promise<{ settings: AppSettings; storageInfo: StorageInfo }> {
  const data = await parseJsonOrThrow<{ settings: unknown; storageInfo: StorageInfo }>(
    await fetch("/api/settings")
  );
  return {
    settings: sanitizeAppSettings(data.settings),
    storageInfo: data.storageInfo,
  };
}

export async function saveSettings(
  settings: AppSettings
): Promise<{ settings: AppSettings; storageInfo: StorageInfo }> {
  const data = await parseJsonOrThrow<{ settings: unknown; storageInfo: StorageInfo }>(
    await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings }),
    })
  );
  return {
    settings: sanitizeAppSettings(data.settings),
    storageInfo: data.storageInfo,
  };
}

export async function fetchWorks(): Promise<WorkWithEditions[]> {
  const data = await parseJsonOrThrow<{ works: WorkWithEditions[] }>(await fetch("/api/works"));
  return data.works;
}

export async function fetchEditionMusicXml(editionId: string): Promise<string> {
  const res = await fetch(`/api/editions/${encodeURIComponent(editionId)}/musicxml`);
  if (!res.ok) throw new Error(`Unable to load MusicXML (HTTP ${res.status})`);
  return await res.text();
}

export async function uploadSheetFile(params: {
  file: File;
  title?: string;
  composer?: string;
  editionLabel?: string;
  genreProfile?: string;
  workId?: string;
}): Promise<{ work: WorkWithEditions }> {
  const form = new FormData();
  form.append("file", params.file);
  if (params.title) form.append("title", params.title);
  if (params.composer) form.append("composer", params.composer);
  if (params.editionLabel) form.append("editionLabel", params.editionLabel);
  if (params.genreProfile) form.append("genreProfile", params.genreProfile);
  if (params.workId) form.append("workId", params.workId);
  return parseJsonOrThrow<{ work: WorkWithEditions }>(
    await fetch("/api/sheets/upload", { method: "POST", body: form })
  );
}

export async function analyzePracticeAudio(params: {
  file: Blob;
  filename: string;
  editionId: string;
  genreProfile: string;
  strictness: string;
  inputSource: "audio_mic" | "audio_upload";
}): Promise<PracticeSessionSummary> {
  const form = new FormData();
  form.append("file", params.file, params.filename);
  form.append("editionId", params.editionId);
  form.append("genreProfile", params.genreProfile);
  form.append("strictness", params.strictness);
  form.append("inputSource", params.inputSource);
  const data = await parseJsonOrThrow<{ session: PracticeSessionSummary }>(
    await fetch("/api/practice/analyze", { method: "POST", body: form })
  );
  return data.session;
}

export async function analyzeLiveMidi(params: {
  editionId: string;
  genreProfile: string;
  strictness: string;
  events: Array<{ type: string; midi?: number; velocity?: number; value?: number; timeSec: number }>;
}): Promise<PracticeSessionSummary> {
  const data = await parseJsonOrThrow<{ session: PracticeSessionSummary }>(
    await fetch("/api/practice/analyze-midi", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    })
  );
  return data.session;
}

export async function runDemoPracticeTake(params: {
  editionId: string;
  scenario: "expressive" | "flat_dynamics" | "blurred_pedal" | "wrong_notes";
  genreProfile: string;
}): Promise<PracticeSessionSummary> {
  const data = await parseJsonOrThrow<{ session: PracticeSessionSummary }>(
    await fetch("/api/practice/demo-take", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    })
  );
  return data.session;
}

export async function fetchPracticeSessions(editionId?: string): Promise<PracticeSessionSummary[]> {
  const qs = editionId ? `?editionId=${encodeURIComponent(editionId)}` : "";
  const data = await parseJsonOrThrow<{ sessions: PracticeSessionSummary[] }>(
    await fetch(`/api/practice/sessions${qs}`)
  );
  return data.sessions;
}

export async function patchOverlay(
  overlayId: string,
  patch: { visible?: boolean; itemId?: string; status?: "proposed" | "accepted" | "rejected" }
): Promise<ScoreOverlayLayer> {
  const data = await parseJsonOrThrow<{ overlay: ScoreOverlayLayer }>(
    await fetch(`/api/overlays/${encodeURIComponent(overlayId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    })
  );
  return data.overlay;
}

export async function deleteWork(workId: string): Promise<void> {
  await parseJsonOrThrow<{ ok: boolean }>(
    await fetch(`/api/works/${encodeURIComponent(workId)}`, { method: "DELETE" })
  );
}

export async function deletePracticeSession(sessionId: string): Promise<void> {
  await parseJsonOrThrow<{ ok: boolean }>(
    await fetch(`/api/practice/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" })
  );
}
