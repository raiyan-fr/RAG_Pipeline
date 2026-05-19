// src/components/VoiceChat.jsx
// Full-screen voice conversation overlay for the ChatPreview panel.
//
// State machine:
//   IDLE → LISTENING → PROCESSING → SPEAKING → LISTENING (auto-loop)
//
// Uses Web Speech API (SpeechRecognition) for STT and the browser's built-in
// SpeechSynthesis for TTS — zero extra dependencies, zero cost.
//
// Language is auto-detected from each transcript by counting Unicode script
// characters (Devanagari → hi, Telugu → te, Tamil → ta, Bengali → bn,
// Latin → en). The detected language is then used for both the RAG API call
// (so Gemini replies in the same language) and the TTS voice selection.
// No manual language picker needed.
//
// If the user speaks while the AI is talking, a tap on the ring interrupts
// TTS and immediately restarts the mic (barge-in / interruption support).

import { useState, useEffect, useRef } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { api } from "../lib/api.js";
import MdText from "../lib/MdText.jsx";
import { detectLangFromText, HINDI_ROMAN_SEED } from "../lib/detectLang.js";

// Maps app language codes → BCP-47 for SpeechSynthesis voice selection.
// hi-en (Hinglish) → hi-IN: an Indian-accented voice handles English words
// naturally; an English-accented voice mangling Hindi words sounds absurd.
const LANG_TO_BCP47 = {
  en:    "en-IN",   // en-IN preferred over en-US — Indian accent suits the context
  "hi-en": "hi-IN", // Hinglish → Hindi voice
  hi:    "hi-IN",
  sa:    "hi-IN",   // Sanskrit — closest available
  te:    "te-IN",
  ta:    "ta-IN",
  bn:    "bn-IN",
  mr:    "mr-IN",
};

/**
 * Detect spoken language from a transcript by counting Unicode script chars.
 * Returns an app language code ("en", "hi", "te", etc.).
 * Falls back to "en" if no dominant script is found.
 */

const S = { IDLE: "idle", LISTENING: "listening", PROCESSING: "processing", SPEAKING: "speaking" };

export default function VoiceChat({ god, onClose, sysTxt, augTxt, grtTxt }) {
  const t = useTheme();
  const [phase, setPhase]             = useState(S.IDLE);
  const [transcript, setTranscript]   = useState("");
  const [aiResponse, setAiResponse]   = useState("");
  const [history, setHistory]         = useState([]);
  const [error, setError]             = useState(null);
  const [detectedLang, setDetectedLang] = useState(null);  // null = not yet detected

  const sessionId        = useRef(crypto.randomUUID());
  const abortRef         = useRef(false);
  const recognitionRef   = useRef(null);
  const audioCtxRef      = useRef(null);      // Web Audio API AudioContext (streaming TTS)
  const ttsReaderRef     = useRef(null);      // ReadableStreamDefaultReader (cancel on abort)
  const ttsPromiseRef    = useRef(null);      // pre-fired ttsFetch Promise<Response>
  const fns              = useRef({});        // mutual-recursion bridge
  const detectedLangRef  = useRef("en");      // ref copy so speak/processQuery always see latest value
  const hindiWordsRef    = useRef(HINDI_ROMAN_SEED); // populated from backend JSON on mount

  // Fetch the Romanized Hindi word list from the backend once on mount.
  // Editing app/config_data/hindi_roman_words.json is all that's needed to add words.
  useEffect(() => {
    api.getHindiRomanWords().then(words => {
      if (words?.length) hindiWordsRef.current = new Set(words);
    }).catch(() => { /* keep seed set on failure */ });
  }, []);

  // ── speak — Gemini TTS streamed via Web Audio API ─────────────────
  fns.current.speak = async (_text) => {
    if (abortRef.current) return;

    // Stop any currently playing Web Audio context
    if (audioCtxRef.current) {
      try { audioCtxRef.current.close(); } catch (_) {}
      audioCtxRef.current = null;
    }
    if (ttsReaderRef.current) {
      try { ttsReaderRef.current.cancel(); } catch (_) {}
      ttsReaderRef.current = null;
    }

    // Clean text — also used as browser SpeechSynthesis fallback
    const clean = _text
      .split("\n").filter((ln) => !ln.trimStart().startsWith(">")).join("\n")
      .replace(/\*\*(.+?)\*\*/g, "$1")
      .replace(/[*_`#>[\]]/g, "")
      .replace(/\n+/g, " ")
      .trim();

    setPhase(S.SPEAKING);

    try {
      // Use the pre-fired Response promise if available, else start a new fetch.
      const resPromise = ttsPromiseRef.current
        || api.ttsFetch(clean, detectedLangRef.current, god || null);
      ttsPromiseRef.current = null;
      const res = await resPromise;
      if (abortRef.current) return;

      // ── Web Audio API streaming playback ───────────────────────────
      // WAV is 24 kHz 16-bit mono. We skip the 44-byte header then schedule
      // each incoming HTTP chunk immediately so playback starts on the first
      // PCM bytes (~200-400ms after request begins).
      const SAMPLE_RATE = 24000;
      const CHANNELS    = 1;
      const WAV_HDR     = 44;

      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      audioCtxRef.current = ctx;
      if (ctx.state === "suspended") await ctx.resume();

      const reader = res.body.getReader();
      ttsReaderRef.current = reader;

      let buf        = new Uint8Array(0);
      let hdrSkipped = false;
      let schedAt    = ctx.currentTime + 0.08; // small initial offset

      const playPcm = (pcmBytes) => {
        if (pcmBytes.length < 2) return;
        const samples = new Int16Array(
          pcmBytes.buffer, pcmBytes.byteOffset, Math.floor(pcmBytes.length / 2)
        );
        if (samples.length === 0) return;
        const audioBuffer = ctx.createBuffer(CHANNELS, samples.length, SAMPLE_RATE);
        const channel     = audioBuffer.getChannelData(0);
        for (let i = 0; i < samples.length; i++) channel[i] = samples[i] / 32768.0;
        const src = ctx.createBufferSource();
        src.buffer = audioBuffer;
        src.connect(ctx.destination);
        const startAt = Math.max(schedAt, ctx.currentTime + 0.01);
        src.start(startAt);
        schedAt = startAt + audioBuffer.duration;
      };

      // Read stream and play each chunk as it arrives
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (abortRef.current) { reader.cancel(); break; }

        // Append to buffer
        const merged = new Uint8Array(buf.length + value.length);
        merged.set(buf);
        merged.set(value, buf.length);
        buf = merged;

        // Skip WAV header bytes
        if (!hdrSkipped) {
          if (buf.length < WAV_HDR) continue;
          buf = buf.slice(WAV_HDR);
          hdrSkipped = true;
        }

        // Play all available PCM, keep any odd trailing byte
        if (buf.length >= 2) {
          const playLen = buf.length & ~1; // round down to even
          playPcm(buf.slice(0, playLen));
          buf = buf.slice(playLen);
        }
      }

      // Play any leftover bytes after stream ends
      if (!abortRef.current && buf.length >= 2) playPcm(buf);

      // Wait until scheduled audio finishes, then transition to listening.
      // Use a deterministic sleep rather than onended (which can misfire).
      if (!abortRef.current) {
        const remainMs = Math.max(0, (schedAt - ctx.currentTime) * 1000) + 200;
        await new Promise((r) => setTimeout(r, remainMs));
      }

      try { ctx.close(); } catch (_) {}
      audioCtxRef.current = null;
      ttsReaderRef.current = null;
      if (!abortRef.current) fns.current.startListening();

    } catch (_err) {
      // Fallback: browser speechSynthesis if Gemini TTS fails
      const locale = LANG_TO_BCP47[detectedLangRef.current] || "en-US";
      const utt = new SpeechSynthesisUtterance(clean);
      utt.lang = locale;
      utt.rate = 0.92;
      const voices = window.speechSynthesis?.getVoices() || [];
      const match = voices.find((v) => v.lang === locale) || voices.find((v) => v.lang.startsWith(locale.split("-")[0]));
      if (match) utt.voice = match;
      utt.onend  = () => { if (!abortRef.current) fns.current.startListening(); };
      utt.onerror = () => { if (!abortRef.current) fns.current.startListening(); };
      window.speechSynthesis?.speak(utt);
    }
  };

  // ── process query through RAG ────────────────────────────────────────────
  fns.current.processQuery = async (query) => {
    if (abortRef.current) return;
    setPhase(S.PROCESSING);
    setTranscript(query);
    setAiResponse("");
    setError(null);

    // Detect language from what the user just said and apply it going forward.
    const lang = detectLangFromText(query, hindiWordsRef.current);
    detectedLangRef.current = lang;
    setDetectedLang(lang);

    let fullText = "";
    try {
      // Pass the frontend-detected lang as a hint; backend will override via
      // langdetect and emit a detected_language event with the authoritative value.
      for await (const evt of api.testPrompt(query, lang, {
        god:            god || undefined,
        session_id:     sessionId.current,
        voice_mode:     true,
        system_prompt_override:              sysTxt || undefined,
        augmented_query_template_override:   augTxt || undefined,
        greeting_template_override:          grtTxt || undefined,
      })) {
        if (abortRef.current) break;
        if (evt.type === "token") {
          fullText += evt.content;
          setAiResponse(fullText);
        } else if (evt.type === "detected_language") {
          // Backend confirmed the real language (langdetect beats Unicode heuristics
          // for Romanized Hindi like "mera naam"). Update ref immediately so the
          // upcoming speak() call uses the correct TTS voice.
          detectedLangRef.current = evt.language;
          setDetectedLang(evt.language);
        } else if (evt.type === "error") {
          throw new Error(evt.message);
        }
      }

      if (!abortRef.current && fullText) {
        // Start TTS fetch immediately (parallel with setHistory update).
        // Strip blockquote lines client-side too so the fetch payload is small.
        const ttsText = fullText
          .split("\n")
          .filter((ln) => !ln.trimStart().startsWith(">"))
          .join("\n");
        // Pre-fire the fetch (returns Response with headers, body not yet buffered)
        ttsPromiseRef.current = api.ttsFetch(
          ttsText
            .replace(/\*\*(.+?)\*\*/g, "$1")
            .replace(/[*_`#>[\]]/g, "")
            .replace(/\n+/g, " ")
            .trim(),
          detectedLangRef.current,
          god || null,
        );
        setHistory((h) => [
          ...h,
          { role: "user", text: query },
          { role: "ai",   text: fullText },
        ]);
        await fns.current.speak(fullText);
      }
    } catch (err) {
      if (!abortRef.current) {
        setError(err.message);
        setPhase(S.IDLE);
      }
    }
  };

  // ── start mic ────────────────────────────────────────────────────────────
  fns.current.startListening = () => {
    if (abortRef.current) return;
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      setError("Voice input is not supported in this browser (try Chrome or Edge).");
      return;
    }

    const rec = new SR();
    // Empty string → browser uses OS/app default but still accepts input
    // in other scripts. Actual language routing happens after transcript
    // via detectLangFromText(), so we don't lock users into one language.
    rec.lang              = "";
    rec.interimResults    = true;
    rec.maxAlternatives   = 1;
    rec.continuous        = false;
    recognitionRef.current = rec;

    let finalTranscript = "";

    rec.onstart = () => { setPhase(S.LISTENING); setError(null); };

    rec.onresult = (e) => {
      finalTranscript = "";
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript;
        if (e.results[i].isFinal) finalTranscript += t;
        else interim += t;
      }
      setTranscript((finalTranscript || interim).trim());
    };

    rec.onend = () => {
      if (abortRef.current) return;
      const q = finalTranscript.trim();
      if (q) fns.current.processQuery(q);
      else   fns.current.startListening();   // silence — loop back
    };

    rec.onerror = (e) => {
      if (abortRef.current) return;
      if (e.error === "no-speech" || e.error === "aborted") {
        fns.current.startListening();
        return;
      }
      setError(`Microphone error: ${e.error}`);
      setPhase(S.IDLE);
    };

    rec.start();
  };

  // ── lifecycle ────────────────────────────────────────────────────────────
  useEffect(() => {
    abortRef.current = false;
    const t = setTimeout(() => fns.current.startListening(), 400);
    return () => {
      clearTimeout(t);
      abortRef.current = true;
      recognitionRef.current?.abort();
      window.speechSynthesis?.cancel();
      if (audioCtxRef.current) { try { audioCtxRef.current.close(); } catch (_) {} audioCtxRef.current = null; }
      if (ttsReaderRef.current) { try { ttsReaderRef.current.cancel(); } catch (_) {} ttsReaderRef.current = null; }
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // ── barge-in: interrupt AI mid-speech and restart mic immediately ─────────
  function handleInterrupt() {
    if (audioCtxRef.current) { try { audioCtxRef.current.close(); } catch (_) {} audioCtxRef.current = null; }
    if (ttsReaderRef.current) { try { ttsReaderRef.current.cancel(); } catch (_) {} ttsReaderRef.current = null; }
    window.speechSynthesis?.cancel();
    recognitionRef.current?.abort();
    setTimeout(() => { if (!abortRef.current) fns.current.startListening(); }, 80);
  }

  function handleClose() {
    abortRef.current = true;
    recognitionRef.current?.abort();
    if (audioCtxRef.current) { try { audioCtxRef.current.close(); } catch (_) {} audioCtxRef.current = null; }
    if (ttsReaderRef.current) { try { ttsReaderRef.current.cancel(); } catch (_) {} ttsReaderRef.current = null; }
    ttsPromiseRef.current = null;
    window.speechSynthesis?.cancel();
    onClose();
  }

  // ── visuals ───────────────────────────────────────────────────────────────
  const ringColor = {
    [S.IDLE]:       t.border,
    [S.LISTENING]:  t.accent2,
    [S.PROCESSING]: "#e67e22",
    [S.SPEAKING]:   "#27ae60",
  }[phase];

  const phaseLabel = {
    [S.IDLE]:       "Starting mic…",
    [S.LISTENING]:  "Listening — speak now",
    [S.PROCESSING]: "Searching scriptures…",
    [S.SPEAKING]:   "Speaking — tap ring to interrupt",
  }[phase];

  const isInterruptable = phase === S.SPEAKING;

  return (
    <div style={{
      position: "absolute", inset: 0, zIndex: 50,
      background: t.bg, display: "flex", flexDirection: "column",
      borderRadius: 9, overflow: "hidden",
    }}>
      {/* ── Header ── */}
      <div style={{
        padding: "8px 12px", borderBottom: `1px solid ${t.border}`,
        display: "flex", alignItems: "center", justifyContent: "space-between",
      }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <I.Phone size={13} style={{ color: t.accent2 }}/>
          <span style={{ fontSize: "0.72rem", fontWeight: 600, color: t.accent2 }}>
            Voice Conversation
          </span>
          {god && (
            <span style={{ fontSize: "0.64rem", color: t.textFaint, marginLeft: 4 }}>
              — {god}
            </span>
          )}
          <span style={{ fontSize: "0.6rem", color: t.textFaint, marginLeft: 4, background: t.surface2, padding: "1px 6px", borderRadius: 4, border: `1px solid ${t.border}` }}>
            {detectedLang ? `${LANG_TO_BCP47[detectedLang] || detectedLang} ✓` : "auto-detect"}
          </span>
        </div>
        <button
          onClick={handleClose}
          style={{ background: "none", border: "none", color: t.textFaint, cursor: "pointer", fontSize: "0.7rem", padding: "2px 6px" }}
        >
          ✕ Exit
        </button>
      </div>

      {/* ── Main area ── */}
      <div style={{
        flex: 1, display: "flex", flexDirection: "column",
        alignItems: "center", justifyContent: "center",
        gap: 20, padding: "20px 16px", overflowY: "auto",
      }}>
        {/* Animated pulse ring */}
        <div
          onClick={isInterruptable ? handleInterrupt : undefined}
          title={isInterruptable ? "Tap to interrupt" : undefined}
          style={{
            width: 88, height: 88, borderRadius: "50%",
            border: `3px solid ${ringColor}`,
            display: "flex", alignItems: "center", justifyContent: "center",
            cursor: isInterruptable ? "pointer" : "default",
            flexShrink: 0,
            boxShadow: phase !== S.IDLE
              ? `0 0 0 8px ${ringColor}22, 0 0 0 16px ${ringColor}0d`
              : "none",
            transition: "border-color 0.35s ease, box-shadow 0.35s ease",
          }}
        >
          {phase === S.LISTENING  && <I.Mic     size={30} style={{ color: t.accent2 }}/>}
          {phase === S.PROCESSING && <I.Mic     size={30} style={{ color: "#e67e22", opacity: 0.6 }}/>}
          {phase === S.SPEAKING   && <I.Volume  size={30} style={{ color: "#27ae60" }}/>}
          {phase === S.IDLE       && <I.Mic     size={30} style={{ color: t.textFaint }}/>}
        </div>

        <span style={{ fontSize: "0.73rem", color: t.textSoft, fontWeight: 500, textAlign: "center" }}>
          {phaseLabel}
        </span>

        {/* User transcript bubble */}
        {transcript && (
          <div style={{
            maxWidth: "82%", padding: "8px 14px",
            background: t.userBubble, borderRadius: 10,
            fontSize: "0.8rem", color: t.text, lineHeight: 1.5,
            alignSelf: "flex-end", marginRight: "4%",
          }}>
            {transcript}
          </div>
        )}

        {/* AI response bubble */}
        {aiResponse && (
          <div style={{
            maxWidth: "82%", padding: "8px 14px",
            background: t.aiBubble, border: `1px solid ${t.border}`,
            borderRadius: 10, fontSize: "0.8rem", color: t.text,
            lineHeight: 1.55, alignSelf: "flex-start", marginLeft: "4%",
          }}>
            <MdText text={aiResponse} streaming={phase === S.PROCESSING} color={t.text} />
          </div>
        )}

        {error && (
          <div style={{
            padding: "8px 14px", background: "#3d1515",
            border: "1px solid #7d2020", borderRadius: 8,
            fontSize: "0.74rem", color: "#ff8080",
            maxWidth: "82%", textAlign: "center",
          }}>
            {error}
          </div>
        )}
      </div>

      {/* ── Conversation history strip (last 3 turns) ── */}
      {history.length > 0 && (
        <div style={{
          borderTop: `1px solid ${t.border}`,
          padding: "5px 12px 6px",
          maxHeight: 64,
          overflowY: "auto",
          display: "flex", flexDirection: "column", gap: 2,
        }}>
          {history.slice(-6).map((m, i) => (
            <div key={i} style={{ fontSize: "0.63rem", color: t.textFaint, lineHeight: 1.3 }}>
              <span style={{ color: m.role === "user" ? t.accent2 : "#27ae60", marginRight: 4, fontWeight: 600 }}>
                {m.role === "user" ? "You" : "AI"}:
              </span>
              {m.text.length > 90 ? m.text.slice(0, 90) + "…" : m.text}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
