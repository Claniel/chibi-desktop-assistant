"""Числата, редните числителни, norm, транслитерацията и рязането на изречения в pixie/text.py.

Допълва tests/test_text.py (там са името и по няколко примера). Тук останалото се проверява систематично:
  - числителните 0–199 с независим генератор (разговорни и книжовни форми, трите рода на „едно“ и „две“);
  - редните числителни във всички родове и членувани форми;
  - norm: препинателни знаци, главни букви, „ѝ“, десетична запетая, точки в адреси, тирета, емоджи;
  - имена на програми на кирилица срещу латиница: кои трябва да съвпаднат и кои не бива;
  - sentences: свойства, проверени с hypothesis.

Случаите с xfail(strict=True) и причина „BUG: …“ са истински грешки в продукта: нещо, което човек
естествено казва, а днес се разбира погрешно. Когато грешката се оправи, тестът „минава неочаквано“
и pytest го показва като провал – тогава просто се маха отбелязването.
"""

import re

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from pixie.text import find_number, norm, number_at, ordinal, phonetic, sentences, similar, translit

# едни и същи примери при всяко пускане (derandomize), без база с примери и без срокове (машината е заета)
PROP = settings(max_examples=100, derandomize=True, database=None, deadline=None,
                suppress_health_check=list(HealthCheck))


def bug(reason: str):
    """Отбелязване за случай, който днес се чупи заради грешка в продукта."""
    return pytest.mark.xfail(strict=True, reason="BUG: " + reason)


# ================================================================ числа с думи

# ---------------------------------------------------------------- независим генератор на числителните 0–199
# Нарочно не ползва таблиците от pixie/text.py: думите се сглобяват от корени, както ги учим в училище.

_ONES = {3: "три", 4: "четири", 5: "пет", 6: "шест", 7: "седем", 8: "осем", 9: "девет"}
_ONE = {"n": "едно", "m": "един", "f": "една"}        # среден, мъжки, женски род
_TWO = {"n": "две", "m": "два", "f": "две"}
_TEEN_STEMS = {11: "еди", 12: "два", 13: "три", 14: "четири", 15: "пет", 16: "шест", 17: "седем", 18: "осем",
               19: "девет"}
_TENS_FORMAL = {20: "двадесет", 30: "тридесет", 40: "четиридесет", 50: "петдесет", 60: "шестдесет",
                70: "седемдесет", 80: "осемдесет", 90: "деветдесет"}
_TENS_SPOKEN = {20: "двайсет", 30: "трийсет", 40: "четирийсет", 60: "шейсет"}   # другите нямат кратка форма


def spell(n: int, spoken: bool = True, gender: str = "n") -> str:
    """Числото n (0–199) с думи. spoken=True → „двайсет“, „единайсет“; False → „двадесет“, „единадесет“."""
    if not 0 <= n <= 199:
        raise ValueError(n)
    if n >= 100:
        if n == 100:
            return "сто"
        tail = spell(n - 100, spoken, gender)
        # „и“ стои пред последната дума: „сто и пет“, „сто и двайсет“, но „сто двайсет и три“
        return f"сто {tail}" if " и " in tail else f"сто и {tail}"
    if n == 0:
        return "нула"
    if n == 1:
        return _ONE[gender]
    if n == 2:
        return _TWO[gender]
    if n < 10:
        return _ONES[n]
    if n == 10:
        return "десет"
    if n < 20:
        return _TEEN_STEMS[n] + ("найсет" if spoken else "надесет")
    tens, unit = n - n % 10, n % 10
    word = _TENS_SPOKEN.get(tens, _TENS_FORMAL[tens]) if spoken else _TENS_FORMAL[tens]
    return word if unit == 0 else f"{word} и {spell(unit, spoken, gender)}"


STYLES = [(True, "n"), (True, "m"), (True, "f"), (False, "n"), (False, "m"), (False, "f")]
STYLE_IDS = ["разговорно-ср.р.", "разговорно-м.р.", "разговорно-ж.р.", "книжовно-ср.р.", "книжовно-м.р.",
             "книжовно-ж.р."]

# изписани на ръка: (число, разговорно ли е, род, думи)
GOLDEN = [
    (0, True, "n", "нула"), (1, True, "n", "едно"), (1, True, "m", "един"), (1, True, "f", "една"),
    (2, True, "m", "два"), (2, True, "f", "две"), (3, True, "n", "три"), (4, True, "n", "четири"),
    (5, True, "n", "пет"), (6, True, "n", "шест"), (7, True, "n", "седем"), (8, True, "n", "осем"),
    (9, True, "n", "девет"), (10, True, "n", "десет"), (11, True, "n", "единайсет"),
    (11, False, "n", "единадесет"), (12, True, "n", "дванайсет"), (12, False, "n", "дванадесет"),
    (13, True, "n", "тринайсет"), (14, True, "n", "четиринайсет"), (15, False, "n", "петнадесет"),
    (16, False, "n", "шестнадесет"), (17, True, "n", "седемнайсет"), (18, False, "n", "осемнадесет"),
    (19, True, "n", "деветнайсет"), (20, True, "n", "двайсет"), (20, False, "n", "двадесет"),
    (21, False, "m", "двадесет и един"), (22, False, "f", "двадесет и две"), (30, True, "n", "трийсет"),
    (30, False, "n", "тридесет"), (33, True, "n", "трийсет и три"), (40, True, "n", "четирийсет"),
    (40, False, "n", "четиридесет"), (45, False, "n", "четиридесет и пет"), (50, True, "n", "петдесет"),
    (56, True, "n", "петдесет и шест"), (60, True, "n", "шейсет"), (60, False, "n", "шестдесет"),
    (67, True, "n", "шейсет и седем"), (70, True, "n", "седемдесет"), (78, False, "n", "седемдесет и осем"),
    (80, True, "n", "осемдесет"), (90, True, "n", "деветдесет"), (91, True, "f", "деветдесет и една"),
    (99, True, "n", "деветдесет и девет"), (100, True, "n", "сто"), (101, True, "n", "сто и едно"),
    (105, True, "n", "сто и пет"), (110, True, "n", "сто и десет"), (111, True, "n", "сто и единайсет"),
    (115, False, "n", "сто и петнадесет"), (120, True, "n", "сто и двайсет"), (123, True, "n", "сто двайсет и три"),
    (130, False, "n", "сто и тридесет"), (150, True, "n", "сто и петдесет"), (160, True, "n", "сто и шейсет"),
    (182, True, "m", "сто осемдесет и два"), (199, True, "n", "сто деветдесет и девет"),
]


def test_generator_agrees_with_handwritten_spellings():
    """Генераторът е „втори чифт очи“ за числата – първо проверяваме самия него с изписани на ръка примери."""
    for n, spoken, gender, text in GOLDEN:
        assert spell(n, spoken, gender) == text
    # никои две различни числа не се изписват еднакво
    seen: dict[str, int] = {}
    for n in range(200):
        for spoken, gender in STYLES:
            assert seen.setdefault(spell(n, spoken, gender), n) == n


@pytest.mark.parametrize("spoken,gender", STYLES, ids=STYLE_IDS)
def test_every_number_0_199_is_understood(spoken, gender):
    """Всяко число от 0 до 199, казано с думи, се чете точно и се изяждат всичките му думи."""
    wrong = []
    for n in range(200):
        text = spell(n, spoken, gender)
        words = text.split()
        got = (find_number(text), number_at(words, 0))
        if got != (n, (n, len(words))):
            wrong.append((text, got))
    assert not wrong, wrong[:10]


@pytest.mark.parametrize("template,gender", [
    ("сложи таймер за {} минути", "f"),             # думи от двете страни
    ("намали звука с {}", "n"),                     # числото е накрая
    ("{} часа", "m"),                               # числото е в началото
    ("Сора, превърти {} секунди назад!", "f"),     # главни букви и препинателни знаци
])
def test_every_number_0_199_inside_a_command(template, gender):
    """Същите числа, но в изречение: думите преди и след числото не пречат."""
    wrong = []
    for n in range(200):
        for spoken in (True, False):
            text = template.format(spell(n, spoken, gender))
            if find_number(text) != n:
                wrong.append((text, find_number(text)))
    assert not wrong, wrong[:10]


@pytest.mark.parametrize("spoken", [True, False], ids=["разговорно", "книжовно"])
def test_and_a_half_after_every_number(spoken):
    """„… и половина“ добавя 0,5 към всяко число, казано с думи."""
    wrong = []
    for n in range(1, 200):
        for gender in ("m", "f"):                   # „два и половина часа“, „две и половина минути“
            text = spell(n, spoken, gender) + " и половина"
            words = text.split()
            got = (find_number(text), number_at(words, 0))
            if got != (n + 0.5, (n + 0.5, len(words))):
                wrong.append((text, got))
    assert not wrong, wrong[:10]


def test_hundreds_tolerate_spoken_and():
    """В говоримата реч „и“-то се мести или изпада: „сто и двайсет и три“, „сто двайсет“ – числото е същото."""
    for n in range(121, 200):
        tail = spell(n - 100)
        if " и " in tail:
            variant = "сто и " + tail           # „сто и двайсет и три“ вместо „сто двайсет и три“
        elif n % 10 == 0:
            variant = "сто " + tail             # „сто двайсет“ вместо „сто и двайсет“
        else:
            continue
        words = variant.split()
        assert find_number(variant) == n, variant
        assert number_at(words, 0) == (n, len(words)), variant


NUMBERS = [
    # родовете на „едно“ и „две“ – заедно с думата, за която се отнасят
    ("един час", 1), ("една минута", 1), ("едно видео", 1), ("два часа", 2), ("две секунди", 2),
    ("двайсет и една минути", 21), ("трийсет и два процента", 32), ("сто и един лева", 101),
    # половинки
    ("половина", 0.5), ("половин час", 0.5), ("една и половина", 1.5), ("десет и половина часа", 10.5),
    # десетични: със запетая и с точка
    ("0,5", 0.5), ("1.5", 1.5), ("3,14", 3.14), ("10.25", 10.25), ("12,5 процента", 12.5), ("след 2,5 минути", 2.5),
    ("за 1.5 часа", 1.5), ("5.0", 5), ("3,14.", 3.14),
    # цифри, залепени за наставка
    ("5-ти", 5), ("3-та", 3), ("1-ви", 1), ("2-ри", 2), ("7-ми", 7), ("4-то", 4), ("5-ия", 5), ("5-ият", 5),
    ("5ти", 5), ("на 25-ти етаж", 25),
    # знаци около числото
    ("30%", 30), ("30 %", 30), ("№5", 5), ("#7", 7), ("(15)", 15), ("„20“", 20), ("50.", 50), ("50!", 50),
    ("50?", 50), ("25,", 25), ("75…", 75), ("20 лв.", 20),
    # в изречение
    ("Сложи таймер за 5 минути.", 5), ("ТАЙМЕР ЗА ПЕТ МИНУТИ", 5),
    ("напомни ми след десет минути да изключа фурната", 10), ("превърти напред трийсет секунди", 30),
    ("ютуб на петдесет", 50), ("усили звука с петнайсет", 15), ("отиди на монитор 2", 2),
    ("ревю на rtx 5080", 5080), ("windows 11", 11),
    # печели първото число
    ("от 10 до 20", 10), ("пет или шест", 5), ("намали звука с 20 и после с 30", 20),
    ("двайсет и пет минути и десет секунди", 25), ("3 пъти по 5", 3), ("една или две", 1),
    ("половин час и 10 минути", 0.5), ("5 6", 5), ("таймер за 2 часа и 30 минути", 2), ("сто и пет, не двеста", 105),
    # големи, нула и водещи нули
    ("двеста", 200), ("двеста и петдесет", 250), ("триста", 300), ("триста шейсет и пет", 365), ("1000", 1000),
    ("2026", 2026), ("0", 0), ("нула градуса", 0), ("05", 5), ("007", 7),
    # английски
    ("five", 5), ("fifteen", 15), ("sixty", 60), ("set volume to thirty", 30),
    # днес се разбират погрешно
    pytest.param("таймер за 2 и половина часа", 2.5),
    pytest.param("четиресет и пет", 45),
    pytest.param("двайсе и пет", 25),
]


@pytest.mark.parametrize("text,n", NUMBERS)
def test_find_number(text, n):
    assert find_number(text) == n


def test_find_number_returns_float_and_zero_is_a_number():
    assert isinstance(find_number("пет"), float) and isinstance(find_number("5"), float)
    # нулата е число, а не „няма число“ – иначе „звука на нула“ би се изгубило
    assert find_number("нула") == 0 and find_number("нула") is not None


def test_edna_ideya_is_one():
    """„една идея“ значи „съвсем малко“, но find_number не тълкува идиоми: „една“ си е 1.
    Решението е съзнателно: „намали звука с една идея“ намалява с 1 – най-малката стъпка, какъвто е и смисълът."""
    assert find_number("една идея") == 1
    assert find_number("намали звука с една идея") == 1


@pytest.mark.parametrize("text", [
    "петък", "стотинка", "двор",                                       # приличат на „пет“, „сто“, „два“
    "стоп", "стол", "столица", "петел", "петно", "петрол", "седмица", "едновременно", "единствен", "двубой",
    "триумф",
    "none", "someone", "often", "tent", "phone",                      # английски думи с „one“ и „ten“ вътре
    "f5", "ф5", "mp3", "v2",                                          # клавиши и имена, не количества
    "много", "малко", "няколко", "и", "и после", "ъъъ", "   ", "!!!",
])
def test_not_a_number(text):
    assert find_number(text) is None


# ---------------------------------------------------------------- number_at

_VOLUME = "звука на двайсет и пет процента"

NUMBER_AT = [
    # (думи, откъде, число, колко думи изяжда)
    ("пет", 0, 5, 1), ("пет", 1, None, 0), ("", 0, None, 0), ("котка", 0, None, 0),
    (_VOLUME, 2, 25, 3), (_VOLUME, 0, None, 0), (_VOLUME, 4, 5, 1), (_VOLUME, 5, None, 0), (_VOLUME, 99, None, 0),
    ("сто и пет", 0, 105, 3), ("сто двайсет и три", 0, 123, 4), ("сто и двайсет", 0, 120, 3),
    ("сто и двайсет и пет", 0, 125, 5), ("двеста и едно", 0, 201, 3),
    # „и“ не се изяжда, ако след него няма подходящо число
    ("сто и котка", 0, 100, 1), ("двайсет и котка", 0, 20, 1), ("двайсет и единайсет", 0, 20, 1),
    ("двайсет и десет", 0, 20, 1), ("пет и шест", 0, 5, 1), ("сто сто", 0, 100, 1), ("и пет", 0, None, 0),
    # половинки
    ("пет и половина минути", 0, 5.5, 3), ("двайсет и пет и половина", 0, 25.5, 5), ("половин час", 0, 0.5, 1),
    ("и половина", 0, None, 0),
    # цифри
    ("5", 0, 5, 1), ("2.5 часа", 0, 2.5, 1), ("2,5", 0, 2.5, 1), ("5-ти", 0, 5, 1),
    pytest.param("5 и половина", 0, 5.5, 3),
]


@pytest.mark.parametrize("text,i,n,used", NUMBER_AT)
def test_number_at(text, i, n, used):
    assert number_at(text.split(), i) == (n, used)


FILLERS = ["звука", "на", "намали", "с", "таймер", "за", "минути", "моля", "те", "сора", "процента", "и", "после"]


@PROP
@given(st.lists(st.sampled_from(FILLERS), max_size=4), st.integers(min_value=0, max_value=10**6),
       st.lists(st.sampled_from(FILLERS), max_size=4))
def test_digits_are_found_between_any_words(before, n, after):
    assert find_number(" ".join(before + [str(n)] + after)) == n


@PROP
@given(st.integers(min_value=0, max_value=999), st.text(alphabet="0123456789", min_size=1, max_size=3),
       st.sampled_from([",", "."]))
def test_decimal_comma_and_dot_mean_the_same(whole, fraction, separator):
    assert find_number(f"{whole}{separator}{fraction}") == float(f"{whole}.{fraction}")


@PROP
@given(st.integers(min_value=0, max_value=9999), st.integers(min_value=0, max_value=9999),
       st.sampled_from([" и ", " или ", ", ", " до ", " после "]))
def test_first_of_two_numbers_wins(first, second, between):
    assert find_number(f"{first}{between}{second}") == first


NUMBER_WORDS = ["нула", "едно", "един", "една", "две", "два", "три", "пет", "десет", "единайсет", "двайсет",
                "двадесет", "трийсет", "сто", "двеста", "триста", "и", "половина", "половин", "5", "12", "2.5",
                "5-ти", "номер", "резултат", "втория", "последния", "на", "котка"]


@PROP
@given(st.lists(st.sampled_from(NUMBER_WORDS), max_size=8))
def test_number_at_never_reads_past_the_words(words):
    """Каквато и каша от числителни да дойде: number_at връща или (None, 0), или число и поне една изядена дума,
    и никога не „изяжда“ повече думи, отколкото има."""
    for i in range(len(words) + 1):
        n, used = number_at(words, i)
        assert (n is None) == (used == 0)
        assert 0 <= used <= len(words) - i
        assert n is None or n >= 0
    found = find_number(" ".join(words))
    assert found is None or (isinstance(found, float) and found >= 0)


# ================================================================ редни числителни

ORD_STEMS = {1: "първ", 2: "втор", 3: "трет", 4: "четвърт", 5: "пет", 6: "шест", 7: "седм", 8: "осм", 9: "девет",
             10: "десет"}
# окончание → форма: „втори“, „втория“, „вторият“, „втора“, „втората“, „второ“, „второто“
ORD_ENDINGS = ("и", "ия", "ият", "а", "ата", "о", "ото")

def _ordinal_forms():       # таблицата _ORDINALS вече се попълва от всички основи и окончания
    for n, stem in ORD_STEMS.items():
        for ending in ORD_ENDINGS:
            yield pytest.param(stem + ending, n)


@pytest.mark.parametrize("word,n", list(_ordinal_forms()))
def test_ordinal_every_gender_and_definite_form(word, n):
    """Първи … десети във всички родове, нечленувани и членувани (и с кратък, и с пълен член:
    на слух „петия“ и „петият“ са еднакви, затова Whisper пише ту едното, ту другото)."""
    assert ordinal(word) == n


BUG_ORDINAL_DIGITS = bug(
    "цифра с наставка за редно числително се познава само с „-ти/-ви/-ри/-ми/-ия/-я/-ят“; „3-тия“, „2-рия“, „1-вия“, "
    "„5-и“, „1-ва“, „2-ра“ дават None и „отвори 3-тия резултат“ става опит да се пусне програма")
BUG_ORDINAL_WORD_AFTER_NOUN = bug(
    "след „резултат“/„линк“ се приема само цифра („резултат 3“ е 3), а число с дума не („резултат три“ е None), "
    "затова „отвори резултат три“ търси програма с това име")

ORDINALS = [
    # „последния“
    ("последният", -1), ("последната", -1), ("последното", -1), ("отвори последния линк", -1),
    # „номер N“ – с цифра и с дума
    ("номер 1", 1), ("номер три", 3), ("номер 12", 12), ("номер дванайсет", 12), ("номер двайсет и пет", 25),
    ("отвори номер 7", 7), ("таб номер 3", 3), ("резултат номер шест", 6), ("number 3", 3), ("number three", 3),
    # цифри
    ("3", 3), ("резултат 3", 3), ("линк 2", 2), ("на 4", 4), ("№3", 3), ("#6", 6), ("2 резултат", 2),
    ("3. резултат", 3), ("3-ти", 3), ("1-ви", 1), ("2-ри", 2), ("7-ми", 7), ("5-ия", 5), ("5ти", 5),
    # английски
    ("first", 1), ("third", 3), ("fourth", 4), ("fifth", 5), ("last", -1), ("the second result", 2),
    ("open the third link", 3),
    # в изречение
    ("кликни на петия линк", 5), ("Отвори ПЪРВИЯ резултат!", 1), ("иди на четвъртия таб", 4),
    ("пусни седмата песен", 7), ("искам осмия", 8), ("а сега втората", 2), ("прочети ми деветата статия", 9),
    # печели първото
    ("втория, не третия", 2), ("първия или последния", 1), ("последния или първия", -1),
    # днес се разбират погрешно
    pytest.param("1-вия", 1), pytest.param("2-рия", 2),
    pytest.param("3-тия", 3), pytest.param("5-и", 5),
    pytest.param("1-ва", 1), pytest.param("2-ра", 2),
    pytest.param("резултат три", 3),
    pytest.param("линк две", 2),
]


@pytest.mark.parametrize("text,n", ORDINALS)
def test_ordinal_phrases(text, n):
    assert ordinal(text) == n


@pytest.mark.parametrize("text", [
    "петък", "вторник", "третина", "петица", "първенец", "второстепенен", "седмица", "седмичен", "десетка",
    "шестица", "третирам",                                           # приличат на редни, но не са
    "следващия", "предишния", "другия",                              # посоки, не поредни номера
    "намали звука с 5", "таймер за 5 минути", "пет минути",          # количества, не поредни номера
    "номер", "номер котка", "", "   ", "ъъъ",
])
def test_not_an_ordinal(text):
    assert ordinal(text) is None


def test_ordinal_returns_int():
    for text in ("втория", "номер 3", "номер пет", "3-ти", "последния"):
        assert type(ordinal(text)) is int, text


# ================================================================ norm

# емоджи (усмивка, палец с цвят на кожата, сърце с вариант) и „невидими“ знаци – изписани с кодове, за да се виждат
GRIN, THUMB, HEART = "\U0001F600", "\U0001F44D\U0001F3FD", "\U00002764\U0000FE0F"
NOTE = chr(0x266A)                                                  # Whisper слага нотки, когато чуе музика
NBSP = "\xa0"                                                       # непрекъсваем интервал
GRAVE, BREVE = "\N{COMBINING GRAVE ACCENT}", "\N{COMBINING BREVE}"  # ударението на „ѝ“ и дъгичката на „й“

BUG_NORM_COLON = bug(
    "двоеточието след дума остава залепено („напиши: здравей“), защото се пази заради часове и адреси; "
    "после „Напиши: Здравей“ и „Потърси: рецепта“ не се познават като команди (parse връща None)")
BUG_NORM_DOT_BEFORE_QUOTE = bug(
    "точката в края на изречение се маха само ако след нея има интервал или край; пред затваряща кавичка или "
    "скоба остава („спри.“) и norm(norm(x)) се различава от norm(x)")

NORM = [
    # главни букви
    ("ОТВОРИ ЮТУБ", "отвори ютуб"), ("YouTube", "youtube"), ("ЗдРаВеЙ", "здравей"),
    # препинателни знаци
    ("Здравей, как си?", "здравей как си"), ("Стоп!", "стоп"), ("Какво?!", "какво"), ("Ами... добре", "ами добре"),
    ("Ами… добре", "ами добре"), ("да; не", "да не"), ("(в скоби)", "в скоби"), ("„Добро утро“", "добро утро"),
    ("«цитат»", "цитат"), ('"кавички"', "кавички"), ("Сора – отвори ютуб", "сора отвори ютуб"),
    ("Сора — спри", "сора спри"), ("Да!Не", "да не"), ("едно,две", "едно две"), ("!!!", ""), ("...", ""),
    # „ѝ“ и букви, дошли на две части (буква + ударение или дъгичка)
    ("кажи ѝ здравей", "кажи и здравей"), ("Кажи Ѝ", "кажи и"), ("кажи и" + GRAVE + " здравей", "кажи и здравей"),
    ("здраве" + "и" + BREVE, "здравей"), ("ёлка", "йолка"),
    # десетична запетая
    ("звука на 12,5 процента", "звука на 12.5 процента"), ("0,5", "0.5"), ("2, 5", "2 5"), ("пет,шест", "пет шест"),
    ("1,5 часа.", "1.5 часа"),
    # точка в края на изречение срещу точка в адрес
    ("Отвори example.com.", "отвори example.com"), ("github.com/user/repo", "github.com/user/repo"),
    ("Отвори bnr.bg/news?", "отвори bnr.bg/news"), ("www.youtube.com/watch", "www.youtube.com/watch"),
    ("https://example.com/path", "https://example.com/path"), ("user@example.com.", "user@example.com"),
    ("Край. Начало.", "край начало"), ("версия 2.0.1", "версия 2.0.1"), ("192.168.0.1", "192.168.0.1"),
    ("в 10:30", "в 10:30"),
    # тирета
    ("по-тихо", "по-тихо"), ("Най-долу!", "най-долу"), ("Wi-Fi", "wi-fi"), ("Counter-Strike", "counter-strike"),
    ("- Отвори ютуб", "отвори ютуб"), ("а - б", "а б"), ("тире -", "тире"), ("2026-12-16", "2026-12-16"),
    # интервали
    ("а\tб\n\nв", "а б в"), ("а" + NBSP + "б", "а б"), ("  водещи и крайни  ", "водещи и крайни"),
    ("много     интервали", "много интервали"), ("ред\r\nред", "ред ред"),
    # емоджи и символи
    ("здравей " + GRIN, "здравей"), (GRIN, ""), ("добре " + THUMB, "добре"), (HEART + " музика", "музика"),
    ("да" + GRIN + "не", "да не"), ("50%", "50"), ("№5", "5"), ("C++", "c++"), ("Ctrl+C", "ctrl+c"),
    ("5 лв.", "5 лв"), ("[Музика]", "музика"), (NOTE + " ла ла " + NOTE, "ла ла"),
    # празно
    ("", ""), ("   ", ""), (None, ""),
    # днес се нормализират погрешно
    pytest.param("Напиши: Здравей, как си?", "напиши здравей как си"),
    pytest.param("Ето какво намерих:", "ето какво намерих"),
    pytest.param("„Спри.“", "спри"),
]


@pytest.mark.parametrize("text,expected", NORM)
def test_norm_cases(text, expected):
    assert norm(text) == expected


BG = "абвгдежзийклмнопрстуфхцчшщъьюя"
LETTERS = BG + BG.upper() + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
# каквото може да дойде от Whisper или от уеб страница: букви, цифри, препинателни знаци, интервали
REALISTIC = LETTERS + "0123456789" + "     .,!?…-:;\n\t„“()'/+@%" + '"'
# всички знаци от Unicode (без „половинките“ на сурогатните двойки) – за текст от произволна уеб страница
UNICODE = st.characters(exclude_categories=("Cs",))
ANY_TEXT = st.one_of(st.text(alphabet=REALISTIC, max_size=200), st.text(alphabet=UNICODE, max_size=120))
WORD = st.text(alphabet=LETTERS + "0123456789", min_size=1, max_size=10)
END = st.sampled_from(["", "", "", ",", ".", "!", "?", "...", "…", ";", "?!", "!!"])


@PROP
@given(st.lists(st.tuples(WORD, END), max_size=14), st.sampled_from([" ", "  ", "\t", "\n", " \n "]))
def test_norm_leaves_exactly_the_lowercase_words(tokens, gap):
    """Думи с препинателен знак накрая (както пише Whisper) → същите думи с малки букви, през един интервал."""
    text = gap.join(word + end for word, end in tokens)
    assert norm(text) == " ".join(word.lower() for word, _ in tokens)


@PROP
@given(ANY_TEXT)
def test_norm_output_shape(text):
    """Какъвто и да е текстът: без излишни интервали и само букви, цифри, интервал и знаците - . / : + @"""
    out = norm(text)
    assert out == " ".join(out.split())
    assert re.fullmatch(r"[\w \-./:+@]*", out), out


@PROP
@given(st.text(alphabet=REALISTIC, max_size=200))
def test_norm_keeps_every_letter_and_digit_in_order(text):
    out = norm(text)
    assert out == out.lower()
    assert [ch for ch in out if ch.isalnum()] == [ch for ch in text.lower() if ch.isalnum()]


# ================================================================ транслитерация и звукова форма

def test_translit_turns_every_bulgarian_letter_into_latin():
    """Всяка буква от азбуката (малка или главна) става една или няколко малки латински букви."""
    for letter in BG:
        latin = translit(letter)
        assert latin and latin.isascii() and latin.isalpha() and latin.islower(), (letter, latin)
        assert translit(letter.upper()) == latin, letter


@pytest.mark.parametrize("text,latin", [
    ("жаба", "zhaba"), ("чушка", "chushka"), ("щъркел", "shtarkel"), ("цвете", "tsvete"), ("хотел", "hotel"),
    ("ЗДРАВО", "zdravo"),
    ("Steam", "steam"),                                  # латиницата само се смалява
    ("дискорд discord 123", "diskord discord 123"),      # цифрите и интервалите остават
    ("а-б.в/г", "a-b.v/g"),                              # знаците не се пипат – чисти ги phonetic
    ("", ""),
])
def test_translit(text, latin):
    assert translit(text) == latin


@PROP
@given(st.text(alphabet=BG + BG.upper() + " 0123456789", max_size=30))
def test_translit_of_bulgarian_text_is_lowercase_ascii(text):
    latin = translit(text)
    assert latin.isascii() and latin == latin.lower()
    assert len(latin) >= len(text)


# по едно правило на двойка: името на български и на латиница трябва да дадат една и съща звукова форма
@pytest.mark.parametrize("spoken,name", [
    ("стийм", "Steam"),            # ea → и, двойно „и“
    ("дискорд", "Discord"),        # c → к
    ("фотошоп", "Photoshop"),      # ph → ф
    ("слак", "Slack"),             # ck → к
    ("роблокс", "Roblox"),         # x → кс
    ("зуум", "Zoom"),              # oo → у
    ("едж", "Edge"),               # dge → дж
    ("пейнт", "Paint"),            # ai → ей
    ("плей", "Play"),              # ay → ей
    ("спийдтест", "Speedtest"),    # ee → и
    ("джава", "Java"),             # j → дж
    ("уинрар", "WinRAR"),          # w → у
    ("редит", "Reddit"),           # двойни букви
])
def test_phonetic_same_sound_same_form(spoken, name):
    assert phonetic(spoken) == phonetic(name)


def test_phonetic_ignores_case_and_punctuation():
    assert phonetic("Стийм!") == phonetic("СТИЙМ") == phonetic("стийм") == phonetic("  стийм  ")
    assert phonetic("Battle.net") == phonetic("battlenet")
    assert phonetic("") == "" and phonetic("!!!") == "" and phonetic(GRIN) == ""


NAME = st.text(alphabet=LETTERS + "0123456789  -.'!", max_size=24)


@PROP
@given(NAME)
def test_phonetic_is_stable_under_case_and_noise(name):
    """Главните букви, интервалите наоколо, кавичките и удивителните не променят звуковата форма."""
    form = phonetic(name)
    assert form == form.strip() and "  " not in form
    assert phonetic(name.upper()) == form == phonetic(name.lower())
    assert phonetic("  " + name + " !") == form
    assert phonetic("„" + name + "“") == form


# ================================================================ similar: имена на програми

THRESHOLD = 78      # с толкова Apps.find (pixie/pc.py) приема, че е намерила програмата

SAME = [
    # браузъри и програми от Windows
    ("хром", "Chrome"), ("гугъл хром", "Google Chrome"), ("файърфокс", "Firefox"),
    ("мозила файърфокс", "Mozilla Firefox"), ("едж", "Edge"), ("майкрософт едж", "Microsoft Edge"),
    ("опера", "Opera"), ("нотпад", "Notepad"), ("калкулатор", "Calculator"), ("пейнт", "Paint"),
    ("камера", "Camera"), ("аутлук", "Outlook"), ("ексел", "Excel"), ("пауърпойнт", "PowerPoint"),
    ("снипинг тул", "Snipping Tool"), ("стики ноутс", "Sticky Notes"), ("медия плейър", "Media Player"),
    ("куик асист", "Quick Assist"), ("уинрар", "WinRAR"), ("виртуалбокс", "VirtualBox"), ("докер", "Docker"),
    # чат и социални мрежи
    ("дискорд", "Discord"), ("телеграм", "Telegram"), ("скайп", "Skype"), ("уатсап", "WhatsApp"),
    ("тиймс", "Teams"), ("зуум", "Zoom"), ("слак", "Slack"), ("сигнал", "Signal"), ("тимспийк", "TeamSpeak"),
    ("инстаграм", "Instagram"), ("тикток", "TikTok"), ("туитър", "Twitter"), ("редит", "Reddit"),
    ("линкедин", "LinkedIn"), ("пинтерест", "Pinterest"),
    # музика, видео, творчество
    ("спотифай", "Spotify"), ("ютуб", "YouTube"), ("нетфликс", "Netflix"), ("туич", "Twitch"), ("обс", "OBS"),
    ("фотошоп", "Photoshop"), ("блендер", "Blender"), ("аудасити", "Audacity"), ("фигма", "Figma"),
    ("лайтрум", "Lightroom"), ("войсмод", "Voicemod"), ("лайтшот", "Lightshot"),
    # програмиране
    ("гитхъб", "GitHub"), ("вижуал студио код", "Visual Studio Code"), ("пайчарм", "PyCharm"), ("юнити", "Unity"),
    ("постман", "Postman"), ("обсидиан", "Obsidian"),
    # игри и магазини за игри
    ("стийм", "Steam"), ("роблокс", "Roblox"), ("роблокс студио", "Roblox Studio"), ("майнкрафт", "Minecraft"),
    ("фортнайт", "Fortnite"), ("валорант", "Valorant"), ("дота", "Dota"), ("батълнет", "Battle.net"),
    ("юбисофт", "Ubisoft"), ("епик геймс", "Epic Games"), ("ексбокс", "Xbox"), ("старкрафт", "StarCraft"),
    ("диабло", "Diablo"), ("терария", "Terraria"), ("овърулф", "Overwolf"), ("райът клиент", "Riot Client"),
    ("тиймфайт тактикс", "Teamfight Tactics"), ("уърлд ъф уоркрафт", "World of Warcraft"),
    ("покемон", "Pok" + chr(0xE9) + "mon"),                           # латинска буква с ударение в името
    # сайтове и фирми
    ("гугъл", "Google"), ("амазон", "Amazon"), ("уикипедия", "Wikipedia"), ("дропбокс", "Dropbox"),
    ("нвидия", "Nvidia"),
    # както го чува Whisper: главни букви, точка, членуване, обеззвучен край, друга гласна
    ("Стийм.", "Steam"), ("СТИЙМ", "steam"), ("стийма", "Steam"), ("дискорда", "Discord"),
    ("калкулатора", "Calculator"), ("дискорт", "Discord"), ("ютюб", "YouTube"), ("гитхаб", "GitHub"),
    ("стим", "Steam"), ("спотифи", "Spotify"), ("you tube", "YouTube"), ("git hub", "GitHub"),
    # казана е само една дума от по-дълго име
    ("тиймс", "Microsoft Teams"), ("едж", "Microsoft Edge"), ("нвидия", "NVIDIA Control Panel"),
    ("докер", "Docker Desktop"), ("клипчамп", "Microsoft Clipchamp"),
]

BUG_SOUND = (
    "phonetic() прилага английски правила за четене и към вече транслитерирана кирилица („ай“ става „ei“, "
    "„оу“ става „u“), а английските „a_e“ [ей], „ce/ci“ [с], „ge“ [дж], „wa“ [уо], „-er“ [ър] и „ch“ [к] "
    "не се покриват; ")

SAME_BROKEN = [
    pytest.param("вайбър", "Viber", marks=bug(BUG_SOUND + "„вайбър“ ~ Viber = 72.7")),
    pytest.param("уотсап", "WhatsApp", marks=bug(BUG_SOUND + "„уотсап“ ~ WhatsApp = 76.9 (а „уатсап“ минава)")),
    pytest.param("месинджър", "Messenger", marks=bug(BUG_SOUND + "„месинджър“ ~ Messenger = 55.6")),
    pytest.param("хроум", "Chrome", marks=bug(BUG_SOUND + "„хроум“ ~ Chrome = 60 и „отвори хроум“ не намира нищо")),
    pytest.param("гейм бар", "Game Bar", marks=bug(BUG_SOUND + "„гейм бар“ ~ Game Bar = 75")),
    pytest.param("фейсит", "FACEIT", marks=bug(BUG_SOUND + "„фейсит“ ~ FACEIT = 66.7")),
    pytest.param("овъруоч", "Overwatch", marks=bug(BUG_SOUND + "„овъруоч“ ~ Overwatch = 70.6")),
    pytest.param("лийг ъф леджъндс", "League of Legends", marks=bug(
        BUG_SOUND + "„лийг ъф леджъндс“ ~ League of Legends = 68.8")),
    # част от името: думата трябва да съвпадне буква по буква, иначе token_set_ratio не помага
    pytest.param("епик геймс", "Epic Games Launcher", marks=bug(
        BUG_SOUND + "„епик геймс“ ~ Epic Games Launcher = 57.1, а само „епик“ е 100")),
    pytest.param("юбисофт", "Ubisoft Connect", marks=bug(
        "„ю“ става „iu“, а английското U остава „u“, затова „юбисофт“ ~ Ubisoft Connect = 63.6 "
        "(с Ubisoft е 93, но програмата се казва Ubisoft Connect)")),
    pytest.param("уоркрафт", "World of Warcraft", marks=bug(
        BUG_SOUND + "„уоркрафт“ ~ World of Warcraft = 64, защото „uorkraft“ не е същата дума като „uarkraft“")),
]


@pytest.mark.parametrize("spoken,name", SAME + SAME_BROKEN)
def test_similar_recognises_the_spoken_name(spoken, name):
    assert similar(spoken, name) >= THRESHOLD, (phonetic(spoken), phonetic(name), similar(spoken, name))


DIFFERENT = [
    # близки по звучене, но различни програми
    ("стийм", "Teams"), ("тиймс", "Steam"), ("тиймс", "TeamSpeak"), ("гитхъб", "GTA"), ("уоркрафт", "StarCraft"),
    ("пейнт", "PowerPoint"), ("фотошоп", "Photos"), ("дискорд", "Discovery"), ("туич", "Twitter"),
    ("туитър", "Twitch"), ("телеграм", "Instagram"), ("нотпад", "WordPad"), ("фигма", "FIFA"),
    ("калкулатор", "Calendar"), ("спотифай", "Shopify"), ("терминал", "Terraria"), ("блендер", "Bitdefender"),
    ("майнкрафт", "Warcraft"), ("майнкрафт", "Microsoft Edge"), ("майкрософт", "Minecraft"), ("скайп", "Skyrim"),
    ("гитхъб", "YouTube"), ("аваст", "Avira"), ("уинрар", "WinSCP"), ("тикток", "Tic Tac Toe"),
    # нищо общо
    ("хром", "Steam"), ("хром", "Opera"), ("хром", "Firefox"), ("калкулатор", "Discord"), ("стийм", "Spotify"),
    ("стийм", "Skype"), ("скайп", "Slack"), ("дискорд", "Docker"), ("дискорд", "Disk Cleanup"),
    ("дискорд", "Dropbox"), ("ексел", "Edge"), ("ексел", "Access"), ("едж", "Excel"), ("обс", "Edge"),
    ("обс", "Opera"), ("опера", "OBS Studio"), ("нетфликс", "Notepad"), ("файърфокс", "FileZilla"),
    ("камера", "Calculator"), ("валорант", "Voicemod"), ("роблокс", "Riot Client"), ("нвидия", "Narrator"),
    ("аутлук", "Audacity"), ("блендер", "Brave"), ("гугъл", "GOG Galaxy"), ("ютуб", "Ubisoft"),
    ("ютуб", "uTorrent"), ("фортнайт", "Forza"),
    # преводът не е същото име – за него има списък с прякори (ALIASES в pixie/pc.py)
    ("настройки", "Settings"), ("снимки", "Photos"), ("бележник", "Notepad"), ("часовник", "Clock"),
    ("времето", "Weather"), ("магазин", "Microsoft Store"),
    # днес се бъркат
    pytest.param("ютуб", "GitHub", marks=bug(
        "„ютуб“ ~ GitHub = 80 („th“ → „t“ изяжда h-то на hub: „iutub“ срещу „gitub“); при отворен само GitHub "
        "„затвори таба с ютуб“ ще затвори него")),
    pytest.param("роблокс", "Dropbox", marks=bug(
        "„роблокс“ ~ Dropbox = 80 („robloks“ срещу „dropboks“) – над прага от 78")),
]


@pytest.mark.parametrize("spoken,name", DIFFERENT)
def test_similar_keeps_different_apps_apart(spoken, name):
    assert similar(spoken, name) < THRESHOLD, (phonetic(spoken), phonetic(name), similar(spoken, name))


@pytest.mark.parametrize("spoken,candidates", [
    # първото име в списъка е правилното; другите са програми, с които може да се обърка
    ("стийм", ["Steam", "Teams", "Spotify", "Skype"]),
    ("тиймс", ["Teams", "Steam", "TeamSpeak", "Twitch"]),
    ("ютуб", ["YouTube", "GitHub", "uTorrent", "Ubisoft"]),
    ("гитхъб", ["GitHub", "YouTube", "GTA", "Git Bash"]),
    ("роблокс", ["Roblox", "Dropbox", "Riot Client"]),
    ("дропбокс", ["Dropbox", "Roblox", "Docker"]),
    ("старкрафт", ["StarCraft", "Warcraft", "Minecraft"]),
    ("фотошоп", ["Photoshop", "Photos", "PowerPoint"]),
    ("пейнт", ["Paint", "PowerPoint", "Print 3D"]),
    ("дискорд", ["Discord", "Discovery", "Docker", "Disk Cleanup"]),
])
def test_similar_ranks_the_right_app_first(spoken, candidates):
    """Дори когато две имена минават прага, правилното трябва да е по-близо – така избира Apps.find."""
    scores = {name: similar(spoken, name) for name in candidates}
    best = max(scores, key=scores.get)
    assert best == candidates[0] and list(scores.values()).count(scores[best]) == 1, scores


def test_similar_edge_cases():
    assert similar("", "Steam") == 0 and similar("Steam", "") == 0 and similar("", "") == 0
    assert similar("!!!", "???") == 0                 # нищо за сравняване не значи „еднакви“
    assert similar(GRIN, "Steam") == 0
    assert similar("стийм", "стийм") == 100 and similar("Steam", "STEAM") == 100
    assert isinstance(similar("стийм", "Steam"), float)


@PROP
@given(NAME, NAME)
def test_similar_is_symmetric_and_bounded(a, b):
    forward, backward = similar(a, b), similar(b, a)
    assert 0 <= forward <= 100
    assert forward == pytest.approx(backward)
    assert similar(a, a) == (100 if phonetic(a) else 0)


# ================================================================ sentences

# sentences() е единствената функция тук с цикъл „докато“. Ако някой ден той спре да напредва, списъкът ще расте
# безкрайно и ще изяде паметта на машината – затова тези тестове имат къс срок (общият срок в pytest.ini е 300 s).
GUARD = pytest.mark.timeout(30)

SENTENCES = [
    ("Първо. Второ! Трето? Четвърто… Пето.", ["Първо.", "Второ!", "Трето?", "Четвърто…", "Пето."]),
    ("Какво?! Наистина... Да.", ["Какво?!", "Наистина...", "Да."]),
    ("Здравей!!! Как си???", ["Здравей!!!", "Как си???"]),
    # точка без интервал след нея не е край на изречение: числа, адреси, часове
    ("Версия 2.5 излезе. Сайтът е example.com и работи.", ["Версия 2.5 излезе.", "Сайтът е example.com и работи."]),
    ("Часът е 15:30. Навън е 2,5 градуса.", ["Часът е 15:30.", "Навън е 2,5 градуса."]),
    # нов ред винаги дели, и без точка
    ("ред едно\nред две\n\n\nред три", ["ред едно", "ред две", "ред три"]),
    ("първи\r\nвтори", ["първи", "втори"]),
    ("Заглавие\nПърво изречение. Второ.", ["Заглавие", "Първо изречение.", "Второ."]),
    # интервалите наоколо се махат, вътрешните знаци остават
    ("  интервали отпред и отзад.  ", ["интервали отпред и отзад."]),
    ("Едно.  Две.\t\tТри.", ["Едно.", "Две.", "Три."]),
    ("без точка накрая", ["без точка накрая"]),
    ("една, две, три", ["една, две, три"]),                    # късото изречение не се реже на запетаите
    (None, []), ("\n\n\n", []),
    pytest.param("Роден е през 1848 г. в Калофер.", ["Роден е през 1848 г. в Калофер."]),
]


@GUARD
@pytest.mark.parametrize("text,parts", SENTENCES)
def test_sentences_cases(text, parts):
    assert sentences(text) == parts


@GUARD
def test_sentences_cuts_long_list_at_commas():
    text = ", ".join(f"точка номер {i}" for i in range(1, 61))
    parts = sentences(text, max_len=100)
    assert len(parts) > 5 and all(len(p) <= 100 for p in parts)
    assert all(p.endswith(",") for p in parts[:-1]) and not parts[-1].endswith(",")
    assert " ".join(parts) == text                             # нищо не е изгубено и редът е същият


@GUARD
def test_sentences_cuts_at_spaces_when_there_are_no_commas():
    words = [f"дума{i}" for i in range(1, 121)]
    parts = sentences(" ".join(words), max_len=90)
    assert all(len(p) <= 90 for p in parts)
    assert " ".join(parts).split() == words                    # нито една дума не е срязана


@GUARD
def test_sentences_prefers_comma_over_space():
    """Ако в обхвата има запетая, реже се на нея, а не на последния интервал."""
    text = "а" * 50 + ", " + " ".join(["бб"] * 40)
    first = sentences(text, max_len=100)[0]
    assert first == "а" * 50 + ","


@GUARD
def test_sentences_without_spaces_still_terminates():
    text = "а" * 1000
    parts = sentences(text, max_len=100)
    assert "".join(parts) == text
    assert all(len(p) <= 101 for p in parts) and len(parts) == 10


@GUARD
def test_sentences_exact_limit_is_not_cut():
    assert sentences("а" * 100, max_len=100) == ["а" * 100]
    assert sentences("б" * 220) == ["б" * 220]                 # по подразбиране границата е 220


@GUARD
def test_sentences_default_limit_on_an_article():
    """Дълъг абзац от страница: всяко парче се побира в 220 знака и текстът е непокътнат."""
    sentence = ("Пролетта дойде рано тази година, снегът се стопи още през февруари, реките придойдоха, "
                "а по южните склонове на планината, където слънцето огрява от сутрин до вечер, поникнаха "
                "първите минзухари, кокичета и теменужки, за радост на всички, които обичат да се разхождат.")
    text = " ".join([sentence] * 6)
    parts = sentences(text)
    assert len(parts) > 6 and all(len(p) <= 220 for p in parts)
    assert " ".join(parts) == text


def _without_spaces(text: str) -> str:
    return "".join(ch for ch in text if not ch.isspace())


@GUARD
@PROP
@given(ANY_TEXT, st.integers(min_value=1, max_value=260))
def test_sentences_lose_nothing_but_whitespace(text, max_len):
    """За всякакъв текст и граница: нито един знак не се губи, редът е същият, парчетата не са празни."""
    parts = sentences(text, max_len)
    assert _without_spaces("".join(parts)) == _without_spaces(text)
    assert all(p and p == p.strip() and "\n" not in p for p in parts)
    assert all(len(p) <= max_len + 1 for p in parts)
    assert bool(parts) == bool(text.strip())


@GUARD
@PROP
@given(st.one_of(st.text(alphabet=REALISTIC, max_size=700), st.text(alphabet=UNICODE, max_size=400)))
def test_sentences_default_limit_holds_for_any_text(text):
    parts = sentences(text)
    assert all(len(p) <= 221 for p in parts)
    assert _without_spaces("".join(parts)) == _without_spaces(text)


COMMA_WORDS = st.lists(st.text(alphabet=BG, min_size=1, max_size=12), min_size=1, max_size=100)


@GUARD
@PROP
@given(COMMA_WORDS, st.integers(min_value=60, max_value=260))
def test_sentences_long_enumeration_is_cut_only_at_commas(words, max_len):
    text = ", ".join(words)
    parts = sentences(text, max_len)
    assert all(len(p) <= max_len for p in parts)
    assert all(p.endswith(",") for p in parts[:-1])
    assert " ".join(parts) == text


@GUARD
@PROP
@given(COMMA_WORDS, st.integers(min_value=60, max_value=260))
def test_sentences_never_split_a_word_when_there_are_spaces(words, max_len):
    text = " ".join(words)
    parts = sentences(text, max_len)
    assert all(len(p) <= max_len for p in parts)
    assert " ".join(parts) == text


# ================================================================ всичко заедно

@GUARD
@PROP
@given(ANY_TEXT, ANY_TEXT)
def test_nothing_crashes_on_arbitrary_text(a, b):
    """Whisper и уеб страниците могат да подадат всякакъв текст – нито една функция не бива да гърми."""
    find_number(a)
    ordinal(a)
    translit(a)
    phonetic(a)
    sentences(a)
    assert 0 <= similar(a, b) <= 100
    words = norm(a).split()
    for i in range(len(words) + 1):
        n, used = number_at(words, i)
        assert (n is None) == (used == 0)
        assert 0 <= used <= len(words) - i
