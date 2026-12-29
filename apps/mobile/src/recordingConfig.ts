/**
 * Platform-accurate Expo AV recording presets for piano practice.
 * - iOS: uncompressed 44.1kHz 16-bit linear PCM WAV.
 * - Android (under expo-av): high-bitrate MPEG-4 AAC (.m4a) so MIME & container always match.
 * Note: For true hardware-level iOS AVAudioSessionModeMeasurement & Android AudioRecord UNPROCESSED
 * PCM, pair with an Expo custom dev client / native audio module.
 */
export const PIANO_AGC_OFF_RECORDING_OPTIONS = {
  isMeteringEnabled: true,
  android: {
    extension: ".m4a",
    outputFormat: 2, // MPEG_4
    audioEncoder: 3, // AAC
    sampleRate: 44100,
    numberOfChannels: 1,
    bitRate: 256000,
  },
  ios: {
    extension: ".wav",
    outputFormat: "lpcm",
    audioQuality: 127, // MAX
    sampleRate: 44100,
    numberOfChannels: 1,
    bitRate: 705600,
    linearPCMBitDepth: 16,
    linearPCMIsBigEndian: false,
    linearPCMIsFloat: false,
  },
  web: {
    mimeType: "audio/wav",
    bitsPerSecond: 705600,
  },
} as const;

export function recordingFileMetaForPlatform(platformOs: string): {
  filename: string;
  mimeType: string;
} {
  if (platformOs === "android") {
    return { filename: "mobile-take.m4a", mimeType: "audio/mp4" };
  }
  return { filename: "mobile-take.wav", mimeType: "audio/wav" };
}

export function escapeJsonForInlineScript(value: unknown): string {
  return JSON.stringify(value)
    .replace(/</g, "\\u003c")
    .replace(/>/g, "\\u003e")
    .replace(/&/g, "\\u0026")
    .replace(/\u2028/g, "\\u2028")
    .replace(/\u2029/g, "\\u2029");
}

export function buildMobileOsmdHtml(musicXml: string, zoom = 0.85): string {
  const safeXmlLiteral = escapeJsonForInlineScript(musicXml);
  const safeZoom = Number.isFinite(zoom) ? Math.max(0.5, Math.min(2.0, zoom)) : 0.85;
  return `<!doctype html>
<html>
  <head>
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=2.0" />
    <style>
      body { margin: 0; padding: 12px; background: #fcfbf8; color: #18181b; font-family: -apple-system, sans-serif; }
      #osmd { width: 100%; }
      #err { color: #b91c1c; font-size: 13px; display: none; }
    </style>
    <script src="https://cdn.jsdelivr.net/npm/opensheetmusicdisplay@1.8.9/build/opensheetmusicdisplay.min.js" crossorigin="anonymous"></script>
  </head>
  <body>
    <div id="err"></div>
    <div id="osmd"></div>
    <script>
      (async () => {
        try {
          if (!window.opensheetmusicdisplay) {
            throw new Error("OSMD engraving library failed to load (check network connection).");
          }
          const osmd = new opensheetmusicdisplay.OpenSheetMusicDisplay("osmd", {
            autoResize: true,
            backend: "svg",
            drawTitle: false,
            drawComposer: false,
            drawingParameters: "compacttight"
          });
          await osmd.load(${safeXmlLiteral});
          osmd.zoom = ${safeZoom};
          osmd.render();
        } catch (err) {
          const msg = err && err.message ? err.message : String(err);
          const el = document.getElementById("err");
          if (el) { el.style.display = "block"; el.textContent = msg; }
          if (window.ReactNativeWebView && window.ReactNativeWebView.postMessage) {
            window.ReactNativeWebView.postMessage(JSON.stringify({ type: "osmd_error", message: msg }));
          }
        }
      })();
    </script>
  </body>
</html>`;
}
