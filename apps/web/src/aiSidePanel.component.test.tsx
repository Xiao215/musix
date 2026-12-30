// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_APP_SETTINGS,
  type PracticeSessionSummary,
  type WorkWithEditions,
} from "@musix/music-core";
import { AiSidePanel } from "./components/AiSidePanel";

// Enable React 19 act environment flag in jsdom
(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const SAMPLE_WORKS: WorkWithEditions[] = [
  {
    id: "work-waltz",
    title: "Windmill Waltz in D Minor",
    composer: "Musix Studio",
    genreProfile: "pop_acg",
    difficulty: "intermediate",
    createdAt: "2026-12-29T00:00:00Z",
    editions: [
      {
        id: "ed-waltz",
        workId: "work-waltz",
        label: "Original Study",
        sourceType: "musicxml",
        measureCount: 8,
        keySignature: "D minor",
        timeSignature: "3/4",
        tempoBpm: 108,
        hasDynamics: true,
        hasPedalMarkings: true,
        qaScore: 98,
        qaIssues: [],
        overlays: [],
        pitchContourHash: "mock-hash",
        storageKey: "sheets/mock.musicxml",
        createdAt: "2026-12-29T00:00:00Z",
      },
    ],
  },
  {
    id: "work-starlight",
    title: "Starlight Harbor",
    composer: "Musix Studio",
    genreProfile: "pop_acg",
    difficulty: "intermediate",
    createdAt: "2026-12-29T00:00:00Z",
    editions: [
      {
        id: "ed-starlight",
        workId: "work-starlight",
        label: "Bare Arrangement",
        sourceType: "musicxml",
        measureCount: 8,
        keySignature: "G major",
        timeSignature: "4/4",
        tempoBpm: 88,
        hasDynamics: false,
        hasPedalMarkings: false,
        qaScore: 76,
        qaIssues: [],
        overlays: [],
        pitchContourHash: "mock-hash",
        storageKey: "sheets/mock.musicxml",
        createdAt: "2026-12-29T00:00:00Z",
      },
    ],
  },
];

const SAMPLE_SESSION: PracticeSessionSummary = {
  id: "sess-123",
  editionId: "ed-waltz",
  workTitle: "Windmill Waltz in D Minor",
  editionLabel: "Original Study",
  genreProfile: "pop_acg",
  inputSource: "audio_upload",
  overallScore: 79,
  scores: {
    overall: 79,
    pitch: 92,
    rhythm: 84,
    dynamics: 76,
    pedal: 62,
    articulation: 83,
    voicing: 80,
  },
  durationSec: 16,
  createdAt: "2026-12-29T00:00:00Z",
};

describe("AiSidePanel DOM interactions", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    // Stub scrollIntoView missing in jsdom
    Element.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it("sends sessionId on the very first click of 'Break down my latest take' starter prompt and renders safe markdown/measure jump pills", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        answer:
          "**Practice Take Breakdown** — Lift pedal *after* beat 1 at [m.4], and ignore `<img src=x onerror=alert(1)>`.",
        source: "music_theory_engine",
        model: "musix-music-theory-v1",
        citedMeasures: [4],
        actions: [
          {
            kind: "set_loop",
            label: "Loop Weakest m.4–6",
            editionId: "ed-waltz",
            measure: 4,
            endMeasure: 6,
          },
        ],
        groundedSystemPrompt: "sys",
        groundedUserPrompt: "usr",
        contextSummary: "Windmill Waltz · Take Report",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const onJump = vi.fn();
    const onExec = vi.fn();

    await act(async () => {
      root.render(
        <AiSidePanel
          open={true}
          onClose={vi.fn()}
          works={SAMPLE_WORKS}
          activeWork={SAMPLE_WORKS[0]}
          activeEdition={SAMPLE_WORKS[0].editions[0]}
          selectedMeasure={4}
          activeSession={SAMPLE_SESSION}
          settings={DEFAULT_APP_SETTINGS}
          byokConfigured={false}
          onOpenAiSettings={vi.fn()}
          onJumpToMeasure={onJump}
          onExecuteAction={onExec}
        />
      );
    });

    const starterBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Break down my latest take")
    );
    expect(starterBtn).toBeTruthy();

    await act(async () => {
      starterBtn!.click();
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
    expect(body.sessionId).toBe("sess-123");
    expect(body.editionIds).toEqual(["ed-waltz"]);

    // Verify *italic* renders as <em>, XSS is escaped (no <img> created), and [m.4] pill jumps!
    expect(container.querySelector("em")?.textContent).toBe("after");
    expect(container.querySelector("img")).toBeNull();
    const m4Chip = container.querySelector(".ai-measure-chip") as HTMLButtonElement | null;
    expect(m4Chip?.textContent).toBe("m.4");
    await act(async () => {
      m4Chip!.click();
    });
    expect(onJump).toHaveBeenCalledWith(4);

    // Click Loop Weakest action button
    const loopBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Loop Weakest m.4–6")
    );
    expect(loopBtn).toBeTruthy();
    await act(async () => {
      loopBtn!.click();
    });
    expect(onExec).toHaveBeenCalledWith(
      expect.objectContaining({ kind: "set_loop", measure: 4, endMeasure: 6 })
    );
  });

  it("supports @ Reference popover filtering, Escape stopPropagation without closing panel, and prunes stale refs on work switch", async () => {
    const onClose = vi.fn();
    const renderPanel = (workIdx: 0 | 1) => {
      root.render(
        <AiSidePanel
          open={true}
          onClose={onClose}
          works={SAMPLE_WORKS}
          activeWork={SAMPLE_WORKS[workIdx]}
          activeEdition={SAMPLE_WORKS[workIdx].editions[0]}
          selectedMeasure={null}
          activeSession={workIdx === 0 ? SAMPLE_SESSION : null}
          settings={DEFAULT_APP_SETTINGS}
          byokConfigured={false}
          onOpenAiSettings={vi.fn()}
          onJumpToMeasure={vi.fn()}
          onExecuteAction={vi.fn()}
        />
      );
    };

    await act(async () => renderPanel(0));

    // Open @ Reference popover via button
    const refBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Reference")
    );
    expect(refBtn).toBeTruthy();
    await act(async () => {
      refBtn!.click();
    });
    expect(container.querySelector(".ai-mention-popover")).toBeTruthy();

    // Pressing Escape inside textarea closes popover ONLY (does NOT call onClose!)
    const textarea = container.querySelector("textarea")!;
    await act(async () => {
      textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(container.querySelector(".ai-mention-popover")).toBeNull();
    expect(onClose).not.toHaveBeenCalled();

    // Re-open popover and attach Starlight Harbor alongside Windmill Waltz
    await act(async () => {
      refBtn!.click();
    });
    const starlightOption = Array.from(container.querySelectorAll(".ai-mention-item")).find((el) =>
      el.textContent?.includes("Starlight Harbor")
    ) as HTMLButtonElement | undefined;
    expect(starlightOption).toBeTruthy();
    await act(async () => {
      starlightOption!.click();
    });
    expect(container.textContent).toContain("@Starlight Harbor · Bare Arrangement");

    // Switching active work to Starlight Harbor resets stale refs cleanly
    await act(async () => renderPanel(1));
    const chips = Array.from(container.querySelectorAll(".ai-context-chip-label")).map(
      (el) => el.textContent
    );
    expect(chips).toEqual(["@Starlight Harbor · Bare Arrangement"]);
  });

  it("renders expandable Music Agent tool trace, fires onEditionsMutated, and executes import_catalog actions", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        answer:
          "I scanned technical hotspots in [m.1–4] and added fingering hints at [m.3].",
        source: "byok_agent",
        model: "sonnet",
        citedMeasures: [3],
        toolTrace: [
          {
            name: "find_technical_hotspots",
            label: "Scanned technical hotspots",
            ok: true,
            summary: "Found 2 hotspot bar(s)",
            durationMs: 12,
          },
          {
            name: "propose_sheet_overlay",
            label: "Saved overlay 'AI Fingering Plan'",
            ok: true,
            summary: "3 fingering item(s) added to score",
            durationMs: 19,
          },
        ],
        mutatedEditionIds: ["ed-waltz"],
        actions: [
          {
            kind: "import_catalog",
            label: "Import Summer Cloud Reverie",
            catalogId: "ghibli-summer-reverie",
          },
        ],
        groundedSystemPrompt: "sys",
        groundedUserPrompt: "usr",
        contextSummary: "Windmill Waltz · 2 tool call(s)",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const onMutated = vi.fn();
    const onExec = vi.fn();

    await act(async () => {
      root.render(
        <AiSidePanel
          open={true}
          onClose={vi.fn()}
          works={SAMPLE_WORKS}
          activeWork={SAMPLE_WORKS[0]}
          activeEdition={SAMPLE_WORKS[0].editions[0]}
          selectedMeasure={3}
          activeSession={SAMPLE_SESSION}
          settings={{
            ...DEFAULT_APP_SETTINGS,
            ai: {
              ...DEFAULT_APP_SETTINGS.ai,
              providerPreset: "local_bridge",
              baseUrl: "https://bridge.tail-example.ts.net:8443/v1",
              coachModel: "sonnet",
            },
          }}
          byokConfigured={true}
          onOpenAiSettings={vi.fn()}
          onJumpToMeasure={vi.fn()}
          onExecuteAction={onExec}
          onEditionsMutated={onMutated}
        />
      );
    });

    const hotspotStarter = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Find technical hotspots")
    );
    expect(hotspotStarter).toBeTruthy();

    await act(async () => {
      hotspotStarter!.click();
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/ai/agent",
      expect.objectContaining({ method: "POST" })
    );
    expect(onMutated).toHaveBeenCalledWith(["ed-waltz"]);

    // Expand tool trace toggle and verify tool details render
    const traceToggle = container.querySelector(".ai-tool-trace-toggle") as HTMLButtonElement | null;
    expect(traceToggle?.textContent).toContain("Music Agent ran 2 tools");
    await act(async () => {
      traceToggle!.click();
    });
    expect(container.textContent).toContain("Scanned technical hotspots");
    expect(container.textContent).toContain("Saved overlay 'AI Fingering Plan'");

    // Verify both [m.1–4] range pill and [m.3] single pill render cleanly
    const rangeChips = Array.from(container.querySelectorAll(".ai-measure-chip")).map(
      (el) => el.textContent
    );
    expect(rangeChips).toEqual(["m.1–4", "m.3"]);

    // Click import_catalog action
    const importBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Import Summer Cloud Reverie")
    );
    expect(importBtn).toBeTruthy();
    await act(async () => {
      importBtn!.click();
    });
    expect(onExec).toHaveBeenCalledWith(
      expect.objectContaining({ kind: "import_catalog", catalogId: "ghibli-summer-reverie" })
    );
  });
});
