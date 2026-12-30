import { describe, expect, it } from "vitest";
import type { EngravingRules } from "opensheetmusicdisplay";
import { applyConcertEngravingRules, createConcertOsmdOptions } from "./osmdEngraving";

describe("concert OSMD engraving standards", () => {
  it("uses default drawing parameters rather than compacttight across all variants", () => {
    for (const variant of ["viewer", "pdf", "preview", "thumbnail"] as const) {
      const opts = createConcertOsmdOptions(variant);
      expect(opts.drawingParameters).toBe("default");
      expect(opts.drawMeasureNumbersOnlyAtSystemStart).toBe(true);
      expect(opts.drawPartNames).toBe(false);
    }
  });

  it("enforces generous bar floor and clear system-vs-staff vertical hierarchy", () => {
    for (const variant of ["viewer", "pdf", "preview"] as const) {
      const rules = {} as EngravingRules;
      applyConcertEngravingRules(rules, variant);

      // Minimum bar floor prevents whole-note bars from collapsing into skinny slivers,
      // and multiplier > 1.0 prevents VexFlow Formatter negative-slack compression on dense bars
      expect(rules.VoiceSpacingAddendVexflow).toBeGreaterThanOrEqual(4.6);
      expect(rules.VoiceSpacingMultiplierVexflow).toBeGreaterThanOrEqual(1.05);

      // Inter-system spacing must clearly exceed inner grand-staff spacing
      expect(rules.MinimumDistanceBetweenSystems).toBeGreaterThan(rules.StaffDistance + 2.0);
      expect(rules.MinSkyBottomDistBetweenSystems).toBeGreaterThan(
        rules.MinSkyBottomDistBetweenStaves + 2.0
      );

      // Concert readability invariants
      expect(rules.StretchLastSystemLine).toBe(false);
      expect(rules.RenderMeasureNumbersOnlyAtSystemStart).toBe(true);
      expect(rules.IgnoreRepeatedDynamics).toBe(true);
      expect(rules.SlurPlacementUseSkyBottomLine).toBe(true);
      expect(rules.OctaveShiftOnWholeMeasureNoteUntilEndOfMeasure).toBe(true);
    }
  });
});
