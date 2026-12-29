import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ActivityIndicator,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";
import { SafeAreaProvider, SafeAreaView } from "react-native-safe-area-context";
import { Audio } from "expo-av";
import * as ImagePicker from "expo-image-picker";
import { WebView } from "react-native-webview";
import {
  AI_PROVIDER_CATALOG,
  DEFAULT_APP_SETTINGS,
  getProviderPreset,
  scoreTierLabel,
  type AiProviderPresetId,
  type AppSettings,
  type PracticeSessionSummary,
  type WorkWithEditions,
} from "@musix/music-core";
import { MusixMobileClient } from "./src/api/mobileClient";
import {
  buildMobileOsmdHtml,
  PIANO_AGC_OFF_RECORDING_OPTIONS,
  recordingFileMetaForPlatform,
} from "./src/recordingConfig";

type MobileTab = "practice" | "scan" | "settings";

export default function App() {
  const [serverUrl, setServerUrl] = useState("http://127.0.0.1:8000");
  const [serverUrlDraft, setServerUrlDraft] = useState("http://127.0.0.1:8000");
  const client = useMemo(() => new MusixMobileClient(serverUrl), [serverUrl]);

  const [tab, setTab] = useState<MobileTab>("practice");
  const [works, setWorks] = useState<WorkWithEditions[]>([]);
  const [activeWork, setActiveWork] = useState<WorkWithEditions | null>(null);
  const [activeEditionId, setActiveEditionId] = useState<string>("");
  const [musicXml, setMusicXml] = useState<string>("");
  const [recording, setRecording] = useState<Audio.Recording | null>(null);
  const recordingRef = useRef<Audio.Recording | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [session, setSession] = useState<PracticeSessionSummary | null>(null);
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_APP_SETTINGS);
  const [statusMessage, setStatusMessage] = useState<string>("");

  const activeEdition = useMemo(
    () =>
      activeWork?.editions.find((e) => e.id === activeEditionId) ??
      activeWork?.editions[0] ??
      null,
    [activeWork, activeEditionId]
  );

  const loadLibrary = useCallback(async () => {
    try {
      setStatusMessage("");
      const [loadedWorks, loadedSettings] = await Promise.all([
        client.listWorks(),
        client.getSettings(),
      ]);
      setWorks(loadedWorks);
      setSettings(loadedSettings);
      if (loadedWorks[0]) {
        setActiveWork(loadedWorks[0]);
        setActiveEditionId(loadedWorks[0].editions[0]?.id ?? "");
      }
    } catch (err) {
      setStatusMessage(err instanceof Error ? err.message : "Unable to reach Musix Studio API.");
    }
  }, [client]);

  useEffect(() => {
    void loadLibrary();
  }, [loadLibrary]);

  useEffect(() => {
    if (!activeEdition) {
      setMusicXml("");
      return;
    }
    let cancelled = false;
    setMusicXml("");
    client
      .getEditionMusicXml(activeEdition.id)
      .then((xml) => {
        if (!cancelled) setMusicXml(xml);
      })
      .catch((err) => {
        if (!cancelled) {
          setStatusMessage(err instanceof Error ? err.message : "Unable to load sheet music.");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [client, activeEdition?.id]);

  // Ensure active recording is cleanly unloaded on unmount
  useEffect(() => {
    return () => {
      if (recordingRef.current) {
        void recordingRef.current.stopAndUnloadAsync().catch(() => {});
        recordingRef.current = null;
      }
    };
  }, []);

  const handleSelectWork = (w: WorkWithEditions) => {
    setActiveWork(w);
    setActiveEditionId(w.editions[0]?.id ?? "");
    setSession(null);
    setMusicXml("");
  };

  const toggleRecording = async () => {
    if (!activeEdition) return;
    try {
      if (!recording) {
        setStatusMessage("");
        const perm = await Audio.requestPermissionsAsync();
        if (!perm.granted) {
          setStatusMessage("Microphone permission is required to record piano practice.");
          return;
        }
        await Audio.setAudioModeAsync({
          allowsRecordingIOS: true,
          playsInSilentModeIOS: true,
        });
        const rec = new Audio.Recording();
        await rec.prepareToRecordAsync(
          PIANO_AGC_OFF_RECORDING_OPTIONS as unknown as Audio.RecordingOptions
        );
        await rec.startAsync();
        recordingRef.current = rec;
        setRecording(rec);
        return;
      }

      await recording.stopAndUnloadAsync();
      const uri = recording.getURI();
      recordingRef.current = null;
      setRecording(null);
      await Audio.setAudioModeAsync({ allowsRecordingIOS: false, playsInSilentModeIOS: true });
      if (!uri) return;

      const fileMeta = recordingFileMetaForPlatform(Platform.OS);
      setAnalyzing(true);
      const result = await client.uploadAudioTake({
        uri,
        filename: fileMeta.filename,
        mimeType: fileMeta.mimeType,
        editionId: activeEdition.id,
        genreProfile: activeWork?.genreProfile ?? "classical",
      });
      setSession(result);
    } catch (err) {
      setStatusMessage(err instanceof Error ? err.message : "Recording or analysis failed.");
    } finally {
      setAnalyzing(false);
    }
  };

  const handleScanPhoto = async () => {
    try {
      const perm = await ImagePicker.requestCameraPermissionsAsync();
      if (!perm.granted) {
        setStatusMessage("Camera permission is required to photograph sheet music.");
        return;
      }
      const picked = await ImagePicker.launchCameraAsync({ quality: 0.9 });
      if (picked.canceled || !picked.assets[0]) return;
      setAnalyzing(true);
      const res = await client.uploadSheetScan({
        uri: picked.assets[0].uri,
        filename: "sheet-capture.jpg",
        mimeType: "image/jpeg",
        title: "Camera Sheet Scan",
      });
      const refreshed = await client.listWorks();
      setWorks(refreshed);
      setActiveWork(res.work);
      setActiveEditionId(res.work.editions[0]?.id ?? "");
      setStatusMessage(`Engraved clean sheet (${Math.round(res.confidenceScore)}% OMR confidence).`);
      setTab("practice");
    } catch (err) {
      setStatusMessage(err instanceof Error ? err.message : "OMR scan failed.");
    } finally {
      setAnalyzing(false);
    }
  };

  const applyPreset = (id: AiProviderPresetId) => {
    const p = getProviderPreset(id);
    setSettings((prev) => ({
      ...prev,
      ai: {
        ...prev.ai,
        providerPreset: id,
        baseUrl: p.defaultBaseUrl || prev.ai.baseUrl,
        coachModel: p.defaultCoachModel || prev.ai.coachModel,
        visionModel: p.defaultVisionModel || prev.ai.visionModel,
      },
    }));
  };

  return (
    <SafeAreaProvider>
      <SafeAreaView style={styles.root}>
        <View style={styles.header}>
          <Text style={styles.brand}>Musix</Text>
          <View style={styles.tabRow}>
            {(["practice", "scan", "settings"] as MobileTab[]).map((t) => (
              <TouchableOpacity
                key={t}
                style={[styles.tabBtn, tab === t && styles.tabBtnActive]}
                onPress={() => setTab(t)}
              >
                <Text style={[styles.tabText, tab === t && styles.tabTextActive]}>
                  {t === "practice" ? "Practice" : t === "scan" ? "Scan OMR" : "Settings"}
                </Text>
              </TouchableOpacity>
            ))}
          </View>
        </View>

        {!!statusMessage && (
          <View style={styles.banner}>
            <Text style={styles.bannerText}>{statusMessage}</Text>
          </View>
        )}

        {tab === "practice" && (
          <ScrollView contentContainerStyle={styles.body}>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.chipScroll}>
              {works.map((w) => (
                <TouchableOpacity
                  key={w.id}
                  style={[styles.chip, activeWork?.id === w.id && styles.chipActive]}
                  onPress={() => handleSelectWork(w)}
                >
                  <Text style={styles.chipText}>{w.title}</Text>
                </TouchableOpacity>
              ))}
            </ScrollView>

            {activeWork && (
              <View style={styles.card}>
                <Text style={styles.pieceTitle}>{activeWork.title}</Text>
                <Text style={styles.pieceMeta}>
                  {activeWork.composer} · {activeEdition?.keySignature} ·{" "}
                  {Math.round(activeEdition?.tempoBpm ?? 96)} BPM
                </Text>

                {activeWork.editions.length > 1 && (
                  <ScrollView horizontal showsHorizontalScrollIndicator={false}>
                    {activeWork.editions.map((ed) => (
                      <TouchableOpacity
                        key={ed.id}
                        style={[styles.chip, activeEdition?.id === ed.id && styles.chipActive]}
                        onPress={() => setActiveEditionId(ed.id)}
                      >
                        <Text style={styles.chipText}>{ed.label}</Text>
                      </TouchableOpacity>
                    ))}
                  </ScrollView>
                )}

                <View style={styles.scoreBox}>
                  {musicXml ? (
                    <WebView
                      originWhitelist={["about:blank", "https://cdn.jsdelivr.net"]}
                      source={{ html: buildMobileOsmdHtml(musicXml, 0.78) }}
                      onMessage={(ev) => {
                        try {
                          const parsed = JSON.parse(ev.nativeEvent.data) as {
                            type?: string;
                            message?: string;
                          };
                          if (parsed.type === "osmd_error" && parsed.message) {
                            setStatusMessage(parsed.message);
                          }
                        } catch {
                          // ignore non-JSON webview message
                        }
                      }}
                      style={{ flex: 1, backgroundColor: "#fcfbf8" }}
                    />
                  ) : (
                    <ActivityIndicator />
                  )}
                </View>

                <TouchableOpacity
                  style={[styles.primaryBtn, recording && styles.recordBtn]}
                  onPress={() => void toggleRecording()}
                  disabled={analyzing}
                >
                  <Text style={styles.primaryBtnText}>
                    {analyzing
                      ? "Analyzing Take..."
                      : recording
                      ? "Stop & Analyze Take"
                      : "Record Piano Practice"}
                  </Text>
                </TouchableOpacity>
                <Text style={styles.noteText}>
                  Mic quality ignored · Relative within-piece dynamics active
                </Text>
              </View>
            )}

            {session?.report && (
              <View style={styles.card}>
                <Text style={styles.scoreBig}>
                  {Math.round(session.overallScore)} / 100 · {scoreTierLabel(session.overallScore)}
                </Text>
                <Text style={styles.pieceMeta}>
                  Pitch {Math.round(session.scores.pitch)} · Rhythm{" "}
                  {Math.round(session.scores.rhythm)} · Dynamics{" "}
                  {Math.round(session.scores.dynamics)} · Pedal {Math.round(session.scores.pedal)}
                </Text>
                <Text style={styles.coachText}>{session.report.coach.summary}</Text>
              </View>
            )}
          </ScrollView>
        )}

        {tab === "scan" && (
          <View style={styles.body}>
            <View style={styles.card}>
              <Text style={styles.pieceTitle}>Camera Sheet Scanner (OMR)</Text>
              <Text style={styles.coachText}>
                Photograph printed piano sheet music. Musix auto-deskews tilt, removes lighting
                shadows, extracts notes & staves, and re-engraves clean vector MusicXML.
              </Text>
              <TouchableOpacity
                style={styles.primaryBtn}
                onPress={() => void handleScanPhoto()}
                disabled={analyzing}
              >
                <Text style={styles.primaryBtnText}>
                  {analyzing ? "Re-Engraving Scan..." : "Capture Sheet Photo"}
                </Text>
              </TouchableOpacity>
            </View>
          </View>
        )}

        {tab === "settings" && (
          <ScrollView contentContainerStyle={styles.body}>
            <View style={styles.card}>
              <Text style={styles.pieceTitle}>Studio Connection & BYOK AI</Text>
              <Text style={styles.label}>Musix Studio Server URL</Text>
              <View style={styles.rowGap}>
                <TextInput
                  style={[styles.input, { flex: 1 }]}
                  value={serverUrlDraft}
                  onChangeText={setServerUrlDraft}
                  autoCapitalize="none"
                  placeholder="http://192.168.1.20:8000"
                />
                <TouchableOpacity
                  style={styles.secondaryBtn}
                  onPress={() => setServerUrl(serverUrlDraft)}
                >
                  <Text style={styles.secondaryBtnText}>Connect</Text>
                </TouchableOpacity>
              </View>

              <Text style={styles.label}>AI Provider Preset</Text>
              <ScrollView horizontal showsHorizontalScrollIndicator={false}>
                {AI_PROVIDER_CATALOG.map((p) => (
                  <TouchableOpacity
                    key={p.id}
                    style={[styles.chip, settings.ai.providerPreset === p.id && styles.chipActive]}
                    onPress={() => applyPreset(p.id)}
                  >
                    <Text style={styles.chipText}>{p.shortLabel}</Text>
                  </TouchableOpacity>
                ))}
              </ScrollView>

              <Text style={styles.label}>Base URL</Text>
              <TextInput
                style={styles.input}
                value={settings.ai.baseUrl}
                onChangeText={(v) =>
                  setSettings({ ...settings, ai: { ...settings.ai, baseUrl: v } })
                }
                autoCapitalize="none"
              />

              <Text style={styles.label}>Coach Model</Text>
              <TextInput
                style={styles.input}
                value={settings.ai.coachModel}
                onChangeText={(v) =>
                  setSettings({ ...settings, ai: { ...settings.ai, coachModel: v } })
                }
                autoCapitalize="none"
              />

              <Text style={styles.label}>API Key</Text>
              <TextInput
                style={styles.input}
                value={settings.ai.apiKey}
                onChangeText={(v) =>
                  setSettings({ ...settings, ai: { ...settings.ai, apiKey: v } })
                }
                secureTextEntry
                autoCapitalize="none"
              />

              <TouchableOpacity
                style={styles.primaryBtn}
                onPress={async () => {
                  try {
                    const saved = await client.saveSettings(settings);
                    setSettings(saved);
                    setStatusMessage("Saved BYOK settings to Musix Studio.");
                  } catch (err) {
                    setStatusMessage(
                      err instanceof Error ? err.message : "Failed to save settings."
                    );
                  }
                }}
              >
                <Text style={styles.primaryBtnText}>Save Settings</Text>
              </TouchableOpacity>
            </View>
          </ScrollView>
        )}
      </SafeAreaView>
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#f4f2ed" },
  header: {
    paddingHorizontal: 16,
    paddingVertical: 12,
    backgroundColor: "#fcfbf8",
    borderBottomWidth: 1,
    borderBottomColor: "rgba(24,24,27,0.09)",
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
  },
  brand: { fontSize: 22, fontWeight: "600", color: "#18181b" },
  tabRow: { flexDirection: "row", backgroundColor: "#eae6df", borderRadius: 8, padding: 3 },
  tabBtn: { paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6 },
  tabBtnActive: { backgroundColor: "#ffffff" },
  tabText: { fontSize: 12.5, color: "#52525b", fontWeight: "500" },
  tabTextActive: { color: "#18181b", fontWeight: "600" },
  banner: { backgroundColor: "#fef3c7", padding: 10, margin: 12, borderRadius: 8 },
  bannerText: { fontSize: 12.5, color: "#92400e" },
  body: { padding: 14, gap: 14 },
  rowGap: { flexDirection: "row", gap: 8, alignItems: "center" },
  chipScroll: { flexGrow: 0, marginBottom: 4 },
  chip: {
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 8,
    backgroundColor: "#ffffff",
    borderWidth: 1,
    borderColor: "rgba(24,24,27,0.1)",
    marginRight: 8,
  },
  chipActive: { borderColor: "#18181b", backgroundColor: "#fcfbf8" },
  chipText: { fontSize: 13, fontWeight: "500", color: "#18181b" },
  card: {
    backgroundColor: "#ffffff",
    borderRadius: 12,
    padding: 16,
    borderWidth: 1,
    borderColor: "rgba(24,24,27,0.09)",
    gap: 10,
  },
  pieceTitle: { fontSize: 20, fontWeight: "600", color: "#18181b" },
  pieceMeta: { fontSize: 12.5, color: "#52525b" },
  scoreBox: {
    height: 240,
    borderRadius: 8,
    overflow: "hidden",
    borderWidth: 1,
    borderColor: "rgba(24,24,27,0.08)",
    backgroundColor: "#fcfbf8",
  },
  primaryBtn: {
    backgroundColor: "#18181b",
    paddingVertical: 12,
    borderRadius: 8,
    alignItems: "center",
  },
  secondaryBtn: {
    backgroundColor: "#eae6df",
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 8,
  },
  secondaryBtnText: { color: "#18181b", fontWeight: "600", fontSize: 13 },
  recordBtn: { backgroundColor: "#b91c1c" },
  primaryBtnText: { color: "#ffffff", fontWeight: "600", fontSize: 14 },
  noteText: { fontSize: 11.5, color: "#71717a", textAlign: "center" },
  scoreBig: { fontSize: 22, fontWeight: "700", color: "#18181b" },
  coachText: { fontSize: 13.5, lineHeight: 20, color: "#27272a" },
  label: { fontSize: 12.5, fontWeight: "600", color: "#18181b", marginTop: 6 },
  input: {
    borderWidth: 1,
    borderColor: "rgba(24,24,27,0.18)",
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 8,
    backgroundColor: "#fcfbf8",
  },
});
