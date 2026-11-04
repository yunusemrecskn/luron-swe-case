"""Masks personal data in a transcript. Recall comes first: an over-masked word is a
small loss, a leaked IBAN is an incident. Two kinds of evidence are combined:

* patterns for what has a shape: IBANs, cards, ID numbers, phones, emails
* the conversation for what has no shape: the words a caller says right after the
  agent asks for a name or an email are that name or email, however badly the
  speech-to-text spelled them ("yunus et demirel nokta kom")

Text format: one turn per line, "Temsilci: ..." or "Müşteri: ...".
"""

import re
from collections import Counter

from .turkish_names import EVERYDAY_WORDS, FIRST_NAMES, SURNAMES

AGENT = "Temsilci"
CALLER = "Müşteri"

PLACEHOLDERS = {"NAME": "[AD]", "EMAIL": "[E-POSTA]", "PHONE": "[TELEFON]", "ID": "[KIMLIK_NO]",
                "CARD": "[KART_NO]", "IBAN": "[IBAN]", "NUMBER": "[NUMARA]"}

# Words a caller often says around a name; they must stay readable in a short answer.
NOT_A_NAME = {
    "evet", "hayır", "tamam", "uygun", "doğru", "doğrudur", "adım", "ismim", "ben", "benim", "soyadım", "olur",
    "merhaba", "teşekkürler", "teşekkür", "ederim", "yok", "var", "bey", "hanım", "ya", "yani", "şey", "o", "de", "da",
    "olsun", "zaman", "lütfen", "ama", "bu", "şu", "ve", "ile", "için", "iyi", "günler", "numaradan", "numara",
    "cuma", "cumartesi", "pazar", "pazartesi", "salı", "çarşamba", "perşembe", "bugün", "yarın", "sabah", "akşam",
    "öğlen", "saat", "online", "şirket", "şirketim", "şirketimin", "adıyla", "hmm", "hımm",
    "ocak", "şubat", "mart", "nisan", "mayıs", "haziran", "temmuz", "ağustos", "eylül", "ekim", "kasım", "aralık",
    "ayına", "ait", "ay", "ayın", "gün", "dönüş", "yapılmasını", "istiyorum",
    # The company the calls are about, as speech-to-text spells it.
    "luron", "lüron", "luro", "lüro", "lurona",
}
COMPANY_WORDS = {"yazılım", "emlak", "otomotiv", "lojistik", "otel", "otoservis", "holding", "sigorta", "bankası",
                 "teknoloji", "inşaat", "ticaret", "limited", "anonim"}

# A longer turn is the caller talking about something else, and learning ordinary words
# from it would mask them for the whole call. Names in long turns are still caught by the list.
MAX_NAME_ANSWER_WORDS = 5

ASKS_FOR_NAME = re.compile(r"(ad[ıi]n[ıi]z[ıi]?( ve)? soyad[ıi]n[ıi]z|ad ?soyad[ıi]n[ıi]z|at soyad[ıi]n[ıi]z|"
                           r"ad[ıi]n[ıi]z[ıi] .*alabilir|hangi ad)", re.I)
ASKS_FOR_EMAIL = re.compile(r"e-?posta adres|e-?mail adres|hangi e-?posta", re.I)
ASKS_FOR_PHONE = re.compile(r"telefon numaran[ıi]z[ıi]|numaran[ıi]z[ıi] (alabilir|öğrenebilir|söyle)", re.I)
ASKS_FOR_ID = re.compile(r"(t\.?c\.?|kimlik) (kimlik )?(numaran|no)", re.I)
ASKS_FOR_PAYMENT = re.compile(r"(kart|iban|hesap) (numaran|no)|iban[ıi]n[ıi]z", re.I)
# Replaces a text the agent reads back, e.g. "adresinizi yunuseddemirel.com olarak"
EMAIL_READBACK = re.compile(r"(?<=adresinizi )[^ ]+(?: [^ ]+){0,2}?(?= olarak)|"
                            r"(?<=Davet, )[^.?!]*?(?= adresine)", re.I)

HONORIFIC = re.compile(r"((?:[A-ZÇĞİÖŞÜ][\wçğıöşüÇĞİÖŞÜ]*[ ,]+){1,3})(Bey|Hanım)\b")
INTRODUCTION = re.compile(r"\b(?:Ben|ben|adım|Adım|ismim|İsmim|Soyadım|soyadım)\s+"
                          r"([A-ZÇĞİÖŞÜ][\wçğıöşü]+(?:\s+[A-ZÇĞİÖŞÜ][\wçğıöşü]+){0,2})")

IBAN = re.compile(r"\bTR[\s.-]*\d{2}(?:[\s.-]*\d){20,24}\b", re.I)
SPOKEN_IBAN = re.compile(r"\bTR\b(?:[\s.,-]*\d){6,}", re.I)
CARD = re.compile(r"(?<!\d)\d(?:[\s.-]?\d){12,18}(?!\d)")
TC_ID = re.compile(r"(?<!\d)[1-9](?:[\s.-]?\d){10}(?!\d)")
PHONE = re.compile(r"(?<![\d])(?:\+?90[\s.-]*)?\(?0?5\d{2}\)?(?:[\s.-]*\d){7}(?!\d)|"
                   r"(?<![\d])(?:\+?90[\s.-]*)?\(?0?[2348]\d{2}\)?[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)")
EMAIL = re.compile(r"(?:[\w.+-]+\s*)?(?:@|\b(?:at|et)\s+)[\w-]+(?:(?:\.|\s+nokta\s+)[\w-]+)+", re.I)
# "nokta kom" is how speech-to-text writes a spoken ".com".
# No spaces around a real dot: "fiyatlandırılır. Net teklif" is a sentence, not a domain.
EMAIL_DOMAIN = re.compile(r"[\w.+-]*\b[\w-]+(?:\.|\snokta\s+)(?:com|kom|net|org|ai|tr|edu|io)\b(?:\.tr)?", re.I)
LONG_NUMBER = re.compile(r"(?<!\d)\d(?:[\s.-]?\d){6,}(?!\d)")

DIGIT_WORDS = {"sıfır", "bir", "iki", "üç", "dört", "beş", "altı", "yedi", "sekiz", "dokuz", "on", "yirmi", "otuz",
               "kırk", "elli", "altmış", "yetmiş", "seksen", "doksan", "yüz", "bin"}
SPOKEN_NUMBER = re.compile(r"\b(?:(?:" + "|".join(DIGIT_WORDS) + r")\b[\s,.-]*){5,}", re.I)

WORD = re.compile(r"[\wçğıöşüÇĞİÖŞÜ]+")


def _lower(text):
    return text.replace("İ", "i").replace("I", "ı").lower()


def _luhn_ok(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


class _Masker:
    def __init__(self):
        self.counts = Counter()

    def sub(self, pattern, kind, text):
        def replace(_match):
            self.counts[kind] += 1
            return PLACEHOLDERS[kind]

        return pattern.sub(replace, text)

    def numbers(self, text):
        """Longest and most specific shapes first."""
        text = self.sub(IBAN, "IBAN", text)
        text = self.sub(SPOKEN_IBAN, "IBAN", text)
        text = self.sub(EMAIL, "EMAIL", text)
        text = self.sub(EMAIL_DOMAIN, "EMAIL", text)
        text = self.sub(PHONE, "PHONE", text)

        def card_or_number(match):
            digits = re.sub(r"\D", "", match.group())
            kind = "CARD" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else "NUMBER"
            self.counts[kind] += 1
            return PLACEHOLDERS[kind]

        text = CARD.sub(card_or_number, text)
        text = self.sub(TC_ID, "ID", text)
        text = self.sub(LONG_NUMBER, "NUMBER", text)
        text = self.sub(SPOKEN_NUMBER, "NUMBER", text)
        return text

    def whole(self, kind, text):
        self.counts[kind] += 1
        return PLACEHOLDERS[kind]


def _name_tokens_in_answer(text):
    """The words of a caller's answer to "what is your name?" that are the name."""
    if len(WORD.findall(text)) > MAX_NAME_ANSWER_WORDS:
        return set()
    return {_lower(w) for w in WORD.findall(text)
            if _lower(w) not in NOT_A_NAME and _lower(w) not in COMPANY_WORDS and not w.isdigit()}


def _learn_names(turns):
    """Names of the people in this call, learned from the whole conversation."""
    learned = set()
    for speaker, text in turns:
        for match in HONORIFIC.finditer(text):
            words = [w for w in WORD.findall(match.group(1))]
            # "Teşekkürler Tuna Bey": only words next to the honorific that are not ordinary sentence words.
            learned.update(_lower(w) for w in words if _lower(w) not in NOT_A_NAME and _lower(w) not in COMPANY_WORDS
                           and _lower(w) not in {"merhaba", "teşekkürler", "anladım", "rica", "ederim", "haklısınız"})
        for match in INTRODUCTION.finditer(text):
            learned.update(_lower(w) for w in WORD.findall(match.group(1))
                           if _lower(w) not in NOT_A_NAME and _lower(w) not in COMPANY_WORDS)

    for previous, current in zip(turns, turns[1:]):
        if previous[0] == AGENT and current[0] == CALLER and ASKS_FOR_NAME.search(previous[1]):
            learned |= _name_tokens_in_answer(current[1])

    # A listed name seen capitalised is a person in this call, so its lower-case spelling
    # is that person too: audio timing can put "yunus" before the question that explains it.
    for _speaker, text in turns:
        for word in WORD.findall(text):
            lower = _lower(word)
            if word[0].isupper() and lower in (FIRST_NAMES | SURNAMES) and lower not in EVERYDAY_WORDS:
                learned.add(lower)
    return learned


def _mask_names(text, learned, masker):
    def replace(match):
        word = match.group()
        lower = _lower(word)
        stem = lower
        is_learned = stem in learned
        is_listed = word[0].isupper() and (stem in FIRST_NAMES or stem in SURNAMES)
        if not (is_learned or is_listed):
            return word
        masker.counts["NAME"] += 1
        return PLACEHOLDERS["NAME"]

    masked = WORD.sub(replace, text)
    # Consecutive placeholders read as one person: "[AD] [AD] Bey" -> "[AD] Bey".
    return re.sub(r"\[AD\](?:[\s,]+\[AD\])+", "[AD]", masked)


def _parse_turns(text):
    turns = []
    for line in text.splitlines():
        speaker, separator, content = line.partition(": ")
        if separator and speaker in (AGENT, CALLER):
            turns.append((speaker, content))
        elif line.strip():
            turns.append((CALLER, line))  # unknown speaker: treat it as the caller, the stricter case
    return turns


def mask_text(text):
    """Returns (masked_text, {"NAME": 2, ...}). The counts never contain values."""
    masker = _Masker()
    turns = _parse_turns(text)
    learned = _learn_names(turns)
    output = []
    previous_agent = ""
    for speaker, content in turns:
        if speaker == CALLER and previous_agent:
            if ASKS_FOR_EMAIL.search(previous_agent):
                content = _mask_spelled_answer(content, "EMAIL", masker, learned)
            elif ASKS_FOR_PHONE.search(previous_agent):
                content = _mask_spelled_answer(content, "PHONE", masker, learned)
            elif ASKS_FOR_ID.search(previous_agent):
                content = _mask_spelled_answer(content, "ID", masker, learned)
            elif ASKS_FOR_PAYMENT.search(previous_agent):
                content = _mask_spelled_answer(content, "NUMBER", masker, learned)
        if speaker == AGENT:
            content = EMAIL_READBACK.sub(lambda m: masker.whole("EMAIL", m.group()), content)
        content = masker.numbers(content)
        content = _mask_names(content, learned, masker)
        output.append(f"{speaker}: {content}")
        # A caller who answers in several short turns is still answering the same question.
        if speaker == AGENT:
            previous_agent = content
    return "\n".join(output), dict(masker.counts)


def _mask_spelled_answer(content, kind, masker, learned):
    """What follows such a question is the value itself, unless it is a plain refusal."""
    words = WORD.findall(content)
    plain = {"evet", "hayır", "tamam", "doğru", "doğrudur", "yok", "olur", "e", "posta", "ne", "alaka", "yanlış",
             "aldın", "bu", "numaradan", "iyi", "günler", "istemiyorum", "yapın", "olsun", "dönüş", "lütfen",
             "teşekkürler", "ya", "bilmiyorum", "ben", "vazgeçtim", "benim", "daha"}
    if all(_lower(w) in plain for w in words):
        return content
    # A long sentence is the caller talking about something else; patterns and names still cover it.
    if len(words) > 8:
        return content
    return masker.whole(kind, content)
