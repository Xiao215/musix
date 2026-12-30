import type { EngravingRules, IOSMDOptions } from "opensheetmusicdisplay";

export type OsmdEngravingVariant = "viewer" | "pdf" | "preview" | "thumbnail";

/**
 * Shared concert-edition OSMD options & engraving rules calibrated against
 * Elaine Gould ("Behind Bars"), G. Henle Verlag, and MOLA piano engraving standards:
 *
 * 1. Uses `drawingParameters: "default"` rather than `"compacttight"` (which collapses
 *    `MinSkyBottomDistBetweenSystems` to 1 and squeezes sparse whole-note bars into slivers).
 * 2. Sets a generous horizontal bar floor (`VoiceSpacingAddendVexflow`) so sparse whole-note
 *    measures stay readable (~9–11 staff spaces) instead of compressing to tiny boxes,
 *    naturally casting off ~4–5 balanced bars per system.
 * 3. Maintains a clear vertical hierarchy where inter-system gap (`MinimumDistanceBetweenSystems`
 *    + `MinSkyBottomDistBetweenSystems`) is unmistakably larger than the inner grand-staff gap,
 *    preventing pedal brackets, bass ledger lines, and treble 8va brackets from colliding across rows.
 * 4. Prevents awkward over-stretching of sparse final systems (`StretchLastSystemLine = false`).
 */
export function createConcertOsmdOptions(
  variant: OsmdEngravingVariant,
  extra: Partial<IOSMDOptions> = {}
): IOSMDOptions {
  return {
    autoResize: false,
    backend: "svg",
    ...(variant === "pdf" ? { pageFormat: "A4_P" } : {}),
    drawTitle: false,
    drawSubtitle: false,
    drawComposer: false,
    drawCredits: false,
    drawPartNames: false,
    drawMeasureNumbersOnlyAtSystemStart: true,
    drawingParameters: "default",
    ...extra,
  };
}

export function applyConcertEngravingRules(
  rules: EngravingRules,
  variant: OsmdEngravingVariant
): void {
  // Universal piano Urtext / conservatory engraving defaults
  rules.RenderPartNames = false;
  rules.RenderPartAbbreviations = false;
  rules.RenderMeasureNumbersOnlyAtSystemStart = true;
  rules.IgnoreRepeatedDynamics = true;
  rules.SlurPlacementUseSkyBottomLine = true;
  rules.OctaveShiftOnWholeMeasureNoteUntilEndOfMeasure = true;
  rules.StretchLastSystemLine = false;
  rules.LastSystemMaxScalingFactor = 1.35;
  rules.SystemLeftMargin = 0;

  if (variant === "viewer") {
    rules.PageTopMargin = 4.6;
    rules.PageBottomMargin = 3.2;
    rules.PageLeftMargin = 2.2;
    rules.PageRightMargin = 2.2;
    rules.StaffDistance = 6.0;
    rules.BetweenStaffDistance = 5.0;
    rules.MinSkyBottomDistBetweenStaves = 2.4;
    rules.MinimumDistanceBetweenSystems = 9.0;
    rules.MinSkyBottomDistBetweenSystems = 5.2;
    // Multiplier > 1.0 guarantees VexFlow Formatter justifyWidth > minTotalWidth so
    // proportional slack is never negative (which otherwise jams quarter notes into beams).
    rules.VoiceSpacingMultiplierVexflow = 1.08;
    rules.VoiceSpacingAddendVexflow = 5.2;
    return;
  }

  if (variant === "pdf") {
    rules.PageTopMargin = 4.0;
    rules.PageBottomMargin = 4.0;
    rules.PageLeftMargin = 2.8;
    rules.PageRightMargin = 2.8;
    rules.StaffDistance = 5.8;
    rules.BetweenStaffDistance = 4.8;
    rules.MinSkyBottomDistBetweenStaves = 2.2;
    rules.MinimumDistanceBetweenSystems = 8.6;
    rules.MinSkyBottomDistBetweenSystems = 4.8;
    rules.VoiceSpacingMultiplierVexflow = 1.06;
    rules.VoiceSpacingAddendVexflow = 4.8;
    return;
  }

  if (variant === "preview") {
    rules.PageTopMargin = 3.4;
    rules.PageBottomMargin = 2.6;
    rules.PageLeftMargin = 2.0;
    rules.PageRightMargin = 2.0;
    rules.StaffDistance = 5.8;
    rules.BetweenStaffDistance = 4.8;
    rules.MinSkyBottomDistBetweenStaves = 2.2;
    rules.MinimumDistanceBetweenSystems = 8.4;
    rules.MinSkyBottomDistBetweenSystems = 4.6;
    rules.VoiceSpacingMultiplierVexflow = 1.06;
    rules.VoiceSpacingAddendVexflow = 4.8;
    return;
  }

  // "thumbnail" — slightly denser for card preview while preserving readable proportions
  rules.PageTopMargin = 3.2;
  rules.PageBottomMargin = 1.6;
  rules.PageLeftMargin = 1.6;
  rules.PageRightMargin = 1.6;
  rules.StaffDistance = 5.0;
  rules.BetweenStaffDistance = 4.2;
  rules.MinSkyBottomDistBetweenStaves = 1.8;
  rules.MinimumDistanceBetweenSystems = 6.8;
  rules.MinSkyBottomDistBetweenSystems = 3.4;
  rules.VoiceSpacingMultiplierVexflow = 0.95;
  rules.VoiceSpacingAddendVexflow = 3.4;
}
