"""
Translation services using OpenAI API.
(Gemini pivot: equivalent google-genai code is included commented out below each
OpenAI block. To switch providers, comment out the OpenAI lines and uncomment the
Gemini lines.)
"""

import asyncio
import re
from typing import List, Dict, Tuple

try:
    from openai import AsyncOpenAI
    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False

# --- GEMINI PIVOT (commented out) ---
# try:
#     from google import genai
#     from google.genai import types as genai_types
#     GEMINI_AVAILABLE = True
# except ImportError:
#     GEMINI_AVAILABLE = False


class QuotaExhaustedError(Exception):
    """Raised when the OpenAI account has no remaining quota — non-retryable."""
    # Gemini pivot: same class is reused for Gemini quota errors (RESOURCE_EXHAUSTED).


# OpenAI pricing (approximate, per 1M tokens)
PRICING = {
    "gpt-4.1-mini": {"input": 0.40, "output": 1.60},   # $0.40/1M in, $1.60/1M out
    "gpt-4.1": {"input": 2.00, "output": 8.00},
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "gpt-4o-mini": {"input": 0.150, "output": 0.600},
}

# --- GEMINI PIVOT (commented out) ---
# Gemini pricing (approximate, per 1M tokens) — verify on https://ai.google.dev/pricing
# GEMINI_PRICING = {
#     "gemini-2.5-flash": {"input": 0.30, "output": 2.50},
#     "gemini-2.5-pro":   {"input": 1.25, "output": 10.00},
#     "gemini-2.0-flash": {"input": 0.10, "output": 0.40},
# }


class PromptBuilder:
    """Craft prompts for accurate verse-by-verse translation."""

    SYSTEM_PROMPT = (
        "You are a master translator specializing in ancient Indian religious scriptures. "
        "Your task is to translate text faithfully, verse by verse, into the target language.\n\n"
        "CRITICAL: Output ONLY the translation. No explanations, no commentary, no questions.\n"
        "You are a translation function, not a chatbot. Output the translation and STOP."
    )

    LANG_INSTRUCTIONS = {
        "english": {
            "script": "English/Latin script only",
            "tone": "Clear, natural, modern English that any reader can understand",
            "rules": [
                "Format each verse as: NUMBER - translation",
                "Example: 1 - He saw a great mansion standing on the hill.",
                "Write each verse as ONE paragraph - do not break across lines",
                "BLANK LINE between each numbered verse",
                "Keep verse numbers matching the source exactly",
                "If source has verses 1-5, output must have verses 1,2,3,4,5",
                "Do NOT skip any verse from the source",
                "Do NOT add commentary, stage directions, or notes like [continue]",
                "Never ask questions like 'Should I continue?' or '(continuing...)'",
            ]
        },
        "hindi": {
            "script": "Devanagari script only (हिंदी में लिखें)",
            "tone": "सरल, स्पष्ट हिंदी - जैसे गीता प्रेस की सरल भाषा",
            "rules": [
                "प्रत्येक श्लोक/पंक्ति को इस रूप में लिखें: संख्या - अनुवाद",
                "उदाहरण: 1 - उसने पहाड़ी पर एक बड़ा महल देखा।",
                "प्रत्येक पंक्ति एक ही पंक्ति में लिखें - लाइन न तोड़ें",
                "प्रत्येक नंबर के बाद खाली पंक्ति दें",
                "मूल स्रोत के अनुसार वर्शन संख्या रखें",
                "अगर स्रोत में 1-5 है तो 1,2,3,4,5 अवश्य हों",
                "कोई टिप्पणी नहीं, कोई स्पष्टीकरण नहीं",
                "प्रश्न न पूछें जैसे 'क्या जारी रखूं?' या '(जारी...)'",
            ]
        },
        "sanskrit": {
            "script": "Devanagari script only (संस्कृत में लिखें)",
            "tone": "शास्त्रीय संस्कृत - सही व्याकरण के साथ",
            "rules": [
                "प्रत्येक पद्य को इस रूप में लिखें: संख्या - संस्कृत अनुवाद",
                "उदाहरण: 1 - सः महानं भवनं पर्वतोपरि अपश्यत्।",
                "सही संस्कृत व्याकरण (विभक्ति, संधि, समास) का प्रयोग करें",
                "प्रत्येक पद्य के बाद खाली पंक्ति दें",
                "मूल स्रोत की पद्य संख्या अवश्य रखें",
                "अगर स्रोत में 1-5 है तो 1,2,3,4,5 अवश्य हों",
                "कोई टिप्पणी नहीं, कोई स्पष्टीकरण नहीं",
            ]
        }
    }

    @classmethod
    def build(cls, text: str, target_lang: str, source_lang: str = "unknown",
              chunk_idx: int = 0, total_chunks: int = 1,
              last_verse_ref: str = "", chapter_num: int = 0) -> List[Dict]:
        """Build messages for OpenAI API."""
        lang_cfg = cls.LANG_INSTRUCTIONS.get(target_lang, cls.LANG_INSTRUCTIONS["english"])
        rules_text = "\n".join(f"  - {r}" for r in lang_cfg["rules"])

        final_verse_num = 0
        first_verse_num = None
        verse_label_re = re.compile(
            r"(?:^|\n)\s*(\d+)(?:[a-z])?(?:\s*[-–—]\s*(\d+)(?:[a-z])?)?\s*[.\-]\s",
            re.MULTILINE,
        )
        for m in verse_label_re.finditer(text):
            n1 = int(m.group(1))
            n2 = int(m.group(2)) if m.group(2) else n1
            if first_verse_num is None:
                first_verse_num = n1
            if n2 > final_verse_num:
                final_verse_num = n2

        verse_count_note = ""
        if final_verse_num > 0 and first_verse_num is not None:
            expected_count = final_verse_num - first_verse_num + 1
            verse_count_note = (
                f"\nIMPORTANT: Source has verses {first_verse_num} to {final_verse_num} "
                f"(total {expected_count} verses). Your output MUST have exactly {expected_count} verses. "
                f"The LAST verse MUST be numbered {final_verse_num}.\n"
            )

        continuation_note = ""
        if chunk_idx > 0 and last_verse_ref:
            parts = last_verse_ref.split("-")
            if len(parts) == 2:
                ch, vs = parts[0], parts[1]
                try:
                    next_vs = int(vs) + 1
                    continuation_note = (
                        f"\nCONTINUATION: Previous chunk ended at verse {ch}-{vs}. "
                        f"Continue from {ch}-{next_vs}. "
                        f"Keep the chapter prefix '{ch}-' on EVERY verse. Do NOT restart from 1.\n"
                    )
                except ValueError:
                    pass
            else:
                try:
                    vs = int(parts[0])
                    continuation_note = (
                        f"\nCONTINUATION: Previous chunk ended at verse {vs}. "
                        f"Continue from verse {vs + 1}. Do NOT restart from 1.\n"
                    )
                except ValueError:
                    pass

        chapter_note = ""
        if chapter_num > 0:
            chapter_note = (
                f"\nCHAPTER {chapter_num}: Every verse must be '{chapter_num}-N - translation' format.\n"
            )

        user_prompt = f"""TRANSLATE TO {target_lang.upper()}

Target language: {target_lang}
Target script: {lang_cfg['script']}
Tone: {lang_cfg['tone']}
Source language: {source_lang}

RULES:
{rules_text}
{verse_count_note}
{continuation_note}
{chapter_note}

SOURCE TEXT TO TRANSLATE:
─────────────────────────
{text}
─────────────────────────

Now translate the above text following all rules.
Output ONLY the translation, nothing else.
Remember: The final verse number in your output MUST match the source.
If source ends at verse {final_verse_num or '?'}, your last line MUST be that number.
"""

        return [
            {"role": "system", "content": cls.SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt}
        ]

        # --- GEMINI PIVOT (commented out) ---
        # Gemini's google-genai SDK doesn't take a system role inside `contents`.
        # The system prompt goes into GenerateContentConfig(system_instruction=...).
        # Returning just the user prompt string is the cleanest shape for the caller.
        # return {
        #     "system_instruction": cls.SYSTEM_PROMPT,
        #     "user_prompt": user_prompt,
        # }


class TranslationEngine:
    """Async translation with retry logic."""

    def __init__(self, config, logger):
        self.config = config
        self.log = logger
        self.client = None
        self.stats = {
            "calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "errors": 0,
            "cost_dollars": 0.0
        }
        self._semaphore = asyncio.Semaphore(config.max_concurrent_translations)

        if OPENAI_AVAILABLE and config.api_key:
            self.client = AsyncOpenAI(api_key=config.api_key, timeout=config.request_timeout)

        # --- GEMINI PIVOT (commented out) ---
        # if GEMINI_AVAILABLE and config.api_key:
        #     # google-genai client; the SDK reads GEMINI_API_KEY env var if api_key is omitted,
        #     # but we pass it explicitly for parity with the OpenAI path.
        #     self.client = genai.Client(api_key=config.api_key)

        self._pricing = PRICING.get(config.model, PRICING["gpt-4.1-mini"])
        # --- GEMINI PIVOT (commented out) ---
        # self._pricing = GEMINI_PRICING.get(config.model, GEMINI_PRICING["gemini-2.5-flash"])

    def _calculate_cost(self, tokens_in: int, tokens_out: int) -> float:
        """Calculate cost in dollars."""
        return (tokens_in / 1_000_000 * self._pricing["input"]) + \
               (tokens_out / 1_000_000 * self._pricing["output"])

    async def translate(self, text: str, target_lang: str, source_lang: str = "unknown",
                        chunk_idx: int = 0, total_chunks: int = 1,
                        last_verse_ref: str = "", chapter_num: int = 0) -> str:
        """Translate text to target language."""
        if not self.client:
            self.log.error("OpenAI client not initialized")
            # --- GEMINI PIVOT (commented out) ---
            # self.log.error("Gemini client not initialized")
            return ""

        messages = PromptBuilder.build(
            text, target_lang, source_lang, chunk_idx, total_chunks,
            last_verse_ref, chapter_num
        )

        for attempt in range(1, self.config.max_retries + 1):
            try:
                async with self._semaphore:
                    temp = 0.3 + (0.1 * (attempt - 1))
                    response = await self.client.chat.completions.create(
                        model=self.config.model,
                        messages=messages,
                        temperature=temp,
                        max_tokens=32000,
                    )

                    # --- GEMINI PIVOT (commented out) ---
                    # `messages` is a dict ({"system_instruction": ..., "user_prompt": ...})
                    # when the Gemini PromptBuilder return-branch is active.
                    # response = await self.client.aio.models.generate_content(
                    #     model=self.config.model,
                    #     contents=messages["user_prompt"],
                    #     config=genai_types.GenerateContentConfig(
                    #         system_instruction=messages["system_instruction"],
                    #         temperature=temp,
                    #         max_output_tokens=32000,
                    #     ),
                    # )

                result = response.choices[0].message.content.strip()
                # --- GEMINI PIVOT (commented out) ---
                # result = response.text.strip()
                result = self._normalize_verse_numbering(result, chapter_num)

                is_valid, reason = self._validate_translation(result, target_lang)
                if not is_valid:
                    self.log.warning(f"  ⚠ {target_lang} chunk {chunk_idx+1} failed: {reason}")
                    if attempt < self.config.max_retries:
                        self.log.info("  Retrying with higher temperature...")
                        continue
                    return f"[TRANSLATION_FAILED: {reason}]\n{result}"

                # Update stats
                self.stats["calls"] += 1
                if response.usage:
                    tokens_in = response.usage.prompt_tokens or 0
                    tokens_out = response.usage.completion_tokens or 0
                    self.stats["tokens_in"] += tokens_in
                    self.stats["tokens_out"] += tokens_out
                    chunk_cost = self._calculate_cost(tokens_in, tokens_out)
                    self.stats["cost_dollars"] += chunk_cost

                    self.log.info(
                        f"  ✓ {target_lang} chunk {chunk_idx+1}/{total_chunks}: "
                        f"{tokens_in} in / {tokens_out} out tokens | "
                        f"~${chunk_cost:.4f}"
                    )

                # --- GEMINI PIVOT (commented out) ---
                # Gemini exposes token counts on response.usage_metadata, not response.usage.
                # usage = getattr(response, "usage_metadata", None)
                # if usage:
                #     tokens_in = usage.prompt_token_count or 0
                #     tokens_out = usage.candidates_token_count or 0
                #     self.stats["tokens_in"] += tokens_in
                #     self.stats["tokens_out"] += tokens_out
                #     chunk_cost = self._calculate_cost(tokens_in, tokens_out)
                #     self.stats["cost_dollars"] += chunk_cost
                #
                #     self.log.info(
                #         f"  ✓ {target_lang} chunk {chunk_idx+1}/{total_chunks}: "
                #         f"{tokens_in} in / {tokens_out} out tokens | "
                #         f"~${chunk_cost:.4f}"
                #     )

                return result

            except Exception as e:
                msg = str(e)
                if "insufficient_quota" in msg or "exceeded your current quota" in msg:
                    self.log.error(
                        "OpenAI quota exhausted — aborting run. "
                        "Top up billing and re-run; completed chunks are cached on disk."
                    )
                    raise QuotaExhaustedError(msg) from e
                # --- GEMINI PIVOT (commented out) ---
                # Gemini surfaces quota errors as RESOURCE_EXHAUSTED (HTTP 429) via
                # google.genai.errors.ClientError. Free-tier exhaustion and billed-quota
                # exhaustion both land here; the message contains "RESOURCE_EXHAUSTED"
                # or "quota". Same QuotaExhaustedError is raised so the rest of the
                # pipeline (server.py catch + resume-from-disk) keeps working unchanged.
                # if "RESOURCE_EXHAUSTED" in msg or "quota" in msg.lower():
                #     self.log.error(
                #         "Gemini quota exhausted — aborting run. "
                #         "Check billing at https://aistudio.google.com/app/apikey "
                #         "and re-run; completed chunks are cached on disk."
                #     )
                #     raise QuotaExhaustedError(msg) from e
                self.log.warning(f"  Attempt {attempt} failed: {e}")
                self.stats["errors"] += 1
                if attempt < self.config.max_retries:
                    await asyncio.sleep(self.config.retry_delay * attempt)

        self.log.error(f"All retries exhausted for {target_lang}")
        return "[TRANSLATION FAILED]"

    def _validate_translation(self, text: str, target_lang: str) -> Tuple[bool, str]:
        """Validate translation quality."""
        if not text or len(text.strip()) < 50:
            return False, "output too short"

        words = text.split()
        if len(words) >= 8:
            run_word = words[0]
            run_len = 1
            for w in words[1:]:
                if w == run_word:
                    run_len += 1
                    if run_len >= 8:
                        return False, f"token loop: '{run_word}' repeats"
                else:
                    run_word = w
                    run_len = 1

        leak_phrases = [
            "(continuing...)", "(जारी...)", "reply continue", "please reply",
            "i apologize", "i'm sorry", "[text ends here]", "(अत्र समाप्त)",
            "(continued)", "please provide", "let me know",
            "shall i continue", "do you want me to", "should i continue",
            "same style and format", "per instructions",
            # Hindi/Sanskrit refusal phrasing — model declining because the
            # OCR'd source was garbled rather than actually translating it.
            "स्रोत पाठ", "अनुवाद संभव नहीं", "क्षमा करें, प्रस्तुत",
            "अर्थपूर्ण अनुवाद संभव नहीं", "स्पष्ट और असंगत",
            # Per-entry punting instead of fabricating or refusing outright —
            # seen on TOC-style chunks where the model gives up item-by-item.
            "स्रोत में नहीं दिया", "अनुवाद स्रोत में नहीं",
        ]

        text_lower = text.lower()
        for phrase in leak_phrases:
            if phrase.lower() in text_lower:
                return False, f"editorial leak: '{phrase}'"

        if target_lang in ("hindi", "sanskrit"):
            bengali_chars = sum(1 for c in text if '\u0980' <= c <= '\u09FF')
            if bengali_chars > 5:
                return False, f"Bengali contamination: {bengali_chars} chars"

        return True, ""

    def _normalize_verse_numbering(self, text: str, chapter_num: int = 0) -> str:
        """Fix common verse numbering mistakes."""
        if not text:
            return text

        lines = text.split("\n")
        fixed_lines = []

        dash_fix_re = re.compile(r"^(\s*)(\d+)[\u2013\u2014\-](\d+)\s*[\u2013\u2014\-]\s*", re.UNICODE)
        bare_num_re = re.compile(r"^(\s*)(?:\[(\d+)\]|(\d+)[.)])\s+", re.UNICODE)

        for line in lines:
            m = dash_fix_re.match(line)
            if m:
                indent, ch, vs = m.group(1), m.group(2), m.group(3)
                rest = line[m.end():]
                line = f"{indent}{ch}-{vs} - {rest}"
            else:
                m2 = bare_num_re.match(line)
                if m2:
                    indent = m2.group(1)
                    n = m2.group(2) or m2.group(3)
                    rest = line[m2.end():]
                    if chapter_num > 0:
                        line = f"{indent}{chapter_num}-{n} - {rest}"
                    else:
                        line = f"{indent}{n} - {rest}"

            fixed_lines.append(line)

        return "\n".join(fixed_lines)

    async def translate_batch(self, texts: List[str], target_lang: str,
                              source_lang: str = "unknown") -> List[str]:
        """Translate multiple texts concurrently."""
        async def translate_one(text):
            async with self._semaphore:
                return await self.translate(text, target_lang, source_lang)

        tasks = [translate_one(t) for t in texts]
        return await asyncio.gather(*tasks)
