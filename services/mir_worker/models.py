from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

GenreProfile = Literal["classical", "pop_acg", "jazz", "contemporary"]
IssueSeverity = Literal["info", "warning", "critical"]
IssueCategory = Literal["pitch", "rhythm", "dynamics", "pedal", "articulation", "voicing"]


@dataclass
class ScoreNote:
    index: int
    midi: int
    measure: int
    beat: float
    offset_quarters: float
    duration_quarters: float
    hand: Literal["right", "left"] = "right"
    is_melody: bool = False
    articulations: list[str] = field(default_factory=list)
    expected_dynamic: str | None = None
    expected_velocity_norm: float = 0.55  # 0..1 normalized target


@dataclass
class ScoreDynamic:
    measure: int
    beat: float
    offset_quarters: float
    marking: str
    end_measure: int | None = None
    end_offset_quarters: float | None = None


@dataclass
class ScorePedalMark:
    measure_start: int
    measure_end: int
    offset_start_quarters: float
    offset_end_quarters: float


@dataclass
class ScoreMeasure:
    measure: int
    start_quarters: float
    end_quarters: float
    time_signature: str
    expected_quarters: float
    actual_quarters: float
    harmony_pitch_classes: list[int] = field(default_factory=list)
    harmony_label: str = ""
    is_harmony_change: bool = False
    expected_dynamic: str | None = None
    pedal_expected: bool = False


@dataclass
class StaticQaIssue:
    id: str
    measure: int
    severity: IssueSeverity
    code: str
    message: str
    suggestion: str | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "measure": self.measure,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "suggestion": self.suggestion,
        }


@dataclass
class ParsedScore:
    title: str
    composer: str
    key_signature: str
    time_signature: str
    tempo_bpm: float
    measure_count: int
    notes: list[ScoreNote]
    measures: list[ScoreMeasure]
    dynamics: list[ScoreDynamic]
    pedal_marks: list[ScorePedalMark]
    pitch_contour_hash: str
    qa_score: float
    qa_issues: list[StaticQaIssue]


@dataclass
class PerformedNote:
    midi: int
    onset_sec: float
    offset_sec: float
    velocity: float  # 1..127
    energy: float = 1.0


@dataclass
class PerformedPedal:
    onset_sec: float
    offset_sec: float
    depth: float = 1.0

    def to_dict(self) -> dict:
        return {
            "onsetSec": round(self.onset_sec, 3),
            "offsetSec": round(self.offset_sec, 3),
            "depth": round(self.depth, 2),
        }


@dataclass
class AlignmentResult:
    matched_pairs: list[tuple[ScoreNote, PerformedNote]]
    missed_notes: list[ScoreNote]
    extra_notes: list[PerformedNote]
    wrong_notes: list[tuple[ScoreNote, PerformedNote]]
    aligned_measure_start: int
    aligned_measure_end: int
    measure_time_bounds: dict[int, tuple[float, float]]
