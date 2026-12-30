import {
  sanitizeAppSettings,
  type AppSettings,
  type PracticeSessionSummary,
  type ScoreOverlayLayer,
  type WorkWithEditions,
} from "@musix/music-core";

async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(input, init);
  } catch (err) {
    const rawMsg = err instanceof Error ? err.message : String(err);
    if (/failed to fetch|load failed|networkerror|network request failed/i.test(rawMsg)) {
      throw new Error(
        "Cannot reach the Musix API server (127.0.0.1:8000). Check that the backend is running and click Retry."
      );
    }
    throw err;
  }
}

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
    await apiFetch("/api/settings")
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
    await apiFetch("/api/settings", {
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
  const data = await parseJsonOrThrow<{ works: WorkWithEditions[] }>(await apiFetch("/api/works"));
  return data.works;
}

export async function fetchTags(): Promise<import("@musix/music-core").SheetTag[]> {
  const data = await parseJsonOrThrow<{ tags: import("@musix/music-core").SheetTag[] }>(
    await apiFetch("/api/tags")
  );
  return data.tags;
}

export async function createTagApi(params: {
  name: string;
  hue?: number;
}): Promise<{
  tag: import("@musix/music-core").SheetTag;
  tags: import("@musix/music-core").SheetTag[];
}> {
  return parseJsonOrThrow(
    await apiFetch("/api/tags", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    })
  );
}

export async function patchTagApi(
  tagId: string,
  params: { name?: string; hue?: number }
): Promise<{
  tag: import("@musix/music-core").SheetTag;
  tags: import("@musix/music-core").SheetTag[];
}> {
  return parseJsonOrThrow(
    await apiFetch(`/api/tags/${encodeURIComponent(tagId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    })
  );
}

export async function deleteTagApi(
  tagId: string
): Promise<{ ok: boolean; tags: import("@musix/music-core").SheetTag[] }> {
  return parseJsonOrThrow(
    await apiFetch(`/api/tags/${encodeURIComponent(tagId)}`, { method: "DELETE" })
  );
}

export async function patchWorkTags(
  workId: string,
  delta: { add?: string[]; remove?: string[] }
): Promise<{
  work: WorkWithEditions;
  tags: import("@musix/music-core").SheetTag[];
}> {
  return parseJsonOrThrow(
    await apiFetch(`/api/works/${encodeURIComponent(workId)}/tags`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(delta),
    })
  );
}

export async function autoTagWork(workId: string): Promise<{
  work: WorkWithEditions;
  addedTags: string[];
  reason: string;
  source: string;
  tags: import("@musix/music-core").SheetTag[];
}> {
  return parseJsonOrThrow(
    await apiFetch(`/api/works/${encodeURIComponent(workId)}/auto-tag`, {
      method: "POST",
    })
  );
}

export async function autoTagUntaggedWorks(): Promise<{
  taggedCount: number;
  source: string;
  works: WorkWithEditions[];
  tags: import("@musix/music-core").SheetTag[];
}> {
  return parseJsonOrThrow(
    await apiFetch("/api/tags/auto-tag-untagged", { method: "POST" })
  );
}

export async function fetchEditionMusicXml(editionId: string): Promise<string> {
  const url = `/api/editions/${encodeURIComponent(editionId)}/musicxml`;
  let res = await apiFetch(url);
  if (res.status >= 500) {
    await new Promise((r) => setTimeout(r, 650));
    res = await apiFetch(url);
  }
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
    await apiFetch(`/api/practice/sessions${qs}`)
  );
  return data.sessions;
}

export async function patchOverlay(
  overlayId: string,
  patch: {
    visible?: boolean;
    itemId?: string;
    status?: "proposed" | "accepted" | "rejected";
    bulkStatus?: "accepted" | "rejected";
  }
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

export async function deleteOverlay(overlayId: string): Promise<void> {
  await parseJsonOrThrow<{ ok: boolean }>(
    await fetch(`/api/overlays/${encodeURIComponent(overlayId)}`, { method: "DELETE" })
  );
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

export async function patchPracticeSessionCoach(
  sessionId: string,
  coach: import("@musix/music-core").CoachFeedback
): Promise<void> {
  await parseJsonOrThrow<{ ok: boolean }>(
    await fetch(`/api/practice/sessions/${encodeURIComponent(sessionId)}/coach`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ coach }),
    })
  );
}

export interface OmrImportResponse {
  work: WorkWithEditions;
  edition: WorkWithEditions["editions"][number];
  omr: {
    pagesProcessed: number;
    stavesDetected: number;
    notesExtracted: number;
    confidenceScore: number;
    previewImageBase64: string;
    diagnostics: string[];
  };
}

export async function omrImportSheet(params: {
  file: File;
  title?: string;
  composer?: string;
  editionLabel?: string;
  genreProfile?: string;
}): Promise<OmrImportResponse> {
  const form = new FormData();
  form.append("file", params.file);
  if (params.title) form.append("title", params.title);
  if (params.composer) form.append("composer", params.composer);
  if (params.editionLabel) form.append("editionLabel", params.editionLabel);
  if (params.genreProfile) form.append("genreProfile", params.genreProfile);
  return parseJsonOrThrow<OmrImportResponse>(
    await fetch("/api/sheets/omr-import", { method: "POST", body: form })
  );
}

export async function createEditionOverlay(
  editionId: string,
  payload: {
    layerType: string;
    name: string;
    source: string;
    items: Array<Record<string, unknown>>;
  }
): Promise<ScoreOverlayLayer> {
  const data = await parseJsonOrThrow<{ overlay: ScoreOverlayLayer }>(
    await fetch(`/api/editions/${encodeURIComponent(editionId)}/overlays`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
  );
  return data.overlay;
}

export interface TrendsResponse {
  points: Array<{
    sessionId: string;
    editionId: string;
    workTitle: string;
    createdAt: string;
    overall: number;
    pitch: number;
    rhythm: number;
    dynamics: number;
    pedal: number;
  }>;
  summary: {
    totalSessions: number;
    averageOverall: number;
    latestOverall: number;
    deltaOverall: number;
  };
}

export async function fetchPracticeTrends(editionId?: string): Promise<TrendsResponse> {
  const qs = editionId ? `?editionId=${encodeURIComponent(editionId)}` : "";
  return parseJsonOrThrow<TrendsResponse>(await apiFetch(`/api/practice/trends${qs}`));
}

export function getEditionReferenceAudioUrl(
  editionId: string,
  opts?: {
    hands?: import("@musix/music-core").PreviewHandsMode;
    applyOverlays?: boolean;
    revision?: string | number;
  }
): string {
  const qs = new URLSearchParams();
  if (opts?.hands && opts.hands !== "both") qs.set("hands", opts.hands);
  if (opts?.applyOverlays === false) qs.set("applyOverlays", "false");
  else qs.set("applyOverlays", "true");
  if (opts?.revision !== undefined) qs.set("v", String(opts.revision));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return `/api/editions/${encodeURIComponent(editionId)}/reference-audio${suffix}`;
}

export async function fetchEditionPreviewPlan(
  editionId: string,
  opts?: {
    hands?: import("@musix/music-core").PreviewHandsMode;
    applyOverlays?: boolean;
  }
): Promise<import("@musix/music-core").PreviewPlan> {
  const qs = new URLSearchParams();
  if (opts?.hands) qs.set("hands", opts.hands);
  qs.set("applyOverlays", opts?.applyOverlays === false ? "false" : "true");
  return parseJsonOrThrow(
    await fetch(`/api/editions/${encodeURIComponent(editionId)}/preview-plan?${qs.toString()}`)
  );
}

export interface AutoAnnotateResponse {
  edition: WorkWithEditions["editions"][number];
  pedalingStyle: string;
  rationale: string[];
  beforeQuality: import("@musix/music-core").SheetQualityReport;
  projectedAfterQuality: import("@musix/music-core").SheetQualityReport;
  summary: {
    aiPedals: number;
    referenceDynamics: number;
    referenceTempo: number;
    fingerings: number;
  };
}

export async function autoAnnotateSheetEdition(
  editionId: string,
  genreProfile?: string
): Promise<AutoAnnotateResponse> {
  return parseJsonOrThrow<AutoAnnotateResponse>(
    await fetch(`/api/sheets/${encodeURIComponent(editionId)}/auto-annotate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(genreProfile ? { genreProfile } : {}),
    })
  );
}

export function getEditionMusicXmlDownloadUrl(editionId: string): string {
  return `/api/editions/${encodeURIComponent(editionId)}/musicxml?download=1`;
}

export async function judgeSheetEdition(
  editionId: string,
  referenceFile?: File | null
): Promise<{ editionId: string; quality: import("@musix/music-core").SheetQualityReport }> {
  const form = new FormData();
  if (referenceFile) {
    form.append("file", referenceFile);
  }
  return parseJsonOrThrow(
    await fetch(`/api/sheets/${encodeURIComponent(editionId)}/judge`, {
      method: "POST",
      body: form,
    })
  );
}

export interface RefineSheetResponse {
  edition: WorkWithEditions["editions"][number];
  quality: import("@musix/music-core").SheetQualityReport;
  summary: {
    scoreDiffs: number;
    aiPedals: number;
    referenceDynamics: number;
    referenceTempo: number;
    alignedMeasures: [number, number];
  };
}

export async function refineSheetFromAudio(params: {
  editionId: string;
  file?: File | null;
  demoReference?: boolean;
}): Promise<RefineSheetResponse> {
  const form = new FormData();
  if (params.file) {
    form.append("file", params.file);
  }
  if (params.demoReference) {
    form.append("demoReference", "true");
  }
  return parseJsonOrThrow<RefineSheetResponse>(
    await fetch(`/api/sheets/${encodeURIComponent(params.editionId)}/refine-from-audio`, {
      method: "POST",
      body: form,
    })
  );
}

export async function applySheetRefinements(
  editionId: string,
  payload: {
    editionLabel: string;
    acceptAllProposed: boolean;
    includeDynamics: boolean;
    includePedals: boolean;
    includeTempos?: boolean;
  }
): Promise<{
  work: WorkWithEditions;
  edition: WorkWithEditions["editions"][number];
  appliedChanges: number;
  quality: import("@musix/music-core").SheetQualityReport;
}> {
  return parseJsonOrThrow(
    await fetch(`/api/sheets/${encodeURIComponent(editionId)}/apply-refinements`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
  );
}

export interface AudioDraftResponse {
  work: WorkWithEditions;
  edition: WorkWithEditions["editions"][number];
  draft: {
    estimatedBpm: number;
    estimatedKey: string;
    estimatedTimeSignature: string;
    notesDrafted: number;
    measuresDrafted: number;
    diagnostics: string[];
    quality: import("@musix/music-core").SheetQualityReport;
  };
}

export interface AuthUser {
  id: string;
  email: string;
  name: string;
  avatarUrl: string;
  driveConnected: boolean;
  driveFolderId: string;
  lastDriveSyncAt: string | null;
  createdAt: string;
}

export interface AuthStatus {
  user: AuthUser | null;
  googleOAuthConfigured: boolean;
  googleOAuthSource?: "env" | "settings" | "none";
  googleClientId?: string;
  redirectUri: string;
}

export interface DriveSyncResult {
  ok: boolean;
  folderId: string;
  folderName: string;
  pushed: number;
  updated: number;
  pulled: number;
  skipped: number;
  totalRemote: number;
  lastSyncAt: string;
}

export async function fetchAuthMe(): Promise<AuthStatus> {
  return parseJsonOrThrow<AuthStatus>(await fetch("/api/auth/me"));
}

export async function saveGoogleOAuthConfig(payload: {
  clientId: string;
  clientSecret: string;
}): Promise<{
  ok: boolean;
  googleOAuthConfigured: boolean;
  googleOAuthSource: "env" | "settings" | "none";
  googleClientId: string;
  redirectUri: string;
}> {
  return parseJsonOrThrow(
    await fetch("/api/auth/google/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
  );
}

export async function logoutAuth(): Promise<void> {
  await parseJsonOrThrow<{ ok: boolean }>(
    await fetch("/api/auth/logout", { method: "POST" })
  );
}

export async function syncGoogleDrive(): Promise<DriveSyncResult> {
  return parseJsonOrThrow<DriveSyncResult>(
    await fetch("/api/drive/sync", { method: "POST" })
  );
}

export async function bindLocalSheetsToAccount(): Promise<{
  ok: boolean;
  boundWorks: number;
  boundSessions: number;
  driveSync?: DriveSyncResult | null;
}> {
  return parseJsonOrThrow(
    await fetch("/api/auth/bind-local", { method: "POST" })
  );
}

export type VideoDraftResponse = AudioDraftResponse & {
  sourceVideo: {
    title: string;
    channel: string;
    platform: string;
    durationSec: number;
  };
};

export interface LiveExtractionNote {
  onsetSec: number;
  durSec: number;
  midi: number;
  velocity: number;
  arrivedAtMs: number;
}

export interface PianoConfidenceInfo {
  score: number;
  level: "high" | "medium" | "low";
  shouldReject: boolean;
  summary: string;
  reasons: string[];
}

export class LowPianoConfidenceError extends Error {
  readonly code = "LOW_PIANO_CONFIDENCE";
  readonly confidence: PianoConfidenceInfo;

  constructor(message: string, confidence: PianoConfidenceInfo) {
    super(message);
    this.name = "LowPianoConfidenceError";
    this.confidence = confidence;
  }
}

export interface VideoExtractionProgressEvent {
  type: "stage" | "metadata" | "chunk" | "stats" | "confidence" | "complete" | "error";
  stage?: "downloading" | "transcribing" | "analyzing" | "engraving" | "saving" | "done";
  label?: string;
  progress?: number;
  title?: string;
  composer?: string;
  platform?: string;
  durationSec?: number;
  chunkIndex?: number;
  totalChunks?: number;
  windowEndSec?: number;
  totalNotesSoFar?: number;
  notes?: [number, number, number, number][];
  estimatedKey?: string;
  estimatedBpm?: number;
  estimatedTimeSignature?: string;
  measuresDrafted?: number;
  notesTotal?: number;
  confidence?: PianoConfidenceInfo;
  code?: string;
  detail?: string;
}

export async function draftSheetFromVideo(params: {
  url: string;
  title?: string;
  composer?: string;
  timeSignatureHint?: string;
}): Promise<VideoDraftResponse> {
  return parseJsonOrThrow(
    await fetch("/api/sheets/draft-from-video", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    })
  );
}

/**
 * Stream live video-to-sheet extraction over Server-Sent Events (SSE):
 * emits real-time metadata, per-chunk decoded notes, musical analysis stats, and final saved edition.
 */
export async function draftSheetFromVideoStream(
  params: {
    url: string;
    title?: string;
    composer?: string;
    timeSignatureHint?: string;
    allowLowConfidence?: boolean;
  },
  onEvent: (ev: VideoExtractionProgressEvent) => void,
  signal?: AbortSignal
): Promise<VideoDraftResponse> {
  const res = await fetch("/api/sheets/draft-from-video-stream", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify(params),
    signal,
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (typeof body?.detail === "string" && body.detail) detail = body.detail;
    } catch {
      // ignore non-json error
    }
    throw new Error(detail);
  }

  const reader = res.body?.getReader();
  if (!reader) {
    throw new Error("Streaming response body is unavailable.");
  }

  const decoder = new TextDecoder();
  let buffer = "";
  let completedResult: VideoDraftResponse | null = null;

  const dispatchBlock = (rawBlock: string) => {
    const lines = rawBlock.split(/\r?\n/);
    let eventName = "message";
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length === 0) return;
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }
    if (eventName === "error") {
      const msg =
        typeof parsed.detail === "string" && parsed.detail
          ? parsed.detail
          : "Video extraction failed.";
      const conf = parsed.confidence as PianoConfidenceInfo | undefined;
      const code = typeof parsed.code === "string" ? parsed.code : undefined;
      onEvent({ type: "error", detail: msg, code, confidence: conf });
      if (code === "LOW_PIANO_CONFIDENCE" && conf) {
        throw new LowPianoConfidenceError(msg, conf);
      }
      throw new Error(msg);
    }
    if (eventName === "complete") {
      onEvent({
        type: "complete",
        stage: "done",
        label: "Sheet engraved!",
        progress: 1,
      });
      completedResult = parsed as unknown as VideoDraftResponse;
      return;
    }
    if (
      eventName === "stage" ||
      eventName === "metadata" ||
      eventName === "chunk" ||
      eventName === "stats" ||
      eventName === "confidence"
    ) {
      onEvent({
        ...(parsed as unknown as VideoExtractionProgressEvent),
        type: eventName,
      });
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let splitIdx: number;
    while ((splitIdx = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, splitIdx).trim();
      buffer = buffer.slice(splitIdx + 2);
      if (block) dispatchBlock(block);
    }
  }
  const trailing = buffer.trim();
  if (trailing) dispatchBlock(trailing);

  if (!completedResult) {
    throw new Error("Extraction stream ended before returning the engraved sheet.");
  }
  return completedResult;
}

export async function draftSheetFromAudio(params: {
  file?: File | null;
  title?: string;
  composer?: string;
  genreProfile?: string;
  timeSignatureHint?: string;
  demoSource?: "ghibli_waltz" | "ghibli_reverie" | "lyric_etude";
}): Promise<AudioDraftResponse> {
  const form = new FormData();
  if (params.file) form.append("file", params.file);
  if (params.title) form.append("title", params.title);
  if (params.composer) form.append("composer", params.composer);
  if (params.genreProfile) form.append("genreProfile", params.genreProfile);
  if (params.timeSignatureHint) form.append("timeSignatureHint", params.timeSignatureHint);
  if (params.demoSource) form.append("demoSource", params.demoSource);
  return parseJsonOrThrow<AudioDraftResponse>(
    await fetch("/api/sheets/draft-from-audio", {
      method: "POST",
      body: form,
    })
  );
}

export async function searchOpenCatalog(
  query = "",
  genre = ""
): Promise<import("@musix/music-core").OpenCatalogItem[]> {
  const qs = new URLSearchParams();
  if (query.trim()) qs.set("q", query.trim());
  if (genre && genre !== "all") qs.set("genre", genre);
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  const data = await parseJsonOrThrow<{ items: import("@musix/music-core").OpenCatalogItem[] }>(
    await fetch(`/api/catalog/search${suffix}`)
  );
  return data.items;
}

export interface CatalogPreviewResponse {
  catalogId: string;
  title: string;
  composer: string;
  keySignature: string;
  timeSignature: string;
  tempoBpm: number;
  measureCount: number;
  durationSec: number;
  measureTimings: import("@musix/music-core").PreviewMeasureTiming[];
  musicXml: string;
  notes: Array<{ midi: number; onsetSec: number; offsetSec: number; velocity: number }>;
  pedals: Array<{ onsetSec: number; offsetSec: number; depth: number }>;
}

const catalogPreviewCache = new Map<string, CatalogPreviewResponse>();

export async function fetchCatalogPreview(catalogId: string): Promise<CatalogPreviewResponse> {
  const cached = catalogPreviewCache.get(catalogId);
  if (cached) return cached;
  const res = await parseJsonOrThrow<CatalogPreviewResponse>(
    await fetch(`/api/catalog/${encodeURIComponent(catalogId)}/preview`)
  );
  catalogPreviewCache.set(catalogId, res);
  return res;
}

export async function importCatalogEntry(catalogId: string): Promise<{
  work: WorkWithEditions;
  edition: WorkWithEditions["editions"][number];
  quality: import("@musix/music-core").SheetQualityReport;
  alreadyImported?: boolean;
}> {
  return parseJsonOrThrow(
    await fetch("/api/catalog/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ catalogId }),
    })
  );
}

export async function importScoreFromUrl(params: {
  url: string;
  title?: string;
  composer?: string;
  genreProfile?: string;
}): Promise<{
  work: WorkWithEditions;
  edition: WorkWithEditions["editions"][number];
  quality: import("@musix/music-core").SheetQualityReport;
}> {
  return parseJsonOrThrow(
    await fetch("/api/catalog/import-url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    })
  );
}

export async function askMusicAssistant(payload: {
  question: string;
  editionIds: string[];
  measureStart?: number | null;
  measureEnd?: number | null;
  sessionId?: string | null;
  includeQualityJudge?: boolean;
}): Promise<import("@musix/music-core").AssistantResponse> {
  return parseJsonOrThrow(
    await fetch("/api/ai/assistant", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question: payload.question,
        editionIds: payload.editionIds,
        measureStart: payload.measureStart ?? null,
        measureEnd: payload.measureEnd ?? null,
        sessionId: payload.sessionId ?? null,
        includeQualityJudge: Boolean(payload.includeQualityJudge),
      }),
    })
  );
}

export async function runMusicAgent(payload: {
  question: string;
  editionIds: string[];
  measureStart?: number | null;
  measureEnd?: number | null;
  sessionId?: string | null;
  includeQualityJudge?: boolean;
  history?: import("@musix/music-core").AssistantChatTurn[];
  useByok?: boolean;
}): Promise<import("@musix/music-core").AssistantResponse> {
  return parseJsonOrThrow(
    await apiFetch("/api/ai/agent", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question: payload.question,
        editionIds: payload.editionIds,
        measureStart: payload.measureStart ?? null,
        measureEnd: payload.measureEnd ?? null,
        sessionId: payload.sessionId ?? null,
        includeQualityJudge: Boolean(payload.includeQualityJudge),
        history: payload.history ?? [],
        useByok: payload.useByok ?? true,
      }),
    })
  );
}


