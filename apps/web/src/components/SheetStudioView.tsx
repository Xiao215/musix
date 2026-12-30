import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  Cloud,
  FileUp,
  Link2,
  Loader2,
  LogIn,
  LogOut,
  Plus,
  Search,
  Trash2,
  X,
} from "lucide-react";
import type { OpenCatalogItem, SheetTag, WorkWithEditions } from "@musix/music-core";
import {
  bindLocalSheetsToAccount,
  draftSheetFromAudio,
  draftSheetFromVideoStream,
  importCatalogEntry,
  importScoreFromUrl,
  logoutAuth,
  LowPianoConfidenceError,
  omrImportSheet,
  searchOpenCatalog,
  uploadSheetFile,
  type AuthStatus,
  type LiveExtractionNote,
  type PianoConfidenceInfo,
} from "../api/client";
import { tagChipStyle } from "../utils/tagColors";
import { CatalogPreviewModal } from "./CatalogPreviewModal";
import { LiveExtractionCard, type LiveExtractionState } from "./LiveExtractionCard";
import { SheetThumbnail } from "./SheetThumbnail";

type ImportTab = "catalog" | "video_audio" | "upload";

interface SheetStudioViewProps {
  mode: "library" | "import";
  works: WorkWithEditions[];
  allTags: SheetTag[];
  selectedTagIds: string[];
  activeEditionId: string;
  authStatus?: AuthStatus | null;
  externalTabSeed?: { nonce: number; tab: "library" | "import"; importTab?: ImportTab } | null;
  onOpenUpload: () => void;
  onNavigateMode: (mode: "library" | "import") => void;
  onToggleTagFilter: (tagId: string) => void;
  onClearTagFilter: () => void;
  onAuthChanged?: () => Promise<void>;
  onOpenSheet: (work: WorkWithEditions, editionId: string) => void;
  onDeleteWork: (workId: string, title: string) => void;
  onRefreshWorks: (selectWorkId?: string, selectEditionId?: string) => Promise<void>;
}

const VIDEO_URL_RE =
  /^https?:\/\/(?:www\.|m\.)?(?:youtube\.com|youtu\.be|music\.youtube\.com|bilibili\.com|b23\.tv)\b/i;

const AUDIO_EXT_RE = /\.(wav|mp3|m4a|ogg|webm)$/i;
const SCAN_EXT_RE = /\.(pdf|png|jpe?g|webp)$/i;
const SCORE_EXT_RE = /\.(musicxml|mxl|xml|mid|midi)$/i;

export function SheetStudioView({
  mode,
  works,
  allTags,
  selectedTagIds,
  authStatus,
  onNavigateMode,
  onToggleTagFilter,
  onClearTagFilter,
  onAuthChanged,
  onOpenSheet,
  onDeleteWork,
  onRefreshWorks,
}: SheetStudioViewProps) {
  const [vaultQuery, setVaultQuery] = useState("");
  const [showGoogleSetup, setShowGoogleSetup] = useState(false);
  const [authNotice, setAuthNotice] = useState<string | null>(null);
  const [bindingLocal, setBindingLocal] = useState(false);

  // Unified Import state
  const [omniLink, setOmniLink] = useState("");
  const [omniBusy, setOmniBusy] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const [liveExtraction, setLiveExtraction] = useState<LiveExtractionState | null>(null);
  const [liveNotesVersion, setLiveNotesVersion] = useState(0);
  const liveNotesRef = useRef<LiveExtractionNote[]>([]);
  const extractAbortRef = useRef<AbortController | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [catalogQuery, setCatalogQuery] = useState("");
  const [catalogItems, setCatalogItems] = useState<OpenCatalogItem[]>([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [importingCatalogId, setImportingCatalogId] = useState<string | null>(null);
  const [previewItem, setPreviewItem] = useState<OpenCatalogItem | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [lowConfidenceRejection, setLowConfidenceRejection] = useState<{
    url: string;
    confidence: PianoConfidenceInfo;
  } | null>(null);

  // Additive OR tag filter (selfmp3-style): any sheet carrying at least one selected tag matches,
  // ranked with most matching tags first.
  const filteredVaultWorks = useMemo(() => {
    const q = vaultQuery.trim().toLowerCase();
    const tagSet = new Set(selectedTagIds);

    const matched = works.filter((w) => {
      if (tagSet.size > 0) {
        const wTagIds = (w.tags ?? []).map((t) => t.id);
        if (!wTagIds.some((id) => tagSet.has(id))) return false;
      }
      if (!q) return true;
      return (
        w.title.toLowerCase().includes(q) ||
        w.composer.toLowerCase().includes(q) ||
        (w.tags ?? []).some((t) => t.name.toLowerCase().includes(q)) ||
        w.editions.some(
          (ed) =>
            ed.label.toLowerCase().includes(q) ||
            ed.keySignature.toLowerCase().includes(q)
        )
      );
    });

    if (tagSet.size > 1) {
      return [...matched].sort((a, b) => {
        const ca = (a.tags ?? []).filter((t) => tagSet.has(t.id)).length;
        const cb = (b.tags ?? []).filter((t) => tagSet.has(t.id)).length;
        return cb - ca;
      });
    }
    return matched;
  }, [works, vaultQuery, selectedTagIds]);

  const workByLibraryKey = useMemo(() => {
    const map = new Map<string, WorkWithEditions>();
    for (const w of works) {
      map.set(`${w.title.trim().toLowerCase()}::${w.composer.trim().toLowerCase()}`, w);
    }
    return map;
  }, [works]);

  useEffect(() => {
    if (mode !== "import") return;
    let cancelled = false;
    setCatalogLoading(true);
    searchOpenCatalog(catalogQuery, "")
      .then((items) => {
        if (!cancelled) setCatalogItems(items);
      })
      .catch(() => {
        if (!cancelled) setCatalogItems([]);
      })
      .finally(() => {
        if (!cancelled) setCatalogLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [mode, catalogQuery]);

  const handleImportCatalog = async (item: OpenCatalogItem) => {
    setImportingCatalogId(item.id);
    setImportError(null);
    try {
      const res = await importCatalogEntry(item.id);
      await onRefreshWorks(res.work.id, res.edition.id);
    } catch (err) {
      setImportError(err instanceof Error ? err.message : "Could not add sheet.");
    } finally {
      setImportingCatalogId(null);
    }
  };

  const handleCancelExtraction = () => {
    extractAbortRef.current?.abort();
    extractAbortRef.current = null;
    liveNotesRef.current = [];
    setLiveExtraction(null);
    setOmniBusy(null);
  };

  const handleSubmitOmniLink = async (overrideUrl?: string, allowLowConfidence = false) => {
    const clean = (overrideUrl ?? omniLink).trim();
    if (!clean || omniBusy) return;
    setImportError(null);
    setLowConfidenceRejection(null);
    const isVideo = VIDEO_URL_RE.test(clean);
    setOmniBusy(isVideo ? "Extracting from video..." : "Importing URL...");
    try {
      if (isVideo) {
        const controller = new AbortController();
        extractAbortRef.current = controller;
        liveNotesRef.current = [];
        setLiveNotesVersion(0);
        setLiveExtraction({
          stage: "downloading",
          label: "Fetching piano audio from video...",
          progress: 0.04,
          title: "",
          composer: "",
          platform: "",
          durationSec: 0,
          windowEndSec: 0,
          totalNotes: 0,
          estimatedKey: null,
          estimatedBpm: null,
          estimatedTimeSignature: null,
          measuresDrafted: null,
          confidence: null,
        });

        const res = await draftSheetFromVideoStream(
          { url: clean, allowLowConfidence },
          (ev) => {
            if (ev.type === "metadata") {
              setLiveExtraction((prev) => ({
                ...(prev ?? {
                  stage: "transcribing",
                  label: "Listening & transcribing piano notes...",
                  progress: 0.14,
                  title: "",
                  composer: "",
                  platform: "",
                  durationSec: 0,
                  windowEndSec: 0,
                  totalNotes: 0,
                  estimatedKey: null,
                  estimatedBpm: null,
                  estimatedTimeSignature: null,
                  measuresDrafted: null,
                  confidence: null,
                }),
                stage: ev.stage ?? "transcribing",
                label: ev.label ?? "Listening & transcribing piano notes...",
                progress: ev.progress ?? 0.14,
                title: ev.title ?? "",
                composer: ev.composer ?? "",
                platform: ev.platform ?? "",
                durationSec: ev.durationSec ?? 0,
              }));
            } else if (ev.type === "chunk") {
              const arrivedAtMs = performance.now();
              if (ev.notes && ev.notes.length > 0) {
                for (const [onsetSec, durSec, midi, velocity] of ev.notes) {
                  liveNotesRef.current.push({
                    onsetSec,
                    durSec,
                    midi,
                    velocity,
                    arrivedAtMs,
                  });
                }
                setLiveNotesVersion((v) => v + 1);
              }
              setLiveExtraction((prev) =>
                prev
                  ? {
                      ...prev,
                      stage: "transcribing",
                      label: ev.label ?? prev.label,
                      progress: ev.progress ?? prev.progress,
                      windowEndSec: ev.windowEndSec ?? prev.windowEndSec,
                      durationSec: ev.durationSec ?? prev.durationSec,
                      totalNotes: ev.totalNotesSoFar ?? liveNotesRef.current.length,
                    }
                  : prev
              );
            } else if (ev.type === "stats") {
              setLiveExtraction((prev) =>
                prev
                  ? {
                      ...prev,
                      stage: ev.stage ?? "engraving",
                      label: ev.label ?? "Engraving grand-staff sheet...",
                      progress: ev.progress ?? 0.92,
                      estimatedKey: ev.estimatedKey ?? prev.estimatedKey,
                      estimatedBpm: ev.estimatedBpm ?? prev.estimatedBpm,
                      estimatedTimeSignature:
                        ev.estimatedTimeSignature ?? prev.estimatedTimeSignature,
                      measuresDrafted: ev.measuresDrafted ?? prev.measuresDrafted,
                      totalNotes: ev.notesTotal ?? prev.totalNotes,
                    }
                  : prev
              );
            } else if (ev.type === "confidence" && ev.confidence) {
              setLiveExtraction((prev) =>
                prev ? { ...prev, confidence: ev.confidence } : prev
              );
            } else if (ev.type === "stage") {
              setLiveExtraction((prev) =>
                prev
                  ? {
                      ...prev,
                      stage: ev.stage ?? prev.stage,
                      label: ev.label ?? prev.label,
                      progress: ev.progress ?? prev.progress,
                    }
                  : prev
              );
            } else if (ev.type === "complete") {
              setLiveExtraction((prev) =>
                prev
                  ? {
                      ...prev,
                      stage: "done",
                      label: "Engraved! Opening sheet...",
                      progress: 1,
                    }
                  : prev
              );
            }
          },
          controller.signal
        );

        setOmniLink("");
        const edId = res.work.editions[res.work.editions.length - 1]?.id ?? res.work.editions[0]?.id ?? "";
        await onRefreshWorks(res.work.id, edId);
        setLiveExtraction(null);
        liveNotesRef.current = [];
        if (edId) onOpenSheet(res.work, edId);
      } else {
        const res = await importScoreFromUrl({ url: clean });
        setOmniLink("");
        const edId = res.work.editions[res.work.editions.length - 1]?.id ?? res.work.editions[0]?.id ?? "";
        await onRefreshWorks(res.work.id, edId);
        if (edId) onOpenSheet(res.work, edId);
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        // User cancelled cleanly
      } else if (err instanceof LowPianoConfidenceError) {
        setLowConfidenceRejection({ url: clean, confidence: err.confidence });
      } else {
        setImportError(err instanceof Error ? err.message : "Import failed.");
      }
      setLiveExtraction(null);
    } finally {
      extractAbortRef.current = null;
      setOmniBusy(null);
    }
  };

  const handleUnifiedFile = async (file: File) => {
    if (omniBusy) return;
    setImportError(null);
    const name = file.name;
    try {
      if (SCORE_EXT_RE.test(name)) {
        setOmniBusy(`Importing ${name}...`);
        const res = await uploadSheetFile({
          file,
          title: "",
          composer: "",
          editionLabel: "Uploaded Edition",
          genreProfile: "classical",
        });
        const edId = res.work.editions[res.work.editions.length - 1]?.id ?? res.work.editions[0]?.id ?? "";
        await onRefreshWorks(res.work.id, edId);
        if (edId) onOpenSheet(res.work, edId);
      } else if (AUDIO_EXT_RE.test(name)) {
        setOmniBusy(`Transcribing ${name}...`);
        const res = await draftSheetFromAudio({ file, genreProfile: "classical" });
        const edId = res.work.editions[res.work.editions.length - 1]?.id ?? res.work.editions[0]?.id ?? "";
        await onRefreshWorks(res.work.id, edId);
        if (edId) onOpenSheet(res.work, edId);
      } else if (SCAN_EXT_RE.test(name)) {
        setOmniBusy(`Scanning ${name}...`);
        const res = await omrImportSheet({
          file,
          title: "",
          composer: "",
          editionLabel: "Scanned Sheet",
          genreProfile: "classical",
        });
        const edId = res.work.editions[res.work.editions.length - 1]?.id ?? res.work.editions[0]?.id ?? "";
        await onRefreshWorks(res.work.id, edId);
        if (edId) onOpenSheet(res.work, edId);
      } else {
        setImportError("Unsupported file type. Use MusicXML, MIDI, PDF, image, or audio.");
      }
    } catch (err) {
      setImportError(err instanceof Error ? err.message : "File import failed.");
    } finally {
      setOmniBusy(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleGoogleSignIn = () => {
    if (authStatus?.googleOAuthConfigured) {
      window.location.href = "/api/auth/google/login";
      return;
    }
    setShowGoogleSetup((v) => !v);
  };

  const handleLogout = async () => {
    try {
      await logoutAuth();
      setAuthNotice("Signed out.");
      await onAuthChanged?.();
    } catch {
      // ignore
    }
  };

  const handleBindLocal = async () => {
    setBindingLocal(true);
    try {
      const res = await bindLocalSheetsToAccount();
      setAuthNotice(
        res.boundWorks > 0
          ? `Bound ${res.boundWorks} local sheet(s) to your Google account.`
          : "All sheets are already bound to your Google account."
      );
      await onRefreshWorks();
    } catch (err) {
      setAuthNotice(err instanceof Error ? err.message : "Could not bind local sheets.");
    } finally {
      setBindingLocal(false);
    }
  };

  const user = authStatus?.user ?? null;

  // ------------------------------------------------------------------
  // MODE B: MINIMAL UNIFIED IMPORT VIEW
  // ------------------------------------------------------------------
  if (mode === "import") {
    return (
      <main key="import-mode" className="page-container page-transition">
        {/* Row 1: Single unified link + file drop/upload bar */}
        <div
          className={`import-omni-bar ${dragOver ? "drag-over" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragOver(false);
            const dropped = e.dataTransfer.files?.[0];
            if (dropped) void handleUnifiedFile(dropped);
          }}
        >
          <div className="import-omni-input-wrap">
            <Link2 size={14} className="import-omni-icon" aria-hidden="true" />
            <input
              type="url"
              aria-label="Import from YouTube, Bilibili, or MusicXML URL"
              className="import-omni-input"
              placeholder="Paste YouTube, Bilibili, or score link..."
              value={omniLink}
              disabled={Boolean(omniBusy)}
              onChange={(e) => setOmniLink(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  void handleSubmitOmniLink();
                }
              }}
            />
            {omniLink.trim() && !omniBusy && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => void handleSubmitOmniLink()}
              >
                Import
              </button>
            )}
          </div>

          <span className="import-omni-divider" aria-hidden="true" />

          <input
            ref={fileInputRef}
            type="file"
            hidden
            accept=".musicxml,.mxl,.xml,.mid,.midi,.wav,.mp3,.m4a,.ogg,.webm,.pdf,.png,.jpg,.jpeg,.webp"
            onChange={(e) => {
              const picked = e.target.files?.[0];
              if (picked) void handleUnifiedFile(picked);
            }}
          />
          <button
            type="button"
            className="btn btn-sm import-upload-btn"
            disabled={Boolean(omniBusy)}
            onClick={() => fileInputRef.current?.click()}
            title="MusicXML, MIDI, audio, PDF, or photo"
          >
            {omniBusy ? <Loader2 size={13.5} className="spin" /> : <FileUp size={13.5} />}
            <span>{omniBusy ?? "Upload file"}</span>
          </button>
        </div>

        {liveExtraction && (
          <LiveExtractionCard
            state={liveExtraction}
            notesRef={liveNotesRef}
            notesVersion={liveNotesVersion}
            onCancel={handleCancelExtraction}
          />
        )}

        {lowConfidenceRejection && (
          <section className="confidence-reject-card" role="alert">
            <div className="confidence-reject-header">
              <div className="confidence-reject-title-row">
                <AlertTriangle size={15} className="confidence-reject-icon" aria-hidden="true" />
                <strong>Not a solo piano recording</strong>
                <span className="confidence-score-pill">
                  {Math.round(lowConfidenceRejection.confidence.score)}% solo-piano confidence
                </span>
              </div>
              <button
                type="button"
                className="btn btn-ghost btn-icon"
                aria-label="Dismiss confidence notice"
                onClick={() => setLowConfidenceRejection(null)}
              >
                <X size={14} />
              </button>
            </div>
            <p className="confidence-reject-summary">
              {lowConfidenceRejection.confidence.summary}
            </p>
            {lowConfidenceRejection.confidence.reasons.length > 0 && (
              <ul className="confidence-reject-reasons">
                {lowConfidenceRejection.confidence.reasons.slice(0, 3).map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            )}
            <div className="confidence-reject-actions">
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void handleSubmitOmniLink(lowConfidenceRejection.url, true)}
              >
                Extract anyway
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setLowConfidenceRejection(null)}
              >
                Dismiss
              </button>
            </div>
          </section>
        )}

        {importError && (
          <div className="alert-banner error">
            <span>{importError}</span>
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              aria-label="Dismiss error"
              onClick={() => setImportError(null)}
            >
              <X size={13} />
            </button>
          </div>
        )}

        {/* Row 2: Clean search + previewable library grid */}
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
          <div style={{ position: "relative", flex: "1 1 240px", maxWidth: 360 }}>
            <Search
              size={14}
              aria-hidden="true"
              style={{
                position: "absolute",
                left: 11,
                top: "50%",
                transform: "translateY(-50%)",
                color: "var(--ink-muted)",
              }}
            />
            <input
              type="search"
              aria-label="Search library"
              className="input"
              style={{ paddingLeft: 32 }}
              placeholder="Search..."
              value={catalogQuery}
              onChange={(e) => setCatalogQuery(e.target.value)}
            />
          </div>
          {!catalogLoading && (
            <span className="mono" style={{ fontSize: 12, color: "var(--ink-muted)" }}>
              {catalogItems.length}
            </span>
          )}
        </div>

        {catalogLoading ? (
          <div className="empty-state">
            <Loader2 size={18} className="spin" />
          </div>
        ) : catalogItems.length === 0 ? (
          <div className="empty-state surface-panel">
            <p style={{ margin: 0 }}>No matches for &ldquo;{catalogQuery}&rdquo;.</p>
          </div>
        ) : (
          <div className="catalog-grid">
            {catalogItems.map((item) => {
              const key = `${item.title.trim().toLowerCase()}::${item.composer.trim().toLowerCase()}`;
              const existing = workByLibraryKey.get(key) ?? null;
              const isAdding = importingCatalogId === item.id;
              return (
                <article
                  key={item.id}
                  className="catalog-card"
                  role="button"
                  tabIndex={0}
                  aria-label={`Preview ${item.title} by ${item.composer}`}
                  onClick={() => setPreviewItem(item)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setPreviewItem(item);
                    }
                  }}
                >
                  <div className="catalog-card-top">
                    <div className="catalog-card-title">{item.title}</div>
                    {existing ? (
                      <button
                        type="button"
                        className="catalog-card-action added"
                        aria-label={`Open ${item.title}`}
                        title="Added — click to open"
                        onClick={(e) => {
                          e.stopPropagation();
                          const edId = existing.editions[0]?.id;
                          if (edId) onOpenSheet(existing, edId);
                        }}
                      >
                        <Check size={14} strokeWidth={2.5} />
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="catalog-card-action"
                        aria-label={`Add ${item.title}`}
                        title="Add"
                        disabled={isAdding}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleImportCatalog(item);
                        }}
                      >
                        {isAdding ? <Loader2 size={13} className="spin" /> : <Plus size={14} />}
                      </button>
                    )}
                  </div>
                  <div className="catalog-card-composer">{item.composer}</div>
                  <div className="catalog-card-meta mono">
                    {item.keySignature} · {item.timeSignature}
                  </div>
                </article>
              );
            })}
          </div>
        )}

        {previewItem && (
          <CatalogPreviewModal
            item={previewItem}
            existingWork={
              workByLibraryKey.get(
                `${previewItem.title.trim().toLowerCase()}::${previewItem.composer.trim().toLowerCase()}`
              ) ?? null
            }
            importing={importingCatalogId === previewItem.id}
            onImport={handleImportCatalog}
            onOpenExisting={(work) => {
              const edId = work.editions[0]?.id;
              if (edId) onOpenSheet(work, edId);
            }}
            onClose={() => setPreviewItem(null)}
          />
        )}
      </main>
    );
  }

  // ------------------------------------------------------------------
  // MODE A: MY SHEETS LIBRARY HOME
  // ------------------------------------------------------------------
  return (
    <main className="page-container">
      {/* Unified Google Account & Google Drive Sync Bar */}
      <div className="vault-status-bar">
        <div style={{ display: "flex", alignItems: "center", gap: 12, minWidth: 0, flex: "1 1 280px" }}>
          {user?.avatarUrl ? (
            <img
              src={user.avatarUrl}
              alt={user.name}
              className="user-avatar-img"
              referrerPolicy="no-referrer"
            />
          ) : (
            <span className={`vault-icon-badge ${user ? "connected" : ""}`} aria-hidden="true">
              <Cloud size={15} />
            </span>
          )}
          <div style={{ minWidth: 0 }}>
            <div
              style={{
                fontSize: 13,
                fontWeight: 600,
                display: "flex",
                alignItems: "center",
                gap: 7,
                flexWrap: "wrap",
              }}
            >
              <span>{user ? `${user.name} (${user.email})` : "Google Drive Sheet Sync"}</span>
              <span className={`badge ${user ? "badge-good" : ""}`}>
                {user ? "Google Drive Connected" : "Local Offline"}
              </span>
            </div>
            <div style={{ fontSize: 12, color: "var(--ink-muted)", marginTop: 2 }}>
              {user
                ? "Your Google account is connected — sheets and library metadata stay bound to your account."
                : "Sign in with Google to bind your library and sync sheets to your Google Drive (15 GB free)."}
            </div>
          </div>
        </div>

        <div style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          {user ? (
            <>
              <button
                type="button"
                className="btn btn-sm"
                disabled={bindingLocal}
                onClick={() => void handleBindLocal()}
                title="Bind any local unowned sheets to your Google account"
              >
                {bindingLocal ? <Loader2 size={12.5} className="spin" /> : <Check size={12.5} />}
                Sync Local Sheets
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => void handleLogout()}>
                <LogOut size={13} />
                Sign out
              </button>
            </>
          ) : (
            <button type="button" className="btn btn-primary btn-sm" onClick={handleGoogleSignIn}>
              <LogIn size={13} />
              Sign in with Google
            </button>
          )}
        </div>
      </div>

      {authNotice && (
        <div className="alert-banner info">
          <span>{authNotice}</span>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            aria-label="Dismiss notice"
            onClick={() => setAuthNotice(null)}
          >
            <X size={13} />
          </button>
        </div>
      )}

      {showGoogleSetup && !user && (
        <div className="surface-panel google-setup-card">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 10 }}>
            <div>
              <div style={{ fontWeight: 600, fontSize: 13.5 }}>
                Connect Google Sign-In &amp; Google Drive Sync
              </div>
              <p style={{ margin: "4px 0 8px", fontSize: 12.5, color: "var(--ink-secondary)" }}>
                Add your Google Cloud OAuth credentials to <code>.env</code> (with Google Drive API
                enabled) and restart the backend to sign in and sync your sheets to Google Drive:
              </p>
              <pre className="google-setup-code mono">
{`MUSIX_GOOGLE_CLIENT_ID=<your-client-id>.apps.googleusercontent.com
MUSIX_GOOGLE_CLIENT_SECRET=<your-client-secret>
MUSIX_GOOGLE_REDIRECT_URI=${authStatus?.redirectUri || "http://127.0.0.1:8000/api/auth/google/callback"}`}
              </pre>
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              aria-label="Close Google setup instructions"
              onClick={() => setShowGoogleSetup(false)}
            >
              <X size={14} />
            </button>
          </div>
        </div>
      )}

      {works.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", justifyContent: "space-between" }}>
            <div style={{ position: "relative", flex: "1 1 240px", maxWidth: 360 }}>
              <Search
                size={14}
                style={{
                  position: "absolute",
                  left: 10,
                  top: "50%",
                  transform: "translateY(-50%)",
                  color: "var(--ink-muted)",
                }}
              />
              <input
                type="search"
                className="input"
                style={{ paddingLeft: 32 }}
                placeholder="Search..."
                value={vaultQuery}
                onChange={(e) => setVaultQuery(e.target.value)}
                aria-label="Search sheets"
              />
            </div>
            <span className="mono" style={{ fontSize: 12, color: "var(--ink-muted)" }}>
              {filteredVaultWorks.length} of {works.length}
            </span>
          </div>

          {allTags.length > 0 && (
            <div className="tag-filter-strip" role="group" aria-label="Filter sheets by tag">
              <button
                type="button"
                className={`tag-chip tag-chip-all ${selectedTagIds.length === 0 ? "active" : ""}`}
                aria-pressed={selectedTagIds.length === 0}
                onClick={onClearTagFilter}
              >
                All
              </button>

              {allTags.map((tag) => {
                const picked = selectedTagIds.includes(tag.id);
                return (
                  <button
                    key={tag.id}
                    type="button"
                    className="tag-chip"
                    style={tagChipStyle(tag.hue, picked)}
                    aria-pressed={picked}
                    onClick={() => onToggleTagFilter(tag.id)}
                  >
                    {picked && <Check size={11} strokeWidth={2.5} />}
                    {tag.name}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}

      {works.length === 0 ? (
        <div className="empty-state surface-panel">
          <p>No sheets yet.</p>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => onNavigateMode("import")}
          >
            <Plus size={14} />
            Import
          </button>
        </div>
      ) : filteredVaultWorks.length === 0 ? (
        <div className="empty-state surface-panel">
          <p>
            No sheets match
            {vaultQuery ? ` “${vaultQuery}”` : ""}
            {selectedTagIds.length > 0 ? " the selected tags" : ""}.
          </p>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setVaultQuery("");
              onClearTagFilter();
            }}
          >
            Clear Filters
          </button>
        </div>
      ) : (
        <div className="sheet-vault-grid">
          {filteredVaultWorks.map((w) => {
            const primaryEd = w.editions[0];
            if (!primaryEd) return null;
            const cardTags = (w.tags ?? []).filter((t) => !selectedTagIds.includes(t.id));
            const shownTags = cardTags.slice(0, 3);
            const overflowTags = cardTags.length - shownTags.length;
            return (
              <article
                key={w.id}
                className="sheet-card"
                role="button"
                tabIndex={0}
                aria-label={`Open ${w.title} by ${w.composer}`}
                onClick={() => onOpenSheet(w, primaryEd.id)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onOpenSheet(w, primaryEd.id);
                  }
                }}
              >
                <button
                  type="button"
                  className="sheet-card-delete"
                  aria-label={`Delete ${w.title}`}
                  title="Delete sheet"
                  onClick={(e) => {
                    e.stopPropagation();
                    onDeleteWork(w.id, w.title);
                  }}
                >
                  <Trash2 size={13.5} />
                </button>

                <SheetThumbnail
                  editionId={primaryEd.id}
                  title={w.title}
                  composer={w.composer}
                />

                <div className="sheet-card-footer">
                  <div className="sheet-card-title">{w.title}</div>
                  <div className="sheet-card-composer">{w.composer}</div>
                  <div className="sheet-card-meta mono">
                    <span>{primaryEd.keySignature}</span>
                    <span>·</span>
                    <span>{primaryEd.timeSignature}</span>
                    <span>·</span>
                    <span>{primaryEd.measureCount} bars</span>
                    {w.editions.length > 1 && (
                      <>
                        <span>·</span>
                        <span>{w.editions.length} editions</span>
                      </>
                    )}
                  </div>
                  {shownTags.length > 0 && (
                    <div className="sheet-card-tags">
                      {shownTags.map((t) => (
                        <button
                          key={t.id}
                          type="button"
                          className="tag-chip tag-chip-xs"
                          style={tagChipStyle(t.hue, false)}
                          onClick={(e) => {
                            e.stopPropagation();
                            onToggleTagFilter(t.id);
                          }}
                          title={`Filter by ${t.name}`}
                        >
                          {t.name}
                        </button>
                      ))}
                      {overflowTags > 0 && (
                        <span className="tag-overflow-count mono">+{overflowTags}</span>
                      )}
                    </div>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </main>
  );
}
