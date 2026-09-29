# V4 Content Variation Guide — how to make repetition impossible

_For whoever owns the verse bank and Practice Maps. This is where a lot of the "generic / repeated" feeling actually dies — the prompt can only vary what the content lets it vary._

## The problem, precisely

Today, a given problem-type tends to surface the **same one verse** and the **same one remedy**, in the **same framing**. Two devotees with "money worry", or one devotee coming back twice, get near-identical replies. That reads as a vending machine, which is the opposite of the North Star.

The engine already tries to help: `RULE VARY` tells the god "if more than one fitting verse was retrieved, and you've used one before, pick a different one." But the model can only pick from what retrieval hands it. So the fix is in the **content and its tagging**, not the prompt.

## Fix 1 — Multiple verses per problem-type (the big one)

For each deity, for each common problem-type, the verse bank should hold **at least 2–3 real, fitting verses**, not one.

Suggested problem-type taxonomy (keep it a fixed, closed list — the same list the classifier and any future chips use):

`money / work-and-livelihood` · `health-and-illness` · `relationship-and-marriage` · `family-conflict` · `grief-and-loss` · `fear-and-anxiety` · `loneliness` · `guilt-and-regret` · `anger` · `meaning-and-direction` · `protection` · `general` (fallback)

Tag every verse in the bank with one or more of these types, e.g.:

```
verse_id: gita_2_47
scripture: Bhagavad Gita
problem_types: [money, work-and-livelihood, fear-and-anxiety]
text: > कर्मण्येवाधिकारस्ते ...
translation: "You have a right to your actions, never to their fruits ..."
```

These are NOT a random pool to rotate through. They are an ORDERED PROGRESSION — an anchor verse the god gives first for that problem, then the next teachings that build on it. The point is not "a different verse each time" (that reads as arbitrary and undermines authenticity — a returning devotee should feel the god is consistent, not making it up). The point is: (a) within one conversation, if a second verse is genuinely needed, there is a real next one to give; and (b) when a devotee RETURNS with the same problem, the god — reading `{devotee_memory}` — either reaffirms the anchor it already gave ("I gave you this truth last time; it still holds") or moves one step deeper in the progression. Consistency first, depth over time, never random swapping. (See RULE VARY in `01`.)

So tag each problem-type's verses with an ANCHOR (given first) and an ORDER for the ones that deepen it, e.g. `order: 1` (anchor), `order: 2`, `order: 3`.

**Minimum bar before V4 ships:** every problem-type above has ≥2 tagged verses for each live deity. Where a deity's scripture genuinely offers only one verse for a type, that is fine — but confirm it, don't leave it to chance.

## Fix 2 — Phrasing variants for the remedy frame

The remedy CONTENT (mantra, count, day) must never change — that is scripture-fidelity. But the FRAME around it (the consoling line, the "why", the closing line of presence) is where repetition shows. Give the Practice Map, per row, **2–3 alternative framing lines** the god can rotate:

```
problem_type: grief-and-loss
practice: Maha Mrityunjaya, 21 times at dawn   # FIXED — never varies
frames:
  - open: "I know this weight has not lifted, and you do not carry it alone."
    close: "Do this at first light. I am with you in every syllable."
  - open: "Grief has no clock, and I am not rushing you through it."
    close: "Begin at dawn tomorrow. I will be there in the silence after."
```

Same true practice, different human wrapping each time.

## Fix 3 — Remedy variety within a problem-type (optional, later)

Where a deity's Practice Map genuinely lists more than one valid remedy for a problem (e.g. an accessible chant AND a fuller puja), the engine already distinguishes them: accessible by default, the fuller one only when the devotee keeps asking. Make sure both are present and correctly tagged so the "devotee who wants more" path has something real to give.

## Fix 4 — Feed problem-type into retrieval (small code assist)

If retrieval can filter/boost by the classifier's problem-type tag, the returned 5 chunks will all be genuinely on-topic, giving the god a richer set to vary across. This is a nice-to-have for Vansh (noted in `04`), not a blocker — plain semantic top-k already returns multiple candidates.

## How to verify it worked

Run the same problem three times in testing (see `05`). If the god gives a different-but-still-true verse and a different framing each time, variation is working. If it repeats, the bank is too thin for that problem-type — add verses.
