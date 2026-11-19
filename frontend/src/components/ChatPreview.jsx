// src/components/ChatPreview.jsx
// Live chat preview panel on the right side of PromptEditorPage.
// Sends real queries to /admin/api/profiles/test and streams Gemini tokens
// via SSE, passing the current unsaved draft prompts as overrides so admins
// test exactly what they are editing — not what is saved in Firestore.
// Supports god-scoped retrieval: selecting a deity narrows the vector search
// to only chunks tagged with that god (e.g. Krishna → Gita + Mahabharata only).
// Voice chat: click the phone button to open a full-screen voice conversation
// overlay (VoiceChat.jsx) that uses STT + TTS with the same RAG backend.
import { useState, useEffect, useRef } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { api } from "../lib/api.js";
import VoiceChat from "./VoiceChat.jsx";
import MdText from "../lib/MdText.jsx";
import { detectLangFromText, HINDI_ROMAN_SEED } from "../lib/detectLang.js";

const DEFAULT_GODS = [
  { value: "", label: "All Deities" },
];

// Names for the test-scope switches; a new backend switch shows up under its key.
const SWITCH_LABELS = {
  rag_enabled: "RAG",
  show_verse_numbers: "Verse numbers",
  return_chat_enabled: "Return chat",
  verse_retry: "Verse retry",
  early_search: "Early search",
  practice_lang: "Practice in chat language",
};

export default function ChatPreview({ sysTxt, augTxt, grtTxt, profileName, profileId }) {
  const t = useTheme();
  const [msgs, setMsgs] = useState([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [god, setGod] = useState("");
  const [gods, setGods] = useState(DEFAULT_GODS);
  // Panel-only TEST model. "auto" = normal per-language routing. Picking a model
  // forces it for THIS preview chat only — production / real users are unaffected.
  const [testModel, setTestModel] = useState("auto");
  const [chatModels, setChatModels] = useState([]);
  // Show chapter.verse numbers on citations. Defaults to OFF: the ingested
  // translation is misaligned to the Sanskrit so verse NUMBERS are unreliable,
  // and the preview should reflect the cleaner default (name without a number).
  // Toggle on only when deliberately testing verse-number behaviour.
  const [showVerseNums, setShowVerseNums] = useState(false);
  // TEST-ONLY verse-identification modes (issue #14):
  //  - verseFromKnowledge: model supplies the canonical verse # from its training.
  //  - webVerse: OpenRouter web search (":online") verifies the # (needs an OpenRouter model).
  const [verseFromKnowledge, setVerseFromKnowledge] = useState(false);
  const [webVerse, setWebVerse] = useState(false);
  const [deityBg, setDeityBg] = useState(null); // URL for current god's bg image
  const [sourceCount, setSourceCount] = useState(null);
  const [suggestions, setSuggestions] = useState([]);
  const [listening, setListening] = useState(false);
  const [voiceError, setVoiceError] = useState(null);
  const [voiceChatOpen, setVoiceChatOpen] = useState(false);
  const ref = useRef(null);
  const recognitionRef = useRef(null);
  // Stable session ID — persists across messages so history is retained.
  // Reset to a fresh UUID whenever the user clears the chat.
  const sessionId = useRef(crypto.randomUUID());
  // The test user behind this chat. "New visit" keeps it, so memory and the return chat can be tried.
  const previewUser = useRef(crypto.randomUUID());
  const hindiWordsRef = useRef(HINDI_ROMAN_SEED);
  // The prompt this chat started on. Editing no longer wipes the chat; a note says
  // later replies use the edited text.
  const chatPromptKey = useRef(null);
  const promptKey = `${sysTxt}\u0000${augTxt}\u0000${grtTxt}`;
  const promptEdited = msgs.length > 0 && chatPromptKey.current !== null && chatPromptKey.current !== promptKey;
  // TEST scope of runtime_config/chat_settings: drives this preview only. This
  // component never writes the live scope.
  const [testSw, setTestSw] = useState(null);

  // Fetch deity list dynamically so newly-added custom deities appear here too.
  //
  // `enabled` means "LIVE IN THE APP" — the server's /api/gods reads exactly this
  // flag to build the user-facing roster. It must NOT also decide what this panel
  // can test: that coupling meant the only way to try a new deity was to ship it
  // to every user first. This preview is already isolated the same way the TEST
  // model is (POST /admin/api/profiles/test takes any god and never gates on
  // `enabled`, and passes apply_production_model=False) — so we list EVERY deity
  // here and just mark which ones are live, exactly like the test-model selector.
  useEffect(() => {
    api.listVoiceProfiles().then(res => {
      const deities = res.deities || {};
      const items = [
        { value: "", label: "All Deities" },
        ...Object.entries(deities)
          .filter(([k]) => k !== "_default")
          .map(([k, v]) => ({
            value: k,
            label: (v.label || k) + (v.enabled === false ? "  · test only" : ""),
            live: v.enabled !== false,
          }))
          // live deities first, then test-only; alphabetical within each group
          .sort((a, b) => (a.live === b.live)
            ? a.label.localeCompare(b.label)
            : (a.live ? -1 : 1)),
      ];
      setGods(items);
    }).catch(() => { /* keep DEFAULT_GODS on error */ });
  }, []);

  // True when the selected deity exists but is NOT live in the app — surfaced as
  // a badge so a tester never mistakes a panel-only preview for shipped behaviour.
  const godIsTestOnly = !!god && gods.some(g => g.value === god && g.live === false);

  // Load deity background image when god selection changes
  useEffect(() => {
    if (!god) { setDeityBg(null); return; }
    // Try fetching the deity media list to get the image URL
    api.listDeityMedia().then(res => {
      const m = (res.media || {})[god];
      setDeityBg(m?.image_url || null);
    }).catch(() => setDeityBg(null));
  }, [god]);

  // Keep Romanized Hindi word list in sync with backend config
  useEffect(() => {
    api.getHindiRomanWords().then(words => {
      if (words?.length) hindiWordsRef.current = new Set(words);
    }).catch(() => {});
  }, []);

  // Load the model registry (managed in Settings) so the preview can be tested
  // against any configured LLM. Only enabled models are offered.
  useEffect(() => {
    api.listChatModels()
      .then(r => setChatModels((r.models || []).filter(m => m.enabled)))
      .catch(() => { /* keep auto-only on error */ });
  }, []);

  function clearChat() {
    sessionId.current = crypto.randomUUID();
    previewUser.current = crypto.randomUUID();
    setMsgs([]);
    setSourceCount(null);
    setSuggestions([]);
  }

  function toggleVoice() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      setVoiceError("Voice input not supported in this browser.");
      return;
    }

    if (listening) {
      recognitionRef.current?.stop();
      return;
    }

    setVoiceError(null);
    const recognition = new SpeechRecognition();
    recognition.lang = "";
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    recognition.continuous = false;
    recognitionRef.current = recognition;

    let finalTranscript = "";

    recognition.onstart = () => setListening(true);

    recognition.onresult = (event) => {
      let interim = "";
      finalTranscript = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const t = event.results[i][0].transcript;
        if (event.results[i].isFinal) finalTranscript += t;
        else interim += t;
      }
      // Show interim results in input as user speaks
      setInput((finalTranscript || interim).trim());
    };

    recognition.onend = () => {
      setListening(false);
    };

    recognition.onerror = (event) => {
      setListening(false);
      if (event.error !== "no-speech" && event.error !== "aborted") {
        setVoiceError(`Mic error: ${event.error}`);
      }
    };

    recognition.start();
  }

  useEffect(() => { ref.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs]);

  // A new chat with the same test user: the same person coming back on another day.
  function newVisit() {
    sessionId.current = crypto.randomUUID();
    setMsgs([]);
    setSourceCount(null);
    setSuggestions([]);
  }

  // A different profile is a different prompt: start a new chat.
  useEffect(() => { clearChat(); }, [profileId]);

  useEffect(() => {
    api.getChatSettings().then(r => setTestSw(r.test || null)).catch(() => {});
  }, []);

  // Saved on click (no Save button) and only to the test scope.
  async function flipTestSwitch(key) {
    const next = !testSw[key];
    setTestSw({ ...testSw, [key]: next });
    try {
      const r = await api.setChatSettings("test", { [key]: next });
      setTestSw(r.test);
    } catch {
      api.getChatSettings().then(r => setTestSw(r.test || null)).catch(() => {});
    }
  }

  async function send(overrideQuery) {
    const q = (overrideQuery || input).trim();
    if (!q || loading) return;
    if (msgs.length === 0) chatPromptKey.current = promptKey;
    setInput("");
    setSourceCount(null);
    setSuggestions([]);
    setMsgs(p => [...p, { role: "user", text: q }]);
    setLoading(true);

    // Placeholder AI message that we'll stream tokens into
    const aiIdx = msgs.length + 1;
    setMsgs(p => [...p, { role: "ai", text: "", streaming: true }]);

    try {
      const overrides = {
        system_prompt_override: sysTxt || undefined,
        augmented_query_template_override: augTxt || undefined,
        greeting_template_override: grtTxt || undefined,
        profile_id: profileId || undefined,  // picks the conversation flow (v14 = mood flow)
        god: god || undefined,
        session_id: sessionId.current,
        preview_user: previewUser.current,
        model: testModel,             // panel-only test model — never affects production
        show_verse_numbers: showVerseNums,  // TEST-ONLY: keep verse numbers in preview
        verse_from_knowledge: verseFromKnowledge,  // TEST-ONLY: model supplies the verse #
        web_search: webVerse && testModel !== "auto",  // TEST-ONLY: needs an OpenRouter model
      };

      for await (const evt of api.testPrompt(q, detectLangFromText(q, hindiWordsRef.current), overrides)) {
        if (evt.type === "token") {
          setMsgs(p => p.map((m, i) =>
            i === aiIdx ? { ...m, text: m.text + evt.content } : m
          ));
        } else if (evt.type === "sources") {
          setSourceCount(evt.count);
        } else if (evt.type === "done") {
          setMsgs(p => p.map((m, i) =>
            i === aiIdx ? { ...m, streaming: false } : m
          ));
        } else if (evt.type === "suggestions") {
          setSuggestions(evt.suggestions || []);
        } else if (evt.type === "correction") {
          // Citation sanitizer removed a forbidden scripture quote after streaming.
          // Replace the entire AI message text with the corrected version.
          setMsgs(p => p.map((m, i) =>
            i === aiIdx ? { ...m, text: evt.text, streaming: false } : m
          ));
        } else if (evt.type === "error") {
          setMsgs(p => p.map((m, i) =>
            i === aiIdx ? { ...m, text: `Error: ${evt.message}`, error: true, streaming: false } : m
          ));
        }
      }
    } catch (err) {
      setMsgs(p => p.map((m, i) =>
        i === aiIdx ? { ...m, text: `Error: ${err.message}`, error: true, streaming: false } : m
      ));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", background: t.bg, borderRadius: 9, border: `1px solid ${t.border}`, overflow: "hidden", position: "relative" }}>
      {/* Deity background image */}
      {deityBg && (
        <>
          <div style={{ position: "absolute", inset: 0, zIndex: 0, backgroundImage: `url(${deityBg})`, backgroundSize: "cover", backgroundPosition: "center top", opacity: 0.28, pointerEvents: "none", borderRadius: 9 }}/>
          <div style={{ position: "absolute", inset: 0, zIndex: 0, background: "linear-gradient(to bottom, transparent 30%, rgba(0,0,0,0.55) 100%)", pointerEvents: "none", borderRadius: 9 }}/>
        </>
      )}
      {voiceChatOpen && (
        <VoiceChat
          god={god}
          sysTxt={sysTxt}
          augTxt={augTxt}
          grtTxt={grtTxt}
          onClose={() => setVoiceChatOpen(false)}
        />
      )}
      <div style={{ padding: "7px 12px", borderBottom: `1px solid ${t.border}`, display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 6, position: "relative", zIndex: 1 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
          <I.Eye style={{ color: t.accent2 }} size={14}/>
          <span style={{ fontSize: "0.72rem", fontWeight: 600, color: t.accent2 }}>Live Preview</span>
          {profileName && <span style={{ fontSize: "0.64rem", color: t.textFaint, marginLeft: 4 }}>— {profileName}</span>}
          {sourceCount !== null && (
            <span style={{ fontSize: "0.6rem", color: t.textFaint, marginLeft: 6, background: t.surface2, padding: "1px 6px", borderRadius: 4, border: `1px solid ${t.border}` }}>
              {sourceCount} chunk{sourceCount !== 1 ? "s" : ""} retrieved
            </span>
          )}
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
          <select
            value={testModel}
            onChange={e => { setTestModel(e.target.value); clearChat(); }}
            title="Test model — applies to this preview only, never to real users"
            style={{
              background: testModel === "auto" ? t.surface2 : `${t.accent2}1a`,
              border: `1px solid ${testModel === "auto" ? t.border : t.accent2}`,
              borderRadius: 5, color: testModel === "auto" ? t.textSoft : t.accent2,
              padding: "2px 6px", fontSize: "0.68rem", outline: "none", fontFamily: "inherit", maxWidth: 150,
            }}
          >
            <option value="auto">Auto (default)</option>
            {chatModels.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
          </select>
          <label title="Show chapter.verse numbers (test only — production strips them)"
                 style={{ display: "flex", alignItems: "center", gap: 3, fontSize: "0.62rem", color: showVerseNums ? t.accent2 : t.textFaint, cursor: "pointer", userSelect: "none" }}>
            <input type="checkbox" checked={showVerseNums} onChange={e => setShowVerseNums(e.target.checked)} style={{ cursor: "pointer", margin: 0 }}/>
            verse#
          </label>
          <label title="Let the model supply the canonical verse number from its own training (test only)"
                 style={{ display: "flex", alignItems: "center", gap: 3, fontSize: "0.62rem", color: verseFromKnowledge ? t.accent2 : t.textFaint, cursor: "pointer", userSelect: "none" }}>
            <input type="checkbox" checked={verseFromKnowledge} onChange={e => setVerseFromKnowledge(e.target.checked)} style={{ cursor: "pointer", margin: 0 }}/>
            LLM#
          </label>
          <label title={testModel === "auto" ? "Select an OpenRouter test model to enable web search" : "Verify the verse number via OpenRouter web search (slower, costs — test only)"}
                 style={{ display: "flex", alignItems: "center", gap: 3, fontSize: "0.62rem", color: testModel === "auto" ? t.textFaint : (webVerse ? t.accent2 : t.textFaint), cursor: testModel === "auto" ? "not-allowed" : "pointer", opacity: testModel === "auto" ? 0.45 : 1, userSelect: "none" }}>
            <input type="checkbox" checked={webVerse && testModel !== "auto"} disabled={testModel === "auto"} onChange={e => setWebVerse(e.target.checked)} style={{ cursor: testModel === "auto" ? "not-allowed" : "pointer", margin: 0 }}/>
            web#
          </label>
          <select value={god} onChange={e => { setGod(e.target.value); clearChat(); }}
                  title={godIsTestOnly ? "This deity is NOT live in the app — panel preview only" : undefined}
                  style={{ background: t.surface2, border: `1px solid ${godIsTestOnly ? t.accent2 : t.border}`, borderRadius: 5, color: godIsTestOnly ? t.accent2 : t.textSoft, padding: "2px 6px", fontSize: "0.68rem", outline: "none", fontFamily: "inherit" }}>
            {gods.map(g => <option key={g.value} value={g.value}>{g.label}</option>)}
          </select>
          {godIsTestOnly && (
            <span title="Not in the app roster (voice_profiles.enabled = false). Real users cannot see this deity."
                  style={{ fontSize: "0.58rem", color: t.accent2, border: `1px solid ${t.accent2}`, borderRadius: 4, padding: "1px 4px", whiteSpace: "nowrap", userSelect: "none" }}>
              TEST ONLY
            </span>
          )}
          <button
            onClick={() => setVoiceChatOpen(true)}
            title="Voice conversation"
            style={{ background: "none", border: "none", color: t.accent2, cursor: "pointer", padding: "2px 4px", display: "flex", alignItems: "center" }}
          >
            <I.Phone size={13}/>
          </button>
          <button onClick={newVisit} title="New chat with the same test user, as if they came back on another day" style={{ background: "none", border: `1px solid ${t.textFaint}`, borderRadius: 4, color: t.accent2, cursor: "pointer", padding: "1px 6px", fontSize: "0.62rem", whiteSpace: "nowrap" }}>New visit</button>
          <button onClick={clearChat} title="New test user, with nothing remembered" style={{ background: "none", border: "none", color: t.textFaint, cursor: "pointer", padding: "2px 4px", fontSize: "0.62rem", whiteSpace: "nowrap" }}>New test user ✕</button>
        </div>
      </div>
      {testSw && (
        <div title="Test switches change this preview for everyone using the panel. They never change the live app."
             style={{ padding: "4px 12px", borderBottom: `1px solid ${t.border}`, display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10, fontSize: "0.62rem", position: "relative", zIndex: 1 }}>
          <span style={{ color: t.textFaint }}>Test switches · saved on click · never live:</span>
          {Object.keys(testSw).map(k => (
            <label key={k} style={{ display: "flex", alignItems: "center", gap: 3, color: testSw[k] ? t.accent2 : t.textFaint, cursor: "pointer", userSelect: "none" }}>
              <input type="checkbox" checked={!!testSw[k]} onChange={() => flipTestSwitch(k)} style={{ cursor: "pointer", margin: 0 }}/>
              {SWITCH_LABELS[k] || k.replace(/_/g, " ")}
            </label>
          ))}
        </div>
      )}
      {promptEdited && (
        <div style={{ padding: "4px 12px", fontSize: "0.62rem", color: t.accent, background: t.surface2, borderBottom: `1px solid ${t.border}`, display: "flex", alignItems: "center", gap: 8, position: "relative", zIndex: 1 }}>
          Prompt edited since this chat began. Later replies use the edited text.
          <button onClick={clearChat} style={{ background: "none", border: `1px solid ${t.accent}`, borderRadius: 4, color: t.accent, cursor: "pointer", padding: "0 6px", fontSize: "0.62rem" }}>Restart</button>
        </div>
      )}
      <div style={{ flex: 1, overflowY: "auto", padding: 12, display: "flex", flexDirection: "column", gap: 10, position: "relative", zIndex: 1 }}>
        {msgs.length === 0 && (
          <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", flexDirection: "column", gap: 4, color: t.textFaint }}>
            <I.Shield style={{ color: t.textFaint }} size={24}/>
            <span style={{ fontSize: "0.72rem" }}>Test your prompt</span>
            <span style={{ fontSize: "0.62rem", color: t.textFaint, textAlign: "center", maxWidth: 240, marginTop: 4 }}>
              Queries run real retrieval + Gemini using the prompt currently in the editor (even unsaved changes).
            </span>
          </div>
        )}
        {msgs.map((m, i) => (
          <div key={i} style={{ alignSelf: m.role === "user" ? "flex-end" : "flex-start", maxWidth: "82%", display: "flex", flexDirection: "column", gap: 2 }}>
            <div style={{
              padding: "10px 14px",
              borderRadius: m.role === "user" ? "18px 18px 4px 18px" : "18px 18px 18px 4px",
              fontSize: "0.8rem",
              lineHeight: 1.6,
              background: m.role === "user" ? t.userBubble : m.error ? "#3d1515" : t.aiBubble,
              color: m.role === "user" ? (t.userBubbleText || "#fff") : m.error ? "#ff8080" : t.text,
              border: m.role === "ai" ? `1px solid ${m.error ? "#7d2020" : (t.aiBubbleBorder || t.border)}` : "none",
              boxShadow: m.role === "user"
                ? "0 2px 8px rgba(74,62,184,0.35)"
                : "0 1px 4px rgba(0,0,0,0.3)",
            }}>
              {m.role === "ai" && !m.error
                ? <MdText text={m.text} streaming={m.streaming} color={t.text}/>
                : <span style={{ whiteSpace: "pre-wrap" }}>{m.text}{m.streaming && <span style={{ opacity: 0.5 }}>▌</span>}</span>
              }
            </div>
          </div>
        ))}
        {loading && msgs[msgs.length - 1]?.streaming === false && (
          <div style={{ alignSelf: "flex-start", padding: "10px 16px", background: t.aiBubble, borderRadius: "18px 18px 18px 4px", border: `1px solid ${t.aiBubbleBorder || t.border}`, display: "flex", gap: 5, alignItems: "center" }}>
            {[0, 1, 2].map(i => <div key={i} style={{ width: 6, height: 6, borderRadius: "50%", background: t.accent2, animation: `pulse 1.2s infinite ${i * 0.2}s` }}/>)}
          </div>
        )}
        <div ref={ref}/>
      </div>
      {suggestions.length > 0 && (
        <div style={{ padding: "8px 10px", display: "flex", gap: 6, flexWrap: "wrap", borderTop: `1px solid ${t.border}`, background: t.surface, position: "relative", zIndex: 1 }}>
          {suggestions.map((s, i) => (
            <button
              key={i}
              onClick={() => send(s)}
              style={{
                background: t.chipBg || t.surface2,
                border: `1px solid ${t.chipBorder || t.accent2}`,
                borderRadius: 20,
                color: t.chipText || t.accent2,
                fontSize: "0.7rem",
                fontWeight: 500,
                padding: "5px 13px",
                cursor: "pointer",
                fontFamily: "inherit",
                transition: "all 0.15s ease",
                boxShadow: "0 1px 3px rgba(0,0,0,0.2)",
                lineHeight: 1.3,
              }}
              onMouseEnter={e => { e.currentTarget.style.background = t.chipBorder || t.accent2; e.currentTarget.style.color = "#fff"; }}
              onMouseLeave={e => { e.currentTarget.style.background = t.chipBg || t.surface2; e.currentTarget.style.color = t.chipText || t.accent2; }}
            >
              {s}
            </button>
          ))}
        </div>
      )}
      {voiceError && (
        <div style={{ padding: "3px 12px", fontSize: "0.65rem", color: "#ff8080", background: "#3d1515", borderTop: `1px solid ${t.border}` }}>
          {voiceError}
        </div>
      )}
      <div style={{ padding: "7px 10px", borderTop: suggestions.length > 0 ? "none" : `1px solid ${t.border}`, display: "flex", gap: 6 }}>
        <input
          value={input}
          onChange={e => setInput(e.target.value)}
          onKeyDown={e => e.key === "Enter" && send()}
          placeholder={listening ? "Listening…" : "Test query…"}
          style={{
            flex: 1,
            background: listening ? `${t.accent2}18` : t.surface2,
            border: `1px solid ${listening ? t.accent2 : t.border}`,
            borderRadius: 6,
            padding: "7px 10px",
            color: t.text,
            fontSize: "0.8rem",
            outline: "none",
            fontFamily: "inherit",
            transition: "border-color 0.2s, background 0.2s",
          }}
        />
        <button
          onClick={toggleVoice}
          title={listening ? "Stop recording" : "Voice input"}
          style={{
            width: 32, height: 32, borderRadius: 6, border: "none",
            background: listening ? "#c0392b" : t.surface2,
            color: listening ? "#fff" : t.textSoft,
            cursor: "pointer",
            display: "flex", alignItems: "center", justifyContent: "center",
            flexShrink: 0,
            boxShadow: listening ? "0 0 0 2px #c0392b55" : "none",
            transition: "background 0.2s, box-shadow 0.2s",
          }}
        >
          {listening ? <I.MicStop size={15}/> : <I.Mic size={15}/>}
        </button>
        <button onClick={() => send()} disabled={loading} style={{ width: 32, height: 32, borderRadius: 6, background: t.accent2, border: "none", color: "#fff", cursor: loading ? "not-allowed" : "pointer", display: "flex", alignItems: "center", justifyContent: "center", opacity: loading ? 0.4 : 1, flexShrink: 0 }}>
          <I.Send/>
        </button>
      </div>
    </div>
  );
}