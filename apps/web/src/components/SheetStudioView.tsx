import { useEffect, useMemo, useState } from "react";
import {
  AudioLines,
  Award,
  BookOpen,
  Check,
  Compass,
  Download,
  FileAudio,
  Loader2,
  Plus,
  Search,
  Sparkles,
  Trash2,
  Volume2,
  Wand2,
  X,
} from "lucide-react";
import {
  GENRE_PROFILES,
  genreProfileLabel,
  hashOverlayState,
  scoreTone,
  type EditionSummary,
  type GenreProfile,
  type OpenCatalogItem,
  type PreviewHandsMode,
  type ScoreOverlayLayer,
  type SheetQualityReport,
  type WorkWithEditions,
} from "@musix/music-core";
import {
  applySheetRefinements,
  autoAnnotateSheetEdition,
  draftSheetFromAudio,
  getEditionMusicXmlDownloadUrl,
  getEditionReferenceAudioUrl,
  importCatalogEntry,
  judgeSheetEdition,
  refineSheetFromAudio,
  searchOpenCatalog,
  type AudioDraftResponse,
  type AutoAnnotateResponse,
  type RefineSheetResponse,
} from "../api/client";

type SheetStudioTab = "library" | "refine" | "draft" | "catalog";

interface SheetStudioViewProps {
  works: WorkWithEditions[];
  activeEditionId: string;
  externalTabSeed?: { nonce: number; tab: SheetStudioTab; editionId?: string } | null;
  onOpenUpload: () => void;
  onPracticeEdition: (work: WorkWithEditions, editionId: string) => void;
  onDeleteWork: (workId: string, title: string) => void;
  onRefreshWorks: (selectWorkId?: string, selectEditionId?: string) => Promise<void>;
  onOverlayItemStatus: (
    overlayId: string,
    itemId: string,
    status: "accepted" | "rejected"
  ) => Promise<void>;
}

function QualityReportCard({
  quality,
  title = "Sheet Quality & Audio-Fidelity Judge",
}: {
  quality: SheetQualityReport;
  title?: string;
}) {
  const tone = scoreTone(quality.overallScore);
  const axes: Array<{ label: string; value: number | null }> = [
    { label: "Engraving Cleanliness", value: quality.axes.engravingCleanliness },
    { label: "Expressive Detail", value: quality.axes.expressiveDetail },
    { label: "Playability", value: quality.axes.playability },
    { label: "Audio Fidelity", value: quality.axes.audioFidelity },
  ];

  return (
    <div className="surface-panel quality-report-card">
      <div className="quality-report-head">
        <div>
          <p className="section-label" style={{ marginBottom: 4 }}>
            <Award size={12} style={{ display: "inline", verticalAlign: "-2px", marginRight: 5 }} />
            {title}
          </p>
          <div style={{ fontFamily: "var(--font-serif)", fontSize: 22, lineHeight: 1.2 }}>
            {quality.tier}
          </div>
          <p style={{ margin: "6px 0 0", fontSize: 13, color: "var(--ink-secondary)" }}>
            {quality.verdict}
          </p>
        </div>
        <div className={`quality-score-badge tone-${tone}`}>
          <span className="mono" style={{ fontSize: 28, fontWeight: 700, lineHeight: 1 }}>
            {Math.round(quality.overallScore)}
          </span>
          <span style={{ fontSize: 11, opacity: 0.85 }}>/ 100</span>
        </div>
      </div>

      <div className="quality-axes-grid">
        {axes.map((ax) => (
          <div key={ax.label} className="quality-axis-item">
            <div className="quality-axis-row">
              <span>{ax.label}</span>
              <span className="mono" style={{ fontWeight: 600 }}>
                {ax.value !== null ? `${Math.round(ax.value)}` : "No Audio"}
              </span>
            </div>
            <div className="meter-track">
              <div
                className={`meter-fill ${ax.value !== null ? `tone-${scoreTone(ax.value)}` : ""}`}
                style={{
                  width: `${ax.value !== null ? Math.min(100, Math.max(4, ax.value)) : 0}%`,
                }}
              />
            </div>
          </div>
        ))}
      </div>

      {quality.fidelityDetails && (
        <div className="fidelity-stat-strip">
          <div className="fidelity-stat">
            <span>Pitch Match</span>
            <strong className="mono">{quality.fidelityDetails.pitchMatchPct}%</strong>
          </div>
          <div className="fidelity-stat">
            <span>Completeness</span>
            <strong className="mono">{quality.fidelityDetails.completenessPct}%</strong>
          </div>
          <div className="fidelity-stat">
            <span>Dynamics Match</span>
            <strong className="mono">{quality.fidelityDetails.dynamicMatchPct}%</strong>
          </div>
          <div className="fidelity-stat">
            <span>Pedal Match</span>
            <strong className="mono">{quality.fidelityDetails.pedalMatchPct}%</strong>
          </div>
        </div>
      )}

      <div className="quality-notes-grid">
        <div>
          <p className="section-label">Strengths</p>
          <ul className="editorial-list">
            {quality.strengths.map((s, idx) => (
              <li key={idx}>{s}</li>
            ))}
          </ul>
        </div>
        <div>
          <p className="section-label">Recommended Improvements</p>
          {quality.recommendations.length > 0 ? (
            <ul className="editorial-list">
              {quality.recommendations.map((r, idx) => (
                <li key={idx}>{r}</li>
              ))}
            </ul>
          ) : (
            <p style={{ margin: "6px 0 0", fontSize: 12.5, color: "var(--tone-good)" }}>
              No major engraving or annotation defects detected.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

export function SheetStudioView({
  works,
  activeEditionId,
  externalTabSeed,
  onOpenUpload,
  onPracticeEdition,
  onDeleteWork,
  onRefreshWorks,
  onOverlayItemStatus,
}: SheetStudioViewProps) {
  const [tab, setTab] = useState<SheetStudioTab>("library");

  // Refine & Judge state
  const allEditions = useMemo(
    () =>
      works.flatMap((w) =>
        w.editions.map((ed) => ({
          work: w,
          edition: ed,
        }))
      ),
    [works]
  );

  const [targetEditionId, setTargetEditionId] = useState<string>(activeEditionId);

  useEffect(() => {
    if (!externalTabSeed) return;
    setTab(externalTabSeed.tab);
    if (externalTabSeed.editionId) {
      setTargetEditionId(externalTabSeed.editionId);
    }
  }, [externalTabSeed]);
  const effectiveTargetId = useMemo(() => {
    if (allEditions.some((item) => item.edition.id === targetEditionId)) return targetEditionId;
    if (allEditions.some((item) => item.edition.id === activeEditionId)) return activeEditionId;
    return allEditions[0]?.edition.id ?? "";
  }, [allEditions, targetEditionId, activeEditionId]);

  const selectedPair = useMemo(
    () => allEditions.find((item) => item.edition.id === effectiveTargetId) ?? null,
    [allEditions, effectiveTargetId]
  );

  const [refFile, setRefFile] = useState<File | null>(null);
  const [refineBusy, setRefineBusy] = useState(false);
  const [refineError, setRefineError] = useState<string | null>(null);
  const [qualityReport, setQualityReport] = useState<SheetQualityReport | null>(null);
  const [refineSummary, setRefineSummary] = useState<RefineSheetResponse["summary"] | null>(null);
  const [autoAnnotateInfo, setAutoAnnotateInfo] = useState<AutoAnnotateResponse | null>(null);
  const [auditionHands, setAuditionHands] = useState<PreviewHandsMode>("both");
  const [auditionWithOverlays, setAuditionWithOverlays] = useState(true);
  const [auditionRev, setAuditionRev] = useState(0);
  const selectedOverlayHash = useMemo(
    () => hashOverlayState(selectedPair?.edition.overlays ?? []),
    [selectedPair]
  );
  const [expandedOverlays, setExpandedOverlays] = useState<Record<string, boolean>>({});
  const [newEditionLabel, setNewEditionLabel] = useState("Audio-Refined Clean Edition");
  const [includeDynamics, setIncludeDynamics] = useState(true);
  const [includePedals, setIncludePedals] = useState(true);
  const [includeTempos, setIncludeTempos] = useState(true);
  const [applyBusy, setApplyBusy] = useState(false);
  const [applySuccess, setApplySuccess] = useState<{
    editionId: string;
    work: WorkWithEditions;
    appliedChanges: number;
    quality: SheetQualityReport;
  } | null>(null);

  // Audio-to-Score Drafting state
  const [draftFile, setDraftFile] = useState<File | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [draftComposer, setDraftComposer] = useState("");
  const [draftGenre, setDraftGenre] = useState<GenreProfile>("pop_acg");
  const [draftMeter, setDraftMeter] = useState<string>("");
  const [draftBusy, setDraftBusy] = useState(false);
  const [draftError, setDraftError] = useState<string | null>(null);
  const [draftResult, setDraftResult] = useState<AudioDraftResponse | null>(null);

  // Open Catalog state
  const [catalogQuery, setCatalogQuery] = useState("");
  const [catalogGenre, setCatalogGenre] = useState("all");
  const [catalogItems, setCatalogItems] = useState<OpenCatalogItem[]>([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [importingCatalogId, setImportingCatalogId] = useState<string | null>(null);
  const [catalogNotice, setCatalogNotice] = useState<{
    kind: "info" | "error";
    text: string;
    editionId?: string;
    quality?: SheetQualityReport;
  } | null>(null);

  const libraryKeys = useMemo(
    () =>
      new Set(
        works.map((w) => `${w.title.trim().toLowerCase()}::${w.composer.trim().toLowerCase()}`)
      ),
    [works]
  );

  const resetRefineWorkspace = (nextEditionId: string, nextQuality: SheetQualityReport | null = null) => {
    setTargetEditionId(nextEditionId);
    setQualityReport(nextQuality);
    setRefineSummary(null);
    setAutoAnnotateInfo(null);
    setApplySuccess(null);
    setRefineError(null);
    setExpandedOverlays({});
  };

  useEffect(() => {
    if (tab !== "catalog") return;
    let cancelled = false;
    setCatalogLoading(true);
    searchOpenCatalog(catalogQuery, catalogGenre)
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
  }, [tab, catalogQuery, catalogGenre]);

  const handleJudgeOnly = async () => {
    if (!effectiveTargetId) return;
    setRefineBusy(true);
    setRefineError(null);
    setApplySuccess(null);
    try {
      const res = await judgeSheetEdition(effectiveTargetId, refFile);
      setQualityReport(res.quality);
    } catch (err) {
      setRefineError(err instanceof Error ? err.message : "Unable to judge sheet quality.");
    } finally {
      setRefineBusy(false);
    }
  };

  const handleAutoAnnotate = async () => {
    if (!effectiveTargetId) return;
    setRefineBusy(true);
    setRefineError(null);
    setApplySuccess(null);
    try {
      const res = await autoAnnotateSheetEdition(
        effectiveTargetId,
        selectedPair?.work.genreProfile
      );
      setAutoAnnotateInfo(res);
      setQualityReport(res.beforeQuality);
      setAuditionWithOverlays(true);
      setAuditionRev((v) => v + 1);
      await onRefreshWorks();
    } catch (err) {
      setRefineError(err instanceof Error ? err.message : "Auto-annotation failed.");
    } finally {
      setRefineBusy(false);
    }
  };

  const handleRefine = async (useDemoReference: boolean) => {
    if (!effectiveTargetId) return;
    if (!useDemoReference && !refFile) {
      setRefineError("Choose a reference piano WAV/MP3/MIDI file first, or run Studio Reference.");
      return;
    }
    setRefineBusy(true);
    setRefineError(null);
    setApplySuccess(null);
    setAutoAnnotateInfo(null);
    try {
      const res = await refineSheetFromAudio({
        editionId: effectiveTargetId,
        file: useDemoReference ? null : refFile,
        demoReference: useDemoReference,
      });
      setQualityReport(res.quality);
      setRefineSummary(res.summary);
      setAuditionWithOverlays(true);
      setAuditionRev((v) => v + 1);
      await onRefreshWorks();
    } catch (err) {
      setRefineError(err instanceof Error ? err.message : "Audio refinement failed.");
    } finally {
      setRefineBusy(false);
    }
  };

  const handleApplyRefinements = async (acceptAllProposed: boolean) => {
    if (!effectiveTargetId) return;
    setApplyBusy(true);
    setRefineError(null);
    try {
      const res = await applySheetRefinements(effectiveTargetId, {
        editionLabel: newEditionLabel.trim() || "Audio-Refined Clean Edition",
        acceptAllProposed,
        includeDynamics,
        includePedals,
        includeTempos,
      });
      setApplySuccess({
        editionId: res.edition.id,
        work: res.work,
        appliedChanges: res.appliedChanges,
        quality: res.quality,
      });
      setQualityReport(res.quality);
      await onRefreshWorks(res.work.id, res.edition.id);
      setTargetEditionId(res.edition.id);
    } catch (err) {
      setRefineError(err instanceof Error ? err.message : "Unable to save refined edition.");
    } finally {
      setApplyBusy(false);
    }
  };

  const handleDraft = async (demoSource?: "ghibli_waltz" | "ghibli_reverie" | "lyric_etude") => {
    if (!demoSource && !draftFile) {
      setDraftError("Select a solo piano WAV/audio/MIDI file or try a Demo Audio Draft below.");
      return;
    }
    setDraftBusy(true);
    setDraftError(null);
    try {
      const res = await draftSheetFromAudio({
        file: demoSource ? null : draftFile,
        title: demoSource ? "" : draftTitle,
        composer: demoSource ? "" : draftComposer,
        genreProfile: draftGenre,
        timeSignatureHint: demoSource ? "" : draftMeter,
        demoSource,
      });
      setDraftResult(res);
      await onRefreshWorks();
    } catch (err) {
      setDraftError(err instanceof Error ? err.message : "Audio-to-score drafting failed.");
    } finally {
      setDraftBusy(false);
    }
  };

  const handleImportCatalog = async (item: OpenCatalogItem) => {
    setImportingCatalogId(item.id);
    setCatalogNotice(null);
    try {
      const res = await importCatalogEntry(item.id);
      await onRefreshWorks();
      resetRefineWorkspace(res.edition.id, res.quality);
      setCatalogNotice({
        kind: "info",
        text: res.alreadyImported
          ? `"${item.title}" is already in your library (Sheet Judge ${Math.round(res.quality.overallScore)}/100 — ${res.quality.tier}).`
          : `Imported "${item.title}" (Sheet Judge ${Math.round(res.quality.overallScore)}/100 — ${res.quality.tier}).`,
        editionId: res.edition.id,
        quality: res.quality,
      });
    } catch (err) {
      setCatalogNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Catalog import failed.",
      });
    } finally {
      setImportingCatalogId(null);
    }
  };

  const refinementOverlays: ScoreOverlayLayer[] = useMemo(() => {
    const ed: EditionSummary | undefined = selectedPair?.edition;
    if (!ed) return [];
    return ed.overlays.filter((ov) =>
      ["score_diff", "reference_dynamics", "ai_pedal", "reference_tempo", "fingering"].includes(
        ov.layerType
      )
    );
  }, [selectedPair]);

  // Exact count of accepted items matching the currently selected include* checkboxes (prevents HTTP 400 mismatch)
  const applicableAcceptedCount = useMemo(
    () =>
      refinementOverlays.reduce((acc, ov) => {
        if (ov.layerType === "fingering") return acc;
        if (ov.layerType === "reference_dynamics" && !includeDynamics) return acc;
        if (ov.layerType === "ai_pedal" && !includePedals) return acc;
        if (ov.layerType === "reference_tempo" && !includeTempos) return acc;
        return acc + ov.items.filter((it) => it.status === "accepted").length;
      }, 0),
    [refinementOverlays, includeDynamics, includePedals, includeTempos]
  );

  const applicableProposedCount = useMemo(
    () =>
      refinementOverlays.reduce((acc, ov) => {
        if (ov.layerType === "fingering") return acc;
        if (ov.layerType === "reference_dynamics" && !includeDynamics) return acc;
        if (ov.layerType === "ai_pedal" && !includePedals) return acc;
        if (ov.layerType === "reference_tempo" && !includeTempos) return acc;
        return (
          acc + ov.items.filter((it) => (it.status ?? "proposed") !== "rejected").length
        );
      }, 0),
    [refinementOverlays, includeDynamics, includePedals, includeTempos]
  );

  return (
    <main className="page-container">
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "flex-end",
          justifyContent: "space-between",
          gap: 16,
        }}
      >
        <div>
          <h2 className="page-title">Sheet Music Studio</h2>
          <p style={{ margin: "4px 0 0", color: "var(--ink-secondary)" }}>
            Clean MusicXML editions, audio-assisted score refinement, pure audio-to-score drafting,
            and objective Sheet Quality &amp; Audio-Fidelity judging.
          </p>
        </div>
        <button type="button" className="btn btn-primary" onClick={onOpenUpload}>
          <Plus size={14} />
          Import / Scan Sheet
        </button>
      </div>

      {/* Studio Sub-navigation */}
      <div className="studio-subtabs" role="tablist" aria-label="Sheet studio workspaces">
        <button
          id="tab-library"
          type="button"
          role="tab"
          aria-selected={tab === "library"}
          aria-controls="panel-library"
          className={`studio-subtab-btn ${tab === "library" ? "active" : ""}`}
          onClick={() => setTab("library")}
        >
          <BookOpen size={14} />
          My Library ({works.length})
        </button>
        <button
          id="tab-refine"
          type="button"
          role="tab"
          aria-selected={tab === "refine"}
          aria-controls="panel-refine"
          className={`studio-subtab-btn ${tab === "refine" ? "active" : ""}`}
          onClick={() => setTab("refine")}
        >
          <Wand2 size={14} />
          Refine &amp; Judge
        </button>
        <button
          id="tab-draft"
          type="button"
          role="tab"
          aria-selected={tab === "draft"}
          aria-controls="panel-draft"
          className={`studio-subtab-btn ${tab === "draft" ? "active" : ""}`}
          onClick={() => setTab("draft")}
        >
          <AudioLines size={14} />
          Audio to Sheet
        </button>
        <button
          id="tab-catalog"
          type="button"
          role="tab"
          aria-selected={tab === "catalog"}
          aria-controls="panel-catalog"
          className={`studio-subtab-btn ${tab === "catalog" ? "active" : ""}`}
          onClick={() => setTab("catalog")}
        >
          <Compass size={14} />
          Open Catalog
        </button>
      </div>

      {/* SUB-TAB 1: MY LIBRARY */}
      {tab === "library" && (
        <section id="panel-library" role="tabpanel" aria-labelledby="tab-library">
          {works.length === 0 ? (
            <div className="empty-state surface-panel">
              <p>Your sheet library is empty. Import a MusicXML/PDF scan or browse the Open Catalog.</p>
              <div style={{ display: "inline-flex", gap: 8, flexWrap: "wrap" }}>
                <button type="button" className="btn btn-primary" onClick={onOpenUpload}>
                  <Plus size={14} />
                  Import / Scan Sheet
                </button>
                <button type="button" className="btn" onClick={() => setTab("catalog")}>
                  <Compass size={14} />
                  Browse Open Catalog
                </button>
              </div>
            </div>
          ) : (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(min(300px, 100%), 1fr))",
                gap: 14,
              }}
            >
              {works.map((w) => (
                <div
                  key={w.id}
                  className="surface-panel"
                  style={{ display: "flex", flexDirection: "column", gap: 12 }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontFamily: "var(--font-serif)", fontSize: 23, lineHeight: 1.15 }}>
                        {w.title}
                      </div>
                      <div style={{ fontSize: 13, color: "var(--ink-secondary)", marginTop: 4 }}>
                        {w.composer} ·{" "}
                        <span className="badge">{genreProfileLabel(w.genreProfile)}</span>
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-ghost btn-icon"
                      aria-label={`Delete ${w.title}`}
                      title="Delete work"
                      onClick={() => onDeleteWork(w.id, w.title)}
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>

                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    {w.editions.map((ed) => (
                      <div
                        key={ed.id}
                        style={{
                          padding: "9px 11px",
                          borderRadius: "var(--radius-sm)",
                          background: "var(--bg-canvas)",
                          border: "1px solid var(--border-hairline)",
                          display: "flex",
                          flexWrap: "wrap",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 8,
                        }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <div style={{ fontSize: 13, fontWeight: 600 }}>{ed.label}</div>
                          <div className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                            {ed.measureCount}m · {ed.keySignature} · {ed.timeSignature} · QA{" "}
                            {Math.round(ed.qaScore)}
                          </div>
                        </div>
                        <div style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => {
                              resetRefineWorkspace(ed.id, null);
                              setTab("refine");
                            }}
                          >
                            <Wand2 size={12} />
                            Refine
                          </button>
                          <a
                            className="btn btn-ghost btn-sm"
                            href={getEditionMusicXmlDownloadUrl(ed.id)}
                            download={`${w.title.replace(/[^a-z0-9]+/gi, "_").toLowerCase()}.musicxml`}
                            title="Download clean canonical MusicXML"
                          >
                            <Download size={12} />
                            XML
                          </a>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() => onPracticeEdition(w, ed.id)}
                          >
                            Practice
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* SUB-TAB 2: REFINE & JUDGE */}
      {tab === "refine" && (
        <section
          id="panel-refine"
          role="tabpanel"
          aria-labelledby="tab-refine"
          style={{ display: "flex", flexDirection: "column", gap: 16 }}
        >
          <div className="surface-panel" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "flex-end" }}>
              <div style={{ flex: "1 1 260px", minWidth: 0, maxWidth: "100%" }}>
                <label className="field-label" htmlFor="refine-edition-select">
                  Target Sheet Edition
                </label>
                <select
                  id="refine-edition-select"
                  className="select"
                  value={effectiveTargetId}
                  onChange={(e) => resetRefineWorkspace(e.target.value, null)}
                >
                  {allEditions.map(({ work, edition }) => (
                    <option key={edition.id} value={edition.id}>
                      {work.title} — {edition.label} ({edition.measureCount}m, QA{" "}
                      {Math.round(edition.qaScore)})
                    </option>
                  ))}
                </select>
              </div>

              <div style={{ flex: "1 1 220px", minWidth: 0, maxWidth: "100%" }}>
                <label className="field-label" htmlFor="refine-audio-input">
                  Reference Performance Audio / MIDI (optional)
                </label>
                <input
                  id="refine-audio-input"
                  type="file"
                  className="input"
                  accept=".wav,.mp3,.m4a,.ogg,.webm,.mid,.midi"
                  onChange={(e) => setRefFile(e.target.files?.[0] ?? null)}
                />
              </div>
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
              <button
                type="button"
                className="btn btn-primary"
                disabled={refineBusy || !effectiveTargetId}
                onClick={() => void handleAutoAnnotate()}
              >
                {refineBusy ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
                Auto-Annotate Pedal &amp; Phrasing
              </button>
              <button
                type="button"
                className="btn"
                disabled={refineBusy || !effectiveTargetId}
                onClick={() => void handleRefine(false)}
              >
                <Wand2 size={14} />
                Refine vs Uploaded Audio
              </button>
              <button
                type="button"
                className="btn"
                disabled={refineBusy || !effectiveTargetId}
                onClick={() => void handleRefine(true)}
              >
                <Wand2 size={14} />
                Run Studio Reference Refinement
              </button>
              <button
                type="button"
                className="btn"
                disabled={refineBusy || !effectiveTargetId}
                onClick={() => void handleJudgeOnly()}
              >
                <Award size={14} />
                Judge Sheet Quality Only
              </button>
            </div>

            {/* Inline Concert-Piano Preview Audition (Hear Raw Score vs With Pedal & Dynamics Overlays!) */}
            {effectiveTargetId && (
              <div className="audition-strip">
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <span
                    className="section-label"
                    style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
                  >
                    <Volume2 size={13} />
                    Preview Sheet Audio
                  </span>
                  <div className="ab-audio-toggle" role="group" aria-label="Preview hands">
                    {(["both", "right", "left"] as const).map((h) => (
                      <button
                        key={h}
                        type="button"
                        aria-pressed={auditionHands === h}
                        className={`ab-audio-btn ${auditionHands === h ? "active" : ""}`}
                        onClick={() => setAuditionHands(h)}
                      >
                        {h === "both" ? "Both Hands" : h === "right" ? "RH Only" : "LH Only"}
                      </button>
                    ))}
                  </div>
                  <div className="ab-audio-toggle" role="group" aria-label="Audition overlays">
                    <button
                      type="button"
                      aria-pressed={auditionWithOverlays}
                      className={`ab-audio-btn ${auditionWithOverlays ? "active" : ""}`}
                      onClick={() => setAuditionWithOverlays(true)}
                    >
                      With AI Pedal &amp; Dyn
                    </button>
                    <button
                      type="button"
                      aria-pressed={!auditionWithOverlays}
                      className={`ab-audio-btn ${!auditionWithOverlays ? "active" : ""}`}
                      onClick={() => setAuditionWithOverlays(false)}
                    >
                      Raw Score Only
                    </button>
                  </div>
                </div>
                <audio
                  key={`${effectiveTargetId}-${auditionHands}-${auditionWithOverlays}-${auditionRev}-${selectedOverlayHash}`}
                  controls
                  preload="metadata"
                  style={{ height: 34, width: "100%", maxWidth: 420 }}
                  src={getEditionReferenceAudioUrl(effectiveTargetId, {
                    hands: auditionHands,
                    applyOverlays: auditionWithOverlays,
                    revision: `${auditionRev}-${selectedOverlayHash}`,
                  })}
                />
              </div>
            )}

            {refineError && (
              <div className="alert-banner error">
                <span>{refineError}</span>
              </div>
            )}

            {autoAnnotateInfo && (
              <div className="surface-panel" style={{ background: "var(--bg-canvas)", padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
                <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <div>
                    <span className="section-label">Music-Theory Auto-Annotation</span>
                    <div style={{ fontWeight: 600, fontSize: 14, marginTop: 2 }}>
                      {autoAnnotateInfo.pedalingStyle}
                    </div>
                  </div>
                  <span className="badge badge-good mono">
                    Quality {Math.round(autoAnnotateInfo.beforeQuality.overallScore)} → Projected{" "}
                    {Math.round(autoAnnotateInfo.projectedAfterQuality.overallScore)}/100
                  </span>
                </div>
                <ul className="editorial-list" style={{ margin: 0 }}>
                  {autoAnnotateInfo.rationale.map((line, i) => (
                    <li key={i}>{line}</li>
                  ))}
                </ul>
                <div className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                  Proposed: {autoAnnotateInfo.summary.aiPedals} pedal mark(s) ·{" "}
                  {autoAnnotateInfo.summary.referenceDynamics} dynamic(s) ·{" "}
                  {autoAnnotateInfo.summary.referenceTempo} rubato cue(s) ·{" "}
                  {autoAnnotateInfo.summary.fingerings} fingering hint(s). Use the Preview Player above to hear Raw Score vs. With AI Pedal &amp; Dyn!
                </div>
              </div>
            )}

            {refineSummary && (
              <div className="alert-banner info">
                <span>
                  Aligned m.{refineSummary.alignedMeasures[0]}–{refineSummary.alignedMeasures[1]}:{" "}
                  <strong>{refineSummary.scoreDiffs}</strong> note diff proposal(s),{" "}
                  <strong>{refineSummary.referenceDynamics}</strong> dynamic markings,{" "}
                  <strong>{refineSummary.aiPedals}</strong> AI pedal spans,{" "}
                  <strong>{refineSummary.referenceTempo}</strong> rubato markers generated.
                </span>
              </div>
            )}

            {applySuccess && (
              <div className="alert-banner info">
                <span>
                  Saved clean refined edition ({applySuccess.appliedChanges} change(s) applied) —
                  new Sheet Quality Score:{" "}
                  <strong className="mono">{Math.round(applySuccess.quality.overallScore)}/100</strong>{" "}
                  ({applySuccess.quality.tier}).
                </span>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => onPracticeEdition(applySuccess.work, applySuccess.editionId)}
                >
                  Open in Practice Studio
                </button>
              </div>
            )}
          </div>

          {qualityReport && <QualityReportCard quality={qualityReport} />}

          {refinementOverlays.length > 0 && (
            <div className="surface-panel" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 10,
                }}
              >
                <div>
                  <p className="section-label">Proposed Non-Destructive Refinement Overlays</p>
                  <p style={{ margin: "3px 0 0", fontSize: 13, color: "var(--ink-secondary)" }}>
                    Review note diffs, inferred dynamics, AI pedal markings, and rubato cues. Accept
                    individual items or materialize all proposed refinements into a new clean Edition.
                  </p>
                </div>
                <span className="badge mono">
                  {applicableAcceptedCount} ready to materialize
                </span>
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {refinementOverlays.map((ov) => {
                  const isExpanded = Boolean(expandedOverlays[ov.id]);
                  const visibleItems = isExpanded ? ov.items : ov.items.slice(0, 12);
                  const hiddenCount = Math.max(0, ov.items.length - visibleItems.length);
                  return (
                    <div key={ov.id} className="overlay-review-group">
                      <div className="overlay-review-header">
                        <strong>{ov.name}</strong>
                        <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                          {ov.items.length} item(s) · {ov.source}
                        </span>
                      </div>
                      <div className="overlay-review-list">
                        {visibleItems.map((item) => (
                          <div
                            key={item.id}
                            className={`overlay-review-item status-${item.status || "proposed"}`}
                          >
                            <div style={{ minWidth: 0 }}>
                              <span
                                className="mono"
                                style={{ fontSize: 11.5, color: "var(--ink-muted)" }}
                              >
                                m.{item.measure} b.{item.beat}
                              </span>{" "}
                              <strong style={{ fontSize: 13 }}>{item.label}</strong>
                              {item.detail && (
                                <div
                                  style={{
                                    fontSize: 12,
                                    color: "var(--ink-secondary)",
                                    marginTop: 2,
                                  }}
                                >
                                  {item.detail}
                                </div>
                              )}
                            </div>
                            <div style={{ display: "inline-flex", gap: 6, flexShrink: 0 }}>
                              <button
                                type="button"
                                className={`btn btn-sm ${item.status === "accepted" ? "btn-primary" : ""}`}
                                onClick={() => void onOverlayItemStatus(ov.id, item.id, "accepted")}
                              >
                                <Check size={12} />
                                {item.status === "accepted" ? "Accepted" : "Accept"}
                              </button>
                              <button
                                type="button"
                                className="btn btn-ghost btn-sm"
                                onClick={() => void onOverlayItemStatus(ov.id, item.id, "rejected")}
                              >
                                <X size={12} />
                                Ignore
                              </button>
                            </div>
                          </div>
                        ))}
                        {ov.items.length > 12 && (
                          <div
                            style={{
                              padding: "8px 12px",
                              borderTop: "1px solid var(--border-hairline)",
                              background: "var(--bg-surface)",
                            }}
                          >
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              onClick={() =>
                                setExpandedOverlays((prev) => ({
                                  ...prev,
                                  [ov.id]: !prev[ov.id],
                                }))
                              }
                            >
                              {isExpanded ? "Show fewer" : `Show all (+${hiddenCount} more)`}
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="apply-refinements-bar">
                <div style={{ flex: "1 1 220px", minWidth: 0, maxWidth: "100%" }}>
                  <label className="field-label" htmlFor="new-refined-label">
                    New Edition Name
                  </label>
                  <input
                    id="new-refined-label"
                    type="text"
                    className="input"
                    value={newEditionLabel}
                    onChange={(e) => setNewEditionLabel(e.target.value)}
                  />
                </div>
                <label className="inline-check">
                  <input
                    type="checkbox"
                    checked={includeDynamics}
                    onChange={(e) => setIncludeDynamics(e.target.checked)}
                  />
                  Include Dynamics
                </label>
                <label className="inline-check">
                  <input
                    type="checkbox"
                    checked={includePedals}
                    onChange={(e) => setIncludePedals(e.target.checked)}
                  />
                  Include AI Pedals
                </label>
                <label className="inline-check">
                  <input
                    type="checkbox"
                    checked={includeTempos}
                    onChange={(e) => setIncludeTempos(e.target.checked)}
                  />
                  Include Tempo / Rubato
                </label>
                <div style={{ display: "inline-flex", gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn"
                    disabled={applyBusy || applicableAcceptedCount === 0}
                    onClick={() => void handleApplyRefinements(false)}
                  >
                    Save Accepted ({applicableAcceptedCount})
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={applyBusy || applicableProposedCount === 0}
                    onClick={() => void handleApplyRefinements(true)}
                  >
                    {applyBusy ? <Loader2 size={14} className="spin" /> : <Check size={14} />}
                    Apply All Proposed &amp; Save Edition
                  </button>
                </div>
              </div>
            </div>
          )}
        </section>
      )}

      {/* SUB-TAB 3: AUDIO TO SHEET DRAFTER */}
      {tab === "draft" && (
        <section
          id="panel-draft"
          role="tabpanel"
          aria-labelledby="tab-draft"
          style={{ display: "flex", flexDirection: "column", gap: 16 }}
        >
          <div className="surface-panel" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div>
              <p className="section-label">Pure Audio-to-Score Drafting</p>
              <p style={{ margin: "4px 0 0", fontSize: 13.5, color: "var(--ink-secondary)" }}>
                Upload any solo piano recording (WAV, MP3, M4A, or MIDI) — including your own film
                or anime piano recordings. Musix transcribes polyphonic pitches, estimates tempo and
                meter, spells accidentals via Krumhansl-Schmuckler key analysis, splits left/right
                hands, infers dynamics &amp; sustain pedal marks, and grades the drafted sheet&apos;s
                fidelity to the source audio.
              </p>
            </div>

            <div className="draft-form-grid">
              <div>
                <label className="field-label" htmlFor="draft-audio-file">
                  Solo Piano Audio / MIDI File
                </label>
                <input
                  id="draft-audio-file"
                  type="file"
                  className="input"
                  accept=".wav,.mp3,.m4a,.ogg,.webm,.mid,.midi"
                  onChange={(e) => setDraftFile(e.target.files?.[0] ?? null)}
                />
              </div>
              <div>
                <label className="field-label" htmlFor="draft-title">
                  Work Title (optional)
                </label>
                <input
                  id="draft-title"
                  type="text"
                  className="input"
                  placeholder="e.g. Evening Waltz Arrangement"
                  value={draftTitle}
                  onChange={(e) => setDraftTitle(e.target.value)}
                />
              </div>
              <div>
                <label className="field-label" htmlFor="draft-composer">
                  Composer / Arranger (optional)
                </label>
                <input
                  id="draft-composer"
                  type="text"
                  className="input"
                  placeholder="e.g. Solo Piano Transcription"
                  value={draftComposer}
                  onChange={(e) => setDraftComposer(e.target.value)}
                />
              </div>
              <div>
                <label className="field-label" htmlFor="draft-genre">
                  Genre Profile
                </label>
                <select
                  id="draft-genre"
                  className="select"
                  value={draftGenre}
                  onChange={(e) => setDraftGenre(e.target.value as GenreProfile)}
                >
                  {GENRE_PROFILES.map((g) => (
                    <option key={g.id} value={g.id}>
                      {g.label}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="field-label" htmlFor="draft-meter">
                  Time Signature Hint
                </label>
                <select
                  id="draft-meter"
                  className="select"
                  value={draftMeter}
                  onChange={(e) => setDraftMeter(e.target.value)}
                >
                  <option value="">Auto-Detect (3/4 or 4/4)</option>
                  <option value="3/4">3/4 Waltz</option>
                  <option value="4/4">4/4 Common Time</option>
                </select>
              </div>
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
              <button
                type="button"
                className="btn btn-primary"
                disabled={draftBusy}
                onClick={() => void handleDraft()}
              >
                {draftBusy ? <Loader2 size={14} className="spin" /> : <FileAudio size={14} />}
                Draft Grand-Staff Sheet from Audio
              </button>
              <span style={{ fontSize: 12.5, color: "var(--ink-muted)", marginLeft: 4 }}>
                Or test live with synthesized solo piano audio:
              </span>
              <button
                type="button"
                className="btn btn-sm"
                disabled={draftBusy}
                onClick={() => void handleDraft("ghibli_waltz")}
              >
                <Sparkles size={12} />
                Demo: Ghibli-Idiom Waltz (3/4)
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={draftBusy}
                onClick={() => void handleDraft("ghibli_reverie")}
              >
                <Sparkles size={12} />
                Demo: Quartal Anime Ballad (4/4)
              </button>
            </div>

            {draftError && (
              <div className="alert-banner error">
                <span>{draftError}</span>
              </div>
            )}
          </div>

          {draftResult && (
            <>
              <div className="surface-panel" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                <div
                  style={{
                    display: "flex",
                    flexWrap: "wrap",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 12,
                  }}
                >
                  <div>
                    <p className="section-label">Draft Complete</p>
                    <div style={{ fontFamily: "var(--font-serif)", fontSize: 22 }}>
                      {draftResult.work.title}
                    </div>
                    <div className="mono" style={{ fontSize: 12, color: "var(--ink-muted)", marginTop: 4 }}>
                      {draftResult.draft.measuresDrafted} measures · {draftResult.draft.notesDrafted}{" "}
                      notes · {draftResult.draft.estimatedKey} ·{" "}
                      {draftResult.draft.estimatedTimeSignature} ·{" "}
                      {Math.round(draftResult.draft.estimatedBpm)} BPM
                    </div>
                  </div>
                  <div style={{ display: "inline-flex", gap: 8, flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => {
                        resetRefineWorkspace(draftResult.edition.id, draftResult.draft.quality);
                        setTab("refine");
                      }}
                    >
                      <Wand2 size={14} />
                      Refine Draft
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => onPracticeEdition(draftResult.work, draftResult.edition.id)}
                    >
                      Open in Practice Studio
                    </button>
                  </div>
                </div>
                <ul className="editorial-list">
                  {draftResult.draft.diagnostics.map((line, i) => (
                    <li key={i}>{line}</li>
                  ))}
                </ul>
              </div>
              <QualityReportCard
                quality={draftResult.draft.quality}
                title="Drafted Sheet Fidelity vs Source Audio"
              />
            </>
          )}
        </section>
      )}

      {/* SUB-TAB 4: OPEN REPERTOIRE CATALOG */}
      {tab === "catalog" && (
        <section
          id="panel-catalog"
          role="tabpanel"
          aria-labelledby="tab-catalog"
          style={{ display: "flex", flexDirection: "column", gap: 14 }}
        >
          <div className="surface-panel" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
              <div style={{ position: "relative", flex: "1 1 240px", minWidth: 0, maxWidth: "100%" }}>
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
                  aria-label="Search open repertoire catalog"
                  className="input"
                  style={{ paddingLeft: 32 }}
                  placeholder="Search open repertoire (e.g. ghibli, waltz, baroque, imslp, refinement)..."
                  value={catalogQuery}
                  onChange={(e) => setCatalogQuery(e.target.value)}
                />
              </div>
              <select
                aria-label="Filter catalog genre"
                className="select"
                style={{ width: "auto", minWidth: 160, maxWidth: "100%" }}
                value={catalogGenre}
                onChange={(e) => setCatalogGenre(e.target.value)}
              >
                <option value="all">All Genres</option>
                <option value="classical">Classical</option>
                <option value="pop_acg">Pop / ACG &amp; Film</option>
              </select>
            </div>
            <p style={{ margin: 0, fontSize: 12.5, color: "var(--ink-secondary)" }}>
              Includes Public-Domain IMSLP/OpenScore idioms, original royalty-free Ghibli-idiom film
              piano studies, and a rough unannotated benchmark draft for testing Audio Refinement.
              For copyrighted film scores you personally own, upload your PDF/MusicXML or solo piano
              audio in <strong>Audio to Sheet</strong> or <strong>Refine &amp; Judge</strong>.
            </p>
            {catalogNotice && (
              <div className={`alert-banner ${catalogNotice.kind}`}>
                <span>{catalogNotice.text}</span>
                {catalogNotice.kind === "info" && catalogNotice.editionId && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      resetRefineWorkspace(
                        catalogNotice.editionId!,
                        catalogNotice.quality ?? null
                      );
                      setTab("refine");
                    }}
                  >
                    Open in Refine &amp; Judge
                  </button>
                )}
              </div>
            )}
          </div>

          {catalogLoading ? (
            <div className="empty-state">
              <Loader2 size={18} className="spin" />
              <p>Searching Open Repertoire Catalog...</p>
            </div>
          ) : catalogItems.length === 0 ? (
            <div className="empty-state surface-panel">
              <p>No catalog pieces match &ldquo;{catalogQuery}&rdquo; in this genre filter.</p>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  setCatalogQuery("");
                  setCatalogGenre("all");
                }}
              >
                Clear Filters
              </button>
            </div>
          ) : (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(min(300px, 100%), 1fr))",
                gap: 14,
              }}
            >
              {catalogItems.map((item) => {
                const inLibrary = libraryKeys.has(
                  `${item.title.trim().toLowerCase()}::${item.composer.trim().toLowerCase()}`
                );
                return (
                  <div
                    key={item.id}
                    className="surface-panel"
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      gap: 10,
                      justifyContent: "space-between",
                    }}
                  >
                    <div>
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          gap: 8,
                          alignItems: "flex-start",
                        }}
                      >
                        <div style={{ fontFamily: "var(--font-serif)", fontSize: 21, lineHeight: 1.2 }}>
                          {item.title}
                        </div>
                        <span className="badge">{genreProfileLabel(item.genreProfile)}</span>
                      </div>
                      <div style={{ fontSize: 12.5, color: "var(--ink-secondary)", marginTop: 4 }}>
                        {item.composer} · {item.source}
                      </div>
                      <div
                        className="mono"
                        style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 6 }}
                      >
                        {item.keySignature} · {item.timeSignature} · {item.tempoBpm} BPM ·{" "}
                        {item.difficulty}
                      </div>
                      <p
                        style={{
                          margin: "8px 0 0",
                          fontSize: 13,
                          color: "var(--ink-secondary)",
                          lineHeight: 1.45,
                        }}
                      >
                        {item.description}
                      </p>
                    </div>

                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: 8,
                      }}
                    >
                      <span style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                        {item.license}
                      </span>
                      <button
                        type="button"
                        className={`btn btn-sm ${inLibrary ? "" : "btn-primary"}`}
                        disabled={importingCatalogId === item.id}
                        onClick={() => void handleImportCatalog(item)}
                      >
                        {importingCatalogId === item.id ? (
                          <Loader2 size={13} className="spin" />
                        ) : inLibrary ? (
                          <Check size={13} />
                        ) : (
                          <Plus size={13} />
                        )}
                        {inLibrary ? "In Library" : "Import"}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}
    </main>
  );
}
