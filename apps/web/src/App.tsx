import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AudioWaveform,
  BookOpen,
  FileAudio,
  Keyboard,
  Loader2,
  Mic,
  Music,
  Pause,
  Play,
  Plus,
  Settings,
  ShieldCheck,
  Sparkles,
  Square,
  Trash2,
  TrendingUp,
} from "lucide-react";
import {
  DEFAULT_APP_SETTINGS,
  GENRE_PROFILES,
  getProviderPreset,
  hashOverlayState,
  inputSourceLabel,
  requestByokCoachingWithStatus,
  scoreTierLabel,
  scoreTone,
  type AppSettings,
  type AssistantAction,
  type EditionSummary,
  type GenreProfile,
  type PracticeSessionSummary,
  type PreviewHandsMode,
  type PreviewPlan,
  type SettingsTabId,
  type WorkWithEditions,
} from "@musix/music-core";
import {
  analyzeLiveMidi,
  analyzePracticeAudio,
  autoAnnotateSheetEdition,
  deletePracticeSession,
  deleteWork,
  fetchEditionMusicXml,
  fetchEditionPreviewPlan,
  fetchPracticeSessions,
  fetchPracticeTrends,
  fetchSettings,
  fetchWorks,
  getEditionReferenceAudioUrl,
  patchOverlay,
  runDemoPracticeTake,
  saveSettings,
  uploadSheetFile,
  type StorageInfo,
  type TrendsResponse,
} from "./api/client";
import { AiSidePanel } from "./components/AiSidePanel";
import { AnalysisInspector } from "./components/AnalysisInspector";
import { ProgressTrendChart } from "./components/ProgressTrendChart";
import { ScoreViewer } from "./components/ScoreViewer";
import { SectionDrillBar } from "./components/SectionDrillBar";
import { SettingsModal } from "./components/SettingsModal";
import { SheetStudioView } from "./components/SheetStudioView";
import { ShortcutsModal } from "./components/ShortcutsModal";
import { UploadSheetModal } from "./components/UploadSheetModal";
import { usePracticeCapture } from "./hooks/usePracticeCapture";
import { isEditableTarget } from "./utils/exportReport";

type PrimaryView = "studio" | "library" | "progress";

function formatClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${String(rem).padStart(2, "0")}`;
}

export function App() {
  const [view, setView] = useState<PrimaryView>("studio");
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_APP_SETTINGS);
  const [storageInfo, setStorageInfo] = useState<StorageInfo | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsInitialTab, setSettingsInitialTab] = useState<SettingsTabId>("ai");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [aiPanelOpen, setAiPanelOpen] = useState(false);
  const [aiPromptSeed, setAiPromptSeed] = useState<{
    nonce: number;
    measure?: number;
    prompt?: string;
  } | null>(null);
  const [sheetTabSeed, setSheetTabSeed] = useState<{
    nonce: number;
    tab: "library" | "refine" | "draft" | "catalog";
    editionId?: string;
  } | null>(null);

  const [works, setWorks] = useState<WorkWithEditions[]>([]);
  const [selectedWorkId, setSelectedWorkId] = useState<string>("");
  const [selectedEditionId, setSelectedEditionId] = useState<string>("");
  const [genreOverride, setGenreOverride] = useState<GenreProfile>("classical");

  const [musicXml, setMusicXml] = useState<string | null>(null);
  const [loadingXml, setLoadingXml] = useState(false);
  const [sessions, setSessions] = useState<PracticeSessionSummary[]>([]);
  const [activeSession, setActiveSession] = useState<PracticeSessionSummary | null>(null);
  const [selectedMeasure, setSelectedMeasure] = useState<number | null>(null);
  const [showHeatmap, setShowHeatmap] = useState(true);
  const [trends, setTrends] = useState<TrendsResponse | null>(null);

  // Section Drill Loop state
  const [loopEnabled, setLoopEnabled] = useState(false);
  const [loopStartMeasure, setLoopStartMeasure] = useState(1);
  const [loopEndMeasure, setLoopEndMeasure] = useState(4);

  const [analyzing, setAnalyzing] = useState(false);
  const [coachingLoading, setCoachingLoading] = useState(false);
  const [coachingError, setCoachingError] = useState<string | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [demoScenario, setDemoScenario] = useState<
    "expressive" | "flat_dynamics" | "blurred_pedal" | "wrong_notes"
  >("expressive");

  // Audio playback state (A/B: User Take vs Clean Studio Reference)
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [audioSourceMode, setAudioSourceMode] = useState<"take" | "reference">("take");
  const [isPlaying, setIsPlaying] = useState(false);
  const [playTime, setPlayTime] = useState(0);
  const [audioDuration, setAudioDuration] = useState(0);
  const [playbackRate, setPlaybackRate] = useState(1.0);

  const audioFileInputRef = useRef<HTMLInputElement | null>(null);
  const capture = usePracticeCapture(settings);

  const resetAudioTransport = () => {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
    }
    setIsPlaying(false);
    setPlayTime(0);
    setAudioDuration(0);
  };

  const refreshTrends = useCallback(async () => {
    try {
      const tr = await fetchPracticeTrends();
      setTrends(tr);
    } catch {
      // ignore non-critical trends error
    }
  }, []);

  const loadInitialData = useCallback(async () => {
    try {
      const [settingsRes, worksList, allSessions, trendsRes] = await Promise.all([
        fetchSettings(),
        fetchWorks(),
        fetchPracticeSessions(),
        fetchPracticeTrends(),
      ]);
      setSettings(settingsRes.settings);
      setStorageInfo(settingsRes.storageInfo);
      setShowHeatmap(settingsRes.settings.sheet.showPracticeHeatmap);
      setWorks(worksList);
      setSessions(allSessions);
      setTrends(trendsRes);
      if (worksList.length > 0) {
        const firstWork = worksList[0];
        setSelectedWorkId(firstWork.id);
        setGenreOverride(firstWork.genreProfile);
        if (firstWork.editions[0]) {
          setSelectedEditionId(firstWork.editions[0].id);
          const matching = allSessions.find((s) => s.editionId === firstWork.editions[0].id) ?? null;
          setActiveSession(matching);
        }
      }
    } catch (err) {
      setBannerError(
        err instanceof Error
          ? err.message
          : "Could not reach Musix backend API on port 8000."
      );
    }
  }, []);

  useEffect(() => {
    void loadInitialData();
  }, [loadInitialData]);

  const activeWork = useMemo(
    () => works.find((w) => w.id === selectedWorkId) ?? works[0] ?? null,
    [works, selectedWorkId]
  );

  const activeEdition: EditionSummary | null = useMemo(() => {
    if (!activeWork) return null;
    return (
      activeWork.editions.find((e) => e.id === selectedEditionId) ??
      activeWork.editions[0] ??
      null
    );
  }, [activeWork, selectedEditionId]);

  const [trendsEditionFilter, setTrendsEditionFilter] = useState<string>("");

  const activeEditionIdForFetch = activeEdition?.id ?? "";
  const activeOverlayHash = useMemo(
    () => hashOverlayState(activeEdition?.overlays ?? []),
    [activeEdition?.overlays]
  );

  const [previewPlan, setPreviewPlan] = useState<PreviewPlan | null>(null);
  const [previewHands, setPreviewHands] = useState<PreviewHandsMode>("both");
  const [previewApplyOverlays, setPreviewApplyOverlays] = useState(true);
  const [previewRevision, setPreviewRevision] = useState(0);
  const [autoAnnotating, setAutoAnnotating] = useState(false);
  const [studioNotice, setStudioNotice] = useState<string | null>(null);

  useEffect(() => {
    setStudioNotice(null);
    if (!activeEditionIdForFetch) return;
    let cancelled = false;
    setLoadingXml(true);
    fetchEditionMusicXml(activeEditionIdForFetch)
      .then((xml) => {
        if (!cancelled) setMusicXml(xml);
      })
      .catch((err) => {
        if (!cancelled) setBannerError(err instanceof Error ? err.message : "Failed to load score.");
      })
      .finally(() => {
        if (!cancelled) setLoadingXml(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeEditionIdForFetch]);

  useEffect(() => {
    if (!activeEditionIdForFetch) {
      setPreviewPlan(null);
      return;
    }
    let cancelled = false;
    fetchEditionPreviewPlan(activeEditionIdForFetch, {
      hands: previewHands,
      applyOverlays: previewApplyOverlays,
    })
      .then((plan) => {
        if (!cancelled) setPreviewPlan(plan);
      })
      .catch(() => {
        if (!cancelled) setPreviewPlan(null);
      });
    return () => {
      cancelled = true;
    };
  }, [activeEditionIdForFetch, previewHands, previewApplyOverlays, activeOverlayHash, previewRevision]);

  const pendingSeekRef = useRef<{ timeSec: number; autoPlay: boolean } | null>(null);

  const isTakeAudioActive = audioSourceMode === "take" && Boolean(activeSession?.audioUrl);
  const playingMeasure = useMemo<number | null>(() => {
    if (!isPlaying && playTime <= 0.01) return null;
    if (isTakeAudioActive && activeSession?.report?.measureBreakdown?.length) {
      const hit = activeSession.report.measureBreakdown.find(
        (m) => playTime >= m.startSec - 0.05 && playTime < m.endSec
      );
      return hit?.measure ?? null;
    }
    if (previewPlan?.measureTimings?.length) {
      const hit = previewPlan.measureTimings.find(
        (m) => playTime >= m.startSec - 0.05 && playTime < m.endSec
      );
      return hit?.measure ?? null;
    }
    return null;
  }, [isPlaying, playTime, isTakeAudioActive, activeSession?.report?.measureBreakdown, previewPlan?.measureTimings]);

  const livePreviewBar = useMemo(() => {
    if (!previewPlan?.measureTimings?.length || playingMeasure === null) return null;
    return previewPlan.measureTimings.find((m) => m.measure === playingMeasure) ?? null;
  }, [previewPlan?.measureTimings, playingMeasure]);

  // Unified bar timings for Section Drill Loop (works in BOTH A · My Take AND B · Preview!)
  const drillBarTimings = useMemo(() => {
    if (isTakeAudioActive && activeSession?.report?.measureBreakdown?.length) {
      return activeSession.report.measureBreakdown;
    }
    if (previewPlan?.measureTimings?.length) {
      return previewPlan.measureTimings.map((mt) => ({
        measure: mt.measure,
        startSec: mt.startSec,
        endSec: mt.endSec,
        pitchAccuracy: 100,
        rhythmAccuracy: 100,
        dynamicsScore: 100,
        pedalScore: 100,
        articulationScore: 100,
        overallScore: 100,
        measuredBpm: mt.bpm,
        relativeVelocity: 0.5,
        expectedDynamic: mt.expectedDynamic ?? undefined,
        pedalCoverage: mt.pedalActive ? 1 : 0,
        pedalBlurDetected: false,
        issueCount: 0,
      }));
    }
    return [];
  }, [isTakeAudioActive, activeSession?.report?.measureBreakdown, previewPlan?.measureTimings]);

  useEffect(() => {
    if (view !== "studio") {
      setIsPlaying(false);
      setPlayTime(0);
    }
  }, [view]);

  useEffect(() => {
    if (audioRef.current) {
      audioRef.current.playbackRate = playbackRate;
    }
  }, [playbackRate, audioSourceMode, activeEditionIdForFetch, activeSession?.audioUrl, previewHands, previewApplyOverlays]);

  // Reset playing state cleanly whenever preview audio URL parameters change mid-playback
  useEffect(() => {
    if (!isTakeAudioActive) {
      setIsPlaying(false);
      setPlayTime(0);
    }
  }, [activeOverlayHash, previewRevision, isTakeAudioActive]);

  const seekAudioSafely = (targetSec: number, autoPlay: boolean) => {
    const el = audioRef.current;
    if (!el) return;
    const clamped = Math.max(0, targetSec);
    if (el.readyState < 1) {
      pendingSeekRef.current = { timeSec: clamped, autoPlay };
      el.load();
      return;
    }
    const maxDur = Number.isFinite(el.duration) && el.duration > 0 ? el.duration : clamped;
    el.currentTime = Math.min(clamped, maxDur);
    setPlayTime(el.currentTime);
    if (autoPlay) {
      el.playbackRate = playbackRate;
      void el.play().then(() => setIsPlaying(true)).catch(() => {});
    }
  };

  const handleSeekPreviewMeasure = (measure: number, startSec: number) => {
    setSelectedMeasure(measure);
    if (!audioRef.current) return;
    const targetSec = Math.max(0, startSec);
    if (audioSourceMode === "take" && activeSession?.audioUrl) {
      pendingSeekRef.current = { timeSec: targetSec, autoPlay: true };
      setAudioSourceMode("reference");
      return;
    }
    seekAudioSafely(targetSec, true);
  };

  const handleAcceptAllOverlayItems = async (overlayId: string) => {
    const targetOv = activeEdition?.overlays.find((o) => o.id === overlayId);
    if (!targetOv) return;
    const pending = targetOv.items.filter((it) => (it.status ?? "proposed") === "proposed");
    if (pending.length === 0) return;
    try {
      const latest = await patchOverlay(overlayId, { bulkStatus: "accepted" });
      updateOverlayInState(latest);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Unable to accept overlay items.");
    }
  };

  const handleAutoAnnotateInStudio = async () => {
    if (!activeEdition) return;
    setAutoAnnotating(true);
    setBannerError(null);
    setStudioNotice(null);
    try {
      const res = await autoAnnotateSheetEdition(activeEdition.id, genreOverride);
      const refreshed = await fetchWorks();
      setWorks(refreshed);
      setPreviewApplyOverlays(true);
      setPreviewRevision((v) => v + 1);
      setStudioNotice(
        `${res.pedalingStyle}: proposed ${res.summary.aiPedals} pedal mark(s), ${res.summary.referenceDynamics} dynamic(s), and ${res.summary.referenceTempo} rubato cue(s) (projected sheet quality ${Math.round(res.beforeQuality.overallScore)} → ${Math.round(res.projectedAfterQuality.overallScore)}/100). Toggle "AI Pedal/Dyn ON" vs "Raw Score" in the transport bar below to audition.`
      );
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Auto-annotation failed.");
    } finally {
      setAutoAnnotating(false);
    }
  };

  const syncLoopFromSession = (session: PracticeSessionSummary | null) => {
    setLoopEnabled(false);
    if (session?.report?.weakestSection) {
      setLoopStartMeasure(session.report.weakestSection.startMeasure);
      setLoopEndMeasure(session.report.weakestSection.endMeasure);
    } else {
      setLoopStartMeasure(1);
      setLoopEndMeasure(4);
    }
  };

  const handleSelectWork = (work: WorkWithEditions, editionId?: string) => {
    setSelectedWorkId(work.id);
    setGenreOverride(work.genreProfile);
    const nextEdId = editionId ?? work.editions[0]?.id ?? "";
    setSelectedEditionId(nextEdId);
    setSelectedMeasure(null);
    setCoachingError(null);
    resetAudioTransport();
    const matchingSession = sessions.find((s) => s.editionId === nextEdId) ?? null;
    setActiveSession(matchingSession);
    syncLoopFromSession(matchingSession);
  };

  const handleSelectSession = (session: PracticeSessionSummary, switchToStudio = false) => {
    const parentWork = works.find((w) => w.editions.some((e) => e.id === session.editionId));
    if (parentWork) {
      setSelectedWorkId(parentWork.id);
      setSelectedEditionId(session.editionId);
      setGenreOverride(session.genreProfile);
    }
    setActiveSession(session);
    setSelectedMeasure(null);
    setCoachingError(null);
    resetAudioTransport();
    syncLoopFromSession(session);
    if (switchToStudio) setView("studio");
  };

  const handleSaveSettings = async (next: AppSettings) => {
    const res = await saveSettings(next);
    setSettings(res.settings);
    setStorageInfo(res.storageInfo);
    setShowHeatmap(res.settings.sheet.showPracticeHeatmap);
  };

  const handleUploadSheet = async (params: {
    file: File;
    title: string;
    composer: string;
    editionLabel: string;
    genreProfile: GenreProfile;
  }) => {
    const res = await uploadSheetFile(params);
    const refreshed = await fetchWorks();
    setWorks(refreshed);
    const uploadedWork = refreshed.find((w) => w.id === res.work.id) ?? res.work;
    const newestEd = uploadedWork.editions[uploadedWork.editions.length - 1];
    handleSelectWork(uploadedWork, newestEd?.id);
    setView("studio");
  };

  const handleDeleteWork = async (workId: string, title: string) => {
    if (!window.confirm(`Remove "${title}" and its practice takes from your library?`)) return;
    try {
      await deleteWork(workId);
      const [refreshedWorks, refreshedSessions] = await Promise.all([
        fetchWorks(),
        fetchPracticeSessions(),
      ]);
      setWorks(refreshedWorks);
      setSessions(refreshedSessions);
      void refreshTrends();
      if (selectedWorkId === workId) {
        if (refreshedWorks[0]) {
          handleSelectWork(refreshedWorks[0]);
        } else {
          setSelectedWorkId("");
          setSelectedEditionId("");
          setActiveSession(null);
          setMusicXml(null);
        }
      }
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Unable to delete work.");
    }
  };

  const handleDeleteSession = async (sessionId: string) => {
    if (!window.confirm("Delete this practice recording and report?")) return;
    try {
      await deletePracticeSession(sessionId);
      setSessions((prev) => prev.filter((s) => s.id !== sessionId));
      void refreshTrends();
      if (activeSession?.id === sessionId) {
        setActiveSession(null);
        resetAudioTransport();
      }
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Unable to delete session.");
    }
  };

  const handleOmrComplete = async (workId: string, editionId: string) => {
    const refreshed = await fetchWorks();
    setWorks(refreshed);
    const createdWork = refreshed.find((w) => w.id === workId);
    if (createdWork) {
      handleSelectWork(createdWork, editionId);
      setView("studio");
    }
  };

  const updateOverlayInState = (updatedOverlay: EditionSummary["overlays"][number]) => {
    setWorks((prev) =>
      prev.map((w) => ({
        ...w,
        editions: w.editions.map((ed) =>
          ed.id === updatedOverlay.editionId
            ? {
                ...ed,
                overlays: ed.overlays.map((o) =>
                  o.id === updatedOverlay.id ? updatedOverlay : o
                ),
              }
            : ed
        ),
      }))
    );
  };

  const handleOverlayItemStatus = async (
    overlayId: string,
    itemId: string,
    status: "accepted" | "rejected"
  ) => {
    try {
      const updated = await patchOverlay(overlayId, { itemId, status });
      updateOverlayInState(updated);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Unable to update overlay status.");
    }
  };

  const recordCompletedSession = (session: PracticeSessionSummary) => {
    setActiveSession(session);
    setAudioSourceMode("take");
    setSessions((prev) => [session, ...prev.filter((s) => s.id !== session.id)]);
    setSelectedMeasure(null);
    setCoachingError(null);
    if (session.report?.weakestSection) {
      setLoopStartMeasure(session.report.weakestSection.startMeasure);
      setLoopEndMeasure(session.report.weakestSection.endMeasure);
    }
    setLoopEnabled(false);
    resetAudioTransport();
    void refreshTrends();
  };

  const handleMicToggle = async () => {
    if (!activeEdition) return;
    setBannerError(null);
    if (!capture.isRecordingMic) {
      await capture.startMicRecording();
      return;
    }
    const wavBlob = await capture.stopMicRecording();
    if (!wavBlob) return;
    setAnalyzing(true);
    try {
      const session = await analyzePracticeAudio({
        file: wavBlob,
        filename: "mic-take.wav",
        editionId: activeEdition.id,
        genreProfile: genreOverride,
        strictness: settings.coach.strictness,
        inputSource: "audio_mic",
      });
      recordCompletedSession(session);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Audio analysis failed.");
    } finally {
      setAnalyzing(false);
    }
  };

  const handleMidiToggle = async () => {
    if (!activeEdition) return;
    setBannerError(null);
    if (!capture.isRecordingMidi) {
      capture.startMidiRecording();
      return;
    }
    const events = capture.stopMidiRecording();
    if (events.length === 0) {
      setBannerError("No MIDI notes were received during capture.");
      return;
    }
    setAnalyzing(true);
    try {
      const session = await analyzeLiveMidi({
        editionId: activeEdition.id,
        genreProfile: genreOverride,
        strictness: settings.coach.strictness,
        events,
      });
      recordCompletedSession(session);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "MIDI analysis failed.");
    } finally {
      setAnalyzing(false);
    }
  };

  const handleAudioFileUpload = async (file: File) => {
    if (!activeEdition) return;
    setBannerError(null);
    setAnalyzing(true);
    try {
      const session = await analyzePracticeAudio({
        file,
        filename: file.name,
        editionId: activeEdition.id,
        genreProfile: genreOverride,
        strictness: settings.coach.strictness,
        inputSource: "audio_upload",
      });
      recordCompletedSession(session);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to analyze uploaded recording.");
    } finally {
      setAnalyzing(false);
    }
  };

  const handleDemoTake = async () => {
    if (!activeEdition) return;
    setBannerError(null);
    setAnalyzing(true);
    try {
      const session = await runDemoPracticeTake({
        editionId: activeEdition.id,
        scenario: demoScenario,
        genreProfile: genreOverride,
      });
      recordCompletedSession(session);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Demo take failed.");
    } finally {
      setAnalyzing(false);
    }
  };

  const handleJumpToMeasure = (measure: number, startSec?: number) => {
    setSelectedMeasure((prev) => (prev === measure && startSec === undefined ? null : measure));
    if (typeof startSec === "number" && audioRef.current) {
      const targetSec = Math.max(0, startSec);
      if (audioSourceMode === "reference" && activeSession?.audioUrl) {
        pendingSeekRef.current = { timeSec: targetSec, autoPlay: true };
        setAudioSourceMode("take");
        return;
      }
      seekAudioSafely(targetSec, true);
    }
  };

  const handleTogglePlayback = () => {
    const el = audioRef.current;
    if (!el) return;
    if (el.paused) {
      el.playbackRate = playbackRate;
      void el.play().then(() => setIsPlaying(true)).catch(() => {});
    } else {
      el.pause();
      setIsPlaying(false);
    }
  };

  const handleRunByokCoach = async () => {
    if (!activeSession?.report) return;
    setCoachingLoading(true);
    setCoachingError(null);
    try {
      const { coach, error } = await requestByokCoachingWithStatus(
        activeSession.report,
        settings
      );
      if (error) {
        setCoachingError(error);
      }
      setActiveSession((prev) =>
        prev && prev.report ? { ...prev, report: { ...prev.report, coach } } : prev
      );
    } finally {
      setCoachingLoading(false);
    }
  };

  const handleToggleOverlay = async (overlayId: string, visible: boolean) => {
    try {
      const updated = await patchOverlay(overlayId, { visible });
      updateOverlayInState(updated);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Unable to toggle overlay.");
    }
  };

  const handleJumpAiMeasure = (measure: number, editionId?: string) => {
    if (editionId && editionId !== activeEdition?.id) {
      const targetWork = works.find((w) => w.editions.some((e) => e.id === editionId));
      if (targetWork) {
        handleSelectWork(targetWork, editionId);
      }
    }
    setView("studio");
    const takeBar = activeSession?.report?.measureBreakdown?.find((m) => m.measure === measure);
    if (takeBar && isTakeAudioActive && activeSession?.audioUrl && (!editionId || editionId === activeEdition?.id)) {
      if (!audioRef.current) {
        pendingSeekRef.current = { timeSec: Math.max(0, takeBar.startSec), autoPlay: true };
        setSelectedMeasure(measure);
      } else {
        handleJumpToMeasure(measure, takeBar.startSec);
      }
      return;
    }
    const prevBar =
      !editionId || editionId === activeEdition?.id
        ? previewPlan?.measureTimings?.find((m) => m.measure === measure)
        : undefined;
    if (prevBar) {
      if (!audioRef.current) {
        pendingSeekRef.current = { timeSec: Math.max(0, prevBar.startSec), autoPlay: true };
        setAudioSourceMode("reference");
        setSelectedMeasure(measure);
      } else {
        handleSeekPreviewMeasure(measure, prevBar.startSec);
      }
    } else {
      setSelectedMeasure(measure);
    }
  };

  const handleExecuteAiAction = (action: AssistantAction) => {
    const targetEdId = action.editionId || activeEdition?.id;
    if (action.kind === "open_refine") {
      setSheetTabSeed({
        nonce: Date.now(),
        tab: "refine",
        editionId: targetEdId,
      });
      setView("library");
      return;
    }
    if (action.kind === "auto_annotate") {
      if (targetEdId && targetEdId !== activeEdition?.id) {
        const targetWork = works.find((w) => w.editions.some((e) => e.id === targetEdId));
        if (targetWork) {
          handleSelectWork(targetWork, targetEdId);
        }
      }
      setView("studio");
      if (targetEdId) {
        void (async () => {
          setAutoAnnotating(true);
          setBannerError(null);
          try {
            const targetWork = works.find((w) => w.editions.some((e) => e.id === targetEdId));
            const res = await autoAnnotateSheetEdition(
              targetEdId,
              targetWork?.genreProfile ?? genreOverride
            );
            const refreshed = await fetchWorks();
            setWorks(refreshed);
            setAudioSourceMode("reference");
            setPreviewApplyOverlays(true);
            setPreviewRevision((v) => v + 1);
            setStudioNotice(
              `${res.pedalingStyle} — proposed ${res.summary.aiPedals} pedal mark(s), ` +
                `${res.summary.referenceDynamics} dynamic(s), and ${res.summary.referenceTempo} rubato cue(s) ` +
                `(Sheet Quality ${Math.round(res.beforeQuality.overallScore)} -> ${Math.round(res.projectedAfterQuality.overallScore)}/100).`
            );
          } catch (err) {
            setBannerError(err instanceof Error ? err.message : "Auto-annotation failed.");
          } finally {
            setAutoAnnotating(false);
          }
        })();
      }
      return;
    }
    if (action.kind === "preview_measure" && action.measure !== undefined) {
      handleJumpAiMeasure(action.measure, action.editionId);
      return;
    }
    if (action.kind === "jump_measure" && action.measure !== undefined) {
      handleJumpAiMeasure(action.measure, action.editionId);
      return;
    }
    if (action.kind === "set_loop" && action.measure !== undefined) {
      if (targetEdId && targetEdId !== activeEdition?.id) {
        const targetWork = works.find((w) => w.editions.some((e) => e.id === targetEdId));
        if (targetWork) {
          handleSelectWork(targetWork, targetEdId);
        }
      }
      setView("studio");
      const startM = action.measure;
      const endM = Math.max(startM, action.endMeasure ?? startM);
      setLoopEnabled(true);
      setLoopStartMeasure(startM);
      setLoopEndMeasure(endM);
      setSelectedMeasure(startM);
      const bar = drillBarTimings.find((m) => m.measure === startM);
      if (bar) {
        if (!audioRef.current) {
          pendingSeekRef.current = { timeSec: Math.max(0, bar.startSec), autoPlay: true };
        } else {
          seekAudioSafely(bar.startSec, true);
        }
      }
    }
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      // Guard modal dialogs first so Ctrl+I and Escape never leak behind Settings/Upload modals
      if (settingsOpen || uploadOpen) return;

      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && (e.key === "i" || e.key === "I")) {
        if (shortcutsOpen) return;
        e.preventDefault();
        setAiPanelOpen((v) => !v);
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "Escape") {
        if (shortcutsOpen) {
          setShortcutsOpen(false);
        } else if (aiPanelOpen) {
          setAiPanelOpen(false);
        }
        return;
      }
      if (isEditableTarget(e.target)) return;

      if (e.key === "?") {
        if (e.repeat) return;
        e.preventDefault();
        setShortcutsOpen((v) => !v);
        return;
      }
      if (shortcutsOpen) return;

      if (e.key === "1") {
        setView("studio");
        return;
      }
      if (e.key === "2") {
        setView("library");
        return;
      }
      if (e.key === "3") {
        setView("progress");
        return;
      }

      if (view !== "studio") return;
      if (e.key === " " && audioRef.current) {
        if (e.repeat) return;
        e.preventDefault();
        const el = audioRef.current;
        if (el.paused) {
          el.playbackRate = playbackRate;
          void el.play().then(() => setIsPlaying(true)).catch(() => {});
        } else {
          el.pause();
          setIsPlaying(false);
        }
      } else if ((e.key === "j" || e.key === "J") && audioRef.current) {
        e.preventDefault();
        const next = Math.max(0, audioRef.current.currentTime - 2);
        audioRef.current.currentTime = next;
        setPlayTime(next);
      } else if ((e.key === "l" || e.key === "L") && audioRef.current) {
        e.preventDefault();
        const dur = audioRef.current.duration || audioDuration || 9999;
        const next = Math.min(dur, audioRef.current.currentTime + 2);
        audioRef.current.currentTime = next;
        setPlayTime(next);
      } else if ((e.key === "a" || e.key === "A") && activeSession?.audioUrl) {
        if (e.repeat) return;
        setAudioSourceMode("take");
        resetAudioTransport();
      } else if (e.key === "b" || e.key === "B") {
        if (e.repeat) return;
        setAudioSourceMode("reference");
        resetAudioTransport();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    view,
    shortcutsOpen,
    aiPanelOpen,
    settingsOpen,
    uploadOpen,
    playbackRate,
    audioDuration,
    activeSession?.audioUrl,
  ]);

  const activePreset = getProviderPreset(settings.ai.providerPreset);
  const byokConfigured = Boolean(
    settings.ai.baseUrl &&
      settings.ai.coachModel &&
      (!activePreset.needsApiKey || settings.ai.apiKey)
  );
  const currentReport = activeSession?.report ?? null;

  return (
    <div className="app-shell">
      {/* Studio Top Bar */}
      <header className="topbar">
        <div className="topbar-left">
          <div className="brand">
            <span className="brand-mark" aria-hidden="true">
              <Music size={15} strokeWidth={2.1} />
            </span>
            <h1 className="brand-title">Musix</h1>
          </div>

          <nav className="nav-segmented" aria-label="Primary views">
            <button
              type="button"
              className={`nav-seg-btn ${view === "studio" ? "active" : ""}`}
              aria-current={view === "studio" ? "page" : undefined}
              onClick={() => setView("studio")}
            >
              <AudioWaveform size={14} />
              Practice
            </button>
            <button
              type="button"
              className={`nav-seg-btn ${view === "library" ? "active" : ""}`}
              aria-current={view === "library" ? "page" : undefined}
              onClick={() => setView("library")}
            >
              <BookOpen size={14} />
              Sheets
            </button>
            <button
              type="button"
              className={`nav-seg-btn ${view === "progress" ? "active" : ""}`}
              aria-current={view === "progress" ? "page" : undefined}
              onClick={() => setView("progress")}
            >
              <TrendingUp size={14} />
              Progress
            </button>
          </nav>
        </div>

        <div className="topbar-right">
          <button
            type="button"
            className={`ai-topbar-btn ${aiPanelOpen ? "active" : ""}`}
            aria-pressed={aiPanelOpen}
            onClick={() => setAiPanelOpen((v) => !v)}
            title="Toggle AI Sheet Assistant Side Panel (Ctrl+I / Cmd+I)"
          >
            <Sparkles size={14} />
            Ask AI
          </button>

          <button
            type="button"
            className="model-pill"
            onClick={() => {
              setSettingsInitialTab("ai");
              setSettingsOpen(true);
            }}
            title="Configure BYOK AI model (Gemini, Claude, OpenAI, Ollama, CLI Bridge)"
          >
            <span className={`status-dot ${byokConfigured ? "connected" : ""}`} />
            <span className="model-pill-text">
              {byokConfigured
                ? `${activePreset.shortLabel} · ${settings.ai.coachModel}`
                : "Connect AI Model"}
            </span>
          </button>

          <button
            type="button"
            className="btn btn-icon"
            onClick={() => setShortcutsOpen(true)}
            aria-label="Keyboard Shortcuts"
            title="Keyboard Shortcuts (?)"
          >
            <Keyboard size={16} />
          </button>

          <button
            type="button"
            className="btn btn-icon"
            onClick={() => {
              setSettingsInitialTab("ai");
              setSettingsOpen(true);
            }}
            aria-label="Open Studio Settings"
          >
            <Settings size={16} />
          </button>
        </div>
      </header>

      {(bannerError || capture.error) && (
        <div style={{ padding: "10px 20px 0" }}>
          <div className="alert-banner error">
            <span>{bannerError || capture.error}</span>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => {
                setBannerError(null);
                capture.clearError();
              }}
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      <div className="workspace-with-ai">
        <div className="workspace-main-slot">
      {/* VIEW 1: PRACTICE STUDIO */}
      {view === "studio" && (
        <main className="studio-layout">
          {/* Left Repertoire Rail */}
          <aside className="rail-left" aria-label="Repertoire and Editions">
            <div className="rail-header">
              <p className="section-label">Repertoire ({works.length})</p>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setUploadOpen(true)}
              >
                <Plus size={13} />
                Import
              </button>
            </div>

            <div className="work-list">
              {works.map((w) => {
                const isWorkSelected = activeWork?.id === w.id;
                return (
                  <div key={w.id} className={`work-card ${isWorkSelected ? "active" : ""}`}>
                    <button
                      type="button"
                      className="work-card-trigger"
                      onClick={() => handleSelectWork(w)}
                    >
                      <span className="work-item-title">{w.title}</span>
                      <span className="work-item-meta">
                        <span>{w.composer}</span>
                        <span className="mono">{w.editions[0]?.measureCount ?? 0}m</span>
                      </span>
                    </button>
                    {w.editions.length > 0 && (
                      <div className="edition-chip-row">
                        {w.editions.map((ed) => (
                          <button
                            key={ed.id}
                            type="button"
                            className={`edition-chip ${
                              activeEdition?.id === ed.id ? "active" : ""
                            }`}
                            onClick={() => handleSelectWork(w, ed.id)}
                          >
                            {ed.label}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {sessions.length > 0 && (
              <div
                style={{
                  marginTop: "auto",
                  paddingTop: 12,
                  borderTop: "1px solid var(--border-hairline)",
                }}
              >
                <p className="section-label" style={{ marginBottom: 8 }}>
                  Recent Takes
                </p>
                <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  {sessions.slice(0, 5).map((s) => (
                    <button
                      key={s.id}
                      type="button"
                      className={`work-item ${activeSession?.id === s.id ? "active" : ""}`}
                      style={{ padding: "7px 9px" }}
                      onClick={() => handleSelectSession(s)}
                    >
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                          fontSize: 12.5,
                        }}
                      >
                        <span
                          style={{
                            fontWeight: 500,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {s.workTitle}
                        </span>
                        <span className={`badge badge-${scoreTone(s.overallScore)} mono`}>
                          {Math.round(s.overallScore)}
                        </span>
                      </div>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </aside>

          {/* Center Score & Capture Stage */}
          <section className="stage-center">
            {activeWork && activeEdition ? (
              <>
                <div className="piece-header">
                  <div style={{ flex: "1 1 280px", minWidth: 0 }}>
                    <h2 className="piece-title">{activeWork.title}</h2>
                    <div className="piece-subtitle">
                      <span>{activeWork.composer}</span>
                      <span>·</span>
                      <span className="mono">{activeEdition.keySignature}</span>
                      <span>·</span>
                      <span className="mono">{activeEdition.timeSignature}</span>
                      <span>·</span>
                      <span className="mono">{Math.round(activeEdition.tempoBpm)} BPM</span>
                    </div>
                  </div>

                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                    <select
                      aria-label="Genre evaluation profile"
                      className="select"
                      style={{ width: "auto", padding: "6px 10px", fontSize: 12.5 }}
                      value={genreOverride}
                      onChange={(e) => setGenreOverride(e.target.value as GenreProfile)}
                    >
                      {GENRE_PROFILES.map((g) => (
                        <option key={g.id} value={g.id}>
                          {g.label} Profile
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                {/* Capture Action Bar */}
                <div className="capture-toolbar">
                  <div className="capture-actions">
                    <button
                      type="button"
                      className={`btn ${capture.isRecordingMic ? "btn-record" : "btn-primary"}`}
                      onClick={handleMicToggle}
                      disabled={analyzing || capture.isRecordingMidi}
                    >
                      {capture.isRecordingMic ? <Square size={14} /> : <Mic size={14} />}
                      {capture.isRecordingMic
                        ? `Stop Mic (${formatClock(capture.elapsedSec)})`
                        : "Record Mic"}
                    </button>

                    <button
                      type="button"
                      className={`btn ${capture.isRecordingMidi ? "btn-record" : ""}`}
                      onClick={handleMidiToggle}
                      disabled={analyzing || capture.isRecordingMic}
                      title={
                        capture.midiInputs.length > 0
                          ? `Connected MIDI: ${capture.midiInputs.join(", ")}`
                          : "Connect USB or Bluetooth MIDI piano"
                      }
                    >
                      {capture.isRecordingMidi ? <Square size={14} /> : <Keyboard size={14} />}
                      {capture.isRecordingMidi
                        ? `Stop MIDI (${capture.midiEventCount} ev)`
                        : capture.midiInputs.length > 0
                        ? "Record MIDI"
                        : "MIDI"}
                    </button>

                    <button
                      type="button"
                      className="btn"
                      onClick={() => audioFileInputRef.current?.click()}
                      disabled={analyzing || capture.isRecordingMic}
                    >
                      <FileAudio size={14} />
                      Upload Audio / MIDI
                    </button>
                    <input
                      ref={audioFileInputRef}
                      type="file"
                      accept=".wav,.webm,.mp3,.m4a,.ogg,.mid,.midi"
                      style={{ display: "none" }}
                      onChange={(e) => {
                        const f = e.target.files?.[0];
                        if (f) void handleAudioFileUpload(f);
                        e.target.value = "";
                      }}
                    />

                    <div
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        flexWrap: "wrap",
                        gap: 4,
                        maxWidth: "100%",
                      }}
                    >
                      <select
                        aria-label="Demo take scenario"
                        className="select"
                        style={{ width: "auto", maxWidth: "100%", padding: "6px 9px", fontSize: 12.5 }}
                        value={demoScenario}
                        onChange={(e) =>
                          setDemoScenario(
                            e.target.value as
                              | "expressive"
                              | "flat_dynamics"
                              | "blurred_pedal"
                              | "wrong_notes"
                          )
                        }
                      >
                        <option value="expressive">Demo: Expressive Take</option>
                        <option value="flat_dynamics">Demo: Flat Dynamics</option>
                        <option value="blurred_pedal">Demo: Blurred Pedal</option>
                        <option value="wrong_notes">Demo: Wrong Notes</option>
                      </select>
                      <button
                        type="button"
                        className="btn"
                        onClick={handleDemoTake}
                        disabled={analyzing}
                      >
                        {analyzing ? (
                          <Loader2 size={14} className="spin" />
                        ) : (
                          <Sparkles size={14} />
                        )}
                        {analyzing ? "Analyzing..." : "Run Demo"}
                      </button>
                    </div>
                  </div>

                  <span className="capture-note">
                    <ShieldCheck size={14} color="var(--tone-good)" />
                    Mic quality ignored · Relative dynamics active
                  </span>
                </div>

                {studioNotice && (
                  <div className="alert-banner info">
                    <span>{studioNotice}</span>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => setStudioNotice(null)}
                    >
                      Dismiss
                    </button>
                  </div>
                )}

                {/* Engraved Vector Sheet Music + Overlays + Live Playhead + Measure Heatmap */}
                <ScoreViewer
                  edition={activeEdition}
                  musicXml={musicXml}
                  loadingXml={loadingXml}
                  defaultZoom={settings.sheet.defaultZoom}
                  measureBreakdown={currentReport?.measureBreakdown ?? []}
                  previewTimings={previewPlan?.measureTimings ?? []}
                  playingMeasure={playingMeasure}
                  selectedMeasure={selectedMeasure}
                  onSelectMeasure={handleJumpToMeasure}
                  onSeekPreviewMeasure={handleSeekPreviewMeasure}
                  showHeatmap={showHeatmap}
                  onToggleHeatmap={() => setShowHeatmap((v) => !v)}
                  onToggleOverlay={handleToggleOverlay}
                  onOverlayItemStatus={handleOverlayItemStatus}
                  onAcceptAllOverlayItems={(ovId) => void handleAcceptAllOverlayItems(ovId)}
                  onAutoAnnotate={() => void handleAutoAnnotateInStudio()}
                  autoAnnotating={autoAnnotating}
                  onAskAiMeasure={(m) => {
                    setAiPanelOpen(true);
                    setAiPromptSeed({
                      nonce: Date.now(),
                      measure: m,
                      prompt: `Explain m.${m} — harmony, pedaling, and phrasing tips.`,
                    });
                  }}
                />

                {/* Section Drill Loop + WebAudio Metronome (works for BOTH Take & Sheet Preview!) */}
                <SectionDrillBar
                  measureBreakdown={drillBarTimings}
                  weakestSection={currentReport?.weakestSection ?? null}
                  defaultBpm={activeEdition.tempoBpm}
                  timeSignature={activeEdition.timeSignature}
                  metronomeVolume={settings.audio.metronomeVolume}
                  loopEnabled={loopEnabled}
                  loopStartMeasure={loopStartMeasure}
                  loopEndMeasure={loopEndMeasure}
                  onChangeLoop={(enabled, startM, endM, autoPlay) => {
                    setLoopEnabled(enabled);
                    setLoopStartMeasure(startM);
                    setLoopEndMeasure(endM);
                    if (enabled && drillBarTimings.length > 0 && audioRef.current) {
                      const startBar = drillBarTimings.find((m) => m.measure === startM);
                      if (startBar) {
                        seekAudioSafely(startBar.startSec, Boolean(autoPlay));
                      }
                    }
                  }}
                />

                {/* Audio Playback Transport (A/B: User Take vs Expressive Sheet Preview) */}
                {(activeSession?.audioUrl || activeEdition) && (
                  <div className="transport-bar">
                    <audio
                      ref={audioRef}
                      src={
                        isTakeAudioActive && activeSession?.audioUrl
                          ? activeSession.audioUrl
                          : getEditionReferenceAudioUrl(activeEdition.id, {
                              hands: previewHands,
                              applyOverlays: previewApplyOverlays,
                              revision: `${previewRevision}-${activeOverlayHash}`,
                            })
                      }
                      onPlay={() => setIsPlaying(true)}
                      onPause={() => setIsPlaying(false)}
                      onError={() => setIsPlaying(false)}
                      onTimeUpdate={(e) => {
                        const cur = e.currentTarget.currentTime;
                        setPlayTime(cur);
                        if (loopEnabled && drillBarTimings.length > 0) {
                          const startBar = drillBarTimings.find(
                            (m) => m.measure === loopStartMeasure
                          );
                          const endBar = drillBarTimings.find(
                            (m) => m.measure === loopEndMeasure
                          );
                          if (startBar && endBar && cur >= endBar.endSec) {
                            e.currentTarget.currentTime = startBar.startSec;
                            setPlayTime(startBar.startSec);
                          }
                        }
                      }}
                      onLoadedMetadata={(e) => {
                        const el = e.currentTarget;
                        el.playbackRate = playbackRate;
                        setAudioDuration(el.duration || 0);
                        if (pendingSeekRef.current) {
                          const { timeSec, autoPlay } = pendingSeekRef.current;
                          pendingSeekRef.current = null;
                          el.currentTime = Math.min(Math.max(0, timeSec), el.duration || timeSec);
                          setPlayTime(el.currentTime);
                          if (autoPlay) {
                            void el.play().then(() => setIsPlaying(true)).catch(() => {});
                          }
                        }
                      }}
                      onEnded={(e) => {
                        if (loopEnabled && drillBarTimings.length > 0) {
                          const startBar = drillBarTimings.find(
                            (m) => m.measure === loopStartMeasure
                          );
                          if (startBar) {
                            e.currentTarget.currentTime = startBar.startSec;
                            setPlayTime(startBar.startSec);
                            void e.currentTarget
                              .play()
                              .then(() => setIsPlaying(true))
                              .catch(() => setIsPlaying(false));
                            return;
                          }
                        }
                        setIsPlaying(false);
                      }}
                    />
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={handleTogglePlayback}
                    >
                      {isPlaying ? <Pause size={14} /> : <Play size={14} />}
                      {isPlaying
                        ? "Pause"
                        : isTakeAudioActive
                        ? "Replay Take"
                        : "Preview Sheet"}
                    </button>

                    <div className="ab-audio-toggle" role="group" aria-label="A/B audio source">
                      <button
                        type="button"
                        aria-pressed={isTakeAudioActive}
                        className={`ab-audio-btn ${isTakeAudioActive ? "active" : ""}`}
                        disabled={!activeSession?.audioUrl}
                        onClick={() => {
                          setAudioSourceMode("take");
                          resetAudioTransport();
                        }}
                      >
                        A · My Take
                      </button>
                      <button
                        type="button"
                        aria-pressed={!isTakeAudioActive}
                        className={`ab-audio-btn ${!isTakeAudioActive ? "active" : ""}`}
                        onClick={() => {
                          setAudioSourceMode("reference");
                          resetAudioTransport();
                        }}
                      >
                        B · Preview
                      </button>
                    </div>

                    {!isTakeAudioActive && (
                      <>
                        <div className="ab-audio-toggle" role="group" aria-label="Preview hands">
                          {(["both", "right", "left"] as const).map((h) => (
                            <button
                              key={h}
                              type="button"
                              aria-pressed={previewHands === h}
                              className={`ab-audio-btn ${previewHands === h ? "active" : ""}`}
                              onClick={() => {
                                setPreviewHands(h);
                                resetAudioTransport();
                              }}
                            >
                              {h === "both" ? "Both" : h === "right" ? "RH" : "LH"}
                            </button>
                          ))}
                        </div>
                        <button
                          type="button"
                          aria-pressed={previewApplyOverlays}
                          className={`toggle-chip ${previewApplyOverlays ? "active" : ""}`}
                          onClick={() => {
                            setPreviewApplyOverlays((v) => !v);
                            resetAudioTransport();
                          }}
                          title="Toggle hearing proposed AI Pedal, Dynamics, and Rubato overlays vs raw sheet only"
                        >
                          {previewApplyOverlays
                            ? `AI Pedal/Dyn ON${
                                previewPlan && previewPlan.usedOverlayPedals > 0
                                  ? ` (+${previewPlan.usedOverlayPedals})`
                                  : ""
                              }`
                            : "Raw Score"}
                        </button>
                      </>
                    )}

                    {livePreviewBar && !isTakeAudioActive && (
                      <span className="live-preview-pill mono">
                        m.{livePreviewBar.measure} · {livePreviewBar.harmonyLabel || "—"} ·{" "}
                        {livePreviewBar.expectedDynamic || "mf"}
                        {livePreviewBar.pedalActive && (
                          <span className="live-pedal-lamp">Ped.</span>
                        )}
                      </span>
                    )}

                    <span className="mono" style={{ fontSize: 12, color: "var(--ink-secondary)" }}>
                      {formatClock(playTime)} /{" "}
                      {formatClock(
                        audioDuration ||
                          (isTakeAudioActive && activeSession
                            ? activeSession.durationSec
                            : previewPlan?.durationSec || 0)
                      )}
                    </span>

                    <input
                      type="range"
                      className="transport-scrubber"
                      min={0}
                      max={Math.max(
                        0.1,
                        audioDuration ||
                          (isTakeAudioActive && activeSession
                            ? activeSession.durationSec
                            : previewPlan?.durationSec || 1)
                      )}
                      step={0.05}
                      value={playTime}
                      aria-label="Seek audio playback"
                      onChange={(e) => {
                        const t = Number(e.target.value);
                        setPlayTime(t);
                        if (audioRef.current) audioRef.current.currentTime = t;
                      }}
                    />

                    <div style={{ display: "inline-flex", gap: 4 }}>
                      {[0.7, 0.85, 1.0].map((rate) => (
                        <button
                          key={rate}
                          type="button"
                          className={`toggle-chip mono ${playbackRate === rate ? "active" : ""}`}
                          onClick={() => setPlaybackRate(rate)}
                        >
                          {rate}x
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </>
            ) : (
              <div className="empty-state">
                <p>No sheet music in library yet. Import a MusicXML or MIDI file to begin.</p>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => setUploadOpen(true)}
                >
                  <Plus size={14} />
                  Import Sheet Music
                </button>
              </div>
            )}
          </section>

          {/* Right Analysis Inspector */}
          <AnalysisInspector
            report={currentReport}
            selectedMeasure={selectedMeasure}
            onJumpToMeasure={handleJumpToMeasure}
            onRunByokCoach={handleRunByokCoach}
            coachingLoading={coachingLoading}
            coachingError={coachingError}
            byokConfigured={byokConfigured}
            onOpenSettings={() => {
              setSettingsInitialTab("ai");
              setSettingsOpen(true);
            }}
          />
        </main>
      )}

      {/* VIEW 2: SHEET STUDIO (Library, Audio Refinement & Quality Judge, Audio-to-Sheet, Open Catalog) */}
      {view === "library" && (
        <SheetStudioView
          works={works}
          activeEditionId={activeEdition?.id ?? ""}
          externalTabSeed={sheetTabSeed}
          onOpenUpload={() => setUploadOpen(true)}
          onPracticeEdition={(work, editionId) => {
            handleSelectWork(work, editionId);
            setView("studio");
          }}
          onDeleteWork={(workId, title) => void handleDeleteWork(workId, title)}
          onRefreshWorks={async (nextWorkId, nextEdId) => {
            const refreshed = await fetchWorks();
            setWorks(refreshed);
            if (nextWorkId) {
              const found = refreshed.find((w) => w.id === nextWorkId);
              if (found) {
                const resolvedEdId = nextEdId || found.editions[0]?.id || "";
                setSelectedWorkId(found.id);
                setGenreOverride(found.genreProfile);
                setSelectedEditionId(resolvedEdId);
                setSelectedMeasure(null);
                setCoachingError(null);
                resetAudioTransport();
                const matchingSession =
                  sessions.find((s) => s.editionId === resolvedEdId) ?? null;
                setActiveSession(matchingSession);
                syncLoopFromSession(matchingSession);
              }
            }
          }}
          onOverlayItemStatus={handleOverlayItemStatus}
        />
      )}

      {/* VIEW 3: PRACTICE PROGRESS */}
      {view === "progress" && (
        <main className="page-container">
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "flex-end",
              justifyContent: "space-between",
              gap: 14,
            }}
          >
            <div>
              <h2 className="page-title">Practice History</h2>
              <p style={{ margin: "4px 0 0", color: "var(--ink-secondary)" }}>
                Track pitch fidelity, dynamic contrast, and sustain pedal clarity across sessions.
              </p>
            </div>
            <select
              aria-label="Filter progress by piece"
              className="select"
              style={{ width: "auto", minWidth: 200, maxWidth: "100%" }}
              value={trendsEditionFilter}
              onChange={async (e) => {
                const edId = e.target.value;
                setTrendsEditionFilter(edId);
                try {
                  const filtered = await fetchPracticeTrends(edId || undefined);
                  setTrends(filtered);
                } catch {
                  // ignore
                }
              }}
            >
              <option value="">All Repertoire Pieces</option>
              {works.flatMap((w) =>
                w.editions.map((ed) => (
                  <option key={ed.id} value={ed.id}>
                    {w.title} — {ed.label}
                  </option>
                ))
              )}
            </select>
          </div>

          {trends && trends.summary.totalSessions > 0 && (
            <>
              <div className="kpi-row">
                <div className="surface-panel" style={{ padding: 16 }}>
                  <div className="section-label">Total Sessions</div>
                  <div className="mono" style={{ fontSize: 28, fontWeight: 600, marginTop: 4 }}>
                    {trends.summary.totalSessions}
                  </div>
                </div>
                <div className="surface-panel" style={{ padding: 16 }}>
                  <div className="section-label">Average Score</div>
                  <div className="mono" style={{ fontSize: 28, fontWeight: 600, marginTop: 4 }}>
                    {Math.round(trends.summary.averageOverall)}
                  </div>
                </div>
                <div className="surface-panel" style={{ padding: 16 }}>
                  <div className="section-label">Latest Take</div>
                  <div className="mono" style={{ fontSize: 28, fontWeight: 600, marginTop: 4 }}>
                    {Math.round(trends.summary.latestOverall)}
                  </div>
                </div>
                <div className="surface-panel" style={{ padding: 16 }}>
                  <div className="section-label">Progress Delta</div>
                  <div
                    className="mono"
                    style={{
                      fontSize: 28,
                      fontWeight: 600,
                      marginTop: 4,
                      color:
                        trends.summary.deltaOverall >= 0
                          ? "var(--tone-good)"
                          : "var(--tone-bad)",
                    }}
                  >
                    {trends.summary.deltaOverall >= 0 ? "+" : ""}
                    {trends.summary.deltaOverall}
                  </div>
                </div>
              </div>

              <ProgressTrendChart points={trends.points} />
            </>
          )}

          {sessions.length === 0 ? (
            <div className="surface-panel empty-state">
              <p>
                No practice sessions recorded yet. Open Practice Studio to record or run a Demo
                Take.
              </p>
              <button type="button" className="btn btn-primary" onClick={() => setView("studio")}>
                Go to Practice Studio
              </button>
            </div>
          ) : (
            <div className="surface-panel" style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", textAlign: "left" }}>
                <thead>
                  <tr
                    style={{
                      borderBottom: "1px solid var(--border-hairline)",
                      fontSize: 12,
                      color: "var(--ink-muted)",
                    }}
                  >
                    <th style={{ padding: "8px 10px" }}>Piece</th>
                    <th style={{ padding: "8px 10px" }}>Overall</th>
                    <th style={{ padding: "8px 10px" }}>Pitch</th>
                    <th style={{ padding: "8px 10px" }}>Rhythm</th>
                    <th style={{ padding: "8px 10px" }}>Dynamics</th>
                    <th style={{ padding: "8px 10px" }}>Pedal</th>
                    <th style={{ padding: "8px 10px" }}>Source</th>
                    <th style={{ padding: "8px 10px" }}></th>
                  </tr>
                </thead>
                <tbody>
                  {sessions.map((s) => (
                    <tr
                      key={s.id}
                      style={{ borderBottom: "1px solid var(--border-hairline)", fontSize: 13 }}
                    >
                      <td style={{ padding: "10px" }}>
                        <div style={{ fontWeight: 600 }}>{s.workTitle}</div>
                        <div style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                          {s.editionLabel} · {scoreTierLabel(s.overallScore)}
                        </div>
                      </td>
                      <td style={{ padding: "10px" }} className="mono">
                        <span className={`badge badge-${scoreTone(s.overallScore)}`}>
                          {Math.round(s.overallScore)}
                        </span>
                      </td>
                      <td style={{ padding: "10px" }} className="mono">
                        {Math.round(s.scores.pitch ?? 0)}
                      </td>
                      <td style={{ padding: "10px" }} className="mono">
                        {Math.round(s.scores.rhythm ?? 0)}
                      </td>
                      <td style={{ padding: "10px" }} className="mono">
                        {Math.round(s.scores.dynamics ?? 0)}
                      </td>
                      <td style={{ padding: "10px" }} className="mono">
                        {Math.round(s.scores.pedal ?? 0)}
                      </td>
                      <td style={{ padding: "10px", fontSize: 12, color: "var(--ink-secondary)" }}>
                        {inputSourceLabel(s.inputSource)}
                      </td>
                      <td style={{ padding: "10px", textAlign: "right", whiteSpace: "nowrap" }}>
                        <div style={{ display: "inline-flex", gap: 6 }}>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => handleSelectSession(s, true)}
                          >
                            Inspect
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-icon"
                            aria-label="Delete session"
                            onClick={() => void handleDeleteSession(s.id)}
                          >
                            <Trash2 size={14} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </main>
      )}
        </div>

        <AiSidePanel
          open={aiPanelOpen}
          onClose={() => setAiPanelOpen(false)}
          works={works}
          activeWork={activeWork}
          activeEdition={activeEdition}
          selectedMeasure={selectedMeasure}
          activeSession={activeSession}
          settings={settings}
          byokConfigured={byokConfigured}
          externalPromptSeed={aiPromptSeed}
          onOpenAiSettings={() => {
            setSettingsInitialTab("ai");
            setSettingsOpen(true);
          }}
          onJumpToMeasure={handleJumpAiMeasure}
          onExecuteAction={handleExecuteAiAction}
        />
      </div>

      {settingsOpen && (
        <SettingsModal
          settings={settings}
          storageInfo={storageInfo}
          initialTab={settingsInitialTab}
          onSave={handleSaveSettings}
          onClose={() => setSettingsOpen(false)}
        />
      )}

      {uploadOpen && (
        <UploadSheetModal
          settings={settings}
          byokConfigured={byokConfigured}
          onUpload={handleUploadSheet}
          onOmrComplete={handleOmrComplete}
          onClose={() => setUploadOpen(false)}
        />
      )}

      <ShortcutsModal open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
    </div>
  );
}
