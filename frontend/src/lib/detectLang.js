// src/lib/detectLang.js
// Shared language detection used by both ChatPreview and VoiceChat.
// Detects script (Devanagari, Telugu, Tamil, Bengali) and Romanized Hindi.

export const HINDI_ROMAN_SEED = new Set([
  // Pronouns / possessives
  "mein","se","ko","ka","ke","hai","hain","kya","koi","nahi","nahin","aur","mera","meri","mere",
  "hamara","hamare","hamen","tumhara","tumhare","tumhe","tumhein","tum","aap","main","hum",
  "yeh","woh","wo","iska","iski","iske","uska","uski","unka","unki","isne","usne",
  // Question words
  "kaise","kyun","kyunki","lekin","magar","kab","kahan","kaun","kaunsa","kitna","kitne",
  // Conjunctions / discourse markers
  "agar","toh","warna","tab","jab","phir","abhi","pehle","baad","sirf","bas",
  "sath","bhi","hi","isliye","dono","saath","bina","zaroor","shayad","bilkul",
  // Common verbs / verb forms
  "karta","karti","karte","hota","hoti","hote","tha","thi",
  "hoon","hains","ho","karna","chahiye","chahta","chahti","chahte",
  "batao","bata","samajh","samjho","suno","dekho","bolo","bol","sun","dekh",
  // Common nouns / adjectives
  "dharm","dharma","karma","jeevan","prem","satya","naam","baar","din","raat",
  "samay","duniya","insaan","manushya","dil","mann","mana","dost","ghar",
  "pyar","mohabbat","zindagi","baat","andar","bahar","yahan","wahan",
  "theek","sahi","accha","thoda","zyada","bahut","matlab","pata","kaafi",
  "saccha","sacche","bachcha","bachche","waqt","aaj","kal",
  // Perception / emotion words common in spiritual Hinglish
  "aawaz","awaaz","sunai","sunaai","takleef","mushkil","dard","khushi","gham",
  "pareshaan","thaka","akela","akelapan","shanti","anand","vishwas","asha",
  // Spiritual vocabulary
  "jiyo","dharm","karma","prem","satya","bhagwan","ishwar","mandir","puja","pooja",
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
