import { useCallback, useEffect, useRef, useState } from "react";
import type { AppSettings } from "@musix/music-core";

export interface CapturedMidiEvent {
  type: "note_on" | "note_off" | "pedal";
  midi?: number;
  velocity?: number;
  value?: number;
  timeSec: number;
}

function encodeWavFromFloat32(chunks: Float32Array[], sampleRate: number): Blob {
  const totalLen = chunks.reduce((acc, c) => acc + c.length, 0);
  const pcm = new Float32Array(totalLen);
  let offset = 0;
  for (const c of chunks) {
    pcm.set(c, offset);
    offset += c.length;
  }

  const buffer = new ArrayBuffer(44 + totalLen * 2);
  const view = new DataView(buffer);
  const writeStr = (pos: number, str: string) => {
    for (let i = 0; i < str.length; i++) view.setUint8(pos + i, str.charCodeAt(i));
  };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + totalLen * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, totalLen * 2, true);

  let idx = 44;
  for (let i = 0; i < totalLen; i++) {
    const s = Math.max(-1, Math.min(1, pcm[i]));
    view.setInt16(idx, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    idx += 2;
  }
  return new Blob([buffer], { type: "audio/wav" });
}

export function usePracticeCapture(settings: AppSettings) {
  const [isRecordingMic, setIsRecordingMic] = useState(false);
  const [isRecordingMidi, setIsRecordingMidi] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [midiInputs, setMidiInputs] = useState<string[]>([]);
  const [midiEventCount, setMidiEventCount] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const audioCtxRef = useRef<AudioContext | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const processorRef = useRef<ScriptProcessorNode | null>(null);
  const chunksRef = useRef<Float32Array[]>([]);
  const sampleRateRef = useRef<number>(44100);
  const startMsRef = useRef<number>(0);
  const timerRef = useRef<number | null>(null);

  const midiEventsRef = useRef<CapturedMidiEvent[]>([]);
  const midiAccessRef = useRef<MIDIAccess | null>(null);

  // Discover connected WebMIDI keyboards passively
  useEffect(() => {
    if (typeof navigator === "undefined" || !("requestMIDIAccess" in navigator)) return;
    navigator
      .requestMIDIAccess()
      .then((access) => {
        midiAccessRef.current = access;
        const refresh = () => {
          const names: string[] = [];
          access.inputs.forEach((inp) => {
            if (inp.name) names.push(inp.name);
          });
          setMidiInputs(names);
        };
        refresh();
        access.onstatechange = refresh;
      })
      .catch(() => {
        // WebMIDI unavailable or denied
      });
  }, []);

  const stopTimer = () => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  };

  const startMicRecording = useCallback(async () => {
    setError(null);
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("Microphone recording is unavailable in this browser context.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          autoGainControl: !settings.audio.disableAgc,
          noiseSuppression: !settings.audio.disableNoiseSuppression,
          echoCancellation: !settings.audio.disableEchoCancellation,
        },
      });
      const ctx = new AudioContext();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }
      const source = ctx.createMediaStreamSource(stream);
      const processor = ctx.createScriptProcessor(4096, 1, 1);
      const silentGain = ctx.createGain();
      silentGain.gain.value = 0;
      chunksRef.current = [];
      sampleRateRef.current = ctx.sampleRate;

      processor.onaudioprocess = (ev) => {
        const input = ev.inputBuffer.getChannelData(0);
        chunksRef.current.push(new Float32Array(input));
      };
      source.connect(processor);
      processor.connect(silentGain);
      silentGain.connect(ctx.destination);

      streamRef.current = stream;
      audioCtxRef.current = ctx;
      processorRef.current = processor;
      startMsRef.current = performance.now();
      setElapsedSec(0);
      setIsRecordingMic(true);
      timerRef.current = window.setInterval(() => {
        setElapsedSec((performance.now() - startMsRef.current) / 1000);
      }, 200);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Microphone permission denied.");
    }
  }, [settings.audio]);

  const stopMicRecording = useCallback(async (): Promise<Blob | null> => {
    stopTimer();
    setIsRecordingMic(false);
    try {
      processorRef.current?.disconnect();
      streamRef.current?.getTracks().forEach((t) => t.stop());
      await audioCtxRef.current?.close();
    } catch {
      // ignore cleanup error
    }
    processorRef.current = null;
    streamRef.current = null;
    audioCtxRef.current = null;

    if (chunksRef.current.length === 0) return null;
    const blob = encodeWavFromFloat32(chunksRef.current, sampleRateRef.current);
    chunksRef.current = [];
    return blob;
  }, []);

  const startMidiRecording = useCallback(() => {
    setError(null);
    const access = midiAccessRef.current;
    if (!access || access.inputs.size === 0) {
      setError("No USB or Bluetooth MIDI piano detected. Connect a keyboard or use Mic / Audio Upload.");
      return;
    }
    midiEventsRef.current = [];
    setMidiEventCount(0);
    startMsRef.current = performance.now();
    setElapsedSec(0);
    setIsRecordingMidi(true);

    const onMessage = (msg: MIDIMessageEvent) => {
      if (!msg.data || msg.data.length < 3) return;
      const [status, d1, d2] = msg.data;
      const cmd = status & 0xf0;
      const timeSec = (performance.now() - startMsRef.current) / 1000;
      if (cmd === 0x90 && d2 > 0) {
        midiEventsRef.current.push({ type: "note_on", midi: d1, velocity: d2, timeSec });
      } else if (cmd === 0x80 || (cmd === 0x90 && d2 === 0)) {
        midiEventsRef.current.push({ type: "note_off", midi: d1, velocity: 0, timeSec });
      } else if (cmd === 0xb0 && d1 === 64) {
        midiEventsRef.current.push({ type: "pedal", value: d2, timeSec });
      }
      setMidiEventCount(midiEventsRef.current.length);
    };

    const preferred = settings.audio.preferredMidiInput.trim().toLowerCase();
    let attached = 0;
    access.inputs.forEach((inp) => {
      if (!preferred || (inp.name || "").toLowerCase().includes(preferred)) {
        inp.onmidimessage = onMessage;
        attached += 1;
      }
    });
    if (attached === 0) {
      access.inputs.forEach((inp) => {
        inp.onmidimessage = onMessage;
      });
    }

    timerRef.current = window.setInterval(() => {
      setElapsedSec((performance.now() - startMsRef.current) / 1000);
    }, 200);
  }, [settings.audio.preferredMidiInput]);

  const stopMidiRecording = useCallback((): CapturedMidiEvent[] => {
    stopTimer();
    setIsRecordingMidi(false);
    midiAccessRef.current?.inputs.forEach((inp) => {
      inp.onmidimessage = null;
    });
    const out = [...midiEventsRef.current];
    midiEventsRef.current = [];
    return out;
  }, []);

  useEffect(() => {
    return () => {
      stopTimer();
      try {
        processorRef.current?.disconnect();
        streamRef.current?.getTracks().forEach((t) => t.stop());
        void audioCtxRef.current?.close();
        midiAccessRef.current?.inputs.forEach((inp) => {
          inp.onmidimessage = null;
        });
      } catch {
        // ignore unmount cleanup error
      }
    };
  }, []);

  return {
    isRecordingMic,
    isRecordingMidi,
    elapsedSec,
    midiInputs,
    midiEventCount,
    error,
    clearError: () => setError(null),
    startMicRecording,
    stopMicRecording,
    startMidiRecording,
    stopMidiRecording,
  };
}
