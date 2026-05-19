// src/lib/detectLang.js
// Shared language detection used by both ChatPreview and VoiceChat.
// Detects script (Devanagari, Telugu, Tamil, Bengali) and Romanized Hindi.

export const HINDI_ROMAN_SEED = new Set([
  "mein","se","ko","ka","ke","hai","hain","kya","koi","nahi","aur","mera","meri",
]);

/**
 * Detect language from text using Unicode script ranges + Romanized Hindi word list.
 * Returns an app language code: "en", "hi", "hi-en", "te", "ta", "bn".
 *
 * hi-en (Hinglish): Latin script with at least one Hindi word present.
 * hi:               Devanagari script dominant.
 */
export function detectLangFromText(text, hindiWords = HINDI_ROMAN_SEED) {
  if (!text) return "en";

  const counts = {
    hi: (text.match(/[\u0900-\u097F]/g) || []).length,  // Devanagari
    te: (text.match(/[\u0C00-\u0C7F]/g) || []).length,  // Telugu
    ta: (text.match(/[\u0B80-\u0BFF]/g) || []).length,  // Tamil
    bn: (text.match(/[\u0980-\u09FF]/g) || []).length,  // Bengali
    en: (text.match(/[a-zA-Z]/g)        || []).length,  // Latin
  };

  const best = Object.entries(counts).sort((a, b) => b[1] - a[1])[0];

  // Non-Latin script wins outright
  if (best[0] !== "en" && best[1] > 0) return best[0];

  // Latin script — check for Romanized Hindi words
  const words = text.toLowerCase().split(/\s+/);
  const hindiWordCount = words.filter(w => hindiWords.has(w)).length;

  if (hindiWordCount > 0) {
    // Has Latin + Hindi words → Hinglish
    const latinOnlyWords = words.filter(w => !hindiWords.has(w) && /[a-z]/.test(w));
    return latinOnlyWords.length > 0 ? "hi-en" : "hi";
  }

  return "en";
}
