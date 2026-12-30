export type GenreProfile = "classical" | "pop_acg" | "jazz" | "contemporary";

export type DynamicLevel = "ppp" | "pp" | "p" | "mp" | "mf" | "f" | "ff" | "fff";

export type IssueSeverity = "info" | "warning" | "critical";

export type IssueCategory =
  | "pitch"
  | "rhythm"
  | "dynamics"
  | "pedal"
  | "articulation"
  | "voicing";

export type InputSource = "audio_mic" | "audio_upload" | "midi_live" | "midi_upload";

export type SheetSourceType =
  | "musicxml"
  | "midi"
  | "pdf_omr"
  | "image_omr"
  | "audio_draft"
  | "catalog";

export type OverlayLayerType =
  | "ai_pedal"
  | "reference_dynamics"
  | "reference_tempo"
  | "score_diff"
  | "fingering"
  | "practice_heatmap";

export interface NoteEvent {
  midi: number;
  onsetSec: number;
  offsetSec: number;
  velocity: number; // 1..127 normalized
  hand?: "left" | "right";
  measure?: number;
  beat?: number;
}

export interface PedalEvent {
  onsetSec: number;
  offsetSec: number;
  depth?: number; // 0..1
  measureStart?: number;
  measureEnd?: number;
}

export interface DynamicAnnotation {
  measure: number;
  beat: number;
  marking: DynamicLevel | "cresc." | "dim." | "sfz" | "fp";
  spanEndMeasure?: number;
}

export interface StaticQaIssue {
  id: string;
  measure: number;
  severity: IssueSeverity;
  code: string;
  message: string;
  suggestion?: string;
}

export interface ScoreOverlayItem {
  id: string;
  measure: number;
  beat: number;
  endMeasure?: number;
  label: string;
  detail?: string;
  value?: number;
  confidence?: number;
  status?: "proposed" | "accepted" | "rejected";
  originalNote?: string;
  suggestedNote?: string;
}

export interface ScoreOverlayLayer {
  id: string;
  editionId: string;
  layerType: OverlayLayerType;
  name: string;
  source: string;
  visible: boolean;
  items: ScoreOverlayItem[];
  createdAt: string;
}

export interface EditionSummary {
  id: string;
  workId: string;
  label: string;
  sourceType: SheetSourceType;
  measureCount: number;
  keySignature: string;
  timeSignature: string;
  tempoBpm: number;
  hasDynamics: boolean;
  hasPedalMarkings: boolean;
  qaScore: number;
  qaIssues: StaticQaIssue[];
  pitchContourHash: string;
  storageKey: string;
  overlays: ScoreOverlayLayer[];
  createdAt: string;
}

export interface SheetTag {
  id: string;
  name: string;
  hue: number;
  sheetCount?: number;
}

export interface WorkWithEditions {
  id: string;
  title: string;
  composer: string;
  genreProfile: GenreProfile;
  difficulty: string;
  tags?: SheetTag[];
  editions: EditionSummary[];
  createdAt: string;
}

export interface AnalysisIssue {
  id: string;
  measure: number;
  beat?: number;
  timeSec?: number;
  category: IssueCategory;
  severity: IssueSeverity;
  title: string;
  detail: string;
  expected?: string;
  actual?: string;
}

export interface MeasureBreakdown {
  measure: number;
  startSec: number;
  endSec: number;
  pitchAccuracy: number; // 0..100
  rhythmAccuracy: number; // 0..100
  dynamicsScore: number; // 0..100
  pedalScore: number; // 0..100
  articulationScore: number; // 0..100
  overallScore: number; // 0..100
  measuredBpm: number;
  relativeVelocity: number; // 0..1 normalized within performance
  expectedDynamic?: string;
  pedalCoverage: number; // 0..1
  pedalBlurDetected: boolean;
  issueCount: number;
}

export interface PracticeDrill {
  title: string;
  measureRange: string;
  targetBpm: number;
  focus: IssueCategory;
  steps: string[];
}

export interface CoachFeedback {
  source: "deterministic" | "byok_llm";
  model?: string;
  summary: string;
  strengths: string[];
  priorityFixes: Array<{
    measureRange: string;
    category: IssueCategory;
    issue: string;
    howToPractice: string;
  }>;
  drills: PracticeDrill[];
}

export interface AxisScores {
  overall: number;
  pitch: number;
  rhythm: number;
  dynamics: number;
  pedal: number;
  articulation: number;
  voicing: number;
}

export interface AnalysisReport {
  sessionId: string;
  editionId: string;
  workTitle: string;
  genreProfile: GenreProfile;
  inputSource: InputSource;
  analyzedAt: string;
  durationSec: number;
  alignedMeasureStart: number;
  alignedMeasureEnd: number;
  totalScoreMeasures: number;
  scores: AxisScores;
  tempoStats: {
    targetBpm: number;
    medianBpm: number;
    stabilityPct: number;
    handAsynchronyMs: number;
  };
  dynamicsStats: {
    dynamicRangeSpread: number; // 0..1 relative internal spread
    contrastCompliancePct: number;
    crescendoTrendCompliancePct: number;
    voicingSeparationDb: number;
    deviceInvariantNormalized: boolean;
  };
  pedalStats: {
    detectedEvents: number;
    blurEvents: number;
    dryGapEvents: number;
    syncopatedCleanEvents: number;
    pedalIntervals: PedalEvent[];
  };
  measureBreakdown: MeasureBreakdown[];
  issues: AnalysisIssue[];
  weakestSection: {
    startMeasure: number;
    endMeasure: number;
    averageScore: number;
    primaryCategory: IssueCategory;
  };
  coach: CoachFeedback;
}

export interface PracticeSessionSummary {
  id: string;
  editionId: string;
  workTitle: string;
  editionLabel: string;
  genreProfile: GenreProfile;
  inputSource: InputSource;
  overallScore: number;
  scores: AxisScores;
  durationSec: number;
  audioUrl?: string;
  createdAt: string;
  report?: AnalysisReport;
}

export interface SheetQualityReport {
  overallScore: number;
  tier: string;
  verdict: string;
  axes: {
    engravingCleanliness: number;
    expressiveDetail: number;
    playability: number;
    audioFidelity: number | null;
  };
  fidelityDetails: {
    pitchMatchPct: number;
    completenessPct: number;
    dynamicMatchPct: number;
    pedalMatchPct: number;
    matchedNotes: number;
    wrongNotes: number;
    missedNotes: number;
    extraNotes: number;
    alignedMeasures: [number, number];
    referenceDurationSec: number;
  } | null;
  strengths: string[];
  recommendations: string[];
}

export interface OpenCatalogItem {
  id: string;
  title: string;
  composer: string;
  source: string;
  license: string;
  genreProfile: GenreProfile;
  difficulty: string;
  keySignature: string;
  timeSignature: string;
  tempoBpm: number;
  tags: string[];
  description: string;
  editionLabel: string;
}

export type PreviewHandsMode = "both" | "right" | "left";

export interface PreviewMeasureTiming {
  measure: number;
  startSec: number;
  endSec: number;
  expectedDynamic: string | null;
  pedalActive: boolean;
  harmonyLabel: string;
  bpm: number;
}

export interface PreviewPlanNote {
  midi: number;
  onsetSec: number;
  offsetSec: number;
  velocity: number;
}

export interface PreviewPlanPedal {
  onsetSec: number;
  offsetSec: number;
  depth?: number;
}

export interface PreviewPlan {
  editionId: string;
  hands: PreviewHandsMode;
  applyOverlays: boolean;
  durationSec: number;
  keySignature: string;
  timeSignature: string;
  tempoBpm: number;
  usedOverlayPedals: number;
  usedOverlayDynamics: number;
  usedOverlayTempos: number;
  measureTimings: PreviewMeasureTiming[];
  notes?: PreviewPlanNote[];
  pedals?: PreviewPlanPedal[];
}

export type AssistantRefKind = "edition" | "measure_range" | "session" | "sheet_quality";

export interface AssistantContextRef {
  id: string;
  kind: AssistantRefKind;
  label: string;
  editionId?: string;
  measureStart?: number;
  measureEnd?: number;
  sessionId?: string;
}

export type AssistantActionKind =
  | "jump_measure"
  | "preview_measure"
  | "auto_annotate"
  | "open_refine"
  | "set_loop"
  | "import_catalog";

export interface AssistantAction {
  kind: AssistantActionKind;
  label: string;
  editionId?: string;
  measure?: number;
  endMeasure?: number;
  hands?: PreviewHandsMode;
  catalogId?: string;
}

export interface AgentToolTraceEntry {
  name: string;
  label: string;
  ok: boolean;
  summary: string;
  durationMs: number;
}

export interface AssistantChatTurn {
  role: "user" | "assistant";
  content: string;
}

export interface AssistantResponse {
  answer: string;
  source: "music_theory_engine" | "byok_llm" | "byok_agent";
  model: string;
  citedMeasures: number[];
  actions: AssistantAction[];
  toolTrace?: AgentToolTraceEntry[];
  mutatedEditionIds?: string[];
  fallbackNote?: string;
  groundedSystemPrompt: string;
  groundedUserPrompt: string;
  contextSummary: string;
}



