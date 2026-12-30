// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LiveExtractionCard, type LiveExtractionState } from "./components/LiveExtractionCard";
import type { LiveExtractionNote } from "./api/client";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

describe("LiveExtractionCard", () => {
  let host: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    host.remove();
  });

  it("renders live metadata, stage progress, musical stat pills, and cancel action", () => {
    const onCancel = vi.fn();
    const notesRef = {
      current: [
        { onsetSec: 0.2, durSec: 0.5, midi: 72, velocity: 82, arrivedAtMs: 0 },
        { onsetSec: 0.2, durSec: 0.5, midi: 48, velocity: 74, arrivedAtMs: 0 },
      ] as LiveExtractionNote[],
    };
    const state: LiveExtractionState = {
      stage: "engraving",
      label: "Engraving grand-staff sheet...",
      progress: 0.92,
      title: "Clair de Lune",
      composer: "Claude Debussy",
      platform: "bilibili",
      durationSec: 244,
      windowEndSec: 244,
      totalNotes: 1420,
      estimatedKey: "Db major",
      estimatedBpm: 94,
      estimatedTimeSignature: "4/4",
      measuresDrafted: 108,
    };

    act(() => {
      root.render(
        <LiveExtractionCard
          state={state}
          notesRef={notesRef}
          notesVersion={2}
          onCancel={onCancel}
        />
      );
    });

    const text = host.textContent ?? "";
    expect(text).toContain("Clair de Lune");
    expect(text).toContain("92%");
    expect(text).toContain("Db major");
    expect(text).toContain("94 BPM");
    expect(text).toContain("108 bars");
    expect(text).toContain("1,420 notes decoded");

    const cancelBtn = host.querySelector<HTMLButtonElement>('button[aria-label="Cancel extraction"]');
    expect(cancelBtn).not.toBeNull();
    act(() => {
      cancelBtn?.click();
    });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
