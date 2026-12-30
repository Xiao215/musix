import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  AudioWaveform,
  BookOpen,
  Download,
  FileAudio,
  FileMusic,
  Keyboard,
  Loader2,
  Mic,
  Music,
  Plus,
  RefreshCw,
  Settings,
  Sparkles,
  Square,
  X,
} from "lucide-react";
import {
  DEFAULT_APP_SETTINGS,
  getProviderPreset,
  hashOverlayState,
  requestByokCoachingWithStatus,
  type AppSettings,
  type AssistantAction,
  type EditionSummary,
  type GenreProfile,
  type PracticeSessionSummary,
  type PreviewPlan,
  type SettingsTabId,
  type SheetTag,
  type WorkWithEditions,
} from "@musix/music-core";
import {
  analyzeLiveMidi,
  analyzePracticeAudio,
  autoAnnotateSheetEdition,
  deleteWork,
  fetchAuthMe,
  fetchEditionMusicXml,
  fetchEditionPreviewPlan,
  fetchPracticeSessions,
  fetchSettings,
  fetchTags,
  fetchWorks,
  getEditionMusicXmlDownloadUrl,
  getEditionReferenceAudioUrl,
  importCatalogEntry,
  patchPracticeSessionCoach,
  runDemoPracticeTake,
  saveSettings,
  uploadSheetFile,
  type AuthStatus,
  type StorageInfo,
} from "./api/client";
import { AiSidePanel } from "./components/AiSidePanel";
import { AnalysisInspector } from "./components/AnalysisInspector";
import { ScorePlaybackBar } from "./components/ScorePlaybackBar";
import { ScoreViewer } from "./components/ScoreViewer";
import { SettingsModal } from "./components/SettingsModal";
import { SheetStudioView } from "./components/SheetStudioView";
import { TagPicker } from "./components/TagPicker";
import { UploadSheetModal } from "./components/UploadSheetModal";
import { usePracticeCapture } from "./hooks/usePracticeCapture";
import { ConcertPianoPlayer } from "./utils/concertPianoPlayer";
import { isEditableTarget } from "./utils/exportReport";

type PrimaryView = "library" | "import" | "sheet" | "practice";

function formatClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${String(rem).padStart(2, "0")}`;
}

export function App() {
  // Sheet-first architecture: users land in My Sheets (Vault / Backblaze B2),
  // open a piece in full-width Sheet View, and jump into dedicated Practice & Rate when recording.
  const [view, setView] = useState<PrimaryView>("library");
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_APP_SETTINGS);
  const [storageInfo, setStorageInfo] = useState<StorageInfo | null>(null);
  const [authStatus, setAuthStatus] = useState<AuthStatus | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsInitialTab, setSettingsInitialTab] = useState<SettingsTabId>("general");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [scoreFullscreen, setScoreFullscreen] = useState(false);
  const [pendingDeleteWork, setPendingDeleteWork] = useState<{ id: string; title: string } | null>(
    null
  );
  const [deletingWork, setDeletingWork] = useState(false);
  const [aiPanelOpen, setAiPanelOpen] = useState(false);
  const [sheetTabSeed, setSheetTabSeed] = useState<{
    nonce: number;
    tab: "library" | "import";
    importTab?: "catalog" | "video_audio" | "upload";
  } | null>(null);

  const [works, setWorks] = useState<WorkWithEditions[]>([]);
  const [allTags, setAllTags] = useState<SheetTag[]>([]);
  const [selectedTagIds, setSelectedTagIds] = useState<string[]>([]);
  const [selectedWorkId, setSelectedWorkId] = useState<string>("");
  const [selectedEditionId, setSelectedEditionId] = useState<string>("");
  const [genreOverride, setGenreOverride] = useState<GenreProfile>("classical");

  const [loadedXml, setLoadedXml] = useState<{ editionId: string; xml: string } | null>(null);
  const [loadingXml, setLoadingXml] = useState(false);
  const [sessions, setSessions] = useState<PracticeSessionSummary[]>([]);
  const [activeSession, setActiveSession] = useState<PracticeSessionSummary | null>(null);
  const [selectedMeasure, setSelectedMeasure] = useState<number | null>(null);
  const [scoreZoom, setScoreZoom] = useState<number>(DEFAULT_APP_SETTINGS.sheet.defaultZoom);

  // Section Drill Loop state (controlled by AI agent actions when requested)
  const [loopEnabled, setLoopEnabled] = useState(false);
  const [loopStartMeasure, setLoopStartMeasure] = useState(1);
  const [loopEndMeasure, setLoopEndMeasure] = useState(4);

  const [analyzing, setAnalyzing] = useState(false);
  const [coachingLoading, setCoachingLoading] = useState(false);
  const [coachingError, setCoachingError] = useState<string | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);

  // Audio playback state:
  // - Reference / Sheet Preview uses ConcertPianoPlayer (real multi-sampled Concert Grand via smplr)
  //   with automatic fallback to backend WAV (<audio>) if offline/unsupported.
  // - Practice "My Take" uses <audio> element streaming the recorded take.
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const concertPlayerRef = useRef<ConcertPianoPlayer | null>(null);
  const [concertSamplerFailed, setConcertSamplerFailed] = useState(false);
  const [audioSourceMode, setAudioSourceMode] = useState<"take" | "reference">("reference");
  const [isPlaying, setIsPlaying] = useState(false);
  const [audioLoading, setAudioLoading] = useState(false);
  const [audioError, setAudioError] = useState<string | null>(null);
  const [playTime, setPlayTime] = useState(0);
  const [audioDuration, setAudioDuration] = useState(0);
  const [playbackRate, setPlaybackRate] = useState(1.0);

  const audioFileInputRef = useRef<HTMLInputElement | null>(null);
  const capture = usePracticeCapture(settings);

  // Initialize Concert Grand Piano engine once
  useEffect(() => {
    const player = new ConcertPianoPlayer();
    player.setCallbacks({
      onTimeUpdate: (sec) => setPlayTime(sec),
      onEnded: () => setIsPlaying(false),
    });
    concertPlayerRef.current = player;
    return () => {
      player.dispose();
      concertPlayerRef.current = null;
    };
  }, []);

  const resetAudioTransport = useCallback(() => {
    concertPlayerRef.current?.stop();
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
    }
    setIsPlaying(false);
    setAudioLoading(false);
    setAudioError(null);
    setPlayTime(0);
    setAudioDuration(0);
  }, []);

  const loadInitialData = useCallback(async () => {
    try {
      const [settingsRes, worksList, tagsList, allSessions, authRes] = await Promise.all([
        fetchSettings(),
        fetchWorks(),
        fetchTags().catch(() => []),
        fetchPracticeSessions(),
        fetchAuthMe().catch(() => null),
      ]);
      setSettings(settingsRes.settings);
      setStorageInfo(settingsRes.storageInfo);
      if (authRes) setAuthStatus(authRes);
      setScoreZoom(settingsRes.settings.sheet.defaultZoom);
      setWorks(worksList);
      setAllTags(tagsList);
      setSessions(allSessions);
      if (worksList.length > 0) {
        const firstWork = worksList[0];
        setSelectedWorkId((prev) => prev || firstWork.id);
        setGenreOverride(firstWork.genreProfile);
        if (firstWork.editions[0]) {
          setSelectedEditionId((prev) => prev || firstWork.editions[0].id);
          const matching = allSessions.find((s) => s.editionId === firstWork.editions[0].id) ?? null;
          setActiveSession((prev) => prev ?? matching);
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

  const activeEditionIdForFetch = activeEdition?.id ?? "";
  const activeOverlayHash = useMemo(
    () => hashOverlayState(activeEdition?.overlays ?? []),
    [activeEdition?.overlays]
  );

  const [previewPlan, setPreviewPlan] = useState<PreviewPlan | null>(null);
  const [previewRevision, setPreviewRevision] = useState(0);
  const [studioNotice, setStudioNotice] = useState<string | null>(null);

  const adjustScoreZoom = useCallback((delta: number) => {
    setScoreZoom((prev) => Math.max(0.55, Math.min(1.5, Math.round((prev + delta) * 100) / 100)));
  }, []);

  const musicXml =
    loadedXml && activeEdition && loadedXml.editionId === activeEdition.id
      ? loadedXml.xml
      : null;

  useEffect(() => {
    setStudioNotice(null);
    if (!activeEditionIdForFetch) {
      setLoadedXml(null);
      return;
    }
    let cancelled = false;
    setLoadingXml(true);
    setLoadedXml((prev) => (prev?.editionId === activeEditionIdForFetch ? prev : null));
    fetchEditionMusicXml(activeEditionIdForFetch)
      .then((xml) => {
        if (!cancelled) {
          setLoadedXml({ editionId: activeEditionIdForFetch, xml });
          setBannerError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setLoadedXml(null);
          setBannerError(err instanceof Error ? err.message : "Failed to load score.");
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingXml(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeEditionIdForFetch, previewRevision]);

  useEffect(() => {
    if (!activeEditionIdForFetch) {
      setPreviewPlan(null);
      concertPlayerRef.current?.loadPlan(null);
      return;
    }
    let cancelled = false;
    setPreviewPlan((prev) => (prev?.editionId === activeEditionIdForFetch ? prev : null));
    fetchEditionPreviewPlan(activeEditionIdForFetch, {
      hands: "both",
      applyOverlays: true,
    })
      .then((plan) => {
        if (!cancelled) {
          setPreviewPlan(plan);
          concertPlayerRef.current?.loadPlan(plan);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setPreviewPlan(null);
          concertPlayerRef.current?.loadPlan(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeEditionIdForFetch, activeOverlayHash, previewRevision]);

  const pendingSeekRef = useRef<{ timeSec: number; autoPlay: boolean } | null>(null);

  // In Sheet View we always audition the piece reference (Concert Grand);
  // in Practice & Rate we support A/B switching between My Take and Concert Grand.
  const isTakeAudioActive =
    view === "practice" && audioSourceMode === "take" && Boolean(activeSession?.audioUrl);

  const useGrandSampler =
    !isTakeAudioActive &&
    !concertSamplerFailed &&
    Boolean(previewPlan?.notes && previewPlan.notes.length > 0);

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

  // Unified bar timings for playback/looping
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

  // Stop audio when switching primary views
  useEffect(() => {
    concertPlayerRef.current?.stop();
    if (audioRef.current) {
      audioRef.current.pause();
    }
    setIsPlaying(false);
    setAudioLoading(false);
    if (view !== "sheet" && view !== "practice") {
      setScoreFullscreen(false);
      setPlayTime(0);
    }
  }, [view]);

  // Sync playback rate across both engines
  useEffect(() => {
    concertPlayerRef.current?.setPlaybackRate(playbackRate);
    if (audioRef.current) {
      audioRef.current.playbackRate = playbackRate;
    }
  }, [playbackRate, audioSourceMode, activeEditionIdForFetch, activeSession?.audioUrl]);

  // Sync loop region to Concert Grand scheduler
  useEffect(() => {
    const startBar = drillBarTimings.find((m) => m.measure === loopStartMeasure);
    const endBar = drillBarTimings.find((m) => m.measure === loopEndMeasure);
    if (loopEnabled && startBar && endBar && endBar.endSec > startBar.startSec) {
      concertPlayerRef.current?.setLoop(true, startBar.startSec, endBar.endSec);
    } else {
      concertPlayerRef.current?.setLoop(false, 0, 0);
    }
  }, [loopEnabled, loopStartMeasure, loopEndMeasure, drillBarTimings]);

  // Reset playing state cleanly whenever preview overlay parameters change mid-playback
  useEffect(() => {
    if (!isTakeAudioActive) {
      concertPlayerRef.current?.stop();
      setIsPlaying(false);
      setPlayTime(0);
    }
  }, [activeOverlayHash, previewRevision, isTakeAudioActive]);

  const seekHtmlAudioSafely = useCallback(
    (targetSec: number, autoPlay: boolean) => {
      const el = audioRef.current;
      if (!el) return;
      setAudioError(null);
      const clamped = Math.max(0, targetSec);
      if (el.readyState < 1 || el.error) {
        pendingSeekRef.current = { timeSec: clamped, autoPlay };
        setAudioLoading(true);
        el.load();
        return;
      }
      const maxDur = Number.isFinite(el.duration) && el.duration > 0 ? el.duration : clamped;
      el.currentTime = Math.min(clamped, maxDur);
      setPlayTime(el.currentTime);
      if (autoPlay) {
        el.playbackRate = playbackRate;
        setAudioLoading(true);
        void el
          .play()
          .then(() => {
            setIsPlaying(true);
            setAudioLoading(false);
          })
          .catch((err) => {
            setIsPlaying(false);
            setAudioLoading(false);
            setAudioError(
              err instanceof Error
                ? `Playback blocked or failed: ${err.message}`
                : "Unable to start audio playback."
            );
          });
      }
    },
    [playbackRate]
  );

  const playGrandAt = useCallback(
    async (targetSec?: number) => {
      const player = concertPlayerRef.current;
      if (!player || !previewPlan?.notes?.length) {
        seekHtmlAudioSafely(targetSec ?? playTime, true);
        return;
      }
      if (audioRef.current && !audioRef.current.paused) {
        audioRef.current.pause();
      }
      setAudioError(null);
      if (!player.isLoaded()) {
        setAudioLoading(true);
      }
      player.setPlaybackRate(playbackRate);
      const ok = await player.play(targetSec);
      setAudioLoading(false);
      if (ok) {
        setAudioDuration(player.getDuration());
        setIsPlaying(true);
      } else {
        // Automatic graceful fallback to upgraded backend WAV synth
        setConcertSamplerFailed(true);
        seekHtmlAudioSafely(targetSec ?? playTime, true);
      }
    },
    [playTime, playbackRate, previewPlan?.notes?.length, seekHtmlAudioSafely]
  );

  const handleTogglePlayback = useCallback(() => {
    setAudioError(null);
    if (useGrandSampler) {
      const player = concertPlayerRef.current;
      if (!player) return;
      if (isPlaying || player.isPlaying()) {
        player.pause();
        setIsPlaying(false);
        setAudioLoading(false);
      } else {
        void playGrandAt(playTime);
      }
      return;
    }

    const el = audioRef.current;
    if (!el) return;
    if (el.paused) {
      el.playbackRate = playbackRate;
      if (el.error || el.networkState === HTMLMediaElement.NETWORK_NO_SOURCE) {
        pendingSeekRef.current = { timeSec: playTime, autoPlay: true };
        setAudioLoading(true);
        el.load();
        return;
      }
      setAudioLoading(el.readyState < 3);
      void el
        .play()
        .then(() => {
          setIsPlaying(true);
          setAudioLoading(false);
        })
        .catch((err) => {
          setIsPlaying(false);
          setAudioLoading(false);
          const msg = err instanceof Error ? err.message : String(err);
          setAudioError(
            /abort/i.test(msg)
              ? null
              : "Could not play audio preview. Verify the Musix backend is running, then click Retry."
          );
        });
    } else {
      el.pause();
      setIsPlaying(false);
      setAudioLoading(false);
    }
  }, [isPlaying, playGrandAt, playTime, playbackRate, useGrandSampler]);

  const handleScrub = useCallback(
    (targetSec: number) => {
      const clamped = Math.max(0, targetSec);
      setPlayTime(clamped);
      if (useGrandSampler) {
        concertPlayerRef.current?.seek(clamped);
      } else if (audioRef.current) {
        audioRef.current.currentTime = clamped;
      }
    },
    [useGrandSampler]
  );

  const handleSeekPreviewMeasure = useCallback(
    (measure: number, startSec: number) => {
      setSelectedMeasure(measure);
      const targetSec = Math.max(0, startSec);
      if (view === "practice" && audioSourceMode === "take" && activeSession?.audioUrl) {
        setAudioSourceMode("reference");
      }
      if (!concertSamplerFailed && previewPlan?.notes?.length) {
        void playGrandAt(targetSec);
        return;
      }
      if (audioSourceMode === "take" && activeSession?.audioUrl) {
        pendingSeekRef.current = { timeSec: targetSec, autoPlay: true };
        setAudioSourceMode("reference");
        return;
      }
      seekHtmlAudioSafely(targetSec, true);
    },
    [
      activeSession?.audioUrl,
      audioSourceMode,
      concertSamplerFailed,
      playGrandAt,
      previewPlan?.notes?.length,
      seekHtmlAudioSafely,
      view,
    ]
  );

  const handleJumpToMeasure = useCallback(
    (measure: number, startSec?: number) => {
      setSelectedMeasure((prev) => (prev === measure && startSec === undefined ? null : measure));
      if (typeof startSec !== "number") return;
      const targetSec = Math.max(0, startSec);
      if (view === "practice" && activeSession?.audioUrl) {
        concertPlayerRef.current?.stop();
        if (audioSourceMode === "reference") {
          pendingSeekRef.current = { timeSec: targetSec, autoPlay: true };
          setAudioSourceMode("take");
          return;
        }
        seekHtmlAudioSafely(targetSec, true);
        return;
      }
      // In Sheet View or without take audio, play Concert Grand from that measure
      if (!concertSamplerFailed && previewPlan?.notes?.length) {
        void playGrandAt(targetSec);
      } else {
        seekHtmlAudioSafely(targetSec, true);
      }
    },
    [
      activeSession?.audioUrl,
      audioSourceMode,
      concertSamplerFailed,
      playGrandAt,
      previewPlan?.notes?.length,
      seekHtmlAudioSafely,
      view,
    ]
  );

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
    setAudioSourceMode(matchingSession?.audioUrl ? "take" : "reference");
    syncLoopFromSession(matchingSession);
  };

  const handleSaveSettings = async (next: AppSettings) => {
    const res = await saveSettings(next);
    setSettings(res.settings);
    setStorageInfo(res.storageInfo);
    setScoreZoom(res.settings.sheet.defaultZoom);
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
    setView("sheet");
  };

  const handleToggleTagFilter = (tagId: string) => {
    setSelectedTagIds((prev) =>
      prev.includes(tagId) ? prev.filter((id) => id !== tagId) : [...prev, tagId]
    );
  };

  const handleRequestDeleteWork = (workId: string, title: string) => {
    setPendingDeleteWork({ id: workId, title });
  };

  const handleConfirmDeleteWork = async () => {
    if (!pendingDeleteWork) return;
    const { id: workId } = pendingDeleteWork;
    setDeletingWork(true);
    try {
      await deleteWork(workId);
      const [refreshedWorks, refreshedTags, refreshedSessions] = await Promise.all([
        fetchWorks(),
        fetchTags().catch(() => []),
        fetchPracticeSessions(),
      ]);
      setWorks(refreshedWorks);
      setAllTags(refreshedTags);
      setSessions(refreshedSessions);
      if (selectedWorkId === workId) {
        if (refreshedWorks[0]) {
          handleSelectWork(refreshedWorks[0]);
        } else {
          setSelectedWorkId("");
          setSelectedEditionId("");
          setActiveSession(null);
          setLoadedXml(null);
        }
      }
      setPendingDeleteWork(null);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Unable to delete work.");
    } finally {
      setDeletingWork(false);
    }
  };

  const handleOmrComplete = async (workId: string, editionId: string) => {
    const refreshed = await fetchWorks();
    setWorks(refreshed);
    const createdWork = refreshed.find((w) => w.id === workId);
    if (createdWork) {
      handleSelectWork(createdWork, editionId);
      setView("sheet");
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

    const presetMeta = getProviderPreset(settings.ai.providerPreset);
    const canAutoCoach = Boolean(
      settings.ai.autoCoachAfterAnalysis &&
        settings.ai.baseUrl &&
        settings.ai.coachModel &&
        (!presetMeta.needsApiKey || settings.ai.apiKey) &&
        session.report
    );
    if (canAutoCoach && session.report) {
      const targetSessionId = session.id;
      const targetReport = session.report;
      setCoachingLoading(true);
      void requestByokCoachingWithStatus(targetReport, settings)
        .then(({ coach }) => {
          if (coach.source === "byok_llm") {
            void patchPracticeSessionCoach(targetSessionId, coach).catch(() => {});
            setActiveSession((prev) =>
              prev && prev.id === targetSessionId && prev.report
                ? { ...prev, report: { ...prev.report, coach } }
                : prev
            );
            setSessions((prev) =>
              prev.map((s) =>
                s.id === targetSessionId && s.report
                  ? { ...s, report: { ...s.report, coach } }
                  : s
              )
            );
          }
        })
        .catch(() => {})
        .finally(() => setCoachingLoading(false));
    }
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
        scenario: "expressive",
        genreProfile: genreOverride,
      });
      recordCompletedSession(session);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Sample take failed.");
    } finally {
      setAnalyzing(false);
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
      if (coach.source === "byok_llm") {
        void patchPracticeSessionCoach(activeSession.id, coach).catch(() => {});
      }
      setActiveSession((prev) =>
        prev && prev.report ? { ...prev, report: { ...prev.report, coach } } : prev
      );
      setSessions((prev) =>
        prev.map((s) =>
          s.id === activeSession.id && s.report
            ? { ...s, report: { ...s.report, coach } }
            : s
        )
      );
    } finally {
      setCoachingLoading(false);
    }
  };

  const handleJumpAiMeasure = (measure: number, editionId?: string) => {
    const switching = Boolean(editionId && editionId !== activeEdition?.id);
    if (switching && editionId) {
      const targetWork = works.find((w) => w.editions.some((e) => e.id === editionId));
      if (targetWork) {
        handleSelectWork(targetWork, editionId);
      }
    }
    const targetView = view === "practice" ? "practice" : "sheet";
    setView(targetView);

    if (targetView === "practice" && isTakeAudioActive && activeSession?.audioUrl && !switching) {
      const takeBar = activeSession?.report?.measureBreakdown?.find((m) => m.measure === measure);
      if (takeBar) {
        handleJumpToMeasure(measure, takeBar.startSec);
        return;
      }
    }
    const prevBar = !switching
      ? previewPlan?.measureTimings?.find((m) => m.measure === measure)
      : undefined;
    if (prevBar) {
      handleSeekPreviewMeasure(measure, prevBar.startSec);
    } else {
      setSelectedMeasure(measure);
    }
  };

  const handleExecuteAiAction = (action: AssistantAction) => {
    const targetEdId = action.editionId || activeEdition?.id;
    if (action.kind === "open_refine") {
      setSheetTabSeed({
        nonce: Date.now(),
        tab: "import",
        importTab: "catalog",
      });
      setView("import");
      return;
    }
    if (action.kind === "auto_annotate") {
      if (targetEdId && targetEdId !== activeEdition?.id) {
        const targetWork = works.find((w) => w.editions.some((e) => e.id === targetEdId));
        if (targetWork) {
          handleSelectWork(targetWork, targetEdId);
        }
      }
      setView("sheet");
      if (targetEdId) {
        void (async () => {
          setBannerError(null);
          try {
            const targetWork = works.find((w) => w.editions.some((e) => e.id === targetEdId));
            await autoAnnotateSheetEdition(
              targetEdId,
              targetWork?.genreProfile ?? genreOverride
            );
            const refreshed = await fetchWorks();
            setWorks(refreshed);
            setAudioSourceMode("reference");
            setPreviewRevision((v) => v + 1);
          } catch (err) {
            setBannerError(err instanceof Error ? err.message : "Auto-annotation failed.");
          }
        })();
      }
      return;
    }
    if (action.kind === "import_catalog" && action.catalogId) {
      const catId = action.catalogId;
      void (async () => {
        setBannerError(null);
        try {
          const res = await importCatalogEntry(catId);
          const refreshed = await fetchWorks();
          setWorks(refreshed);
          const importedWork = refreshed.find((w) => w.id === res.work.id) ?? res.work;
          handleSelectWork(importedWork, res.edition.id);
          setView("sheet");
          setStudioNotice(
            res.alreadyImported
              ? `"${importedWork.title}" is already in your vault — opened in Sheet View.`
              : `Imported "${importedWork.title}" into your Sheet Vault.`
          );
        } catch (err) {
          setBannerError(err instanceof Error ? err.message : "Failed to import catalog piece.");
        }
      })();
      return;
    }
    if (action.kind === "preview_measure" && action.measure !== undefined) {
      setAudioSourceMode("reference");
      handleJumpAiMeasure(action.measure, action.editionId);
      return;
    }
    if (action.kind === "jump_measure" && action.measure !== undefined) {
      handleJumpAiMeasure(action.measure, action.editionId);
      return;
    }
    if (action.kind === "set_loop" && action.measure !== undefined) {
      const switchedEdition = Boolean(targetEdId && targetEdId !== activeEdition?.id);
      if (switchedEdition && targetEdId) {
        const targetWork = works.find((w) => w.editions.some((e) => e.id === targetEdId));
        if (targetWork) {
          handleSelectWork(targetWork, targetEdId);
        }
      }
      if (view !== "sheet" && view !== "practice") {
        setView("sheet");
      }
      const startM = action.measure;
      const endM = Math.max(startM, action.endMeasure ?? startM);
      setLoopEnabled(true);
      setLoopStartMeasure(startM);
      setLoopEndMeasure(endM);
      setSelectedMeasure(startM);
      if (!switchedEdition) {
        const bar = drillBarTimings.find((m) => m.measure === startM);
        if (bar) {
          if (useGrandSampler) {
            void playGrandAt(bar.startSec);
          } else {
            seekHtmlAudioSafely(bar.startSec, true);
          }
        }
      }
    }
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (settingsOpen || uploadOpen) return;

      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && (e.key === "i" || e.key === "I")) {
        e.preventDefault();
        setAiPanelOpen((v) => !v);
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "Escape") {
        if (pendingDeleteWork) {
          setPendingDeleteWork(null);
        } else if (scoreFullscreen) {
          setScoreFullscreen(false);
        } else if (aiPanelOpen) {
          setAiPanelOpen(false);
        }
        return;
      }
      if (isEditableTarget(e.target)) return;

      if (e.key === "?") {
        if (e.repeat) return;
        e.preventDefault();
        setSettingsInitialTab("shortcuts");
        setSettingsOpen(true);
        return;
      }

      if (e.key === "1") {
        setView("library");
        return;
      }
      if (e.key === "2") {
        setView("import");
        return;
      }

      if (view !== "sheet" && view !== "practice") return;

      if (e.key === "p" || e.key === "P") {
        if (e.repeat) return;
        e.preventDefault();
        setView(view === "sheet" ? "practice" : "sheet");
        return;
      }

      if (e.key === "f" || e.key === "F") {
        if (e.repeat) return;
        e.preventDefault();
        setScoreFullscreen((v) => !v);
        return;
      }
      if (e.key === " ") {
        if (e.repeat) return;
        e.preventDefault();
        handleTogglePlayback();
      } else if (e.key === "j" || e.key === "J") {
        e.preventDefault();
        handleScrub(Math.max(0, playTime - 2));
      } else if (e.key === "l" || e.key === "L") {
        e.preventDefault();
        const dur =
          (useGrandSampler
            ? previewPlan?.durationSec
            : audioDuration ||
              (isTakeAudioActive && activeSession
                ? activeSession.durationSec
                : previewPlan?.durationSec)) || 9999;
        handleScrub(Math.min(dur, playTime + 2));
      } else if (view === "practice" && (e.key === "a" || e.key === "A") && activeSession?.audioUrl) {
        if (e.repeat) return;
        setAudioSourceMode("take");
        resetAudioTransport();
      } else if (view === "practice" && (e.key === "b" || e.key === "B")) {
        if (e.repeat) return;
        setAudioSourceMode("reference");
        resetAudioTransport();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    view,
    pendingDeleteWork,
    scoreFullscreen,
    aiPanelOpen,
    settingsOpen,
    uploadOpen,
    playTime,
    audioDuration,
    activeSession,
    isTakeAudioActive,
    previewPlan?.durationSec,
    useGrandSampler,
    handleTogglePlayback,
    handleScrub,
    resetAudioTransport,
  ]);

  const activePreset = getProviderPreset(settings.ai.providerPreset);
  const byokConfigured = Boolean(
    settings.ai.baseUrl &&
      settings.ai.coachModel &&
      (!activePreset.needsApiKey || settings.ai.apiKey)
  );
  const currentReport = activeSession?.report ?? null;

  const totalDurationSec = useGrandSampler
    ? previewPlan?.durationSec || audioDuration || 0
    : audioDuration ||
      (isTakeAudioActive && activeSession
        ? activeSession.durationSec
        : previewPlan?.durationSec || 0);

  const renderTopPlaybackBar = (showTakeToggle: boolean) => (
    <ScorePlaybackBar
      isPlaying={isPlaying}
      audioLoading={audioLoading}
      playTime={playTime}
      totalDurationSec={totalDurationSec}
      playingMeasure={playingMeasure}
      playbackRate={playbackRate}
      onTogglePlay={handleTogglePlayback}
      onCommitSeek={handleScrub}
      onChangeRate={setPlaybackRate}
      showTakeToggle={showTakeToggle && Boolean(activeSession?.audioUrl)}
      isTakeAudioActive={isTakeAudioActive}
      onSwitchAudioSource={(mode) => {
        setAudioSourceMode(mode);
        resetAudioTransport();
      }}
      zoom={scoreZoom}
      onAdjustZoom={adjustScoreZoom}
      fullscreen={scoreFullscreen}
      onToggleFullscreen={() => setScoreFullscreen((v) => !v)}
    />
  );

  return (
    <div className="app-shell">
      {/* Persistent HTMLAudioElement for Practice Take playback and offline backend WAV fallback */}
      {activeEdition && (view === "sheet" || view === "practice") && (
        <audio
          ref={audioRef}
          preload="none"
          style={{ display: "none" }}
          src={
            isTakeAudioActive && activeSession?.audioUrl
              ? activeSession.audioUrl
              : getEditionReferenceAudioUrl(activeEdition.id, {
                  hands: "both",
                  applyOverlays: true,
                  revision: `${previewRevision}-${activeOverlayHash}`,
                })
          }
          onPlay={() => {
            if (!useGrandSampler) {
              setIsPlaying(true);
              setAudioLoading(false);
              setAudioError(null);
            }
          }}
          onPause={() => {
            if (!useGrandSampler) {
              setIsPlaying(false);
              setAudioLoading(false);
            }
          }}
          onWaiting={() => {
            if (!useGrandSampler) setAudioLoading(true);
          }}
          onCanPlay={() => {
            if (!useGrandSampler) {
              setAudioLoading(false);
              setAudioError(null);
            }
          }}
          onError={() => {
            if (!useGrandSampler) {
              setIsPlaying(false);
              setAudioLoading(false);
              if (pendingSeekRef.current || isPlaying) {
                setAudioError(
                  "Audio stream failed to load from the Musix server. Click Retry Audio."
                );
              }
            }
          }}
          onTimeUpdate={(e) => {
            if (useGrandSampler) return;
            const cur = e.currentTarget.currentTime;
            setPlayTime(cur);
            if (loopEnabled && drillBarTimings.length > 0) {
              const startBar = drillBarTimings.find((m) => m.measure === loopStartMeasure);
              const endBar = drillBarTimings.find((m) => m.measure === loopEndMeasure);
              if (startBar && endBar && cur >= endBar.endSec) {
                e.currentTarget.currentTime = startBar.startSec;
                setPlayTime(startBar.startSec);
              }
            }
          }}
          onLoadedMetadata={(e) => {
            if (useGrandSampler) return;
            const el = e.currentTarget;
            el.playbackRate = playbackRate;
            setAudioDuration(el.duration || 0);
            if (pendingSeekRef.current) {
              const { timeSec, autoPlay } = pendingSeekRef.current;
              pendingSeekRef.current = null;
              el.currentTime = Math.min(Math.max(0, timeSec), el.duration || timeSec);
              setPlayTime(el.currentTime);
              if (autoPlay) {
                void el
                  .play()
                  .then(() => {
                    setIsPlaying(true);
                    setAudioLoading(false);
                  })
                  .catch((err) => {
                    setIsPlaying(false);
                    setAudioLoading(false);
                    const msg = err instanceof Error ? err.message : String(err);
                    if (!/abort/i.test(msg)) {
                      setAudioError("Could not start audio playback. Click Retry Audio.");
                    }
                  });
              } else {
                setAudioLoading(false);
              }
            }
          }}
          onEnded={(e) => {
            if (useGrandSampler) return;
            if (loopEnabled && drillBarTimings.length > 0) {
              const startBar = drillBarTimings.find((m) => m.measure === loopStartMeasure);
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
      )}

      {/* Studio Top Bar */}
      <header className="topbar">
        <div className="topbar-left">
          <button
            type="button"
            className="brand brand-btn"
            onClick={() => setView("library")}
            title="Return to My Sheets Vault"
          >
            <span className="brand-mark" aria-hidden="true">
              <Music size={15} strokeWidth={2.1} />
            </span>
            <h1 className="brand-title">Musix</h1>
          </button>

          <nav className="nav-segmented" aria-label="Primary views">
            <button
              type="button"
              className={`nav-seg-btn ${view !== "import" ? "active" : ""}`}
              aria-current={view !== "import" ? "page" : undefined}
              onClick={() => setView("library")}
            >
              <BookOpen size={14} />
              Sheets
            </button>
            <button
              type="button"
              className={`nav-seg-btn ${view === "import" ? "active" : ""}`}
              aria-current={view === "import" ? "page" : undefined}
              onClick={() => setView("import")}
            >
              <Plus size={14} />
              Import
            </button>
          </nav>
        </div>

        <div className="topbar-right">
          <button
            type="button"
            className={`btn btn-icon ai-star-btn ${aiPanelOpen ? "active" : ""}`}
            aria-label="Ask AI Assistant"
            aria-pressed={aiPanelOpen}
            onClick={() => setAiPanelOpen((v) => !v)}
            title="Ask AI (Cmd+I / Ctrl+I)"
          >
            <Sparkles size={16} />
          </button>

          <button
            type="button"
            className="btn btn-icon"
            onClick={() => {
              setSettingsInitialTab("general");
              setSettingsOpen(true);
            }}
            aria-label="Open Studio Settings"
            title="Settings & Shortcuts"
          >
            <Settings size={16} />
          </button>
        </div>
      </header>

      {(bannerError || capture.error) && (
        <div className="global-banner-slot">
          <div className="alert-banner error" role="alert">
            <span className="alert-banner-msg">
              <AlertCircle size={15} style={{ flexShrink: 0 }} />
              <span>{bannerError || capture.error}</span>
            </span>
            <div className="alert-banner-actions">
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  setBannerError(null);
                  capture.clearError();
                  void loadInitialData();
                  setPreviewRevision((v) => v + 1);
                }}
              >
                <RefreshCw size={12.5} />
                Retry
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-icon"
                aria-label="Dismiss error"
                onClick={() => {
                  setBannerError(null);
                  capture.clearError();
                }}
              >
                <X size={14} />
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="workspace-with-ai">
        <div className="workspace-main-slot">
          <div key={view} className="page-transition">
          {/* VIEW 1 & 2: MY SHEETS VAULT & UNIFIED IMPORT MUSIC */}
          {(view === "library" || view === "import") && (
            <SheetStudioView
              mode={view === "import" ? "import" : "library"}
              works={works}
              allTags={allTags}
              selectedTagIds={selectedTagIds}
              activeEditionId={activeEdition?.id ?? ""}
              authStatus={authStatus}
              externalTabSeed={sheetTabSeed}
              onOpenUpload={() => setUploadOpen(true)}
              onNavigateMode={(nextMode) => setView(nextMode === "import" ? "import" : "library")}
              onToggleTagFilter={handleToggleTagFilter}
              onClearTagFilter={() => setSelectedTagIds([])}
              onAuthChanged={async () => {
                const fresh = await fetchAuthMe().catch(() => null);
                setAuthStatus(fresh);
                await loadInitialData();
              }}
              onOpenSheet={(work, editionId) => {
                handleSelectWork(work, editionId);
                setView("sheet");
              }}
              onDeleteWork={(workId, title) => handleRequestDeleteWork(workId, title)}
              onRefreshWorks={async (nextWorkId, nextEdId) => {
                const [refreshed, freshTags] = await Promise.all([
                  fetchWorks(),
                  fetchTags().catch(() => allTags),
                ]);
                setWorks(refreshed);
                setAllTags(freshTags);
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
            />
          )}

          {/* VIEW 2: SHEET VIEW (Full-Width Engraved Score Reading, Concert Grand Playback, Overlays, AI) */}
          {view === "sheet" && (
            <main className="sheet-page-container">
              {activeWork && activeEdition ? (
                <>
                  <div className="sheet-page-header" style={{ alignItems: "center" }}>
                    <div className="sheet-page-title-block" style={{ gap: 6 }}>
                      <div className="sheet-breadcrumb-row">
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={() => setView("library")}
                          style={{ paddingLeft: 4 }}
                        >
                          <ArrowLeft size={14} />
                          Sheets
                        </button>
                        {activeWork.editions.length > 1 && (
                          <div className="edition-chip-row" style={{ marginTop: 0 }}>
                            {activeWork.editions.map((ed) => (
                              <button
                                key={ed.id}
                                type="button"
                                className={`edition-chip ${
                                  activeEdition.id === ed.id ? "active" : ""
                                }`}
                                onClick={() => handleSelectWork(activeWork, ed.id)}
                              >
                                {ed.label}
                              </button>
                            ))}
                          </div>
                        )}
                      </div>

                      <TagPicker
                        work={activeWork}
                        allTags={allTags}
                        onWorkAndTagsUpdated={(updatedWork, updatedTags) => {
                          setWorks((prev) =>
                            prev.map((w) => (w.id === updatedWork.id ? updatedWork : w))
                          );
                          setAllTags(updatedTags);
                        }}
                        onTagsOnlyUpdated={(updatedTags) => {
                          setAllTags(updatedTags);
                          void fetchWorks().then(setWorks);
                        }}
                        onTagFilterClick={(tagId) => {
                          setSelectedTagIds([tagId]);
                          setView("library");
                        }}
                      />
                    </div>

                    <div className="sheet-page-actions">
                      <div className="nav-segmented" role="tablist" aria-label="Sheet mode">
                        <button
                          type="button"
                          role="tab"
                          aria-selected
                          className="nav-seg-btn active"
                          onClick={() => setView("sheet")}
                        >
                          <FileMusic size={13.5} />
                          Score
                        </button>
                        <button
                          type="button"
                          role="tab"
                          aria-selected={false}
                          className="nav-seg-btn"
                          onClick={() => setView("practice")}
                        >
                          <AudioWaveform size={13.5} />
                          Practice
                        </button>
                      </div>

                      <a
                        className="btn btn-sm"
                        href={getEditionMusicXmlDownloadUrl(activeEdition.id)}
                        download
                        title="Download MusicXML"
                      >
                        <Download size={13.5} />
                        XML
                      </a>
                    </div>
                  </div>

                  {studioNotice && (
                    <div className="alert-banner info">
                      <span style={{ flex: "1 1 240px" }}>{studioNotice}</span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        style={{ flexShrink: 0 }}
                        onClick={() => setStudioNotice(null)}
                      >
                        Dismiss
                      </button>
                    </div>
                  )}

                  {audioError && (
                    <div className="alert-banner error" role="alert">
                      <span className="alert-banner-msg">
                        <AlertCircle size={14} style={{ flexShrink: 0 }} />
                        <span>{audioError}</span>
                      </span>
                      <div className="alert-banner-actions">
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            setAudioError(null);
                            setConcertSamplerFailed(false);
                            void playGrandAt(playTime);
                          }}
                        >
                          <RefreshCw size={12} />
                          Retry Audio
                        </button>
                        <button
                          type="button"
                          className="btn btn-ghost btn-icon"
                          aria-label="Dismiss audio error"
                          onClick={() => setAudioError(null)}
                        >
                          <X size={13} />
                        </button>
                      </div>
                    </div>
                  )}

                  {/* Full-width Engraved Sheet Music with Sleek Sticky Top Playback Bar */}
                  <ScoreViewer
                    workTitle={activeWork.title}
                    composer={activeWork.composer}
                    edition={activeEdition}
                    musicXml={musicXml}
                    loadingXml={loadingXml}
                    zoom={scoreZoom}
                    fullscreen={scoreFullscreen}
                    onToggleFullscreen={() => setScoreFullscreen((v) => !v)}
                    topBar={renderTopPlaybackBar(false)}
                    playTime={playTime}
                    isPlaying={isPlaying}
                    measureTimings={previewPlan?.measureTimings}
                    onSeekTime={(sec) => handleScrub(sec)}
                  />
                </>
              ) : (
                <div className="surface-panel empty-state">
                  <p>Select a sheet from your vault or import a MusicXML / MIDI score.</p>
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => setView("library")}
                  >
                    <BookOpen size={14} />
                    Open My Sheets
                  </button>
                </div>
              )}
            </main>
          )}

          {/* VIEW 3: PRACTICE & RATE (Dedicated Audio Recording, A/B Comparison, 6-Axis Performance Rating) */}
          {view === "practice" && (
            <main className="practice-layout">
              <section className="stage-center">
                {activeWork && activeEdition ? (
                  <>
                    <div className="piece-header" style={{ alignItems: "center" }}>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => setView("library")}
                        style={{ paddingLeft: 4 }}
                      >
                        <ArrowLeft size={14} />
                        Sheets
                      </button>

                      <div className="nav-segmented" role="tablist" aria-label="Sheet mode">
                        <button
                          type="button"
                          role="tab"
                          aria-selected={false}
                          className="nav-seg-btn"
                          onClick={() => setView("sheet")}
                        >
                          <FileMusic size={13.5} />
                          Score
                        </button>
                        <button
                          type="button"
                          role="tab"
                          aria-selected
                          className="nav-seg-btn active"
                          onClick={() => setView("practice")}
                        >
                          <AudioWaveform size={13.5} />
                          Practice
                        </button>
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

                        {analyzing && (
                          <span
                            className="badge"
                            style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                          >
                            <Loader2 size={13} className="spin" />
                            Analyzing take...
                          </span>
                        )}
                      </div>
                    </div>

                    {audioError && (
                      <div className="alert-banner error" role="alert">
                        <span className="alert-banner-msg">
                          <AlertCircle size={14} style={{ flexShrink: 0 }} />
                          <span>{audioError}</span>
                        </span>
                        <div className="alert-banner-actions">
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => {
                              setAudioError(null);
                              if (useGrandSampler) {
                                void playGrandAt(playTime);
                              } else {
                                seekHtmlAudioSafely(playTime, true);
                              }
                            }}
                          >
                            <RefreshCw size={12} />
                            Retry Audio
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-icon"
                            aria-label="Dismiss audio error"
                            onClick={() => setAudioError(null)}
                          >
                            <X size={13} />
                          </button>
                        </div>
                      </div>
                    )}

                    {/* Score with Sleek Top Playback Bar */}
                    <ScoreViewer
                      workTitle={activeWork.title}
                      composer={activeWork.composer}
                      edition={activeEdition}
                      musicXml={musicXml}
                      loadingXml={loadingXml}
                      zoom={scoreZoom}
                      fullscreen={scoreFullscreen}
                      onToggleFullscreen={() => setScoreFullscreen((v) => !v)}
                      topBar={renderTopPlaybackBar(true)}
                      playTime={playTime}
                      isPlaying={isPlaying}
                      measureTimings={previewPlan?.measureTimings}
                      onSeekTime={(sec) => handleScrub(sec)}
                    />
                  </>
                ) : (
                  <div className="empty-state">
                    <p>Open a sheet from your vault first to practice and rate your audio.</p>
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => setView("library")}
                    >
                      <BookOpen size={14} />
                      Browse My Sheets
                    </button>
                  </div>
                )}
              </section>

              {/* Dedicated 6-Axis Performance Rating & Piano Coach Inspector */}
              <AnalysisInspector
                report={currentReport}
                selectedMeasure={selectedMeasure}
                onJumpToMeasure={handleJumpToMeasure}
                onRunByokCoach={handleRunByokCoach}
                coachingLoading={coachingLoading}
                coachingError={coachingError}
                byokConfigured={byokConfigured}
                analyzing={analyzing}
                onTrySampleTake={() => void handleDemoTake()}
                onOpenSettings={() => {
                  setSettingsInitialTab("ai");
                  setSettingsOpen(true);
                }}
              />
            </main>
          )}
          </div>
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
          externalPromptSeed={null}
          onOpenAiSettings={() => {
            setSettingsInitialTab("ai");
            setSettingsOpen(true);
          }}
          onJumpToMeasure={handleJumpAiMeasure}
          onExecuteAction={handleExecuteAiAction}
          onEditionsMutated={(mutatedIds) => {
            const knownEdIds = new Set(works.flatMap((w) => w.editions.map((e) => e.id)));
            void Promise.all([fetchWorks(), fetchTags().catch(() => allTags)]).then(
              ([refreshed, freshTags]) => {
                setWorks(refreshed);
                setAllTags(freshTags);
                setPreviewRevision((v) => v + 1);
                const createdId = mutatedIds.find((id) => !knownEdIds.has(id));
                if (createdId) {
                  const parent = refreshed.find((w) => w.editions.some((e) => e.id === createdId));
                  if (parent) {
                    handleSelectWork(parent, createdId);
                    setView("sheet");
                    setStudioNotice(
                      `Opened "${parent.title}" (${parent.editions.find((e) => e.id === createdId)?.measureCount ?? 0} bars).`
                    );
                    return;
                  }
                }
              }
            );
          }}
        />
      </div>

      {settingsOpen && (
        <SettingsModal
          settings={settings}
          storageInfo={storageInfo}
          authStatus={authStatus}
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

      {pendingDeleteWork && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="confirm-delete-title"
          onClick={(e) => {
            if (e.target === e.currentTarget && !deletingWork) setPendingDeleteWork(null);
          }}
        >
          <div className="modal-card" style={{ width: "min(420px, 100%)" }}>
            <div className="modal-header">
              <h2
                id="confirm-delete-title"
                style={{ margin: 0, fontSize: 16, fontWeight: 600, letterSpacing: "-0.01em" }}
              >
                Remove Sheet
              </h2>
              <button
                type="button"
                className="btn btn-ghost btn-icon"
                disabled={deletingWork}
                onClick={() => setPendingDeleteWork(null)}
                aria-label="Cancel removal"
              >
                <X size={16} />
              </button>
            </div>
            <div className="modal-content" style={{ padding: "16px 20px" }}>
              <p style={{ margin: 0, fontSize: 13.5, color: "var(--ink-secondary)", lineHeight: 1.5 }}>
                Remove <strong style={{ color: "var(--ink-primary)" }}>{pendingDeleteWork.title}</strong>{" "}
                from your sheet vault? This cannot be undone.
              </p>
            </div>
            <div className="modal-footer" style={{ justifyContent: "flex-end" }}>
              <button
                type="button"
                className="btn"
                disabled={deletingWork}
                onClick={() => setPendingDeleteWork(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="btn btn-record"
                disabled={deletingWork}
                onClick={() => void handleConfirmDeleteWork()}
              >
                {deletingWork ? <Loader2 size={14} className="spin" /> : null}
                {deletingWork ? "Removing..." : "Remove"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
