// src/lib/detectLang.js
// Shared language detection used by both ChatPreview and VoiceChat.
// Detects script (Devanagari, Telugu, Tamil, Bengali) and Romanized Hindi.

export const HINDI_ROMAN_SEED = new Set([
  "mein","se","ko","ka","ke","hai","hain","kya","koi","nahi","aur","mera","meri",
  "hamara","hamare","hamen","tumhara","tumhare","tum","aap","main","hum",
  "yeh","woh","iska","uska","isne","usne","kaise","kyun","kyunki","lekin",
  "sath","bhi","hi","to","phir","ab","sirf","bahut","accha","theek",
  "karta","karti","karte","hota","hoti","hote","tha","thi","the",
  "jiyo","jiyo","jiyo","dharm","dharma","karma","jeevan","prem","satya",
  "sikhata","sikhati","batao","bata","samajh","samjho","mann","mana",
  "naam","baar","din","raat","samay","duniya","insaan","manushya",
]);

// Common English-only words that signal intentional English use.
// Must NOT overlap with Romanized Hindi.
const ENGLISH_SIGNAL = new Set([
  "the","this","that","these","those","is","are","was","were","be","been",
  "have","has","had","will","would","could","should","may","might","shall",
  "do","does","did","can","must","need","used","get","got","make","made",
  "which","where","when","how","why","who","whose","whom","what",
  "about","some","each","every","their","they","them","your","our","its",
  "with","from","into","onto","upon","through","between","tell","said",
  "also","just","even","very","more","most","much","many","other","own",
]);

/**
 * Detect language from text using Unicode script ranges + Romanized Hindi word list.
 * Returns an app language code: "en", "hi", "hi-en", "te", "ta", "bn".
 *
 * Bias: default to "hi" whenever Hindi words are detected unless there is
 * clearly significant English content (≥2 English signal words or >40% English fraction).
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
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  const hindiWordCount   = words.filter(w => hindiWords.has(w)).length;
  const englishSignalCount = words.filter(w => ENGLISH_SIGNAL.has(w)).length;

  if (hindiWordCount > 0) {
    // Significant English signal: ≥2 English signal words OR English fraction >40%
    const nonHindiWords = words.filter(w => !hindiWords.has(w) && /[a-z]/.test(w));
    const englishFraction = nonHindiWords.length / words.length;
    if (englishSignalCount >= 2 || englishFraction > 0.4) return "hi-en";
    return "hi";
  }

  return "en";
}
