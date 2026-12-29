import type { GenreProfile, IssueCategory, MeasureBreakdown } from "./types.js";

const PITCH_CLASSES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"] as const;

export function midiToNoteName(midi: number): string {
  const clamped = Math.max(0, Math.min(127, Math.round(midi)));
  const octave = Math.floor(clamped / 12) - 1;
  return `${PITCH_CLASSES[clamped % 12]}${octave}`;
}

export interface GenreProfileMeta {
  id: GenreProfile;
  label: string;
  description: string;
  emphasis: string;
}

export const GENRE_PROFILES: GenreProfileMeta[] = [
  {
    id: "classical",
    label: "Classical",
    description: "Score-faithful dynamics, rubato phrasing, voicing, and clean harmonic pedaling.",
    emphasis: "Dynamics · Pedaling · Voicing",
  },
  {
    id: "pop_acg",
    label: "Pop / ACG / Soundtrack",
    description: "Flexible arpeggiation tolerance with focus on pulse stability and melody clarity.",
    emphasis: "Groove · Melody · Cleanup",
  },
  {
    id: "jazz",
    label: "Jazz & Improvisation",
    description: "Evaluates swing feel, harmonic chord-tone alignment, and comping balance.",
    emphasis: "Swing · Harmony · Balance",
  },
  {
    id: "contemporary",
    label: "Contemporary / Film",
    description: "Balanced modern piano grading emphasizing atmosphere, sustain control, and flow.",
    emphasis: "Sustain · Flow · Contrast",
  },
];

export function scoreTierLabel(score: number): "Concert Ready" | "Expressive" | "Developing" | "Needs Focus" {
  if (score >= 90) return "Concert Ready";
  if (score >= 78) return "Expressive";
  if (score >= 62) return "Developing";
  return "Needs Focus";
}

export function scoreTone(score: number): "good" | "warn" | "bad" {
  if (score >= 82) return "good";
  if (score >= 64) return "warn";
  return "bad";
}

export function categoryLabel(category: IssueCategory): string {
  switch (category) {
    case "pitch":
      return "Pitch";
    case "rhythm":
      return "Rhythm & Tempo";
    case "dynamics":
      return "Dynamics";
    case "pedal":
      return "Sustain Pedal";
    case "articulation":
      return "Articulation";
    case "voicing":
      return "Voicing";
  }
}

export function genreProfileLabel(genre: GenreProfile | string): string {
  const found = GENRE_PROFILES.find((g) => g.id === genre);
  return found ? found.label : String(genre);
}

export function inputSourceLabel(source: string): string {
  switch (source) {
    case "audio_mic":
      return "Microphone";
    case "audio_upload":
      return "Audio File";
    case "midi_live":
      return "Live MIDI";
    case "midi_upload":
      return "MIDI File";
    default:
      return source;
  }
}

export function findWeakestMeasureWindow(
  measures: MeasureBreakdown[],
  windowSize = 4
): { startMeasure: number; endMeasure: number; averageScore: number } {
  if (measures.length === 0) {
    return { startMeasure: 1, endMeasure: 1, averageScore: 0 };
  }
  const size = Math.min(windowSize, measures.length);
  let bestStart = 0;
  let bestAvg = Infinity;
  for (let i = 0; i <= measures.length - size; i++) {
    let sum = 0;
    for (let j = i; j < i + size; j++) {
      sum += measures[j].overallScore;
    }
    const avg = sum / size;
    if (avg < bestAvg) {
      bestAvg = avg;
      bestStart = i;
    }
  }
  return {
    startMeasure: measures[bestStart].measure,
    endMeasure: measures[bestStart + size - 1].measure,
    averageScore: Math.round(bestAvg * 10) / 10,
  };
}

export function hashOverlayState(
  overlays: Array<{
    id: string;
    visible: boolean;
    items: Array<{ id: string; status?: string }>;
  }>
): string {
  const sig = overlays
    .map(
      (ov) =>
        `${ov.id}:${ov.visible ? "1" : "0"}:${ov.items
          .map((it) => `${it.id}:${it.status ?? "proposed"}`)
          .join(",")}`
    )
    .sort()
    .join("|");
  let h = 0x811c9dc5;
  for (let i = 0; i < sig.length; i += 1) {
    h ^= sig.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(36);
}

