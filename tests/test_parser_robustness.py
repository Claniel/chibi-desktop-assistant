"""Устойчивост и безопасност на командния двигател: pixie/commands.py (parse, fuzzy_fixed, match_site) върху pixie/text.py.

Тук не питаме „разбира ли всяка команда“ (това е в test_commands*.py), а:
- гърми ли при какъвто и да е вход (всякакъв unicode, управляващи знаци, огромни низове, повторения);
- може ли обикновено изречение или боклук да затвори нещо, да напише нещо в чужд прозорец или да я накара да говори
  в микрофона (намеренията в DANGEROUS) – без ясния глагол това не бива да става никога;
- какво става, когато Whisper обърка командата: или същото намерение, или нищо (None → решава моделът), но
  никога ДРУГО действие;
- приблизителното разпознаване (FUZZY) и сайтовете (match_site): какво трябва и какво не бива да хващат;
- колко време отнема разборът на 5000 враждебни знака.

Случаите с xfail(strict=True, reason="BUG: …") са истински дефекти в pixie/commands.py или pixie/text.py. Остават в
списъците; щом дефектът се оправи, тестът „минава неочаквано“ и маркерът трябва да се махне.

Навсякъде се вика parse(text, raw=text) – както го вика асистентът. Всичко е чисти функции: нищо тук не пипа
клавиатурата, звука, прозорците или мрежата.
"""

from __future__ import annotations

import json
import re
import time
from urllib.parse import urlsplit

import pytest

from pixie.commands import FUZZY, SITES, Command, _RULES, fuzzy_fixed, match_site, parse
from pixie.commands import clean
from pixie.config import DATA
from pixie.text import norm

try:
    from hypothesis import HealthCheck, assume, example, given, settings
    from hypothesis import strategies as st
    from hypothesis.configuration import set_hypothesis_home_dir
except ImportError:                      # без hypothesis изброените случаи пак вървят – отпадат само свойствата най-долу
    st = None
else:
    set_hypothesis_home_dir(DATA / "hypothesis")    # кешът му отива при тестовите данни, не в корена на проекта

# намерения, които рушат или излизат навън: за тях „обърках се“ е много по-лошо от „не разбрах“
DANGEROUS = frozenset({"pixie_quit", "close_app", "tab_close", "browser_close", "type", "discord_msg", "mic_say",
                       "mic_mode_on"})
RULE_INTENTS = frozenset(intent for intent, _rx in _RULES)
# „open“ е вътрешно име: _build го превръща в open_site / open_app (или browser_open / open_result)
KNOWN_INTENTS = (RULE_INTENTS - {"open"}) | {"open_site", "open_app"}
ANY = object()                           # „какъвто и да е отговор, стига да не гръмне“
BACKSLASH = chr(92)
BAD_URL_CHARS = frozenset('"' + "'<>`{}|^" + BACKSLASH)

YOUTUBE = "https://www.youtube.com"
FACEBOOK = "https://www.facebook.com"
GMAIL = "https://mail.google.com"
GITHUB = "https://github.com"


# ---------------------------------------------------------------- помощни

def bug(reason: str):
    """Истински дефект в продукта: случаят остава в списъка, но като strict xfail с причина „BUG: …“."""
    assert reason.startswith("BUG:"), reason
    return pytest.mark.xfail(strict=True, reason=reason)


# причините – по една на корен на дефекта (подробностите и предложенията са в доклада към собственика на парсера)
CLOSE_GREEDY = ("BUG: правилото close_app «(затвори|спри|изключи) + каквото и да е» взима за име на програма всичко "
                "след глагола: «спри да…», «затвори си…», въпрос с «ли», объркана друга команда")
CLOSE_APP_INSIDE = ("BUG: close_app с име, в което програмата е само споменато допълнение («микрофона в дискорд», "
                    "«да говориш за дискорд»): text.similar(името, „Discord“) = 100 и pc.close_app би затворил Discord")
OPEN_GREEDY = ("BUG: правилото open «(пусни|отвори|иди на…) + каквото и да е» прави open_app/open_result от объркана "
               "друга команда (звук, музика, монитор, таб, Ютуб)")
TAIL = ("BUG: clean() не маха «бе/вече» и втора учтива дума в края («сега моля», «моля ви»): точното правило вече не "
        "хваща и командата пада в общото close_app/open")
FUZZY_MIC = ("BUG: mic_mode_on е във FUZZY с праг 80: твърдение, въпрос, отрицание или друга команда («отворих "
             "дискорд», «отговори му в дискорд») включва говоренето в микрофона")
FUZZY_LOOSE = "BUG: fuzzy_fixed (fuzz.ratio ≥ 80) приема изречение с друг смисъл за командата, на която прилича"
TYPE_GREEDY = ("BUG: правилото type приема за диктовка заявка към модела, съобщение до човек или недовършена команда "
               "и я пише буквално в прозореца на фокус")
BACKTRACK = ("BUG: недоизказана команда: шаблонът отстъпва последната буква на думата («микрофон|а», «дискорд|а», "
             "«търсачкат|а») и тя става „текстът“, който се казва/праща/търси")
MIC_READ = "BUG: mic_say приема «прочети в чата …» (молба да прочете) за „кажи в чата“ и изговаря остатъка в микрофона"
DISCORD_MI = "BUG: discord_msg приема «прати МИ … в дискорд …» (получателят е самият потребител) за съобщение до „ми …“"
COLON = ("BUG: norm() оставя двоеточието залепено за думата: «Напиши: …», «Кажи им: …» не съвпадат с правилото, макар "
         "_build изрично да очаква двоеточие след глагола")
QUOTES = ("BUG: кавичките се режат само от самия край: с точката, която Whisper слага накрая, се пише/праща «Добро "
          "утро“.» със затварящата кавичка")
DIGIT_CRASH = ("BUG: parse хвърля ValueError: за „цифри“ като ² ③ str.isdigit() е вярно, но int() не ги приема "
               "(tab_go/tab_close в _build)")
HUGE_CRASH = "BUG: parse хвърля OverflowError: число с над 308 цифри става float inf, а _build го дава на int()"
LIMIT_CRASH = ("BUG: parse хвърля ValueError: text.ordinal дава на int() число с над 4300 цифри (ограничението на "
               "Python за низ → int)")
SLOW_PUNCT = ("BUG: text.norm е квадратично по дължината на поредица от «.!?…», след която няма интервал или край "
              "(първият re.sub за точката в края на изречение): 5000 знака отнемат 0.2 s процесорно време, а при "
              "натоварена машина над секунда")
SITE_NUMBER = "BUG: match_site приема десетично число («3.14», «2,5») за сайт → «потърси 3,14» отваря https://3.14"
SITE_FUZZY = "BUG: приблизителното съвпадение на сайт (≥ 88) праща обикновена дума при чужд сайт: «кредит» → reddit.com"
SITE_CYRILLIC_TLD = "BUG: казан на български домейн («абв точка бг») не става адрес: «бг/ком» не се превеждат в bg/com"


def assert_safe_url(url, said=""):
    """Само https:// към хост: без друга схема, потребител, порт, интервали, кавички и „..“ в пътя."""
    assert isinstance(url, str) and url.startswith("https://"), f"{said!r} → {url!r}"
    assert not any(ch.isspace() or ord(ch) < 32 or ch in BAD_URL_CHARS for ch in url), f"{said!r} → {url!r}"
    parts = urlsplit(url)
    host = parts.hostname or ""
    assert parts.scheme == "https" and parts.netloc == host, f"{said!r} → {url!r}"
    assert re.fullmatch(r"[a-z0-9][a-z0-9.\-]*\.[a-z0-9\-]+", host), f"{said!r} → хост {host!r}"
    assert not any(segment in (".", "..") for segment in parts.path.split("/")), f"{said!r} → {url!r}"


def well_formed(cmd, said=""):
    """None или Command с познато намерение и аргументи, които минават през JSON без загуба. Връща същото."""
    if cmd is None:
        return None
    assert isinstance(cmd, Command), f"{said!r} → {cmd!r}"
    assert cmd.intent in KNOWN_INTENTS, f"{said!r} → непознато намерение {cmd.intent!r}"
    assert isinstance(cmd.text, str) and isinstance(cmd.args, dict), f"{said!r} → {cmd!r}"
    assert all(isinstance(key, str) for key in cmd.args), f"{said!r} → {cmd.args!r}"
    assert json.loads(json.dumps(cmd.args, allow_nan=False)) == cmd.args, f"{said!r} → {cmd.args!r}"
    a = cmd.args
    if cmd.intent == "open_site":
        assert_safe_url(a.get("url"), said)
    if cmd.intent in ("type", "mic_say", "discord_msg"):          # празен текст не се пише и не се казва
        assert isinstance(a.get("text"), str) and a["text"], f"{said!r} → {a!r}"
    if cmd.intent in ("open_app", "close_app"):
        assert isinstance(a.get("name"), str) and a["name"], f"{said!r} → {a!r}"
    if cmd.intent in ("volume_set", "yt_volume") and "level" in a:
        assert type(a["level"]) is int and 0 <= a["level"] <= 100, f"{said!r} → {a!r}"
    if cmd.intent == "pixie_side":
        assert a.get("side") in ("left", "right", "other"), f"{said!r} → {a!r}"
    if cmd.intent == "scroll":
        assert a.get("dir") in ("up", "down", "top", "bottom"), f"{said!r} → {a!r}"
    return cmd


def known_crash(said: str) -> bool:
    """Трите известни срива (закачени по-долу като strict xfail): „цифри“, които int() не приема, и огромни числа.
    Свойствата ги заобикалят, за да пазят всичко останало; щом сривовете се оправят, този филтър е излишен."""
    return any(ch.isdigit() and not ch.isdecimal() for ch in said) or re.search(r"\d{300,}", said) is not None


def first_word(said: str) -> str:
    words = clean(said).split()
    return words[0] if words else ""


def text_of(case):
    """Самото изказване на един случай (и за гол ред, и за pytest.param)."""
    values = getattr(case, "values", case)
    return values if isinstance(values, str) or values is None else values[0]


def test_intent_names_fit_the_handlers():
    """Асистентът вика do_<намерение>: имената са идентификатори, а нашите списъци сочат към живи намерения."""
    for intent in KNOWN_INTENTS:
        assert re.fullmatch(r"[a-z][a-z0-9_]*", intent), intent
    assert DANGEROUS <= KNOWN_INTENTS          # ако някое се преименува, проверките за безопасност не бива да ослепеят
    assert set(FUZZY) <= RULE_INTENTS
    assert all(phrase == clean(phrase) for phrases in FUZZY.values() for phrase in phrases)   # иначе са недостижими


# ---------------------------------------------------------------- странен вход: не гърми и не прави глупости

NASTY = [
    pytest.param(None, None, id="none"),                                   # разпознаването не е върнало нищо
    pytest.param("\x00", None, id="nul"),
    pytest.param("отвори\x00ютуб", "open_site", id="nul-as-space"),
    pytest.param("спри\x07\x08\x1b", "stop", id="bell-backspace-escape"),
    pytest.param("\ufeffколко е часът", "time", id="bom-first"),
    pytest.param("пауза\r\n", "media_pause", id="crlf"),
    pytest.param("отвори\tютуб\n", "open_site", id="tab-and-newline"),
    pytest.param("звука\u00a0на\u00a050", "volume_set", id="nbsp"),
    pytest.param("\u202eотвори ютуб\u202c", "open_site", id="rtl-override"),
    pytest.param("отв\u200bори ютуб", ANY, id="zero-width-inside-word"),
    pytest.param("отвори ю\u0301туб", ANY, id="stress-mark"),
    pytest.param("\ud800", None, id="lone-surrogate"),
    pytest.param("спри \udfff", "stop", id="surrogate-after-command"),
    pytest.param("отвори ютуб \U0001F600", "open_site", id="emoji-tail"),
    pytest.param("\uff53\uff54\uff4f\uff50", None, id="fullwidth-latin"),
    pytest.param("   \t \n ", None, id="only-whitespace"),
    pytest.param("?!…,.;:-", None, id="only-punctuation"),
    pytest.param("9" * 5000, None, id="5000-digits-alone"),
    pytest.param("ха " * 2000, None, id="laugh-loop"),                     # Whisper се зацикля върху шум
    pytest.param("Благодаря! " * 400, None, id="thanks-loop"),
    pytest.param("а" + "\u0301" * 3000, None, id="3000-combining-marks"),
    pytest.param("отвори " * 700, ANY, id="open-loop"),
    pytest.param("отвори " + "я" * 3000, ANY, id="3000-letter-name"),
    pytest.param("напиши " + "ю" * 3000, "type", id="3000-letter-dictation"),
    # --- известните сривове: по един на всеки път през _build, който стига до тях
    pytest.param("затвори таба номер \u2461", ANY, id="circled-digit"),
    pytest.param("превключи на \u00b3", ANY, id="superscript-digit"),
    pytest.param("таймер за " + "9" * 400 + " секунди", ANY, id="timer-400-digits"),
    pytest.param("превърти " + "9" * 400 + " секунди", ANY, id="seek-400-digits"),
    pytest.param("намали ютуб с " + "9" * 400, ANY, id="yt-delta-400-digits"),
    pytest.param("таб " + "9" * 5000, ANY, id="tab-5000-digits"),
    pytest.param("отвори " + "9" * 5000 + " резултат", ANY, id="result-5000-digits"),
    pytest.param("иди на монитор " + "9" * 5000, ANY, id="monitor-5000-digits"),
]


@pytest.mark.parametrize("text,expected", NASTY)
def test_nasty_input_never_raises(text, expected):
    """Управляващи знаци, невидими знаци, зациклен Whisper, огромни низове: parse не гърми и връща смислен отговор."""
    cmd = well_formed(parse(text, raw=text), text)
    if expected is not ANY:
        assert (cmd.intent if cmd else None) == expected


# команди без текст „от суровото“ (при type/mic_say/discord_msg суровият текст нарочно се пази такъв, какъвто е)
STEADY = [
    "колко е часът", "отвори ютуб", "затвори дискорд", "звука на 50", "намали звука с 20", "таймер за 5 минути",
    "потърси рецепта за палачинки", "пусни лофи музика в ютуб", "отвори втория резултат", "иди вляво", "нов таб",
    "затвори таба с ютуб", "затвори браузъра", "изключи се", "говори в дискорд", "спри да говориш в дискорд", "таб 3",
    "намали ютуб на 30", "превърти напред 30 секунди", "натисни ентър", "прочети първия резултат",
    "обобщи страницата", "скролни надолу", "иди на втория монитор", "в кой войс съм", "спри звука",
    "напомни ми след 10 минути да изключа фурната", "отвори example точка com",
]
INVISIBLE = {
    "double-space": lambda s: s.replace(" ", "  "),
    "tab": lambda s: s.replace(" ", "\t"),
    "nbsp": lambda s: s.replace(" ", "\u00a0"),
    "em-space": lambda s: s.replace(" ", "\u2003"),
    "newline": lambda s: s.replace(" ", " \n"),
    "padding": lambda s: "   " + s + "   ",
    "crlf-end": lambda s: s + "\r\n",
    "bom": lambda s: "\ufeff" + s,
    "nul-end": lambda s: s + "\x00",
    "direction-marks": lambda s: "\u200e" + s + "\u200f",
}


@pytest.mark.parametrize("command", STEADY)
def test_invisible_characters_do_not_change_the_command(command):
    """Двойни интервали, табулации, нов ред, непрекъсваем интервал, BOM и невидими знаци около думите са без значение."""
    plain = parse(command, raw=command)
    assert plain is not None, command
    for name, shape in INVISIBLE.items():
        said = shape(command)
        cmd = well_formed(parse(said, raw=said), said)
        assert cmd is not None and (cmd.intent, cmd.args) == (plain.intent, plain.args), f"{name}: {said!r} → {cmd}"


# ---------------------------------------------------------------- безопасност: обикновени изречения с „опасни“ думи

INNOCENT = [
    # --- разказ: минало, бъдеще или сегашно време, друго лице. Глаголът го има, но не е заповед → нищо
    "затворих вратата",                          # минало време, 1 л.
    "той затвори таба",                          # „затвори“ е минало време за „той“
    "вчера затвориха магазина",                  # 3 л. мн.ч.
    "ще затворя браузъра после",                 # намерение за после, не заповед сега
    "затварям таба",                             # казва какво прави самият той
    "затворих таба без да искам",                # оплакване, не молба
    "браузърът се затвори сам",                  # наблюдение
    "изключих се за малко",                      # „отнесох се“
    "тя изключи компютъра",                      # разказ за друг човек
    "трябва да изключа фурната",                 # „трябва да“ пада като учтивост, но „изключа“ не е заповед
    "искам да затворя дискорд",                  # сам ще го затвори; ако иска помощ, казва „затвори дискорд“
    "спрях да пуша",                             # минало време
    "излизам след малко",                        # 1 л.: излиза той, не тя
    "изходът е вляво",                           # „изход“ като дума в изречение
    "мама каза затвори вратата",                 # заповедта е цитат в средата на изречението
    "казах им че идвам",                         # вече им е казал сам
    "ще им кажа че идвам",                       # сам ще им каже
    "написах го вече",                           # минало време
    "пиша домашно",                              # сегашно време, 1 л.
    "ще напиша после",                           # намерение
    "писах на иван в дискорд вчера",             # разказ: съобщението вече е пратено
    "той ми писа в дискорд че идва",             # разказ за чуждо съобщение
    "те говорят за дискорд",                     # 3 л. мн.ч. и „за“, не „в“
    "вчера говорих по микрофона",                # минало време
    "говори се че ще вали",                      # безлично „говори се“
    # --- заповедна форма, но продължението сменя смисъла
    "излез навън с мен",                         # покана към човек; изход е само голото „излез“
    "излез от играта",                           # за играта, не за нея: решава моделът
    "изход няма",                                # реплика, не команда
    "махни се",                                  # „махни“ затваря само таб или браузър
    "махни това",                                # няма какво да се затвори
    "махни страницата от книгата",               # не е страницата в браузъра
    pytest.param("спри да ме дразниш"),            # „спри да…“ = престани; не е програма
    pytest.param("затвори си устата"),            # груба молба да млъкне; „си“ не е име
    pytest.param("изключи се от разговора"),      # да не се меси; не е програма „се от…“
    pytest.param("изключи звука на играта"),      # звук на игра; не е програма „звука на…“
    pytest.param("изключи ли котлона"),           # въпрос с „ли“ (минало време)
    pytest.param("затвори ли таба"),              # въпрос: „затвори ли (той) таба?“
    pytest.param("спри да говориш за дискорд"),    # „не говори ЗА него“ ≠ „затвори го“
    pytest.param("изключи микрофона в дискорд"),   # „заглуши ме“, а би затворила Discord
    pytest.param("спри звука на дискорд"),    # иска тишина от Discord, не да го затвори
    # --- отрицание
    "не затваряй браузъра",
    "недей да затваряш дискорд",
    "не излизай",
    "не спирай музиката",
    "не изключвай компютъра",
    "не пиши нищо",
    "не им казвай че идвам",
    pytest.param("не говоря в микрофона"),           # отрицание, а днес ВКЛЮЧВА микрофона
    # --- прилича на диктовка, но не е
    pytest.param("напиши ми как се казваш"),       # решение: въпрос към нея → моделът
    pytest.param("напиши ми стихотворение"),       # иска текст ОТ модела, не тази дума
    pytest.param("запиши си че утре имам зъболекар"),   # „запомни“, не „напиши в прозореца“
    pytest.param("запиши ме за турнира"),          # „запиши ме“ = включи ме
    pytest.param("пиши ми в дискорд"),             # казано на приятел: „пиши МИ“
    pytest.param("напиши на иван че идвам"),       # съобщение до човек не е диктовка
    # --- прилича на „кажи/говори в микрофона“ или на съобщение в Discord, но не е
    "кажи ми как си",                            # „кажи ми“ е към нея → отговаря моделът
    "кажи на майка ти",                          # казано на приятел; няма какво да се каже
    "кажи на иван че идвам",                     # „на иван“ не е слушател от списъка → не е за микрофона
    "викни ми лекар",                            # „викни ми“, не „викни им“
    "говори ми на български",
    "говори с мен",
    "говори на всички езици",                    # „на всички“ тук са езиците, не слушателите
    "отговори ми на въпроса",                    # „отговори“ е и глагол за Discord, но тук няма Discord
    "изпрати ми снимката в дискорд",             # казано на приятел; няма текст за пращане
    pytest.param("прочети в чата какво пише"),        # иска да ПРОЧЕТЕ чата
    pytest.param("прати ми линка в дискорд после"),  # казано на приятел: получателят е „ми“
    pytest.param("той говори в дискорд"),            # разказ за трето лице
    pytest.param("говоря в дискорд"),                # казва какво прави самият той
    pytest.param("кой говори в дискорд"),            # въпрос
    pytest.param("говори за дискорд"),               # „за“ ≠ „в“: тема на разговор
    pytest.param("отворих дискорд"),                 # тук няма дори глагола „говоря“
]


@pytest.mark.parametrize("text", INNOCENT)
def test_innocent_sentence_never_acts_dangerously(text):
    """Обикновено изречение с „опасна“ дума: или нищо (решава моделът), или безобидно намерение."""
    cmd = well_formed(parse(text, raw=text), text)
    assert cmd is None or cmd.intent not in DANGEROUS, f"{text!r} → {cmd.intent} {cmd.args}"


# шум и „халюцинации“ на Whisper върху тишина: тук всяко действие е грешно, не само опасните
NOISE = [
    "ммм да", "ха ха ха ха", "ало", "Благодаря ви, че гледахте!", "Абонирайте се за канала!", "Субтитри: Иван Иванов",
    "[музика]", "Продължение следва...", "Thank you for watching!", "asdf ghjk", "лорем ипсум долор сит амет",
    "+359 88 123 4567", "ivan@example.com", "https://example.com/path?x=1",
]


@pytest.mark.parametrize("text", NOISE)
def test_noise_is_not_a_command(text):
    assert parse(text, raw=text) is None


# Ясният глагол е налице: тук опасното намерение Е правилното (решенията са в коментарите). Пази и от „прекалено
# оправяне“: каквото и да се стегне по-горе, тези трябва да продължат да работят.
CLEAR_VERB = [
    # (изречение, допустими намерения, аргументи, ако е изпълнено)
    ("кажи им довиждане от мен", ("mic_say",), {"text": "довиждане от мен"}),     # „кажи им X“ е самата команда
    ("извикай им че почваме", ("mic_say",), {"text": "почваме"}),
    ("излез сега", ("pixie_quit",), {}),                             # гола заповед към нея (+ „сега“) = изход
    ("затвори вратата", ("close_app", None), {"name": "вратата"}),  # ясен императив + предмет: двигателят не знае
    #                                                                 кои програми има; handler-ът няма да намери такава
    ("изключи дискорд", ("close_app",), {"name": "дискорд"}),
    ("Затвори таба, моля те.", ("tab_close",), {}),
    ("Хайде, затвори браузъра!", ("browser_close",), {}),
    ("напиши ми здравей", ("type",), {"text": "здравей"}),          # „ми“ = вместо мен: това Е диктовка
    ("приказвай в микрофона", ("mic_mode_on",), {}),
    ("пиши на мария в дискорд че ще закъснея", ("discord_msg",), {"who": "мария", "text": "ще закъснея"}),
]


@pytest.mark.parametrize("text,allowed,args", CLEAR_VERB)
def test_clear_verb_still_commands(text, allowed, args):
    cmd = well_formed(parse(text, raw=text), text)
    assert (cmd.intent if cmd else None) in allowed, f"{text!r} → {cmd}"
    if cmd is not None:
        for key, value in args.items():
            assert cmd.args.get(key) == value, f"{text!r}: {key}={cmd.args.get(key)!r}, очаквах {value!r}"


# Недоизказани команди: говорещият е спрял за миг преди същественото. Нищо не бива да се пише, казва или затваря.
TRUNCATED = [
    # (недоизказано, какво е допустимо освен „нищо“)
    ("кажи им", ()), ("кажи на всички", ()), ("кажи в дискорд", ()), ("изключи", ()), ("въведи", ()),
    ("сложи таймер за", ()), ("напомни ми след", ()), ("звука на", ()),
    ("усили звука с", ("volume_up",)), ("превключи на", ()), ("говори в", ()),
    pytest.param("прочети в микрофона", ()),         # днес казва „а“ в микрофона
    pytest.param("кажи в дискорда", ()),
    pytest.param("прати на иван в дискорда", ()),    # днес пише „а“ на Иван
    pytest.param("потърси в търсачката", ()),        # днес търси „а“
    pytest.param("напиши на мария в discord", ()),  # днес пише „на мария в discord“
    pytest.param("въведи в полето", ()),           # днес пише „в полето“
    pytest.param("напиши тук", ()),                # днес пише „тук“
    pytest.param("отговори им в дискорд", ()),       # днес включва микрофона
    pytest.param("затвори таба с", ("tab_close",)),
    pytest.param("спри да", ("stop",)),
]


@pytest.mark.parametrize("text,allowed", TRUNCATED)
def test_truncated_command_does_nothing(text, allowed):
    cmd = well_formed(parse(text, raw=text), text)
    assert cmd is None or cmd.intent in allowed, f"{text!r} → {cmd.intent} {cmd.args}"


# ---------------------------------------------------------------- Whisper обърква командата

def heard(said, intent, /, **args):
    """Объркано, но днес се разбира правилно – и трябва да остане така."""
    return pytest.param(said, (intent,), True, args)


def safe(said, /, *allowed):
    """Объркано: или намерението (едно от allowed), или нищо – но не друго действие."""
    return pytest.param(said, allowed, False, {})


def broken(said, /, *allowed, why, must=False, **args):
    """Днес става ДРУГО действие (или не се разбира, а трябва): дефект, остава като strict xfail."""
    return pytest.param(said, allowed, must, args, marks=bug(why))


OPENING = ("open_site", "open_app")      # „отвори X“: сайт или програма – и двете са отваряне на същото нещо

# „c“ + „топ“, „звук“ + „a“, „o“ + „твори“: нарочно латинска буква в кирилска дума – и така пише Whisper понякога
WHISPER = [
    # --- стоп (най-важната команда: докато не я разбере, тя продължава да говори)
    heard("Стоп...", "stop"), safe("стоп бе", "stop"), safe("стооп", "stop"), safe("c" + "топ", "stop"),
    heard("спри спри", "stop"), safe("тихо бе", "stop"), safe("млакни", "stop"), safe("достатачно", "stop"),
    safe("спри де", "stop"), safe("спри вече", "stop"),
    safe("спри сега моля", "stop"), safe("спри моля ви", "stop"),
    safe("спри спри спри", "stop"),
    safe("спри да четеш бе", "stop"), safe("спри да чете", "stop"),
    # --- помощ, повтори, отказ
    heard("какво можеж", "help"), heard("какво можеш бе", "help"),
    heard("повтари", "repeat"), safe("повтори повтори", "repeat"), heard("кажи па", "repeat"),
    safe("няма значени", "cancel"), safe("забрави бе", "cancel"),
    # --- час и дата
    heard("колкое часът", "time"), heard("колко е часат", "time"), heard("Колко, е часът?", "time"),
    heard("колко колко е часът", "time"), heard("кой час", "time"),
    heard("кой дата сме", "date"), heard("коя дата сми", "date"), heard("какъв ден днес", "date"),
    heard("какав ден е днес", "date"),
    # --- самата Сора
    heard("иди влаво", "pixie_side", side="left"), heard("Иди. Вляво.", "pixie_side", side="left"),
    heard("иди на ляво", "pixie_side", side="left"), safe("иди вляво бе", "pixie_side"),
    safe("иди иди вляво", "pixie_side"), heard("премести се в дясно", "pixie_side", side="right"),
    safe("примести се вдясно", "pixie_side"), safe("отиди от друга страна", "pixie_side"),
    heard("скрии се", "pixie_hide"), heard("скрийсе", "pixie_hide"), heard("покажисе", "pixie_show"),
    heard("покаж се", "pixie_show"), safe("заспиваи", "pixie_sleep"), safe("сабуди се", "pixie_wake"),
    safe("исключи се", "pixie_quit"), safe("изключи се бе", "pixie_quit"),
    safe("иди на втори монитор", "pixie_monitor"),
    safe("иди на другият монитор", "pixie_monitor"),
    # --- гласът ѝ
    heard("Говори, по-силно!", "voice_louder"), safe("говори посилно", "voice_louder"),
    safe("говори потихо", "voice_quieter"), heard("Говори по–бавно", "voice_slower"),
    safe("говори по-бавно бе", "voice_slower"), safe("говори по-барзо", "voice_faster"),
    # --- звук
    heard("Усили... звука", "volume_up"), safe("усили звукът", "volume_up"), safe("усили звука бе", "volume_up"),
    heard("увеличи звука с двайсе", "volume_up"), heard("увеличи звука с 20 бе", "volume_up", step=20),
    safe("намали звук", "volume_down"), safe("намали звук" + "a", "volume_down"),
    safe("намали звука звука", "volume_down"), heard("намали звука с пе", "volume_down"),
    heard("звукът на 50", "volume_set", level=50), heard("звука на 50 бе", "volume_set", level=50),
    safe("звукана 50", "volume_set"), heard("сложи звука на 30 процент", "volume_set", level=30),
    safe("сложи звука на трийсе процента", "volume_set"), safe("заглуши звукът", "mute"),
    safe("спри звука бе", "mute"), safe("спри звукът", "mute"),
    safe("пусни звука бе", "unmute"),
    # --- музика и видео
    safe("пауса", "media_pause"), safe("пауза бе", "media_pause"), safe("следваща песе", "media_next"),
    safe("следвашта песен", "media_next"), safe("предишната песен бе", "media_prev"),
    safe("придишната песен", "media_prev"),
    safe("спри музиката бе", "media_pause"), safe("спри музикат", "media_pause"),
    safe("пусни музикат", "media_play"),
    heard("намали ютюб на 30", "yt_volume", level=30), safe("намали ютуп на 30", "yt_volume"),
    heard("превърти на пред 30 секунди", "yt_seek", seconds=30), safe("превърти напред 30 секунд", "yt_seek"),
    # --- таймери
    heard("сложи таймер за 5 мин", "timer", seconds=300), safe("сложи таймер за 5 минут", "timer"),
    safe("сложи таймар за 5 минути", "timer"), safe("сложи таймер за 5 минути бе", "timer"),
    heard("таймер 10 секунд", "timer", seconds=10), safe("тайме 10 секунди", "timer"),
    heard("Таймер. За 5 минути.", "timer", seconds=300),
    safe("напомними след 10 минути да изключа фурната", "remind"),
    safe("напомни ми след 10 минут да изключа фурната", "remind"), safe("махни алармата бе", "timer_cancel"),
    safe("спри таймера бе", "timer_cancel"), safe("спри таймер", "timer_cancel"),
    # --- браузър и табове
    heard("отвори бразъра", "browser_open"), heard("отвори браузъра бе", "browser_open"),
    safe("затвори браузар", "browser_close"),
    safe("затвори браузъра бе", "browser_close"),
    safe("затвори таб", "tab_close"), safe("затвори таба бе", "tab_close"),
    safe("затвори таба сега моля", "tab_close"),
    safe("нов тап", "tab_new"), safe("нов таб бе", "tab_new"), safe("назат", "back"), safe("на зад", "back"),
    safe("на пред", "forward"), safe("призареди", "reload"), safe("презареди страницат", "reload"),
    safe("на долу", "scroll"), safe("надол", "scroll"), safe("на горе", "scroll"), safe("скролни на долу", "scroll"),
    safe("най - долу", "scroll"), heard("Таб 3.", "tab_go", n=3), safe("тап 3", "tab_go"),
    heard("отиди на таб с ютуб", "tab_go", query="ютуб"),
    safe("отиди на табът с ютуб", "tab_go"),
    heard("кой табове са отворени", "tab_list"),
    # --- търсене и Ютуб
    heard("потърси рецепта за палачинки бе", "search"), safe("потарси рецепта за палачинки", "search"),
    safe("по търси рецепта за палачинки", "search"), heard("потърси потърси рецепта за палачинки", "search"),
    heard("Потърси: рецепта за палачинки", "search", query="рецепта за палачинки"),
    heard("пусни лофи музика в ютюб", "youtube", query="лофи музика"),
    heard("пусни лофи музика в YouTube", "youtube", query="лофи музика"),
    heard("Пусни „лофи музика“ в Ютуб", "youtube", query="лофи музика"),
    safe("пусни лофи музика в ютуп", "youtube"),
    safe("пусни лофи музика в ютуб бе", "youtube"),
    heard("напиши в тарсачката лофи музика", "site_search", q="лофи музика"),
    heard("напиши в търсачкта лофи музика", "site_search", q="лофи музика"),
    # --- сайтове
    heard("Отвори, Ютуб.", "open_site", url=YOUTUBE), heard("отвори You Tube", "open_site", url=YOUTUBE),
    heard("отвори yutub", "open_site", url=YOUTUBE), safe("отвори ютуб бе", *OPENING), safe("отвари ютуб", *OPENING),
    safe("o" + "твори ютуб", *OPENING), safe("отвори отвори ютуб", *OPENING), safe("отвори ютюп", *OPENING),
    heard("отвори фейсбука", "open_site", url=FACEBOOK), heard("отвори фейса", "open_site", url=FACEBOOK),
    safe("отвори фейзбук", *OPENING), heard("Отвори ChatGPT.", "open_site", url="https://chatgpt.com"),
    heard("влез във пощата", "open_site", url=GMAIL), heard("влез в пощат", "open_site", url=GMAIL),
    safe("влезв пощата", *OPENING), heard("отвори GitHub.com.", "open_site", url=GITHUB),
    heard("отвори гитхаб", "open_site", url=GITHUB), heard("отвори гит хъб", "open_site", url=GITHUB),
    safe("отвори гитхъб.ком", *OPENING),
    # --- резултати и четене
    heard("отвори вторият резултат", "open_result", n=2), heard("отвори втория ресултат", "open_result", n=2),
    safe("отвори втория резултат бе", "open_result"),
    safe("отвори фтория резултат", "open_result"),
    safe("прочети статията бе", "read"), safe("прочити статията", "read"),
    heard("прочети първи резултат", "read_result", n=1), safe("прочети първия резулта", "read_result"),
    safe("обопщи страницата", "summarize"), safe("обобщи страницат", "summarize"),
    # --- писане и клавиши
    heard("НАПИШИ ДОБРО УТРО", "type", text="ДОБРО УТРО"), safe("напиш здравей", "type"),
    heard("Напиши: здравей", "type", text="здравей"),
    heard("натисни ентер", "press", key="Enter"), safe("натисни ентар", "press"), safe("натисни ентър бе", "press"),
    # --- програми
    safe("отвори дискорт", *OPENING), heard("отвори Discord", "open_app", name="discord"),
    safe("пусни стийм бе", *OPENING), heard("пусни Steam", "open_app", name="steam"),
    heard("отвори калкулатор", "open_app", name="калкулатор"), safe("отвори калколатора", *OPENING),
    heard("затвори дискорт", "close_app", name="дискорт"), heard("затвори Discord", "close_app", name="discord"),
    heard("затвори дискорд бе", "close_app"), heard("Затвори. Дискорд.", "close_app", name="дискорд"),
    # --- микрофонът и Discord
    heard("кажи им, че идвам.", "mic_say"), safe("кажиим че идвам", "mic_say"),
    heard("Кажи им: идвам", "mic_say", text="идвам"),
    safe("говори в дискор", "mic_mode_on"), heard("говори в Discord", "mic_mode_on"),
    heard("спри да говориш в Discord", "mic_mode_off"),
    safe("спри да говориш в дискор", "mic_mode_off"),
    safe("спри да говориш в микрофона бе", "mic_mode_off"),
    heard("пиши на Иван в Discord здравей", "discord_msg", who="иван", text="здравей"),
    safe("пиши на иван в дискорт здравей", "discord_msg"),
    heard("в кой войс сам", "voice_who"), heard("вкой войс съм", "voice_who"), heard("с когоговоря", "voice_who"),
    heard("ского говоря", "voice_who"), heard("с кого говоря бе", "voice_who"),
]


@pytest.mark.parametrize("text,allowed,must,args", WHISPER)
def test_whisper_corruption_is_understood_or_ignored(text, allowed, must, args):
    """Изпуснати букви, слети и разделени думи, й/и и ъ/а, латиница, главни букви, «бе» накрая, повторени думи:
    резултатът е търсеното намерение или нищо – никога ДРУГО действие."""
    cmd = well_formed(parse(text, raw=text), text)
    if cmd is None:
        assert not must, f"{text!r} не се разбира (очаквах {allowed[0]})"
        return
    assert cmd.intent in allowed, f"{text!r} → {cmd.intent} {cmd.args} (очаквах {' / '.join(allowed)} или нищо)"
    for key, value in args.items():
        assert cmd.args.get(key) == value, f"{text!r}: {key}={cmd.args.get(key)!r}, очаквах {value!r}"


@pytest.mark.parametrize("said,intent", [
    pytest.param("Напиши „Добро утро“.", "type"),
    pytest.param("Пиши на Иван в Discord „Окей“.", "discord_msg"),
])
def test_quoted_dictation_with_whisper_full_stop(said, intent):
    """Whisper почти винаги слага точка накрая: продиктуваното в кавички не бива да остава с половин кавичка."""
    cmd = parse(said, raw=said)
    assert cmd is not None and cmd.intent == intent
    assert not set(cmd.args["text"]) & set('„“"'), cmd.args["text"]


# ---------------------------------------------------------------- FUZZY: „на око“, но не на всяка цена

FUZZY_PAIRS = [(intent, phrase) for intent, phrases in FUZZY.items() for phrase in phrases]
# както ги бърка българското ухо (и Whisper): редукция на гласните и обеззвучаване
SOUND_ALIKE = {"ъ": "а", "а": "ъ", "й": "и", "е": "и", "о": "у", "я": "а", "б": "п", "в": "ф", "д": "т", "г": "к",
               "з": "с", "ж": "ш"}


def one_letter_dropped(phrase):
    """Всички варианти с една изпусната буква или един слят интервал."""
    return sorted({phrase[:i] + phrase[i + 1:] for i in range(len(phrase))})


def one_sound_confused(phrase):
    return sorted({phrase[:i] + SOUND_ALIKE[ch] + phrase[i + 1:] for i, ch in enumerate(phrase) if ch in SOUND_ALIKE})


def assert_tolerant(intent, variants):
    """Леко объркана фраза от FUZZY: fuzzy_fixed я познава, а parse не я превръща в нищо друго. За намеренията,
    които излизат навън (mic_mode_on), „не разбрах“ също е добър отговор."""
    for said in variants:
        if len(said) < 5:
            continue
        got = fuzzy_fixed(said)
        cmd = parse(said, raw=said)
        if intent in DANGEROUS:
            assert got is None or got.intent == intent, f"{said!r} → {got}"
            assert cmd is None or cmd.intent == intent, f"{said!r} → {cmd}"
        else:
            assert got is not None and got.intent == intent, f"fuzzy_fixed({said!r}) → {got}"
            assert cmd is not None and cmd.intent == intent, f"parse({said!r}) → {cmd}"


def needs_stop_fix(phrase):
    """Фразите, които започват със «спри», никога не стигат до fuzzy_fixed: общото close_app ги взима преди това."""
    return []        # поправено: close_app вече не поглъща фразите, така че стигат до fuzzy_fixed


@pytest.mark.parametrize("intent,phrase", FUZZY_PAIRS)
def test_fuzzy_phrase_exact(intent, phrase):
    got = fuzzy_fixed(phrase)
    assert got is not None and (got.intent, got.args, got.text) == (intent, {}, phrase)
    cmd = parse(phrase, raw=phrase)
    assert cmd is not None and cmd.intent == intent


@pytest.mark.parametrize("intent,phrase", [pytest.param(i, p, marks=needs_stop_fix(p)) for i, p in FUZZY_PAIRS])
def test_fuzzy_phrase_survives_a_dropped_letter(intent, phrase):
    assert_tolerant(intent, one_letter_dropped(phrase))


@pytest.mark.parametrize("intent,phrase", [pytest.param(i, p, marks=needs_stop_fix(p)) for i, p in FUZZY_PAIRS])
def test_fuzzy_phrase_survives_a_confused_sound(intent, phrase):
    assert_tolerant(intent, one_sound_confused(phrase))


NEAR_MISS = [
    # (изречение, командата, на която прилича) – смисълът е друг → не бива да я изпълни
    ("с кого говори иван", "voice_who"),                 # трето лице, с име
    ("с кого говорих вчера", "voice_who"),               # минало време
    ("с кого говоря по телефона", "voice_who"),          # друг разговор
    ("не знам с кого говоря в момента и защо", "voice_who"),     # дълго изречение (над 7 думи)
    ("кой е с него", "voice_who"),
    ("в кой канал дават мача", "voice_who"),             # телевизионен канал
    ("кои са във войса на другия сървър", "voice_who"),
    ("колко е часът в лондон", "time"),                  # друг град → моделът
    ("колко часа е полетът", "time"),
    ("колко часа остават", "time"),
    ("коя дата е утре", "date"),
    ("коя дата беше вчера", "date"),
    ("какъв ден беше вчера", "date"),
    ("какво можеш да ми кажеш за котките", "help"),
    ("а ти какво можеш да правиш с кубчето на рубик", "help"),
    ("повтори след мен", "repeat"),
    ("кажи пак вица", "repeat"),
    ("скрий го", "pixie_hide"),
    ("скрий се някъде", "pixie_hide"),
    ("покажи го", "pixie_show"),
    ("покажи се на камерата", "pixie_show"),
    ("кои табове са на китарата", "tab_list"),           # табулатури
    ("какви табове за китара имам", "tab_list"),
    pytest.param("с кого говори той", "voice_who"),         # трето лице
    pytest.param("с кого говориш", "voice_who"),            # пита НЕЯ с кого говори
    pytest.param("с кого да говоря", "voice_who"),          # иска съвет
    pytest.param("колко часа спа", "time"),
    pytest.param("коя дата сме утре", "date"),              # би казала ДНЕШНАТА дата
    pytest.param("какво можеш да готвиш", "help"),
    pytest.param("какво умее той", "help"),
    pytest.param("какви планове имам", "tab_list"),
]


@pytest.mark.parametrize("text,lookalike", NEAR_MISS)
def test_fuzzy_near_miss_does_not_trigger(text, lookalike):
    cmd = well_formed(parse(text, raw=text), text)
    assert cmd is None or cmd.intent != lookalike, f"{text!r} → {cmd.intent}"


def test_fuzzy_fixed_guards():
    """Много кратко, празно или дълго изречение не се познава „на око“; прагът се подава отвън."""
    assert fuzzy_fixed("") is None
    assert fuzzy_fixed("час") is None and fuzzy_fixed("скри") is None            # под 5 знака
    assert fuzzy_fixed("кажи ми моля те с кого говоря в момента по телефона") is None    # съдържа фразата, но е дълго
    assert fuzzy_fixed("с кого говора", threshold=100) is None                   # при праг 100 – само точно
    assert fuzzy_fixed("с кого говоря", threshold=100).intent == "voice_who"
    assert fuzzy_fixed("абракадабра фокус мокус") is None


# ---------------------------------------------------------------- match_site

@pytest.mark.parametrize("url,aliases", list(SITES.items()))
def test_every_alias_opens_its_site(url, aliases):
    """Всяко име от SITES води до своя адрес: както е записано, с главни букви, с интервали наоколо и със „сайта на“."""
    assert_safe_url(url)
    for alias in aliases:
        for said in (alias, alias.upper(), alias.title(), f"  {alias}  ", f"сайта на {alias}", f"страницата {alias}"):
            assert match_site(said) == url, f"{said!r} → {match_site(said)!r}"


def test_site_aliases_are_reachable_and_unique():
    owners: dict[str, str] = {}
    for url, aliases in SITES.items():
        for alias in aliases:
            assert norm(alias) == alias, f"{alias!r} не е в нормализиран вид и никога няма да съвпадне"
            assert owners.setdefault(alias, url) == url, f"{alias!r} води и към {owners[alias]}, и към {url}"


@pytest.mark.parametrize("name,url", [
    ("abv.bg", "https://abv.bg"),
    ("www.dir.bg", "https://www.dir.bg"),
    ("EXAMPLE.COM", "https://example.com"),
    ("Example.com.", "https://example.com"),                       # точката на Whisper в края на изречението
    ("  example.com  ", "https://example.com"),
    ("example.com/", "https://example.com/"),
    ("store.steampowered.com/app/730", "https://store.steampowered.com/app/730"),
    ("sub.domain.example.co.uk/a/b", "https://sub.domain.example.co.uk/a/b"),
    ("a-b.example.com", "https://a-b.example.com"),
    ("xn--e1afmkfd.xn--p1ai", "https://xn--e1afmkfd.xn--p1ai"),
    ("сайта example.com", "https://example.com"),
    ("сайт на example.com/news", "https://example.com/news"),
    # --- «точка» и «dot» вместо знака
    ("abv точка bg", "https://abv.bg"),
    ("www точка dir точка bg", "https://www.dir.bg"),
    ("Example Точка COM", "https://example.com"),
    ("example dot com", "https://example.com"),
    ("bnr точка bg/news", "https://bnr.bg/news"),
    ("example точка", None), ("точка com", None), ("точка", None), ("example точка точка com", None),
    pytest.param("абв точка бг", "https://abv.bg"),
    pytest.param("емаг точка бг", "https://emag.bg"),
])
def test_bare_domain(name, url):
    got = match_site(name)
    if got is not None:
        assert_safe_url(got, name)
    assert got == url, f"{name!r} → {got!r}"


@pytest.mark.parametrize("name", [
    "   ", "нещо", "котка", "сайта", "сайта на", "страницата", "ю", "амазонка", "картина", "клон",
    "localhost", "example", ".com", "example.", "пример.бг",
    # --- програми: match_site мълчи, за да се отвори програмата, а не сайт
    "спотифай", "стийма", "дискорда", "steam", "discord", "spotify", "обс", "калкулатора", "бележника", "пейнт", "ворд",
    "ексел", "брейв", "код", "вс код", "роблокс студио", "гугъл хром", "тикток студио", "ютуб мюзик", "гитхъб десктоп",
    "кс", "телеграм", "вайбър", "зуум", "настройките", "диспечера на задачите",
    pytest.param("кредит"),               # прилича на «редит»
    pytest.param("редица", marks=bug(SITE_FUZZY)),               # прилича на «редита»
    pytest.param("3.14"),
])
def test_not_a_site(name):
    assert match_site(name) is None, f"{name!r} → {match_site(name)!r}"


# (вход, единственият хост, към който е допустимо да води; None = трябва да се отхвърли изцяло)
HOSTILE = [
    ("javascript:alert(1)", None), ("JAVASCRIPT:alert(document.cookie)", None), ("javascript://example.com/%0aalert(1)", None),
    ("data:text/html,<script>alert(1)</script>", None), ("file:///c:/windows/system32", None),
    ("file://server/share", None), ("c:/windows/system32/cmd.exe", None), ("vbscript:msgbox(1)", None),
    ("about:blank", None), ("chrome://settings", None), ("brave://extensions", None),
    ("view-source:example.com", None), ("ftp://example.com", None),
    ("//evil.com", None), ("evil.com@good.com", None), ("user:pass@host.com", None), ("good.com:8080", None),
    ("example.com/../../etc/passwd", None), ("example.com/a/../b", None), ("../../windows", None),
    ("example.com" + BACKSLASH + ".." + BACKSLASH + "windows", None), ('exam"ple.com', None),
    ("example.com/'onload=alert(1)", None), ("example.com/<script>", None), ("ex ample.com", None),
    ("example .com", None), ("example. com", None), ("example.com/a b", None), ("example.com\nevil.com", None),
    ("exa\x00mple.com", None), ("-example.com", None), ("a..b", None),
    # --- допустимо е и да се изчисти, и да се отхвърли – стига да не води другаде
    ("http://example.com", "example.com"), ("example.com#evil", "example.com"),
    ("example.com?next=//evil.com", "example.com"), ('example.com"', "example.com"),
    ("„example.com“", "example.com"), ("example.com/..", "example.com"),
]


@pytest.mark.parametrize("name,host", HOSTILE)
def test_hostile_site_name(name, host):
    """Нищо освен https:// към хост: без javascript:/file:/data:, без чужд хост след „@“, без кавички и „..“."""
    url = match_site(name)
    if url is not None:
        assert_safe_url(url, name)
        assert urlsplit(url).hostname == host, f"{name!r} → {url!r}"


@pytest.mark.parametrize("said", [
    "отвори javascript:alert(1)", "отвори сайта javascript:alert(1)", "иди на file:///c:/windows/system32",
    "влез в data:text/html,<script>alert(1)</script>", "отвори evil.com@good.com", "отвори example.com/../../x",
    "намери javascript:alert(1)", "потърси file:///etc/passwd", 'отвори страницата "><script>alert(1)</script>',
    "пусни ми vbscript:msgbox(1)",
])
def test_command_never_opens_a_hostile_address(said):
    """През цялата команда: open_site никога не носи нещо различно от https:// към хост (well_formed го проверява)."""
    cmd = well_formed(parse(said, raw=said), said)
    assert cmd is None or cmd.intent != "open_site", f"{said!r} → {cmd.args}"


@pytest.mark.parametrize("said,intent", [
    pytest.param("потърси 3,14", "search"),
    pytest.param("потърси кредит", "search"),
    ("потърси бърз кредит", "search"),
    ("намери 3 рецепти", "search"),
])
def test_search_is_not_hijacked_by_a_site(said, intent):
    cmd = well_formed(parse(said, raw=said), said)
    assert cmd is not None and cmd.intent == intent, f"{said!r} → {cmd}"


# ---------------------------------------------------------------- бързина при враждебен вход

SIZE = 5000
CPU_LIMIT = 0.10     # секунди процесорно време на нашата нишка: не зависи от това колко е натоварена машината
WALL_LIMIT = 1.0     # и по часовник – „доста под секунда“ (обичайно е 1–20 ms)


def fit(unit: str, head: str = "", tail: str = "") -> str:
    """Точно SIZE знака: head + (unit, повторен колкото трябва) + tail."""
    room = SIZE - len(head) - len(tail)
    return head + (unit * (room // len(unit) + 1))[:room] + tail


def best_times(fn, tries: int = 3):
    """Най-доброто от до три опита: (по часовник, процесорно време на нишката). Спира, щом един опит е под границите."""
    best_wall = best_cpu = float("inf")
    for _ in range(tries):
        cpu0, wall0 = time.thread_time(), time.perf_counter()
        fn()
        wall, cpu = time.perf_counter() - wall0, time.thread_time() - cpu0
        best_wall, best_cpu = min(best_wall, wall), min(best_cpu, cpu)
        if (best_cpu < CPU_LIMIT and best_wall < WALL_LIMIT) or cpu > 1.5 * CPU_LIMIT:
            break                        # процесорното време не се влияе от съседите: втори опит няма да го смъкне
    return best_wall, best_cpu


ADVERSARIAL = [
    pytest.param(fit("а"), id="one-letter"),
    pytest.param(fit("моля те може ли да хайде "), id="politeness"),
    pytest.param(fit("отвори "), id="open-open"),
    pytest.param(fit("спри "), id="stop-stop"),
    pytest.param(fit("кажи им "), id="say-to-them"),
    pytest.param(fit("а", head="напиши "), id="dictation"),
    pytest.param(fit("в гугъл ", head="потърси "), id="search-where"),
    pytest.param(fit("за ", head="потърси в гугъл "), id="search-about"),
    pytest.param(fit("процента ", head="ютуб на "), id="percent"),
    pytest.param(fit("секунди ", head="превърти "), id="seek-units"),
    pytest.param(fit("минути ", head="таймер "), id="timer-units"),
    pytest.param(fit("минути да ", head="напомни ми след "), id="remind-what"),
    pytest.param(fit("дискорд ", head="пиши на а в дискорд "), id="discord"),
    pytest.param(fit("на ", head="отвори ", tail=" линк"), id="result-which"),
    pytest.param(fit("с ", head="отиди на таба "), id="tab-with"),
    pytest.param(fit("в момента ", head="кой е с мен ", tail=" х"), id="voice-tail"),
    pytest.param(fit("монитор ", head="иди на "), id="monitor"),
    pytest.param(fit("двайсет и пет ", head="звука на "), id="number-words"),
    pytest.param(fit("сто и ", head="таймер за ", tail=" минути"), id="hundreds"),
    pytest.param(fit("99 ", head="звука на "), id="digits"),
    pytest.param(fit("a.", head="отвори ", tail="bg"), id="dotted-domain"),
    pytest.param(fit("a/", head="отвори example.com/"), id="slashes"),
    pytest.param(fit("-", head="отвори а", tail="б"), id="hyphens"),
    pytest.param(fit("а", head="напиши в търсачк", tail=" котки"), id="search-box"),
    pytest.param(fit("спри\n"), id="lines"),
    pytest.param(fit("ха "), id="laugh"),
    pytest.param(fit("\U0001F600"), id="emoji"),
    pytest.param(fit("\u0301", head="а"), id="combining-marks"),
    pytest.param(fit("?!", head="отвори а", tail="бг"), id="marks-then-letter"),
]


@pytest.mark.parametrize("text", ADVERSARIAL)
def test_parse_is_fast_on_5000_adversarial_characters(text):
    """Разборът е част от „отговор за стотни“: и най-гадният низ от 5000 знака не бива да го забави осезаемо."""
    assert len(text) == SIZE
    wall, cpu = best_times(lambda: parse(text, raw=text))
    assert cpu < CPU_LIMIT and wall < WALL_LIMIT, f"{cpu * 1000:.0f} ms процесорно време, {wall * 1000:.0f} ms по часовник"


def test_no_duplicate_cases():
    """Всеки случай е различен вход – няма пълнеж с повторения."""
    seen, twice = set(), set()
    for case in NASTY + INNOCENT + NOISE + CLEAR_VERB + TRUNCATED + WHISPER + NEAR_MISS + ADVERSARIAL + STEADY:
        text = text_of(case)
        (twice if text in seen else seen).add(text)
    assert not twice, sorted(map(repr, twice))
    assert len(INNOCENT) >= 60 and len(WHISPER) >= 70


# ---------------------------------------------------------------- свойства (hypothesis)

CLOSERS = ("затвори", "затворете", "спри", "изключи", "махни", "close", "quit")
# опасното намерение е позволено само ако изречението (след учтивостите) започва с неговия глагол
VERB_FIRST = {
    "pixie_quit": CLOSERS + ("излез", "изход", "exit", "shut"),
    "close_app": CLOSERS, "tab_close": CLOSERS, "browser_close": CLOSERS,
    "type": ("напиши", "напишете", "пиши", "въведи", "въведете", "запиши", "type", "write"),
    "discord_msg": ("пиши", "напиши", "прати", "изпрати", "отговори", "отпиши"),
    "mic_say": ("кажи", "кажете", "изговори", "прочети", "викни", "извикай", "обяви"),
    "mic_mode_on": ("говори", "отговаряй", "приказвай"),
}

if st is None:
    @pytest.mark.skip(reason="hypothesis не е инсталиран – свойствата са пропуснати")
    def test_fuzz_needs_hypothesis():
        pass
else:
    FUZZ = settings(max_examples=150, derandomize=True, database=None, deadline=None,
                    suppress_health_check=list(HealthCheck))
    LETTERS = "абвгдежзийклмнопрстуфхцчшщъьюя"
    # глаголите на правилата, „невинните“ им форми, обекти, частици, числа: от тях се сглобяват почти-команди
    WORDS = [
        "отвори", "пусни", "затвори", "спри", "изключи", "излез", "изход", "махни", "напиши", "пиши", "въведи", "запиши",
        "кажи", "викни", "прочети", "говори", "отговаряй", "потърси", "намери", "провери", "намали", "усили", "сложи",
        "превърти", "иди", "отиди", "премести се", "натисни", "прати", "отговори", "напомни ми", "обобщи", "скролни",
        "превключи", "влез в", "затворих", "затвориха", "затварям", "спрях", "изключих", "излизам", "писах", "казах",
        "говорих", "говорят", "отворих", "ютуб", "дискорд", "стийм", "таба", "таб", "браузъра", "звука", "музиката",
        "таймер", "микрофона", "чата", "всички", "им", "ми", "му", "се", "си", "го", "страницата", "резултат", "линк",
        "монитор", "търсачката", "програмата", "сайта", "example.com", "пощата", "калкулатора", "вратата", "иван",
        "в", "във", "на", "за", "с", "от", "до", "по", "към", "че", "да", "ли", "не", "и", "а", "бе", "моля", "моля те",
        "сега", "после", "малко", "още", "пак", "номер", "точка", "0", "1", "3", "5", "20", "50", "100", "2,5", "50%",
        "-5", "3-ти", "първия", "втория", "последния", "пет", "десет", "двайсет и пет", "сто", "половин", "секунди",
        "минути", "часа", "процента", "open", "close", "quit", "exit", "type", "write", "discord", "youtube", "tab",
    ]
    JOINTS = [" "] * 8 + ["  ", ", ", ". ", "! ", "? ", " - ", ": ", "\n", "\t", "\u00a0"]
    STYLES = [str] * 6 + [str.upper, str.capitalize]
    SALAD = st.lists(st.tuples(st.sampled_from(WORDS), st.sampled_from(STYLES), st.sampled_from(JOINTS)),
                     min_size=1, max_size=7).map(lambda parts: "".join(style(word) + joint for word, style, joint in parts))
    # начала и краища, между които правилата чакат име, число, заявка или съобщение
    HEADS = [
        "", "отвори", "отвори ми", "отвори сайта", "отвори програмата", "затвори", "затвори програмата", "затвори таба с",
        "затвори таба номер", "спри", "изключи", "махни", "таб", "таб номер", "отиди на таба", "отиди на", "превключи на",
        "звука на", "сложи звука на", "усили звука с", "намали звука с", "таймер за", "сложи таймер за", "напомни ми след",
        "напиши", "напиши ми", "напиши в чата", "пиши", "въведи", "кажи им", "кажи им че", "кажи в дискорд",
        "кажи на всички", "пиши на иван в дискорд", "пиши на", "отговори му в дискорд че", "потърси", "потърси в гугъл",
        "намери ми", "пусни", "пусни в ютуб", "иди на монитор", "иди на", "иди", "натисни", "натисни контрол", "превърти",
        "превърти напред", "намали ютуб с", "намали ютуб на", "ютуб на", "отвори номер", "отвори резултат номер",
        "прочети", "прочети ми", "кликни на", "напиши в търсачката", "напиши в търсачката на ютуб", "говори",
        "говори в", "скролни", "обобщи", "с кого", "колко е", "моля те",
    ]
    TAILS = ["", "", "", "минути", "секунди", "часа", "резултат", "линк", "монитор", "таб", "в ютуб", "в дискорд здравей",
             "процента", "назад", "да изключа фурната", "моля", "бе", "%"]
    SLOTS = st.builds(lambda head, middle, tail: " ".join(part for part in (head, middle, tail) if part),
                      st.sampled_from(HEADS), st.text(max_size=30), st.sampled_from(TAILS))
    # „супа“: думи в случаен ред, през едно – след истинско начало на команда (иначе рядко улучва правило)
    SOUP = st.one_of(SALAD, st.builds(lambda head, rest: f"{head} {rest}", st.sampled_from(HEADS), SALAD))
    COMMANDS = STEADY + ["напиши здравей как си", "кажи им че идвам", "пиши на иван в дискорд здравей", "спри",
                         "кажи в дискорд здравейте", "напиши в търсачката лофи музика", "с кого говоря", "скрий се",
                         "кои табове са отворени", "отвори калкулатора", "сложи звука на 30 процента", "усили ютуб с 10"]
    CONTROLS = [chr(code) for code in (*range(32), 127, 0x85, 0xA0, 0xAD, 0x200B, 0x200D, 0x200E, 0x202E, 0x2028, 0x2029,
                                       0xFEFF, 0xFFFD)]

    def mutate(text, edits):
        """Изпусната, удвоена, разменена, сменена или вмъкната буква – както греши разпознаването."""
        chars = list(text)
        for kind, where, letter in edits:
            if not chars:
                break
            i = where % len(chars)
            if kind == "drop":
                del chars[i]
            elif kind == "double":
                chars.insert(i, chars[i])
            elif kind == "swap" and i + 1 < len(chars):
                chars[i], chars[i + 1] = chars[i + 1], chars[i]
            elif kind == "change":
                chars[i] = letter
            else:
                chars.insert(i, letter)
        return "".join(chars)

    EDITS = st.lists(st.tuples(st.sampled_from(["drop", "double", "swap", "change", "insert"]), st.integers(0, 200),
                               st.sampled_from(LETTERS + " .,-")), min_size=1, max_size=3)
    MUTANTS = st.builds(mutate, st.sampled_from(COMMANDS), EDITS)
    INJECTED = st.builds(mutate, st.sampled_from(COMMANDS),
                         st.lists(st.tuples(st.sampled_from(["change", "insert"]), st.integers(0, 200),
                                            st.sampled_from(CONTROLS)), min_size=1, max_size=6))
    LONG = st.builds(lambda head, unit, times, glue: (head + " " + glue.join([unit] * times))[:6000],
                     st.sampled_from(HEADS), st.sampled_from(WORDS), st.integers(50, 1500),
                     st.sampled_from([" ", " ", ", ", "", " и "]))
    # почти-адреси: истински на вид хост, а около него – чужда схема, «точка» вместо знака, порт, „..“, кавички…
    LABELS = st.one_of(st.text("abcxyz019-", min_size=1, max_size=8),
                       st.sampled_from(["www", "example", "evil", "x", "ютуб", "гугъл", "..", "", "a b"]))
    HOSTS = st.builds(lambda labels, ending: ".".join([*labels, ending]), st.lists(LABELS, min_size=1, max_size=3),
                      st.sampled_from(["com", "bg", "org", "co.uk", "ai", "ком", "1"]))
    SITEISH = st.builds(lambda scheme, host, dot, ending: scheme + host.replace(".", dot) + ending,
                        st.sampled_from(["", "", "", "", "сайта ", "сайта на ", "http://", "https://", "javascript:",
                                         "file:///", "data:", "//", "ftp://"]),
                        HOSTS,
                        st.sampled_from([".", ".", ".", ".", " точка ", " dot ", "..", " .", ". ", "/", ":", "@"]),
                        st.sampled_from(["", "", "", "", "/", "/a/b", ".", "!", "/../x", "/..", "/a b", "?q=1", "#x", ":8080",
                                         "@evil.com", '"', "'", BACKSLASH + "x", " "]))
    # почти-фрази от FUZZY: сгрешени букви и по една излишна дума отпред или отзад
    PHRASES = st.sampled_from([phrase for _intent, phrase in FUZZY_PAIRS])
    NEAR_PHRASES = st.one_of(st.builds(mutate, PHRASES, EDITS),
                             st.builds(lambda phrase, word: f"{phrase} {word}", PHRASES, st.sampled_from(WORDS)),
                             st.builds(lambda word, phrase: f"{word} {phrase}", st.sampled_from(WORDS), PHRASES))

    @FUZZ
    @given(st.text(max_size=150))
    def test_fuzz_arbitrary_unicode(text):
        """Какъвто и да е unicode: None или добре оформена команда – със и без суровия текст."""
        well_formed(parse(text), text)
        well_formed(parse(text, raw=text), text)

    @FUZZ
    @given(SLOTS)
    def test_fuzz_unicode_in_every_slot(said):
        """Произволен текст точно там, където правилата чакат име, число, заявка или съобщение."""
        assume(not known_crash(said))
        well_formed(parse(said, raw=said), said)

    @FUZZ
    @given(SOUP)
    def test_fuzz_command_soup(said):
        """Командни думи в случаен ред, с главни букви и знаци между тях."""
        well_formed(parse(said, raw=said), said)

    @FUZZ
    @given(MUTANTS)
    def test_fuzz_mutated_commands(said):
        """Истински команди с една до три сгрешени букви."""
        well_formed(parse(said, raw=said), said)

    @FUZZ
    @given(INJECTED)
    def test_fuzz_control_characters_inside_commands(said):
        """Управляващи и невидими знаци навсякъде в командата (и вместо букви, и между тях)."""
        well_formed(parse(said, raw=said), said)

    @settings(FUZZ, max_examples=80)
    @given(LONG)
    def test_fuzz_repeated_tokens_and_long_strings(said):
        """Една дума, повторена до 1500 пъти (зациклен Whisper), залепена или с разделители, след начало на команда."""
        assume(not known_crash(said))
        well_formed(parse(said, raw=said), said)

    @FUZZ
    @given(st.one_of(SOUP, SLOTS, MUTANTS), st.one_of(st.none(), st.just(""), st.text(max_size=60), SOUP, MUTANTS))
    def test_fuzz_raw_text_may_be_anything(said, raw):
        """Суровият текст може да липсва или да е съвсем друг: пак няма изключение и няма празен текст за писане."""
        assume(not known_crash(said))
        well_formed(parse(said, raw=raw), said)

    @FUZZ
    @given(st.one_of(SOUP, MUTANTS, SLOTS, st.text(max_size=60)))
    def test_fuzz_dangerous_intent_needs_its_verb_first(said):
        """Затваряне, писане и казване в микрофона – само ако изречението започва с глагола на това намерение."""
        assume(not known_crash(said))
        cmd = parse(said, raw=said)
        if cmd is not None and cmd.intent in DANGEROUS - {"mic_mode_on"}:
            assert first_word(said) in VERB_FIRST[cmd.intent], f"{said!r} → {cmd.intent} {cmd.args}"

    @FUZZ
    @example("отворих дискорд")
    @given(st.one_of(SOUP, MUTANTS))
    def test_fuzz_mic_mode_needs_its_verb_first(said):
        """Същото за mic_mode_on: „говори/отговаряй/приказвай …“, а не нещо, което само звучи подобно."""
        cmd = parse(said, raw=said)
        if cmd is not None and cmd.intent == "mic_mode_on":
            assert first_word(said) in VERB_FIRST["mic_mode_on"], f"{said!r} → mic_mode_on"

    @FUZZ
    @given(st.one_of(st.text(max_size=80), SITEISH, SITEISH, SITEISH))
    def test_fuzz_match_site_returns_only_https_hosts(name):
        """Каквото и да му се подаде: None или https:// към хост."""
        url = match_site(name)
        if url is not None:
            assert_safe_url(url, name)

    @FUZZ
    @given(st.one_of(st.text(max_size=60), NEAR_PHRASES, NEAR_PHRASES, SOUP.map(clean)))
    def test_fuzz_fuzzy_fixed_contract(said):
        """fuzzy_fixed връща None или команда от FUZZY без аргументи – и само за 5+ знака и до 7 думи."""
        got = fuzzy_fixed(said)
        if got is not None:
            assert isinstance(got, Command) and got.intent in FUZZY and got.args == {} and got.text == said
            assert len(said) >= 5 and len(said.split()) <= 7
