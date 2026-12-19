"""Текст: почистване, числа с думи, името (wake word), транслитерация за съвпадения."""

from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

_PUNCT = re.compile(r"[^\w\s\-./:+@]", re.UNICODE)
_SPACES = re.compile(r"\s+")


def norm(s: str) -> str:
    """Малки букви, без препинателни знаци и излишни интервали."""
    s = unicodedata.normalize("NFC", s or "").lower().replace("ѝ", "и").replace("ё", "йо")
    s = re.sub(r"(\d),(\d)", r"\1.\2", s)           # 2,5 → 2.5
    s = _PUNCT.sub(" ", s)                           # кавички и скоби – преди края на изречението („Спри.“)
    s = re.sub(r"(?<![.!?…])[.!?…]+(?=\s|$)", " ", s)  # точка в края на изречение (но не в example.com); линейно
    s = re.sub(r":(?=\s|$)", " ", s)                 # „напиши: …“ – двоеточие, залепено за думата
    s = re.sub(r"(?<![\w])[-.](?![\w])", " ", s)
    return _SPACES.sub(" ", s).strip()


# ---------------------------------------------------------------- числа с думи

_UNITS = {
    "нула": 0, "едно": 1, "един": 1, "една": 1, "едната": 1, "две": 2, "два": 2, "три": 3, "четири": 4,
    "пет": 5, "шест": 6, "седем": 7, "осем": 8, "девет": 9, "десет": 10,
    "единайсет": 11, "единадесет": 11, "дванайсет": 12, "дванадесет": 12, "тринайсет": 13, "тринадесет": 13,
    "четиринайсет": 14, "четиринадесет": 14, "петнайсет": 15, "петнадесет": 15, "шестнайсет": 16,
    "шестнадесет": 16, "седемнайсет": 17, "седемнадесет": 17, "осемнайсет": 18, "осемнадесет": 18,
    "деветнайсет": 19, "деветнадесет": 19,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
}
_TENS = {
    "двайсет": 20, "двадесет": 20, "трийсет": 30, "тридесет": 30, "четирийсет": 40, "четиридесет": 40,
    "двайсе": 20, "четиресет": 40, "петдесет": 50, "шейсет": 60, "шестдесет": 60, "седемдесет": 70, "осемдесет": 80, "деветдесет": 90,
}
_HUNDREDS = {"сто": 100, "двеста": 200, "триста": 300}
_ORDINALS = {
    "първи": 1, "първия": 1, "първият": 1, "първа": 1, "първата": 1, "първото": 1, "първо": 1,
    "втори": 2, "втория": 2, "вторият": 2, "втора": 2, "втората": 2, "второто": 2,
    "трети": 3, "третия": 3, "третият": 3, "трета": 3, "третата": 3, "третото": 3,
    "четвърти": 4, "четвъртия": 4, "четвърта": 4, "четвъртата": 4,
    "пети": 5, "петия": 5, "пета": 5, "петата": 5,
    "шести": 6, "шестия": 6, "шеста": 6, "шестата": 6,
    "седми": 7, "седмия": 7, "седма": 7, "седмата": 7,
    "осми": 8, "осмия": 8, "осма": 8, "осмата": 8,
    "девети": 9, "деветия": 9, "девета": 9, "деветата": 9,
    "десети": 10, "десетия": 10, "десета": 10, "десетата": 10,
    "последния": -1, "последният": -1, "последната": -1, "последното": -1,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1,
}
for _n, _stem in enumerate(("първ", "втор", "трет", "четвърт", "пет", "шест", "седм", "осм", "девет", "десет"), 1):
    for _end in ("и", "ия", "ият", "а", "ата", "о", "ото"):
        _ORDINALS.setdefault(_stem + _end, _n)

# ---- числата и поредните думи на другите езици (руски, немски, испански; английски – по-пълно). Членовете
#      („ein“, „una“) нарочно не са числа: „ein bisschen“ и „pon una alarma“ не са „1“; „час“, „eine Minute“ се
#      четат като мерна единица без число.
_UNITS.update({
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14,
    "ноль": 0, "один": 1, "одна": 1, "одну": 1, "одно": 1, "два": 2, "две": 2, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17,
    "восемнадцать": 18, "девятнадцать": 19,
    "null": 0, "eins": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8,
    "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12, "dreizehn": 13, "vierzehn": 14, "fünfzehn": 15,
    "sechzehn": 16, "siebzehn": 17, "achtzehn": 18, "neunzehn": 19,
    "cero": 0, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9,
    "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15, "dieciséis": 16,
    "dieciseis": 16, "diecisiete": 17, "dieciocho": 18, "diecinueve": 19, "veinte": 20,
})
for _i, _w in enumerate(("uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve"), 1):
    _UNITS["veinti" + _w] = 20 + _i
_UNITS["veintiún"] = 21
_TENS.update({
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70,
    "восемьдесят": 80, "девяносто": 90,
    "zwanzig": 20, "dreißig": 30, "dreissig": 30, "vierzig": 40, "fünfzig": 50, "sechzig": 60, "siebzig": 70,
    "achtzig": 80, "neunzig": 90,
    "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60, "setenta": 70, "ochenta": 80, "noventa": 90,
})
_HUNDREDS.update({"hundred": 100, "hundert": 100, "cien": 100, "ciento": 100, "четыреста": 400,
                  "пятьсот": 500, "doscientos": 200})
_ORDINALS.update({"sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10, "latest": -1})
_ORD_STEMS = {                 # основа → число; към нея се лепят окончанията на рода/падежа
    "ru": (("перв", 1), ("втор", 2), ("четвйорт", 4), ("пят", 5), ("шест", 6), ("седьм", 7), ("восьм", 8),
           ("девят", 9), ("десят", 10)),
    "de": (("erst", 1), ("zweit", 2), ("dritt", 3), ("viert", 4), ("fünft", 5), ("sechst", 6), ("siebt", 7),
           ("neunt", 9), ("zehnt", 10), ("letzt", -1)),
    "es": (("primer", 1), ("segund", 2), ("tercer", 3), ("cuart", 4), ("quint", 5), ("sext", 6), ("séptim", 7),
           ("septim", 7), ("octav", 8), ("noven", 9), ("décim", 10), ("decim", 10)),
}
_ORD_ENDS = {"ru": ("ый", "ой", "ий", "ая", "ое", "ую", "ого", "ом", "ому", "ым", "ые", "ых"),
             "de": ("e", "en", "er", "es", "em"), "es": ("o", "a", "os", "as", "")}
for _lang, _stems in _ORD_STEMS.items():
    for _stem, _n in _stems:
        for _end in _ORD_ENDS[_lang]:
            _ORDINALS.setdefault(_stem + _end, _n)
_ORDINALS.update({"achte": 8, "achten": 8, "achter": 8, "achtes": 8, "achtem": 8})
for _w in ("третий", "третья", "третье", "третью", "третьем", "третьего", "третьей", "третьи"):
    _ORDINALS[_w] = 3
for _w in ("последний", "последняя", "последнее", "последнюю", "последнем", "последнего", "последней",
           "último", "última", "ultimo", "ultima", "último", "últimos"):
    _ORDINALS[_w] = -1


_AND = frozenset(("и", "and", "y"))     # „двайсет и пет“, „twenty and five“, „treinta y cinco“


def number_at(words: list[str], i: int) -> tuple[float | None, int]:
    """Чете число от думите започвайки от i. Връща (число, колко думи е изяло)."""
    if i >= len(words):
        return None, 0
    w = words[i]
    m = re.fullmatch(r"([0-9]{1,12}(?:[.,][0-9]{1,6})?)(?:-?(?:ти|ви|ри|ми|та|то|ия|ият))?", w)
    if m:
        val, used = float(m.group(1).replace(",", ".")), 1
        if i + 2 < len(words) + 0 and words[i + 1] == "и" and words[i + 2] in ("половина", "половин") and "." not in m.group(1):
            return val + 0.5, 3
        return val, used
    if w in ("половин", "половина"):
        return 0.5, 1
    m = re.fullmatch(r"(\w+?)und(\w+)", w)          # немски: „fünfundzwanzig“ = 25
    if m and _UNITS.get(m.group(1), 10) < 10 and m.group(2) in _TENS:
        return float(_TENS[m.group(2)] + _UNITS[m.group(1)]), 1
    total, used = 0.0, 0
    j = i
    if j < len(words) and words[j] in _HUNDREDS:
        total += _HUNDREDS[words[j]]
        j += 1
        if j + 1 < len(words) and words[j] in _AND and (words[j + 1] in _TENS or words[j + 1] in _UNITS):
            j += 1
    if j < len(words) and words[j] in _TENS:
        total += _TENS[words[j]]
        j += 1
        if j + 1 < len(words) and words[j] in _AND and words[j + 1] in _UNITS and _UNITS[words[j + 1]] < 10:
            total += _UNITS[words[j + 1]]
            j += 2
        elif j < len(words) and words[j] in _UNITS and 0 < _UNITS[words[j]] < 10:     # „двадцать пять“, „twenty five“
            total += _UNITS[words[j]]
            j += 1
    elif j < len(words) and words[j] in _UNITS:
        total += _UNITS[words[j]]
        j += 1
    used = j - i
    if used == 0:
        return None, 0
    # „пет и половина“
    if j + 1 < len(words) and words[j] == "и" and words[j + 1] in ("половина", "половин"):
        total += 0.5
        used += 2
    return total, used


def find_number(text: str) -> float | None:
    words = norm(text).split()
    for i in range(len(words)):
        n, used = number_at(words, i)
        if used:
            return n
    return None


_NUMBER_WORDS = ("номер", "number", "nummer", "número", "numero")      # „номер 3“, „result number 3“, „Ergebnis Nummer 3“


def ordinal(text: str) -> int | None:
    """„отвори втория резултат“ → 2; „последния“ → -1; „номер 3“ → 3."""
    words = norm(text).split()
    for i, w in enumerate(words):
        if w in _ORDINALS:
            return _ORDINALS[w]
        m = re.fullmatch(r"([0-9]{1,9})(?:-?(?:ти|ви|ри|ми|я|ят|и|ва|ра|та|[врт]?ия|ият))?", w)
        if m and (i == 0 or words[i - 1] in _NUMBER_WORDS + ("резултат", "линк", "#", "на")):
            return int(m.group(1))
    for i, w in enumerate(words):
        if w in _NUMBER_WORDS + ("резултат", "линк") and i + 1 < len(words):
            n, used = number_at(words, i + 1)
            if used:
                return int(n)
    return None


# ---------------------------------------------------------------- името

def split_wake_raw(text: str, wake_words: list[str], threshold: int = 82) -> tuple[bool, str]:
    """Като split_wake, но връща остатъка с оригиналните главни букви и препинателни знаци."""
    raw = (text or "").strip()
    heard, _rest = split_wake(raw, wake_words, threshold)
    if not heard:
        return False, raw
    lowered = [w.lower() for w in wake_words]
    seen = 0
    for m in re.finditer(r"\w+", raw):
        seen += 1
        heard_here, _ = split_wake(raw[:m.end()], wake_words, threshold, allow_end=False)
        if heard_here:
            out = raw[m.end():]
            while True:                                  # повторено име: „Пикси! Пикси!“
                m2 = re.match(r"[\s,.!?:;…\-–—]*(\w+)", out)
                if m2 and _is_wake(norm(m2.group(1)), lowered, max(threshold, 82)):
                    out = out[m2.end():]
                else:
                    break
            return True, out.lstrip(" ,.!?:;…-–—").strip()
        if seen > 4:
            break
    # името е накрая: махаме последната дума-име от оригиналния текст
    toks = list(re.finditer(r"\w+", raw))
    for m in reversed(toks[-3:]):
        if split_wake(m.group(0), wake_words, threshold, allow_end=False)[0]:
            tail = raw[m.end():].strip()
            tail = tail if tail and all(not ch.isalnum() for ch in tail) else ""
            out = raw[:m.start()].rstrip(" ,") + tail
            return True, out.strip(" ,")
    return True, _rest


def split_wake(text: str, wake_words: list[str], threshold: int = 82, allow_end: bool = True) -> tuple[bool, str]:
    """Има ли обръщение към Пикси в началото (до 4-тата дума, след „ей“, „хей“…).
    Връща (чу ли името, останалия текст след името)."""
    raw = (text or "").strip()
    words: list[str] = []
    comma: list[bool] = []                       # има ли запетая (или „;“, „:“) веднага след думата
    for chunk in raw.split():
        ws = norm(chunk).split()
        for j, w in enumerate(ws):
            words.append(w)
            comma.append(j == len(ws) - 1 and chunk.rstrip(".!?…\"'»“”").endswith((",", ";", ":")))
    if not words:
        return False, ""
    lowered = [w.lower() for w in wake_words]

    def is_wake(w: str) -> bool:
        return _is_wake(w, lowered, threshold)

    for i, w in enumerate(words[:4]):
        if is_wake(w):
            pre = words[:i]
            plain = all(x in _FILLERS for x in pre)
            # „Здравей, Пикси, …“: поздрав/увод, но само ако след него има запетая
            lead = i > 0 and comma[i - 1] and all(x in _FILLERS or x in _LEAD_INS for x in pre)
            if plain or lead:
                rest = words[i + 1:]
                while rest and _is_wake(rest[0], lowered, max(threshold, 82)):   # „Пикси! Пикси!“, „Ей, Пикси, Пикси“
                    rest = rest[1:]
                return True, " ".join(rest)
    # „Какво правиш, Пикси?“ – името накрая (последната дума, след поне 2 други)
    if not allow_end:
        return False, " ".join(words)
    end = len(words)
    while end > 0 and words[end - 1] in _TAIL_FILL:
        end -= 1
    if end >= 2 and is_wake(words[end - 1]):
        # запетая пред името („Спри, Пикси!“, „Чуваш ли, Пикси?“) е обръщение дори след една дума;
        # без запетая пред името не бива да има предлог: „говорих със Пикси“ е за нея, не към нея
        if comma[end - 2] or (end >= 3 and words[end - 2] not in _PREPS):
            return True, " ".join(words[:end - 1])
    return False, " ".join(words)


_FILLERS = frozenset(("ей", "хей", "ехо", "ало", "абе", "е", "hey", "hi", "ok", "окей", "оки", "мила", "ми", "о", "ох",
                      "эй", "привет", "hallo", "hola", "oye", "okay", "hello"))   # и на другите езици
_LEAD_INS = frozenset(("ок", "здравей", "здрасти", "привет", "добре", "хайде", "айде", "моля", "те", "ъъъ", "ъъ", "ъ",
                       "ами", "ъм", "мм", "да"))
_TAIL_FILL = frozenset(("бе", "де", "ма", "мила", "моля", "те"))
_PREPS = frozenset(("с", "със", "на", "за", "от", "при", "към", "до", "без", "като", "и", "или", "та", "ли", "в", "във",
                    "по", "върху", "през", "чрез", "заради", "според", "освен", "срещу", "относно", "вместо", "около",
                    "зад", "пред", "над", "под", "между", "преди", "след", "из", "сред", "спрямо", "благодарение"))


def _is_wake(w: str, lowered: list[str], threshold: int) -> bool:
    if len(w) < 3:
        return False
    # „!дума“ в списъка = истинска дума, която прилича на името, но НЕ е то („!зора“ за Пикси)
    if "!" + w in lowered:
        return False
    if w in lowered:
        return True
    names = [ww for ww in lowered if not ww.startswith("!")]
    # приблизително – само спрямо основното име (пикси/pixie); другите варианти трябва да съвпаднат точно
    best = max((fuzz.ratio(w, ww) for ww in names[:2]), default=0)
    # кратки думи – по-строго, за да не реагира на „сорт“, „зор“…; „Булбанк“ (две букви повече) не е името
    need = threshold if len(w) >= 4 else 95
    return best >= need and abs(len(w) - len(names[0])) <= 1


# ---------------------------------------------------------------- транслитерация

_BG2LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i", "й": "i",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sht", "ъ": "a", "ь": "i", "ю": "iu", "я": "ia",
    "ё": "yo", "ы": "y", "э": "e",                       # руските букви, които ги няма в българската азбука
}


def translit(s: str) -> str:
    return "".join(_BG2LAT.get(ch, ch) for ch in s.lower())


def phonetic(s: str) -> str:
    """Груба „звукова“ форма, за да съвпаднат „стийм“ и „Steam“, „дискорд“ и „Discord“."""
    s = translit(norm(s))
    s = re.sub(r"[^a-z0-9 ]", "", s)
    for a, b in (("dge", "dzh"), ("ph", "f"), ("ck", "k"), ("qu", "kv"), ("x", "ks"), ("ee", "i"), ("ea", "i"), ("oo", "u"),
                 ("ou", "u"), ("ai", "ei"), ("ay", "ei"), ("igh", "ai"), ("th", "t"), ("w", "u"), ("c", "k"),
                 ("q", "k"), ("y", "i"), ("j", "dzh")):
        s = s.replace(a, b)
    s = re.sub(r"(.)\1+", r"\1", s)  # двойни букви
    return s.strip()


def similar(a: str, b: str) -> float:
    """0..100 – колко си приличат две имена (на кирилица или латиница)."""
    pa, pb = phonetic(a), phonetic(b)
    if not pa or not pb:
        return 0.0
    return max(fuzz.ratio(pa, pb), fuzz.token_set_ratio(pa, pb) if min(len(pa), len(pb)) >= 4 else 0)


def sentences(text: str, max_len: int = 220) -> list[str]:
    """Нарязва текст на изречения за говорене (дългите се режат на запетаи)."""
    # съкращенията („г.“, „т.е.“, „ул.“) не са край на изречение
    parts = re.split(r"(?<=[.!?…])(?<!\bг\.)(?<!\bт\.е\.)(?<!\bт\.н\.)(?<!\bул\.)(?<!\bбр\.)(?<!\bстр\.)(?<!\bнапр\.)"
                     r"(?<!\bпроф\.)(?<!\bгр\.)(?<!\bсв\.)(?<!\bпр\.)\s+|\n+", (text or "").strip())
    out: list[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        while len(p) > max_len:
            cut = p.rfind(", ", 0, max_len)
            if cut < 40:
                cut = p.rfind(" ", 0, max_len)
            if cut < 40:
                cut = max_len
            out.append(p[:cut + 1].strip())
            p = p[cut + 1:].strip()
        if p:
            out.append(p)
    return out
