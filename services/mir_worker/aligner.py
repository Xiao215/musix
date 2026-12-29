from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .models import AlignmentResult, ParsedScore, PerformedNote, ScoreNote


@dataclass
class _ScoreChord:
    offset_quarters: float
    measure: int
    notes: list[ScoreNote]
    pitches: set[int]
    pitch_classes: set[int]


@dataclass
class _PerfChord:
    onset_sec: float
    notes: list[PerformedNote]
    pitches: set[int]
    pitch_classes: set[int]


def _group_score_chords(notes: list[ScoreNote], tol_quarters: float = 0.06) -> list[_ScoreChord]:
    if not notes:
        return []
    ordered = sorted(notes, key=lambda n: (n.offset_quarters, n.midi))
    groups: list[list[ScoreNote]] = [[ordered[0]]]
    for n in ordered[1:]:
        if abs(n.offset_quarters - groups[-1][0].offset_quarters) <= tol_quarters:
            groups[-1].append(n)
        else:
            groups.append([n])
    return [
        _ScoreChord(
            offset_quarters=g[0].offset_quarters,
            measure=g[0].measure,
            notes=g,
            pitches={x.midi for x in g},
            pitch_classes={x.midi % 12 for x in g},
        )
        for g in groups
    ]


def _group_perf_chords(notes: list[PerformedNote], tol_sec: float = 0.055) -> list[_PerfChord]:
    if not notes:
        return []
    ordered = sorted(notes, key=lambda n: (n.onset_sec, n.midi))
    groups: list[list[PerformedNote]] = [[ordered[0]]]
    for n in ordered[1:]:
        if abs(n.onset_sec - groups[-1][0].onset_sec) <= tol_sec:
            groups[-1].append(n)
        else:
            groups.append([n])
    return [
        _PerfChord(
            onset_sec=sum(x.onset_sec for x in g) / len(g),
            notes=g,
            pitches={x.midi for x in g},
            pitch_classes={x.midi % 12 for x in g},
        )
        for g in groups
    ]


def _chord_similarity(sc: _ScoreChord, pc: _PerfChord) -> float:
    """Similarity score in [-1.2, +2.0] rewarding exact MIDI match, partial credit for pitch class."""
    exact_inter = len(sc.pitches & pc.pitches)
    exact_union = len(sc.pitches | pc.pitches)
    exact_j = exact_inter / exact_union if exact_union else 0.0

    pc_inter = len(sc.pitch_classes & pc.pitch_classes)
    pc_union = len(sc.pitch_classes | pc.pitch_classes)
    pc_j = pc_inter / pc_union if pc_union else 0.0

    if exact_inter > 0:
        return 0.6 + 1.4 * exact_j
    if pc_inter > 0:
        return 0.15 + 0.5 * pc_j
    # Check close semitone mistake (1-2 semitones off)
    min_dist = min(abs(a - b) for a in sc.pitches for b in pc.pitches)
    if min_dist <= 2:
        return -0.25
    return -1.1


def align_performance_to_score(
    score: ParsedScore,
    performed_notes: list[PerformedNote],
) -> AlignmentResult:
    """Semi-global subsequence alignment resilient to partial-piece takes, pauses, restarts, and wrong notes."""
    score_chords = _group_score_chords(score.notes)
    perf_chords = _group_perf_chords(performed_notes)

    if not score_chords or not perf_chords:
        return AlignmentResult(
            matched_pairs=[],
            missed_notes=list(score.notes),
            extra_notes=list(performed_notes),
            wrong_notes=[],
            aligned_measure_start=1,
            aligned_measure_end=max(1, score.measure_count),
            measure_time_bounds={},
        )

    n_s = len(score_chords)
    n_p = len(perf_chords)

    gap_skip_score = -0.75  # missed score chord
    gap_skip_perf = -0.65  # extra performed chord / restart stutter

    # Semi-global DP: free start anywhere along score (handles partial-piece practice like m.17-32!)
    dp = [[0.0] * (n_p + 1) for _ in range(n_s + 1)]
    bt = [[0] * (n_p + 1) for _ in range(n_s + 1)]  # 1=diag, 2=up(skip score), 3=left(skip perf)

    for i in range(1, n_s + 1):
        dp[i][0] = 0.0  # free start at any score position
        bt[i][0] = 0
    for j in range(1, n_p + 1):
        dp[0][j] = dp[0][j - 1] + gap_skip_perf
        bt[0][j] = 3

    for i in range(1, n_s + 1):
        sc = score_chords[i - 1]
        for j in range(1, n_p + 1):
            pc = perf_chords[j - 1]
            sim = _chord_similarity(sc, pc)
            v_diag = dp[i - 1][j - 1] + sim
            v_up = dp[i - 1][j] + gap_skip_score
            v_left = dp[i][j - 1] + gap_skip_perf

            if v_diag >= v_up and v_diag >= v_left:
                dp[i][j] = v_diag
                bt[i][j] = 1
            elif v_up >= v_left:
                dp[i][j] = v_up
                bt[i][j] = 2
            else:
                dp[i][j] = v_left
                bt[i][j] = 3

    # Free end at any score position (also handles stopping early)
    best_i = max(range(1, n_s + 1), key=lambda i: dp[i][n_p])

    aligned_chord_pairs: list[tuple[int, int]] = []
    skipped_score_chords: list[int] = []
    skipped_perf_chords: list[int] = []

    i, j = best_i, n_p
    while j > 0 and i > 0:
        move = bt[i][j]
        if move == 1:
            aligned_chord_pairs.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif move == 2:
            skipped_score_chords.append(i - 1)
            i -= 1
        else:
            skipped_perf_chords.append(j - 1)
            j -= 1
    while j > 0:
        skipped_perf_chords.append(j - 1)
        j -= 1

    aligned_chord_pairs.reverse()

    matched_pairs: list[tuple[ScoreNote, PerformedNote]] = []
    missed_notes: list[ScoreNote] = []
    extra_notes: list[PerformedNote] = []
    wrong_notes: list[tuple[ScoreNote, PerformedNote]] = []

    for s_idx, p_idx in aligned_chord_pairs:
        sc = score_chords[s_idx]
        pc = perf_chords[p_idx]
        remaining_perf = list(pc.notes)
        unmatched_score: list[ScoreNote] = []

        # Exact MIDI match first
        for sn in sc.notes:
            exact = next((pn for pn in remaining_perf if pn.midi == sn.midi), None)
            if exact is not None:
                matched_pairs.append((sn, exact))
                remaining_perf.remove(exact)
            else:
                unmatched_score.append(sn)

        # Pair remaining unmatched score notes with closest remaining performed notes as wrong notes
        for sn in unmatched_score:
            if remaining_perf:
                closest = min(remaining_perf, key=lambda pn: abs(pn.midi - sn.midi))
                if abs(closest.midi - sn.midi) <= 12:
                    wrong_notes.append((sn, closest))
                    remaining_perf.remove(closest)
                else:
                    missed_notes.append(sn)
            else:
                missed_notes.append(sn)

        extra_notes.extend(remaining_perf)

    for s_idx in skipped_score_chords:
        missed_notes.extend(score_chords[s_idx].notes)
    for p_idx in skipped_perf_chords:
        extra_notes.extend(perf_chords[p_idx].notes)

    aligned_measures = [score_chords[s_idx].measure for s_idx, _ in aligned_chord_pairs]
    if aligned_measures:
        m_start = min(aligned_measures)
        m_end = max(aligned_measures)
    else:
        m_start = 1
        m_end = max(1, score.measure_count)

    # Filter missed_notes strictly to the aligned range so partial practice isn't penalized for unplayed bars
    missed_in_range = [n for n in missed_notes if m_start <= n.measure <= m_end]

    # Compute onset-to-next-measure-onset bounds so pedal tails never stretch m.1 into m.4
    onsets_by_measure: dict[int, list[float]] = defaultdict(list)
    offsets_by_measure: dict[int, list[float]] = defaultdict(list)
    for sn, pn in matched_pairs:
        onsets_by_measure[sn.measure].append(pn.onset_sec)
        offsets_by_measure[sn.measure].append(pn.offset_sec)
    for sn, pn in wrong_notes:
        onsets_by_measure[sn.measure].append(pn.onset_sec)
        offsets_by_measure[sn.measure].append(pn.offset_sec)

    sorted_ms = sorted(onsets_by_measure.keys())
    measure_time_bounds: dict[int, tuple[float, float]] = {}
    for idx, m_num in enumerate(sorted_ms):
        m_start_sec = min(onsets_by_measure[m_num])
        if idx + 1 < len(sorted_ms):
            next_start = min(onsets_by_measure[sorted_ms[idx + 1]])
            m_end_sec = max(m_start_sec + 0.15, next_start)
        else:
            last_onset = max(onsets_by_measure[m_num])
            last_off = max(offsets_by_measure[m_num]) if offsets_by_measure[m_num] else last_onset + 0.5
            m_end_sec = max(m_start_sec + 0.25, min(last_off, last_onset + 2.5))
        measure_time_bounds[m_num] = (m_start_sec, m_end_sec)

    return AlignmentResult(
        matched_pairs=matched_pairs,
        missed_notes=missed_in_range,
        extra_notes=extra_notes,
        wrong_notes=wrong_notes,
        aligned_measure_start=m_start,
        aligned_measure_end=m_end,
        measure_time_bounds=measure_time_bounds,
    )
