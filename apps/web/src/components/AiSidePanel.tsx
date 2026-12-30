import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import {
  AlertCircle,
  AtSign,
  Award,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  FileAudio,
  Hash,
  Loader2,
  Play,
  Repeat,
  RotateCcw,
  Send,
  Settings,
  Sparkles,
  Wand2,
  Wrench,
  X,
} from "lucide-react";
import {
  type AgentToolTraceEntry,
  type AppSettings,
  type AssistantAction,
  type AssistantContextRef,
  type EditionSummary,
  type PracticeSessionSummary,
  type WorkWithEditions,
} from "@musix/music-core";
import { runMusicAgent } from "../api/client";

export interface AiSidePanelMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  refs?: AssistantContextRef[];
  source?: "music_theory_engine" | "byok_llm" | "byok_agent";
  model?: string;
  contextSummary?: string;
  actions?: AssistantAction[];
  toolTrace?: AgentToolTraceEntry[];
  fallbackNote?: string;
}

interface AiSidePanelProps {
  open: boolean;
  onClose: () => void;
  works: WorkWithEditions[];
  activeWork: WorkWithEditions | null;
  activeEdition: EditionSummary | null;
  selectedMeasure: number | null;
  activeSession: PracticeSessionSummary | null;
  settings: AppSettings;
  byokConfigured: boolean;
  externalPromptSeed?: { nonce: number; measure?: number; prompt?: string } | null;
  onOpenAiSettings: () => void;
  onJumpToMeasure: (measure: number) => void;
  onExecuteAction: (action: AssistantAction) => void;
  onEditionsMutated?: (editionIds: string[]) => void;
}

/**
 * Safely render simple Markdown (**bold**, *italic*, `code`, and clickable [m.X] measure pills)
 * without dangerouslySetInnerHTML.
 */
function renderInlineTokens(
  line: string,
  keyPrefix: string,
  onClickMeasure: (m: number) => void
): ReactNode[] {
  const tokenRe =
    /(\[m\.?\s*(\d{1,3})(?:\s*[-–—~]\s*(?:m\.?\s*)?(\d{1,3}))?\]|\*\*([^*]+)\*\*|`([^`]+)`|\*([^*]+)\*)/g;
  const parts: ReactNode[] = [];
  let lastIdx = 0;
  let match: RegExpExecArray | null = null;
  let seq = 0;

  while ((match = tokenRe.exec(line)) !== null) {
    if (match.index > lastIdx) {
      parts.push(line.slice(lastIdx, match.index));
    }
    seq += 1;
    if (match[2]) {
      const mStart = Number(match[2]);
      const mEnd = match[3] ? Number(match[3]) : null;
      const chipLabel = mEnd && mEnd !== mStart ? `m.${mStart}–${mEnd}` : `m.${mStart}`;
      parts.push(
        <button
          key={`${keyPrefix}-m-${seq}`}
          type="button"
          className="ai-measure-chip mono"
          onClick={() => onClickMeasure(mStart)}
          title={`Jump to ${chipLabel}`}
        >
          {chipLabel}
        </button>
      );
    } else if (match[4]) {
      parts.push(
        <strong key={`${keyPrefix}-b-${seq}`}>
          {renderInlineTokens(match[4], `${keyPrefix}-b-${seq}`, onClickMeasure)}
        </strong>
      );
    } else if (match[5]) {
      parts.push(
        <code key={`${keyPrefix}-c-${seq}`} className="ai-inline-code mono">
          {match[5]}
        </code>
      );
    } else if (match[6]) {
      parts.push(
        <em key={`${keyPrefix}-i-${seq}`}>
          {renderInlineTokens(match[6], `${keyPrefix}-i-${seq}`, onClickMeasure)}
        </em>
      );
    }
    lastIdx = tokenRe.lastIndex;
  }

  if (lastIdx < line.length) {
    parts.push(line.slice(lastIdx));
  }
  return parts;
}

function RichAssistantContent({
  content,
  onClickMeasure,
}: {
  content: string;
  onClickMeasure: (m: number) => void;
}) {
  const lines = content.split("\n");
  return (
    <div className="ai-msg-body">
      {lines.map((rawLine, idx) => {
        const line = rawLine.trimEnd();
        if (!line.trim()) {
          return <div key={idx} style={{ height: 6 }} />;
        }
        if (line.trimStart().startsWith("- ")) {
          return (
            <div key={idx} className="ai-bullet-line">
              <span className="ai-bullet-dot" aria-hidden="true" />
              <span>{renderInlineTokens(line.trimStart().slice(2), `l-${idx}`, onClickMeasure)}</span>
            </div>
          );
        }
        return (
          <p key={idx} style={{ margin: 0 }}>
            {renderInlineTokens(line, `p-${idx}`, onClickMeasure)}
          </p>
        );
      })}
    </div>
  );
}

function mergeContextRefs(
  base: AssistantContextRef[],
  extras: AssistantContextRef[]
): AssistantContextRef[] {
  let next = [...base];
  for (const refItem of extras) {
    if (next.some((r) => r.id === refItem.id)) continue;
    if (refItem.kind === "measure_range") {
      next = [...next.filter((r) => r.kind !== "measure_range"), refItem];
    } else if (refItem.kind === "session") {
      next = [...next.filter((r) => r.kind !== "session"), refItem];
    } else if (refItem.kind === "sheet_quality") {
      next = [...next.filter((r) => r.kind !== "sheet_quality"), refItem];
    } else {
      next = [...next, refItem];
    }
  }
  return next;
}

function AgentToolTraceBlock({ trace }: { trace: AgentToolTraceEntry[] }) {
  const [expanded, setExpanded] = useState(false);
  if (trace.length === 0) return null;
  const okCount = trace.filter((t) => t.ok).length;
  return (
    <div className="ai-tool-trace">
      <button
        type="button"
        className="ai-tool-trace-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
      >
        <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
          <Wrench size={11.5} />
          <span>
            Music Agent ran {trace.length} tool{trace.length === 1 ? "" : "s"} ({okCount}/{trace.length} ok)
          </span>
        </span>
        {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
      </button>
      {expanded && (
        <div className="ai-tool-trace-list">
          {trace.map((entry, idx) => (
            <div key={`${entry.name}-${idx}`} className="ai-tool-trace-item">
              <span
                className="ai-tool-trace-status"
                style={{ color: entry.ok ? "var(--tone-good)" : "var(--tone-bad)" }}
                aria-hidden="true"
              >
                {entry.ok ? <CheckCircle2 size={11.5} /> : <AlertCircle size={11.5} />}
              </span>
              <span style={{ minWidth: 0, flex: 1 }}>
                <span style={{ fontWeight: 600 }}>{entry.label}</span>
                {entry.summary ? (
                  <span style={{ color: "var(--ink-muted)" }}> — {entry.summary}</span>
                ) : null}
              </span>
              <span className="mono" style={{ fontSize: 10, color: "var(--ink-muted)", flexShrink: 0 }}>
                {entry.durationMs}ms
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function AiSidePanel({
  open,
  onClose,
  works,
  activeWork,
  activeEdition,
  selectedMeasure,
  activeSession,
  settings,
  byokConfigured,
  externalPromptSeed,
  onOpenAiSettings,
  onJumpToMeasure,
  onExecuteAction,
  onEditionsMutated,
}: AiSidePanelProps) {
  const [messages, setMessages] = useState<AiSidePanelMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [refs, setRefs] = useState<AssistantContextRef[]>([]);
  const [mentionOpen, setMentionOpen] = useState(false);
  const [mentionManual, setMentionManual] = useState(false);
  const [mentionQuery, setMentionQuery] = useState("");
  const [activeMentionIdx, setActiveMentionIdx] = useState(0);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const feedEndRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const composerWrapRef = useRef<HTMLDivElement | null>(null);
  const lastEditionIdRef = useRef<string>("");
  const lastSeedNonceRef = useRef<number>(0);

  // Sync primary active edition and prune stale measure/session/quality/deleted-edition refs
  useEffect(() => {
    const validEditionIds = new Set(works.flatMap((w) => w.editions.map((ed) => ed.id)));

    if (!activeEdition || !activeWork) {
      lastEditionIdRef.current = "";
      setRefs((prev) =>
        prev.filter((r) => r.kind === "edition" && r.editionId && validEditionIds.has(r.editionId))
      );
      return;
    }

    const editionChanged = lastEditionIdRef.current !== activeEdition.id;
    lastEditionIdRef.current = activeEdition.id;

    const primaryRef: AssistantContextRef = {
      id: `ed:${activeEdition.id}`,
      kind: "edition",
      label: `${activeWork.title} · ${activeEdition.label}`,
      editionId: activeEdition.id,
    };

    setRefs((prev) => {
      if (editionChanged) {
        // Switching pieces resets measure pin, previous take report, and old sheet_quality target
        return [primaryRef];
      }
      // Prune deleted editions and refresh attached session chip when a new take finishes
      const pruned = prev
        .filter((r) => {
          if (r.kind === "edition") return Boolean(r.editionId && validEditionIds.has(r.editionId));
          if (r.kind === "session") return Boolean(activeSession);
          if (r.kind === "sheet_quality") return r.editionId === activeEdition.id;
          return true;
        })
        .map((r) => {
          if (r.kind === "session" && activeSession) {
            const latestScore = Math.round(
              activeSession.report?.scores.overall ?? activeSession.overallScore
            );
            return {
              ...r,
              id: `session:${activeSession.id}`,
              label: `Latest Take (${latestScore}/100)`,
              sessionId: activeSession.id,
            };
          }
          return r;
        });
      return pruned;
    });
  }, [activeEdition, activeWork, works, activeSession]);

  // Deduplicate external deep-link triggers (e.g. "Ask AI · m.4") by nonce so switching works never re-fires stale seeds
  useEffect(() => {
    if (!externalPromptSeed || externalPromptSeed.nonce === lastSeedNonceRef.current) return;
    lastSeedNonceRef.current = externalPromptSeed.nonce;
    if (externalPromptSeed.measure !== undefined && activeEdition) {
      const m = externalPromptSeed.measure;
      setRefs((prev) =>
        mergeContextRefs(prev, [
          {
            id: `m:${m}-${m}`,
            kind: "measure_range",
            label: `m.${m}`,
            editionId: activeEdition.id,
            measureStart: m,
            measureEnd: m,
          },
        ])
      );
    }
    if (externalPromptSeed.prompt) {
      setInput(externalPromptSeed.prompt);
    }
    setTimeout(() => textareaRef.current?.focus(), 60);
  }, [externalPromptSeed, activeEdition]);

  useEffect(() => {
    if (open) {
      feedEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, sending, open]);

  // Close @ mention popover on outside click
  useEffect(() => {
    if (!mentionOpen) return;
    const onDocMouseDown = (ev: MouseEvent) => {
      if (composerWrapRef.current && !composerWrapRef.current.contains(ev.target as Node)) {
        setMentionOpen(false);
        setMentionManual(false);
      }
    };
    document.addEventListener("mousedown", onDocMouseDown);
    return () => document.removeEventListener("mousedown", onDocMouseDown);
  }, [mentionOpen]);

  // Build candidate @ mention catalog
  const mentionCandidates = useMemo(() => {
    const list: Array<AssistantContextRef & { group: string; subtitle: string }> = [];

    if (selectedMeasure !== null && activeEdition) {
      list.push({
        id: `m:${selectedMeasure}-${selectedMeasure}`,
        kind: "measure_range",
        label: `m.${selectedMeasure}`,
        editionId: activeEdition.id,
        measureStart: selectedMeasure,
        measureEnd: selectedMeasure,
        group: "Measures",
        subtitle: "Currently selected bar on score",
      });
    }
    if (activeEdition && activeEdition.measureCount >= 4) {
      const mid = Math.min(4, activeEdition.measureCount);
      list.push({
        id: `m:1-${mid}`,
        kind: "measure_range",
        label: `m.1–${mid}`,
        editionId: activeEdition.id,
        measureStart: 1,
        measureEnd: mid,
        group: "Measures",
        subtitle: "Opening phrase",
      });
      if (activeEdition.measureCount >= 8) {
        list.push({
          id: `m:5-8`,
          kind: "measure_range",
          label: `m.5–8`,
          editionId: activeEdition.id,
          measureStart: 5,
          measureEnd: 8,
          group: "Measures",
          subtitle: "Second phrase",
        });
      }
    }

    if (activeSession) {
      list.push({
        id: `session:${activeSession.id}`,
        kind: "session",
        label: `Latest Take (${Math.round(activeSession.overallScore)}/100)`,
        sessionId: activeSession.id,
        group: "Analysis",
        subtitle: `${activeSession.workTitle} · 6-axis performance report`,
      });
    }

    if (activeEdition) {
      list.push({
        id: `judge:${activeEdition.id}`,
        kind: "sheet_quality",
        label: "Sheet Quality Judge",
        editionId: activeEdition.id,
        group: "Analysis",
        subtitle: "4-axis engraving, dynamics & pedal audit",
      });
    }

    for (const w of works) {
      for (const ed of w.editions) {
        list.push({
          id: `ed:${ed.id}`,
          kind: "edition",
          label: `${w.title} · ${ed.label}`,
          editionId: ed.id,
          group: "Sheets in Library",
          subtitle: `${ed.measureCount}m · ${ed.keySignature} · ${ed.timeSignature} · QA ${Math.round(ed.qaScore)}`,
        });
      }
    }

    const q = mentionQuery.trim().toLowerCase();
    if (!q) return list.slice(0, 40);
    return list
      .filter(
        (item) =>
          item.label.toLowerCase().includes(q) ||
          item.subtitle.toLowerCase().includes(q) ||
          item.group.toLowerCase().includes(q)
      )
      .slice(0, 40);
  }, [works, activeEdition, selectedMeasure, activeSession, mentionQuery]);

  // Reset highlighted option when candidate list shrinks
  useEffect(() => {
    setActiveMentionIdx(0);
  }, [mentionQuery, mentionOpen]);

  const addRef = (refItem: AssistantContextRef) => {
    setRefs((prev) => mergeContextRefs(prev, [refItem]));
    setInput((prev) => prev.replace(/(?:^|\s)@[^\s@]*$/, (m) => (m.startsWith(" ") ? " " : "")).trimEnd());
    setMentionOpen(false);
    setMentionManual(false);
    setMentionQuery("");
    textareaRef.current?.focus();
  };

  const removeRef = (id: string) => {
    setRefs((prev) => prev.filter((r) => r.id !== id));
  };

  const handleInputChange = (val: string) => {
    setInput(val);
    const atMatch = val.match(/(?:^|\s)@([^\s@]*)$/);
    if (atMatch) {
      setMentionOpen(true);
      setMentionManual(false);
      setMentionQuery(atMatch[1] ?? "");
    } else if (mentionOpen && !mentionManual) {
      setMentionOpen(false);
      setMentionQuery("");
    }
  };

  const sendQuestion = async (overrideText?: string, extraRefs: AssistantContextRef[] = []) => {
    const questionText = (overrideText ?? input).trim();
    if (!questionText || sending) return;

    setErrorMsg(null);
    setMentionOpen(false);
    setMentionManual(false);
    setMentionQuery("");

    // Synchronously merge any extraRefs (fixes starter-prompt setState batching!)
    let effectiveRefs = mergeContextRefs(refs, extraRefs);
    if (!effectiveRefs.some((r) => r.kind === "edition") && activeEdition && activeWork) {
      effectiveRefs = [
        {
          id: `ed:${activeEdition.id}`,
          kind: "edition",
          label: `${activeWork.title} · ${activeEdition.label}`,
          editionId: activeEdition.id,
        },
        ...effectiveRefs,
      ];
    }
    if (effectiveRefs !== refs) {
      setRefs(effectiveRefs);
    }

    const userMsg: AiSidePanelMessage = {
      id: `u-${Date.now()}`,
      role: "user",
      content: questionText,
      refs: effectiveRefs,
    };

    const historySnapshot = messages.slice(-6).map((m) => ({
      role: m.role,
      content: m.content,
    }));

    setMessages((prev) => [...prev, userMsg]);
    if (!overrideText) setInput("");
    setSending(true);

    try {
      const editionIds = effectiveRefs
        .filter((r) => r.kind === "edition" && r.editionId)
        .map((r) => r.editionId as string);
      const measureRef = effectiveRefs.find((r) => r.kind === "measure_range");
      const sessionRef = effectiveRefs.find((r) => r.kind === "session");
      const includeQualityJudge = effectiveRefs.some((r) => r.kind === "sheet_quality");

      const agentRes = await runMusicAgent({
        question: questionText,
        editionIds,
        measureStart: measureRef?.measureStart ?? null,
        measureEnd: measureRef?.measureEnd ?? null,
        sessionId: sessionRef?.sessionId ?? null,
        includeQualityJudge,
        history: historySnapshot,
        useByok: byokConfigured,
      });

      if (agentRes.mutatedEditionIds && agentRes.mutatedEditionIds.length > 0) {
        onEditionsMutated?.(agentRes.mutatedEditionIds);
      }

      const assistantMsg: AiSidePanelMessage = {
        id: `a-${Date.now()}`,
        role: "assistant",
        content: agentRes.answer,
        source: agentRes.source,
        model: agentRes.model,
        contextSummary: agentRes.contextSummary,
        actions: agentRes.actions,
        toolTrace: agentRes.toolTrace,
        fallbackNote: agentRes.fallbackNote,
      };
      setMessages((prev) => [...prev, assistantMsg]);
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Unable to reach Musix AI Assistant."
      );
    } finally {
      setSending(false);
    }
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (mentionOpen && mentionCandidates.length > 0) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveMentionIdx((idx) => (idx + 1) % mentionCandidates.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveMentionIdx((idx) => (idx - 1 + mentionCandidates.length) % mentionCandidates.length);
        return;
      }
      if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
        e.preventDefault();
        const chosen = mentionCandidates[activeMentionIdx] ?? mentionCandidates[0];
        if (chosen) addRef(chosen);
        return;
      }
    }

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      if (mentionOpen) {
        setMentionOpen(false);
        setMentionManual(false);
        return;
      }
      onClose();
      return;
    }

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void sendQuestion();
    }
  };

  const starterPrompts = useMemo(() => {
    const items: Array<{ text: string; attach?: "session" | "sheet_quality" }> = [
      { text: "Auto-tag my music sheets" },
      { text: "How should I pedal this piece?" },
      { text: "Find technical hotspots & add fingering hints" },
    ];
    if (activeSession) {
      items.push({
        text: "Break down my latest take & weakest measures",
        attach: "session",
      });
    } else {
      items.push({
        text: "Explain the chord progression bar-by-bar",
      });
    }
    return items;
  }, [activeSession]);

  const [mounted, setMounted] = useState(open);

  useEffect(() => {
    if (open) {
      setMounted(true);
      return;
    }
    if (!mounted) return;
    const t = window.setTimeout(() => setMounted(false), 200);
    return () => window.clearTimeout(t);
  }, [open, mounted]);

  if (!mounted) return null;

  const panelState = open ? "open" : "closing";

  return (
    <>
      <div
        className="ai-sidepanel-backdrop"
        data-state={panelState}
        onClick={onClose}
        aria-hidden="true"
      />
      <aside
        className="ai-sidepanel"
        data-state={panelState}
        aria-label="Musix AI Sheet Assistant"
        role="complementary"
      >
        <div className="ai-sidepanel-header">
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0, flex: 1 }}>
            <span className="ai-sidepanel-icon" aria-hidden="true">
              <Sparkles size={14} />
            </span>
            <div style={{ minWidth: 0, flex: 1 }}>
              <div style={{ fontWeight: 600, fontSize: 13.5, lineHeight: 1.2 }}>
                Musix AI Assistant
              </div>
              <div
                className="mono"
                style={{
                  fontSize: 11,
                  color: "var(--ink-muted)",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                }}
              >
                {byokConfigured
                  ? `Agent · ${settings.ai.coachModel}`
                  : "Local Music Theory Engine"}
              </div>
            </div>
          </div>

          <div style={{ display: "inline-flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
            {!byokConfigured && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={onOpenAiSettings}
                title="Connect Gemini, Claude, OpenAI, or Ollama"
              >
                <Settings size={12} />
                Connect LLM
              </button>
            )}
            {messages.length > 0 && (
              <button
                type="button"
                className="btn btn-ghost btn-icon"
                onClick={() => {
                  setMessages([]);
                  setErrorMsg(null);
                }}
                aria-label="Clear conversation"
                title="Clear conversation"
              >
                <RotateCcw size={14} />
              </button>
            )}
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              onClick={onClose}
              aria-label="Close AI side panel"
              title="Close (Esc)"
            >
              <X size={15} />
            </button>
          </div>
        </div>

        {/* Message Feed */}
        <div className="ai-sidepanel-feed">
          {messages.length === 0 ? (
            <div className="ai-empty-welcome">
              <p className="section-label">Grounded Sheet &amp; Practice Copilot</p>
              <p style={{ margin: "6px 0 0", fontSize: 13, color: "var(--ink-secondary)", lineHeight: 1.5 }}>
                Reference any sheet, measure range, or take report with{" "}
                <code className="ai-inline-code mono">@</code> to ask about pedaling, harmony,
                dynamics, fingering, or edition quality.
              </p>
              <div className="ai-starter-grid">
                {starterPrompts.map((item) => (
                  <button
                    key={item.text}
                    type="button"
                    className="ai-starter-chip"
                    onClick={() => {
                      const extras: AssistantContextRef[] = [];
                      if (item.attach === "session" && activeSession) {
                        extras.push({
                          id: `session:${activeSession.id}`,
                          kind: "session",
                          label: `Latest Take (${Math.round(activeSession.overallScore)}/100)`,
                          sessionId: activeSession.id,
                        });
                      } else if (item.attach === "sheet_quality" && activeEdition) {
                        extras.push({
                          id: `judge:${activeEdition.id}`,
                          kind: "sheet_quality",
                          label: "Sheet Quality Judge",
                          editionId: activeEdition.id,
                        });
                      }
                      void sendQuestion(item.text, extras);
                    }}
                  >
                    <Sparkles size={12} />
                    <span>{item.text}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg) => (
              <div key={msg.id} className={`ai-msg-card role-${msg.role}`}>
                <div className="ai-msg-meta">
                  <span className="section-label">
                    {msg.role === "user"
                      ? "You"
                      : msg.source === "byok_agent"
                      ? `Agent · ${msg.model || "BYOK"}`
                      : msg.source === "byok_llm"
                      ? `AI · ${msg.model || "BYOK"}`
                      : "Musix Theory Engine"}
                  </span>
                  {msg.contextSummary && (
                    <span className="mono" style={{ fontSize: 10.5, color: "var(--ink-muted)" }}>
                      {msg.contextSummary}
                    </span>
                  )}
                </div>

                {msg.refs && msg.refs.length > 0 && (
                  <div className="ai-msg-ref-row">
                    {msg.refs.map((r) => (
                      <span key={r.id} className="ai-ref-badge">
                        @{r.label}
                      </span>
                    ))}
                  </div>
                )}

                {msg.role === "assistant" && msg.toolTrace && msg.toolTrace.length > 0 && (
                  <AgentToolTraceBlock trace={msg.toolTrace} />
                )}

                {msg.role === "assistant" ? (
                  <RichAssistantContent
                    content={msg.content}
                    onClickMeasure={onJumpToMeasure}
                  />
                ) : (
                  <p style={{ margin: 0, fontSize: 13, lineHeight: 1.5, overflowWrap: "anywhere" }}>
                    {msg.content}
                  </p>
                )}

                {msg.fallbackNote && (
                  <div style={{ fontSize: 11, color: "var(--ink-muted)", marginTop: 6 }}>
                    {msg.fallbackNote}
                  </div>
                )}

                {msg.actions && msg.actions.length > 0 && (
                  <div className="ai-action-row">
                    {msg.actions.map((act, idx) => (
                      <button
                        key={`${act.kind}-${act.editionId ?? ""}-${act.measure ?? 0}-${idx}`}
                        type="button"
                        className="btn btn-sm"
                        onClick={() => onExecuteAction(act)}
                      >
                        {act.kind === "preview_measure" || act.kind === "jump_measure" ? (
                          <Play size={12} />
                        ) : act.kind === "set_loop" ? (
                          <Repeat size={12} />
                        ) : act.kind === "auto_annotate" ? (
                          <Sparkles size={12} />
                        ) : act.kind === "import_catalog" ? (
                          <Download size={12} />
                        ) : (
                          <Wand2 size={12} />
                        )}
                        {act.label}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ))
          )}

          {sending && (
            <div className="ai-msg-card role-assistant">
              <div style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 12.5, color: "var(--ink-secondary)" }}>
                <Loader2 size={13} className="spin" />
                {byokConfigured
                  ? "Music Agent running score & MIR tools..."
                  : "Inspecting referenced sheet measures and harmony..."}
              </div>
            </div>
          )}

          {errorMsg && (
            <div className="alert-banner error" style={{ fontSize: 12 }}>
              <span>{errorMsg}</span>
            </div>
          )}

          <div ref={feedEndRef} />
        </div>

        {/* Composer + @ Context Chips + Mention Popover */}
        <div className="ai-composer-wrap" ref={composerWrapRef}>
          {mentionOpen && (
            <div className="ai-mention-popover" role="listbox" aria-label="Reference sheet or context">
              <div className="ai-mention-head">
                <span className="section-label">Attach Context (@)</span>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  style={{ padding: "2px 6px", fontSize: 11 }}
                  onClick={() => {
                    setMentionOpen(false);
                    setMentionManual(false);
                  }}
                >
                  Close
                </button>
              </div>
              {mentionManual && (
                <div style={{ padding: "6px 8px", borderBottom: "1px solid var(--border-hairline)" }}>
                  <input
                    type="search"
                    className="input"
                    style={{ padding: "5px 8px", fontSize: 12 }}
                    placeholder="Filter sheets, measures, or reports..."
                    value={mentionQuery}
                    onChange={(e) => setMentionQuery(e.target.value)}
                    aria-label="Filter context references"
                  />
                </div>
              )}
              <div className="ai-mention-list">
                {mentionCandidates.length === 0 ? (
                  <div style={{ padding: "10px 12px", fontSize: 12, color: "var(--ink-muted)" }}>
                    No matching sheets or contexts.
                  </div>
                ) : (
                  mentionCandidates.map((cand, idx) => {
                    const already = refs.some((r) => r.id === cand.id);
                    const isFocused = idx === activeMentionIdx;
                    return (
                      <button
                        key={cand.id}
                        type="button"
                        role="option"
                        aria-selected={already}
                        className={`ai-mention-item ${already ? "attached" : ""} ${
                          isFocused ? "keyboard-active" : ""
                        }`}
                        onMouseEnter={() => setActiveMentionIdx(idx)}
                        onClick={() => addRef(cand)}
                      >
                        <span className="ai-mention-icon" aria-hidden="true">
                          {cand.kind === "edition" ? (
                            <BookOpen size={13} />
                          ) : cand.kind === "measure_range" ? (
                            <Hash size={13} />
                          ) : cand.kind === "session" ? (
                            <FileAudio size={13} />
                          ) : (
                            <Award size={13} />
                          )}
                        </span>
                        <span style={{ minWidth: 0, flex: 1, textAlign: "left" }}>
                          <span className="ai-mention-title">{cand.label}</span>
                          <span className="ai-mention-sub">{cand.subtitle}</span>
                        </span>
                        <span className="mono" style={{ fontSize: 10.5, color: "var(--ink-muted)" }}>
                          {already ? "Added" : cand.group}
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            </div>
          )}

          {/* Attached @ Reference Chips */}
          <div className="ai-ref-chip-bar">
            <button
              type="button"
              className="ai-add-ref-btn"
              onClick={() => {
                setMentionOpen((v) => {
                  const next = !v;
                  setMentionManual(next);
                  return next;
                });
                setMentionQuery("");
              }}
              title="Reference a sheet, measure range, take report, or quality judge"
            >
              <AtSign size={12} />
              Reference
            </button>

            {selectedMeasure !== null &&
              activeEdition &&
              !refs.some(
                (r) =>
                  r.kind === "measure_range" &&
                  r.measureStart === selectedMeasure &&
                  r.measureEnd === selectedMeasure
              ) && (
                <button
                  type="button"
                  className="ai-add-ref-btn"
                  onClick={() =>
                    addRef({
                      id: `m:${selectedMeasure}-${selectedMeasure}`,
                      kind: "measure_range",
                      label: `m.${selectedMeasure}`,
                      editionId: activeEdition.id,
                      measureStart: selectedMeasure,
                      measureEnd: selectedMeasure,
                    })
                  }
                >
                  + Pin m.{selectedMeasure}
                </button>
              )}

            {refs.map((r) => (
              <span key={r.id} className="ai-context-chip">
                <span className="ai-context-chip-label">@{r.label}</span>
                <button
                  type="button"
                  className="ai-context-chip-rm"
                  aria-label={`Remove reference ${r.label}`}
                  onClick={() => removeRef(r.id)}
                >
                  <X size={11} />
                </button>
              </span>
            ))}
          </div>

          <div className="ai-input-box">
            <textarea
              ref={textareaRef}
              rows={2}
              className="ai-textarea"
              placeholder="Ask about pedaling, chords, m.4 dynamics, or type @ to reference another sheet..."
              value={input}
              onChange={(e) => handleInputChange(e.target.value)}
              onKeyDown={handleKeyDown}
              aria-label="Ask Musix AI about your sheet music"
            />
            <button
              type="button"
              className="btn btn-primary btn-sm ai-send-btn"
              disabled={sending || !input.trim()}
              onClick={() => void sendQuestion()}
              aria-label="Send question"
            >
              {sending ? <Loader2 size={14} className="spin" /> : <Send size={14} />}
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}
