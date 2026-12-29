"""Which of Loona's two languages a short text is written in.

A reply should follow the words a person used, not the language their phone shows
the page in; that one only decides when the text itself gives no hint ("Loona 2").
"""
from __future__ import annotations

import re
import unicodedata

# Words that exist in both languages ("in", "are", "am", "an", "la la") are left out
_RO = frozenset(
    "si este sunt esti suntem ce cum unde cand cat cati cate cine care de cu pe un unei unui nu da ma te imi iti "
    "vreau vrei poti pot spune spunemi zi zimi fa du mi ti ne va le lui ei salut buna bine mai din pentru despre azi "
    "maine ieri ora rog multumesc hai haide sa se asta acum aici casa camera poveste gluma dimineata seara noapte "
    "e o al ale cel cea sau dar iar cand la".split()
)
_EN = frozenset(
    "the is what what's how where when who why which you your you're me my i i'm we our they it it's to and of can could "
    "do does did don't please hello hi hey tell go come this that these those with for good morning night want play "
    "say show find look like be was were will would have has she he her his about today there".split()
)
_WORD = re.compile(r"[a-z']+")


def norm_lang(lang: object, default: str = "ro") -> str:
    code = str(lang or "").strip().lower()[:2]
    return code if code in ("ro", "en") else default


def text_lang(text: str, default: str = "ro") -> str:
    """``"ro"`` or ``"en"``; ``default`` when the words do not decide."""
    raw = str(text or "").lower().replace("\u2019", "'")
    if re.search(r"[ăâîșşțţ]", raw):
        return "ro"
    folded = "".join(ch for ch in unicodedata.normalize("NFD", raw) if unicodedata.category(ch) != "Mn")
    words = _WORD.findall(folded)
    ro = sum(w in _RO for w in words)
    en = sum(w in _EN for w in words)
    if ro == en:
        return norm_lang(default)
    return "ro" if ro > en else "en"
