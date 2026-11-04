"""Finds the meeting request and the complaint in a masked transcript.

Rule-based on purpose: no key, no cost, same answer every run, and each rule has a test.
The agent in these calls follows a script and reads back what it understood, so its
turns are the strongest evidence; the caller's words confirm or overrule them. When
the evidence is not good enough the answer is a follow-up, not a guess.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from .masking import AGENT, CALLER, _lower, _parse_turns

WEEKDAYS = {"pazartesi": 0, "salı": 1, "çarşamba": 2, "perşembe": 3, "cuma": 4, "cumartesi": 5, "pazar": 6}
MONTHS = {"ocak": 1, "şubat": 2, "mart": 3, "nisan": 4, "mayıs": 5, "haziran": 6, "temmuz": 7, "ağustos": 8,
          "eylül": 9, "ekim": 10, "kasım": 11, "aralık": 12}
# Meetings run from 09:00 to 18:00, so a bare "1" or "4" means the afternoon.
FIRST_AFTERNOON_HOUR, LAST_AFTERNOON_HOUR = 1, 8
DAY_PARTS = {"sabah": (9, 12), "öğleden önce": (9, 12), "öğleden sonra": (12, 18), "öğle": (12, 14), "öğlen": (12, 14),
             "akşam": (16, 18), "ikindi": (15, 18)}

AGENT_AGREES_TO_MEET = re.compile(
    r"hangi gün( ve saat)?|toplant[ıi]\w* .*not|not .*toplant[ıi]|toplant[ıi] talebi|"
    r"toplant[ıi]s[ıi] ayarlayal[ıi]m\s*\.|toplant[ıi]s[ıi] ayarlayabiliriz|yüz yüze görüşebiliriz", re.I)
CALLER_ASKS_TO_MEET = re.compile(
    r"(toplant[ıi]\w*|görüşme|randevu)\s+(\w+\s+)?(ayarla|oluştur|yapal|istiyor|isterim)|"
    r"yüz yüze (tan[ıi]ş|görüş|konuş)|randevu oluşturmak", re.I)
CALLER_DECLINES_MEETING = re.compile(r"toplant[ıi]\w* gerek yok|toplant[ıi] istemiyorum|gerek yok", re.I)
TENTATIVE = re.compile(r"kesinleştirmeden|kesin değil", re.I)

COMPLAINT_AGENT = re.compile(
    r"yaşad[ıi]ğ[ıi]n[ıi]z .*(üzgünüm|anl[ıi]yorum)|yaşanan durum|şikayet|iptal talebi|iade talebi|fatura sorun|"
    r"aksakl[ıi]k", re.I)
COMPLAINT_CALLER = re.compile(r"\bşikayet|paramı iade|iade edin|iadesini ist|hata yaşıyor|çalışmıyor|"
                              r"sözleşmeyi iptal|faturasını (mı )?kes", re.I)
RECAP = re.compile(
    r"(kaydediyorum|kaydettim|kayda al[ıi]yorum|belirtiyorsunuz|talebinizi kaydettim|belirtiliyor|yapılamıyor|"
    r"şikayetini|iade talebi)", re.I)
SKIP_RECAP = re.compile(r"\?$|üzgünüm|^teşekkür|en kısa sürede|^talebinizi kayda ald", re.I)
TOPICS = (
    (re.compile(r"sözleşme|iptal", re.I), "Sözleşme iptali / hizmet şikayeti"),
    (re.compile(r"fatura|iade|ücret", re.I), "Fatura itirazı"),
    (re.compile(r"çalışm|hata|arıza|yapılam|aksakl|oluştur", re.I), "Ürün arızası"),
)
MAX_SUMMARY = 240
MIN_RECAP_WORDS = 5

# Sentences about the rules of the calendar, not about what this caller wants.
NOT_A_REQUEST = re.compile(
    r"\?|arasında|dışında|planlayamıyoruz|yapılır|yapılıyor|gerçekleşiyor|doğrulayamıyorum|günün 24|olayı|sabah saat 10 civarında",
    re.I)
CLOCK = re.compile(r"\bsaat\s+(?:akşam\s+|sabah\s+)?(\d{1,2})(?:[.:](\d{1,2}))?|"
                   r"\b(?:sabah|akşam|öğlen|öğle)\s+(\d{1,2})(?:[.:](\d{1,2}))?|"
                   r"\b(\d{1,2})(?:[.:](\d{2}))?'?(?:de|da|te|ta)\b|"
                   r"\byarın\s+(\d{1,2})\b")


@dataclass(frozen=True)
class MeetingAction:
    requested_text: str
    requested_start: Optional[datetime] = None
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None
    unresolved: Optional[str] = None


@dataclass(frozen=True)
class CallActions:
    meeting: Optional[MeetingAction] = None
    complaint_summary: Optional[str] = None


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def wants_meeting(turns):
    """The caller, not the agent's sales script, decides whether there is a meeting."""
    declined = any(speaker == CALLER and CALLER_DECLINES_MEETING.search(text) for speaker, text in turns)
    if declined:
        return False
    return any((speaker == AGENT and AGENT_AGREES_TO_MEET.search(text))
               or (speaker == CALLER and CALLER_ASKS_TO_MEET.search(text)) for speaker, text in turns)


def _next_weekday(reference, weekday):
    return reference.date() + timedelta(days=(weekday - reference.weekday()) % 7)


def _find_day(lower, reference):
    """The day a sentence names, relative to when the call took place."""
    match = re.search(r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r")\b", lower)
    if match:
        month, day = MONTHS[match.group(2)], int(match.group(1))
        candidate = reference.date().replace(month=month, day=day)
        return candidate if candidate >= reference.date() else candidate.replace(year=candidate.year + 1)
    if re.search(r"\bbugün|\bbu gün\b", lower):
        return reference.date()
    if re.search(r"\byarın\b|\byarin\b", lower):
        return reference.date() + timedelta(days=1)
    next_week = bool(re.search(r"\bhaftaya\b|\bgelecek hafta|\bönümüzdeki hafta", lower))
    for name, weekday in sorted(WEEKDAYS.items(), key=lambda item: -len(item[0])):
        if re.search(r"\b" + name, lower):
            day = _next_weekday(reference, weekday)
            if next_week and day - reference.date() < timedelta(days=7 - reference.weekday()):
                day += timedelta(days=7)
            return day
    return None


def _find_hour(lower):
    """(hour, minute), read as a working-day clock: bare "4" is 16:00, "akşam 6" is 18:00."""
    match = CLOCK.search(lower)
    if not match:
        return None
    numbers = [g for g in match.groups() if g is not None]
    hour = int(numbers[0])
    minute = int(numbers[1]) if len(numbers) > 1 and len(numbers[1]) == 2 else 0
    if hour > 23 or minute > 59:
        return None
    if "sabah" not in lower and hour < 12 and ("akşam" in lower or FIRST_AFTERNOON_HOUR <= hour <= LAST_AFTERNOON_HOUR):
        hour += 12
    return hour, minute


def _find_day_part(lower):
    for name in sorted(DAY_PARTS, key=len, reverse=True):
        if name in lower:
            return DAY_PARTS[name]
    return None


def parse_request(turns, recorded_at):
    """Walk the conversation; the latest day and the latest time still standing win,
    which is how "Saturday at 8... no, Friday at 6" ends up as Friday at 6."""
    tz = recorded_at.tzinfo
    day, hour_minute, day_part = None, None, None
    quoted = []
    for speaker, text in turns:
        for sentence in _sentences(text):
            if NOT_A_REQUEST.search(sentence):
                continue
            lower = _lower(sentence)
            found_day = _find_day(lower, recorded_at)
            found_hour = _find_hour(lower)
            found_part = _find_day_part(lower)
            if found_day is None and found_hour is None and found_part is None:
                continue
            if found_day is not None:
                day = found_day
            if found_hour is not None:
                hour_minute = found_hour
                day_part = None
            elif found_part is not None:
                day_part, hour_minute = found_part, None
            elif found_day is not None:
                # A new day without a time keeps the time said before: "Sat at 4?" "Yes, Saturday."
                pass
            quoted.append(sentence)

    requested_text = " | ".join(quoted[-2:]) if quoted else "Toplantı talebi, gün ve saat belirtilmedi"
    requested_text = requested_text[:200]
    if day is not None and hour_minute is not None:
        start = datetime(day.year, day.month, day.day, *hour_minute, tzinfo=tz)
        return MeetingAction(requested_text, requested_start=start)
    if day is not None:
        hours = day_part or (0, 24)
        start = datetime(day.year, day.month, day.day, hours[0], tzinfo=tz)
        return MeetingAction(requested_text, window_start=start, window_end=start + timedelta(hours=hours[1] - hours[0]))
    if hour_minute is not None:
        # A time with no day: the first time that clock comes around after the call.
        candidate = recorded_at.replace(hour=hour_minute[0], minute=hour_minute[1], second=0, microsecond=0)
        return MeetingAction(requested_text, requested_start=candidate)
    return MeetingAction(requested_text, window_start=recorded_at)


def find_complaint_summary(turns):
    is_complaint = any((speaker == AGENT and COMPLAINT_AGENT.search(text))
                       or (speaker == CALLER and COMPLAINT_CALLER.search(text)) for speaker, text in turns)
    if not is_complaint:
        return None
    # The agent's read-back is the best summary available, and it is already masked.
    recaps = [s for speaker, text in turns if speaker == AGENT for s in _sentences(text)
              if RECAP.search(s) and not SKIP_RECAP.search(s)]
    caller_words = " ".join(text for speaker, text in turns if speaker == CALLER)
    # A read-back of a few words ("Talebinizi kayda alıyorum.") says nothing; the caller's words do.
    useful = [r for r in recaps if len(r.split()) >= MIN_RECAP_WORDS]
    source = useful[-1] if useful else _best_caller_sentence(turns)
    haystack = " ".join(recaps) + " " + caller_words
    topic = next((label for pattern, label in TOPICS if pattern.search(haystack)), "Müşteri şikayeti")
    summary = f"{topic}: {source}" if source else topic
    return summary[:MAX_SUMMARY].rstrip()


def _best_caller_sentence(turns):
    sentences = [s for speaker, text in turns if speaker == CALLER for s in _sentences(text)
                 if COMPLAINT_CALLER.search(s)]
    return sentences[0] if sentences else ""


def extract_actions(masked_text, recorded_at):
    turns = _parse_turns(masked_text)
    meeting = None
    if wants_meeting(turns):
        meeting = parse_request(turns, recorded_at)
        if any(TENTATIVE.search(text) for _speaker, text in turns):
            # The caller backed out of a firm time: a person calls back, no slot is held.
            meeting = MeetingAction(meeting.requested_text, meeting.requested_start, meeting.window_start,
                                    meeting.window_end, unresolved="caller was not firm about the meeting")
    return CallActions(meeting=meeting, complaint_summary=find_complaint_summary(turns))
