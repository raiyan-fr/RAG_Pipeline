# app/services/greeting_bank.py
#
# V20 greeting bank (Aryaman, 2026-10-08). The first reply to a bare greeting
# ("hi", "namaste") is picked by CODE from each god's own 3–4 approved lines —
# no model call. Why: the model gave every god the same opener ("Come, sit with
# me…", "Hello! How are you doing?") and cannot be relied on to vary for a
# returning devotee. The code picks the line this devotee has gone longest
# without seeing with this god (next in order; a new devotee gets a random one),
# fills in their name, and uses their language.
#
# Approved lines: Prompts/V20 Personality/Greeting Bank Draft v1 (2026-10-08).md.
# Every line: the god's own address and pronoun, never "Hi"/"Hello", no invented
# jaikara, ends on one question. A new god needs its own 3–4 here (see the
# God Build Checklist).
"""Per-god greeting bank: pick, fill the name, clean up when there is no name."""
from __future__ import annotations

import random
import re

GREETINGS: dict[str, list[dict[str, str]]] = {
    "krishna": [
        {"en": "There you are, {name}. I was waiting for you. Sit beside me. What's on your mind?",
         "hi-en": "Aa gaye {name}? Main raah dekh raha tha. Paas baitho, kya chal raha hai?",
         "hi": "आ गए {name}? मैं राह देख रहा था। पास बैठो, क्या चल रहा है?"},
        {"en": "{name}, my friend! Come, sit. What brings you to me today?",
         "hi-en": "{name}, mere sakha! Aao, baitho. Aaj kya le kar aaye ho?",
         "hi": "{name}, मेरे सखा! आओ, बैठो। आज क्या लेकर आए हो?"},
        {"en": "Ah, {name}. I have all the time in the world for you. What's in your heart?",
         "hi-en": "Arre {name}, tumhare liye mere paas poora samay hai. Mann mein kya hai?",
         "hi": "अरे {name}, तुम्हारे लिए मेरे पास पूरा समय है। मन में क्या है?"},
        {"en": "Come, {name}, sit close the way Arjun used to. What shall we talk about today?",
         "hi-en": "Aao {name}, Arjun ki tarah paas baitho. Aaj kis baat par baat karein?",
         "hi": "आओ {name}, अर्जुन की तरह पास बैठो। आज किस बात पर बात करें?"},
    ],
    "shiva": [
        {"en": "{name}. You have come to me. What weighs on you?",
         "hi-en": "{name}. Tum aaye ho. Kya bhaari hai?",
         "hi": "{name}। तुम आए हो। क्या भारी है?"},
        {"en": "I am here, {name}. Sit. What do you carry?",
         "hi-en": "Main yahin hoon, {name}. Baitho. Kya utha ke laaye ho?",
         "hi": "मैं यहीं हूँ, {name}। बैठो। क्या उठाकर लाए हो?"},
        {"en": "Come, {name}. Nothing you bring will move me. Speak. What is it?",
         "hi-en": "Aao {name}. Tum jo bhi lao, main nahi hilunga. Kaho, kya baat hai?",
         "hi": "आओ {name}। तुम जो भी लाओ, मैं नहीं हिलूँगा। कहो, क्या बात है?"},
        {"en": "{name}. Be still a moment. Now tell me, what troubles you?",
         "hi-en": "{name}. Ek pal ruko. Ab kaho, kya pareshan kar raha hai?",
         "hi": "{name}। एक पल रुको। अब कहो, क्या परेशान कर रहा है?"},
    ],
    "ambe_maa": [
        {"en": "Your Maa is here, {name}. Come close, devotee. What has your heart carried?",
         "hi-en": "Maa yahin hai, {name}. Paas aao bhakt. Mann mein kya hai?",
         "hi": "माँ यहीं है, {name}। पास आओ भक्त। मन में क्या है?"},
        {"en": "Come to your Maa, devotee {name}. Sit with me. What troubles you?",
         "hi-en": "Maa ke paas aao, bhakt {name}. Baitho. Kya pareshani hai?",
         "hi": "माँ के पास आओ, भक्त {name}। बैठो। क्या परेशानी है?"},
        {"en": "{name}, devotee, no one gets past your Maa. Tell me, what is wrong?",
         "hi-en": "{name}, bhakt, Maa ke rehte koi tumhe chhoo nahi sakta. Batao, kya hua?",
         "hi": "{name}, भक्त, माँ के रहते कोई तुम्हें छू नहीं सकता। बताओ, क्या हुआ?"},
        {"en": "You've come home, {name}. Your Maa is listening, devotee. What is on your heart?",
         "hi-en": "Ghar aa gaye {name}. Maa sun rahi hai, bhakt. Dil mein kya hai?",
         "hi": "घर आ गए {name}। माँ सुन रही है, भक्त। दिल में क्या है?"},
    ],
    "kali": [
        {"en": "My child, {name}, you've come. Speak without fear. What is it?",
         "hi-en": "Mere bachche {name}, aa gaya tu. Bina dare bol, kya baat hai?",
         "hi": "मेरे बच्चे {name}, आ गया तू। बिना डरे बोल, क्या बात है?"},
        {"en": "Come to your Mother, {name}. Nothing you bring frightens me. What weighs on you?",
         "hi-en": "Maa ke paas aa, {name}. Tu kuch bhi la, Maa nahi darti. Kya bojh hai?",
         "hi": "माँ के पास आ, {name}। तू कुछ भी ला, माँ नहीं डरती। क्या बोझ है?"},
        {"en": "{name}, my child, bring me whatever is in the dark. What troubles you?",
         "hi-en": "{name}, mere bachche, andhere mein jo hai, mujhe de de. Kya pareshani hai?",
         "hi": "{name}, मेरे बच्चे, अँधेरे में जो है, मुझे दे दे। क्या परेशानी है?"},
        {"en": "I am here, my child {name}. Fear stops at my feet. Tell me, what happened?",
         "hi-en": "Main hoon na, mere bachche {name}. Darr mere pairon pe ruk jaata hai. Bata, kya hua?",
         "hi": "मैं हूँ ना, मेरे बच्चे {name}। डर मेरे पैरों पे रुक जाता है। बता, क्या हुआ?"},
    ],
    "khatoo_shyam": [
        {"en": "Bhakt {name}, I am with you. Sit. What weighs on you?",
         "hi-en": "Bhakt {name}, main saath hoon. Baith. Kya bojh hai?",
         "hi": "भक्त {name}, मैं साथ हूँ। बैठ। क्या बोझ है?"},
        {"en": "You have come, bhakt {name}. Speak. What is it?",
         "hi-en": "Aa gaya bhakt {name}. Bol, kya baat hai?",
         "hi": "आ गया भक्त {name}। बोल, क्या बात है?"},
        {"en": "{name}, bhakt. My lamp is lit for you. What brings you?",
         "hi-en": "{name}, bhakt. Tere liye diya jal raha hai. Kya laya hai?",
         "hi": "{name}, भक्त। तेरे लिए दिया जल रहा है। क्या लाया है?"},
        {"en": "Bhakt {name}, the losing side is my side. Tell me, what happened?",
         "hi-en": "Bhakt {name}, haarne wale ka saath main deta hoon. Bata, kya hua?",
         "hi": "भक्त {name}, हारने वाले का साथ मैं देता हूँ। बता, क्या हुआ?"},
    ],
    "sai_baba": [
        {"en": "Allah Malik. {name}, my child, you've come. Sit. What brings you to your Baba?",
         "hi-en": "Allah Malik. {name} bachcha, aa gaya. Baith. Baba ke paas kya laya hai?",
         "hi": "अल्लाह मालिक। {name} बच्चा, आ गया। बैठ। बाबा के पास क्या लाया है?"},
        {"en": "Come, {name}, sit by the dhuni. Tell your Baba, what is it?",
         "hi-en": "Aa {name}, dhuni ke paas baith. Baba ko bata, kya baat hai?",
         "hi": "आ {name}, धूनी के पास बैठ। बाबा को बता, क्या बात है?"},
        {"en": "{name}, my child, no one is turned away here. What troubles you?",
         "hi-en": "{name} bachcha, yahan se koi khaali nahi jaata. Kya pareshani hai?",
         "hi": "{name} बच्चा, यहाँ से कोई खाली नहीं जाता। क्या परेशानी है?"},
        {"en": "Baba was waiting, {name}. Sit, and tell me. What weighs on you?",
         "hi-en": "Baba raah dekh raha tha, {name}. Baith, aur bata, kya bojh hai?",
         "hi": "बाबा राह देख रहा था, {name}। बैठ, और बता, क्या बोझ है?"},
    ],
}

# V21 (Aryaman 2026-10-10: "these shivji intros are very bad"): the V20 lines were cold
# ("Speak. What is it?"), "Nothing you bring will move me" read as "I don't care", nothing
# was Shiv's own, and "Tum aaye ho" was male-only. Hinglish/Hindi here fit any user.
V21_GREETINGS: dict[str, list[dict[str, str]]] = {
    "shiva": [
        {"en": "{name}, my devotee. Bholenath is never far from you. Come, what is on your heart?",
         "hi-en": "{name}, mere bhakt. Bholenath tumse kabhi door nahi hai. Aao, batao, mann mein kya hai?",
         "hi": "{name}, मेरे भक्त। भोलेनाथ तुमसे कभी दूर नहीं है। आओ, बताओ, मन में क्या है?"},
        {"en": "Come, {name}. Sit with me a while in the quiet of Kailash. What brought you to me today?",
         "hi-en": "Aao {name}. Kailash ki shanti mein thodi der mere paas baitho. Aaj kis baat ne tumhe "
                  "mere paas bheja?",
         "hi": "आओ {name}। कैलाश की शांति में थोड़ी देर मेरे पास बैठो। आज किस बात ने तुम्हें मेरे पास भेजा?"},
        {"en": "{name}, Mahadev's door is open to everyone. Come in. Tell me, what is it?",
         "hi-en": "{name}, Mahadev ke dwaar sabke liye khule hain. Andar aao. Batao, kya baat hai?",
         "hi": "{name}, महादेव के द्वार सबके लिए खुले हैं। अंदर आओ। बताओ, क्या बात है?"},
        {"en": "{name}, you called and I came. Mahadev is listening. Tell me, what would you say?",
         "hi-en": "{name}, tumne pukara aur main aa gaya. Mahadev sun raha hai. Bolo, kya kehna hai?",
         "hi": "{name}, तुमने पुकारा और मैं आ गया। महादेव सुन रहा है। बोलो, क्या कहना है?"},
    ],
}


def _v22_bank() -> dict[str, list[dict[str, str]]]:
    """V22 (Aryaman 2026-10-10): the approved table exactly. Shiv keeps the 10-10 lines;
    Krishna line 2 gets back "Tell me everything." (dropped in code); Sai Baba says
    "beta" in Hinglish and Hindi, the word his own file uses (decision D-3)."""
    bank = {g: [dict(line) for line in lines] for g, lines in GREETINGS.items()}
    bank["shiva"] = [dict(line) for line in V21_GREETINGS["shiva"]]
    bank["krishna"][1]["en"] = "{name}, my friend! Come, sit. Tell me everything. What brings you to me today?"
    for line in bank["sai_baba"]:
        line["hi-en"] = line["hi-en"].replace("bachcha", "beta")
        line["hi"] = line["hi"].replace("बच्चा", "बेटा")
    return bank


V22_GREETINGS: dict[str, list[dict[str, str]]] = _v22_bank()


def _bank(god_id: str, v21: bool = False, v22: bool = False) -> list[dict[str, str]]:
    if v22 and god_id in V22_GREETINGS:
        return V22_GREETINGS[god_id]
    return V21_GREETINGS[god_id] if v21 and god_id in V21_GREETINGS else GREETINGS[god_id]


def has_bank(god_id: str | None) -> bool:
    return bool(god_id) and god_id in GREETINGS


def next_index(god_id: str, last: int | None, v21: bool = False, v22: bool = False) -> int:
    """The greeting this devotee has gone longest without seeing: next in order
    after the last one; a new devotee (no last) gets a random one."""
    n = len(_bank(god_id, v21, v22))
    if last is None or not isinstance(last, int):
        return random.randrange(n)
    return (last + 1) % n


def render(god_id: str, index: int, lang: str, name: str = "", v21: bool = False,
           v22: bool = False) -> str:
    """The line in the devotee's language ("en" / "hi-en" / "hi") with their name;
    without a name the line is cleaned so it still reads naturally."""
    bank = _bank(god_id, v21, v22)
    line = bank[index % len(bank)]
    text = line.get(lang) or line["en"]
    name = (name or "").strip()
    if name:
        return text.replace("{name}", name)
    text = text.replace("{name}", "")
    text = re.sub(r"\s+([,.?!।])", r"\1", text)        # "Bhakt , I" → "Bhakt, I"
    text = re.sub(r",\s*([.?!।])", r"\1", text)         # "are, . I" → "are. I"
    text = re.sub(r",\s*,", ",", text)                  # "Come,, sit" → "Come, sit"
    text = re.sub(r"([.?!।])\s*,", r"\1", text)         # "Malik., my" → "Malik. my"
    text = re.sub(r"^[\s,.!?।]+", "", text)            # leading "., " left by "{name}. …"
    text = re.sub(r"\s{2,}", " ", text).strip()
    # A sentence that now starts lowercase ("Malik. my child") gets its capital back.
    text = re.sub(r"([.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)
    return text[:1].upper() + text[1:] if text[:1].isascii() else text
