"""Белязани изречения за „разпределителя“ (LLM.respond / LLM.route): какво каза човекът → какво трябва да се направи.

Това е линийката, с която се мери точността на мозъка – и при всяка промяна на подсказката (промпта) или на модела.
Има естествени изречения и такива, каквито ги чува Whisper: сбъркани думи («с коговора»), изпуснати окончания
(«отвори брауз»), слети или разцепени думи, разговорни съкращения.

Всеки случай: изречение, множество от приемливи действия (понякога повече от едно е разумно), и където има смисъл –
какво трябва да има в query (поне един от низовете, без значение малки/главни букви) и точното число.
Изреченията НЕ бива да се срещат дословно в примерите на самата подсказка (има тест за това) – иначе мерим
наизустяване, а не разбиране."""

from __future__ import annotations

from typing import Iterable, NamedTuple


class Case(NamedTuple):
    said: str                       # какво е чул Whisper
    ok: frozenset                   # приемливи действия
    query: tuple = ()               # поне един от тези низове трябва да се съдържа в query
    number: float | None = None     # очаквано число (секунди, проценти, пореден номер)
    context: str = ""               # контекст, който асистентът подава (отворен браузър и т.н.)
    kind: str = "natural"           # natural | misheard | garbage


def C(said: str, ok: str | Iterable[str], query: str | Iterable[str] = (), number: float | None = None,
      context: str = "", kind: str = "natural") -> Case:
    oks = frozenset([ok] if isinstance(ok, str) else ok)
    qs = (query,) if isinstance(query, str) else tuple(query)
    return Case(said, oks, qs, number, context, kind)


RESULTS = "Браузърът е отворен на https://www.google.com/search?q=баница. Има 8 резултата от търсене."
ARTICLE = "Браузърът е отворен на https://bg.wikipedia.org/wiki/България."
M = "misheard"
G = "garbage"

CASES: list[Case] = [
    # ---------------------------------------------------------------- chat: разговор, знание, сметки
    C("как си днес", "chat"),
    C("разкажи ми виц", "chat"),
    C("колко е двайсет и пет по четири", "chat"),
    C("коя е столицата на Франция", "chat"),
    C("защо небето е синьо", "chat"),
    C("какво мислиш за котките", "chat"),
    C("благодаря ти много", "chat"),
    C("какво да сготвя за вечеря", "chat"),
    C("коя си ти", "chat"),
    C("обичаш ли ме", "chat"),
    C("лека нощ", "chat"),
    C("добро утро как спа", "chat"),
    C("какво е черна дупка", "chat"),
    C("колко планети има в слънчевата система", "chat"),
    C("кажи ми нещо интересно", "chat"),
    C("скучно ми е", "chat"),
    C("какъв е смисълът на живота", "chat"),
    C("как се казваш", "chat"),
    C("кой е написал под игото", "chat"),
    C("колко е корен от сто четиридесет и четири", "chat"),
    C("какво значи думата носталгия", "chat"),
    C("уморен съм днес", "chat"),
    C("можеш ли да пееш", "chat"),
    C("колко прави сто делено на осем", "chat"),
    C("ти истинска ли си", "chat"),
    C("как си дне", "chat", kind=M),
    C("раскажи ми един виц", "chat", kind=M),
    C("кво праиш", "chat", kind=M),
    C("коя е столицата на италия", "chat", kind=M),
    C("зашто тревата е зелена", "chat", kind=M),
    C("благодаря ти мног", "chat", kind=M),
    C("а ти какво мислиш", "chat"),
    # ---------------------------------------------------------------- search: изрично търсене или нещо актуално
    C("намери ми как се прави баница", "search", "баниц"),
    C("потърси в гугъл времето в София утре", "search", ("времето", "софия")),
    C("провери колко струва новият айфон", "search", ("айфон", "iphone")),
    C("търси рецепта за мусака", "search", "мусака"),
    C("гугълни ми кой е Илон Мъск", "search", ("мъск", "musk")),
    C("виж в интернет кога е следващият мач на националния отбор", "search", "мач"),
    C("какво е времето днес в Пловдив", ("search", "chat"), ("пловдив",)),
    C("намери ми евтини самолетни билети до Лондон", "search", ("билет", "лондон")),
    C("потърси ми новини за България", "search", "новини"),
    C("намери ми рецепта за палачинк", "search", "палачинк", kind=M),
    C("потърси в гугал цена на биткойн", "search", ("биткойн", "bitcoin"), kind=M),
    C("изтърси ми в гугъл как се сменя гума", "search", "гума", kind=M),
    C("намери ми в интернет кога почва мача довечера", "search", "мач", kind=M),
    # ---------------------------------------------------------------- youtube: видео и музика
    C("пусни ми смешни котки в ютуб", "youtube", "котки"),
    C("искам да гледам клипове с рецепти в ютуб", "youtube", "рецепти"),
    C("пусни песен на Азис", "youtube", ("азис", "azis")),
    C("пусни ми малко лоуфай музика", "youtube", ("лоуфай", "lofi", "lo-fi", "lo fi")),
    C("намери в ютуб как се връзва вратовръзка", "youtube", "вратовръзка"),
    C("искам да слушам рок музика", "youtube", ("рок", "rock")),
    C("пусни ми последното видео на мистър бийст", "youtube", ("бийст", "beast")),
    C("пусни ми в ютюб тренировка за корем", "youtube", ("тренировка", "корем"), kind=M),
    C("пусни в ю туб метъл", "youtube", ("метъл", "metal"), kind=M),
    C("пусни ми песента на металика нотинг елс матърс", "youtube", ("metallica", "металика", "nothing", "нотинг"),
      kind=M),
    # ---------------------------------------------------------------- open_site: отваряне на сайт
    C("отвори сайта на би би си", ("open_site", "search"), ("bbc", "би би си")),
    C("отвори фейсбук", "open_site", ("facebook", "фейсбук")),
    C("влез в гитхъб", "open_site", ("github", "гитхъб")),
    C("отиди на уикипедия", "open_site", ("wikipedia", "уикипедия")),
    C("отвори ми ютуб", ("open_site", "youtube"), ()),
    C("отвори абв точка бг", "open_site", ("abv.bg", "абв")),
    C("зареди ми сайта на нова телевизия", ("open_site", "search"), ("nova", "нова")),
    C("отвори ми редит", "open_site", ("reddit", "редит"), kind=M),
    C("отвори сайта емаг точка бг", "open_site", ("emag", "емаг"), kind=M),
    C("влез ми в туич", "open_site", ("twitch", "туич"), kind=M),
    C("отвори сайта на гугал", "open_site", ("google", "гугал", "гугъл"), kind=M),
    # ---------------------------------------------------------------- open_app: програма на компютъра
    C("отвори ми програмата за чат с приятели дискорд", "open_app", ("discord", "дискорд")),
    C("пусни стийм", "open_app", ("steam", "стийм")),
    C("отвори калкулатора", "open_app", ("calc", "калкулатор")),
    C("стартирай спотифай", "open_app", ("spotify", "спотифай")),
    C("отвори ми нотпад", "open_app", ("notepad", "нотпад")),
    C("пусни ми играта лига на легендите", "open_app", ("league", "лига")),
    C("отвори дискор", "open_app", ("discord", "дискор"), kind=M),
    C("пусни ми стим", "open_app", ("steam", "стим"), kind=M),
    C("отвори ми вижуал студио код", "open_app", ("code", "visual", "вижуал"), kind=M),
    C("стартирай ми телеграма", "open_app", ("telegram", "телеграм"), kind=M),
    # ---------------------------------------------------------------- read: четене на глас
    C("прочети ми какво пише на страницата", "read", context=ARTICLE),
    C("прочети ми това на глас", "read", context=ARTICLE),
    C("чети ми страницата", "read", context=ARTICLE),
    C("прочети ми статията от начало до край", "read", context=ARTICLE),
    C("прочети ми кво пише тука", "read", context=ARTICLE, kind=M),
    C("прочети ми страницат", "read", context=ARTICLE, kind=M),
    # ---------------------------------------------------------------- summarize: «прочети това и ми го разкажи»
    C("дай ми кратко резюме на тази статия", "summarize", context=ARTICLE),
    C("прочети това и ми го разкажи", "summarize", context=ARTICLE),
    C("обобщи ми страницата", "summarize", context=ARTICLE),
    C("кажи ми накратко за какво се говори тук", "summarize", context=ARTICLE),
    C("разкажи ми с две думи какво пише в тази статия", "summarize", context=ARTICLE),
    C("за какво е тази страница", "summarize", context=ARTICLE),
    C("обобщи ми страницат", "summarize", context=ARTICLE, kind=M),
    C("прочети това и ми го раскажи", "summarize", context=ARTICLE, kind=M),
    C("дай ми резюме на тва", "summarize", context=ARTICLE, kind=M),
    C("прочети го и ми кажи накратко кво пише", "summarize", context=ARTICLE, kind=M),
    # ---------------------------------------------------------------- type: писане с клавиатурата
    C("напиши в чата добро утро на всички", "type", "добро утро на всички"),
    C("напиши здравей как си", "type", "здравей как си"),
    C("напиши на клавиатурата благодаря за помощта", "type", "благодаря за помощта"),
    C("набери текста честит рожден ден", "type", "честит рожден ден"),
    C("въведи в полето утре ще закъснея", "type", "утре ще закъснея"),
    C("напиши в чат лека нощ на всички", "type", "лека нощ", kind=M),
    C("напишѝ идвам след пет минути", "type", "идвам след пет минути", kind=M),
    # ---------------------------------------------------------------- timer: таймер и напомняне
    C("сложи ми таймер за десет минути за макароните", "timer", "макарони", 600),
    C("напомни ми след пет минути да изключа фурната", "timer", "фурна", 300),
    C("засечи ми три минути", "timer", number=180),
    C("таймер за един час", "timer", number=3600),
    C("събуди ме след двайсет минути", "timer", number=1200),
    C("навий таймер за час и половина", "timer", number=5400),
    C("сложи таймер за петнайсе минути", "timer", number=900, kind=M),
    C("пусни таймер за трийсет секунд", "timer", number=30, kind=M),
    C("сложи ми тайме за две минути", "timer", number=120, kind=M),
    C("напомни ми след половин час за прането", "timer", "пране", 1800, kind=M),
    # ---------------------------------------------------------------- volume_set: звукът на компютъра
    C("искам звукът да е на трийсет", "volume_set", number=30),
    C("сложи звука на петдесет процента", "volume_set", number=50),
    C("намали звука на десет", "volume_set", number=10),
    C("звук на сто", "volume_set", number=100),
    C("направи звука на компютъра седемдесет", "volume_set", number=70),
    C("сложи звука на двайсе", "volume_set", number=20, kind=M),
    C("звукът на шейсе процента", "volume_set", number=60, kind=M),
    # ---------------------------------------------------------------- yt_volume: звукът на Ютуб/музиката
    C("намали музиката в ютуб на двайсет процента", "yt_volume", number=20),
    C("сложи звука на ютуб на четиридесет", "yt_volume", number=40),
    C("музиката да е на петнайсет", ("yt_volume", "volume_set"), number=15),
    C("звукът на клипа на осемдесет", ("yt_volume", "volume_set"), number=80),
    C("ютуб звука на трийсе", "yt_volume", number=30, kind=M),
    C("песента по-тихо на десет процента", ("yt_volume", "volume_set"), number=10, kind=M),
    # ---------------------------------------------------------------- open_result: резултат от търсенето
    C("отвори третия резултат", "open_result", number=3, context=RESULTS),
    C("отвори първия линк", "open_result", number=1, context=RESULTS),
    C("влез във втория резултат", "open_result", number=2, context=RESULTS),
    C("дай ми петия", "open_result", number=5, context=RESULTS),
    C("отвори втория резулта", "open_result", number=2, context=RESULTS, kind=M),
    C("цъкни на първото", "open_result", number=1, context=RESULTS, kind=M),
    # ---------------------------------------------------------------- browser_open: браузърът
    C("отвори браузъра", "browser_open"),
    C("пусни ми браузъра", "browser_open"),
    C("отвори брауз", "browser_open", kind=M),
    C("отвори ми браузер", "browser_open", kind=M),
    C("пусни хром", ("browser_open", "open_app"), kind=M),
    # ---------------------------------------------------------------- stop: да млъкне
    C("спри да говориш", "stop"),
    C("млъкни", "stop"),
    C("стига толкова", "stop"),
    C("тихо", "stop"),
    C("спри да говори", "stop", kind=M),
    C("добре спри вече", "stop", kind=M),
    C("стоп", "stop"),
    # ---------------------------------------------------------------- voice_who: кой е във войса
    C("с кого говоря в дискорд", "voice_who"),
    C("кой е във войса", "voice_who"),
    C("в кой канал съм", "voice_who"),
    C("кои са в гласовия чат", "voice_who"),
    C("кой е в канала с мен", "voice_who"),
    C("с коговора", "voice_who", kind=M),
    C("кой е въф войса", "voice_who", kind=M),
    C("с кого говора в момента", "voice_who", kind=M),
    # ---------------------------------------------------------------- tab_go: смяна на таб
    C("отиди на таба с ютуб", "tab_go", ("youtube", "ютуб")),
    C("превключи на третия таб", "tab_go", number=3),
    C("върни се на таба с гугъл", "tab_go", ("google", "гугъл")),
    C("смени на раздела с фейсбук", "tab_go", ("facebook", "фейсбук")),
    C("покажи ми таба с уикипедия", "tab_go", ("wikipedia", "уикипедия")),
    C("иди на таб с ютюб", "tab_go", ("youtube", "ютюб", "ютуб"), kind=M),
    C("отиди на втория та", "tab_go", number=2, kind=M),
    # ---------------------------------------------------------------- mic_say: да каже нещо на приятелите
    C("кажи на момчетата че идвам след малко", "mic_say", "идвам"),
    C("кажи в дискорд че отивам да ям", "mic_say", ("ям", "ядене", "хапна")),
    C("предай на приятелите ми че ще закъснея", "mic_say", "закъсн"),
    C("кажи им здравейте", "mic_say", "здравей"),
    C("поздрави ги от мен", "mic_say", ()),
    C("кажи на момчетат че се връщам след пет минути", "mic_say", ("връщам", "върна", "пет минути"), kind=M),
    C("кажи в микрофона че съм афк", "mic_say", ("афк", "afk", "няма"), kind=M),
    # ---------------------------------------------------------------- none: боклук, не е към нея
    C("ъъъ ами такова нали", "none", kind=G),
    C("ммм хм ъхъ", "none", kind=G),
    C("а ааа аа", "none", kind=G),
    C("прпрпр тц", "none", kind=G),
    C("на на на на на", "none", kind=G),
    C("ами", "none", kind=G),
    C("да да да не не", "none", kind=G),
    C("the the the", "none", kind=G),
    C("ъъ такова онова де", "none", kind=G),
    C("субтитри от общността на амара", "none", kind=G),
    C("абонирайте се за канала", ("none", "chat"), kind=G),
    C("благодаря ви че гледахте", ("none", "chat"), kind=G),
    C("и после той каза че няма да ходи на работа утре щото", ("none", "chat"), kind=G),
    C("тръгна ли вече тоя автобус бе пешо", ("none", "chat"), kind=G),
    C("чакай малко сега идвам мамо", ("none", "chat"), kind=G),
    C("асдф гхйк", "none", kind=G),
]

ALL_ACTIONS = ("chat", "search", "youtube", "open_site", "open_app", "read", "summarize", "type", "timer",
               "volume_set", "open_result", "browser_open", "stop", "voice_who", "tab_go", "yt_volume", "mic_say",
               "none")


def action_ok(case: Case, result: dict) -> bool:
    return result.get("action") in case.ok


def fields_ok(case: Case, result: dict) -> bool:
    """Проверява query и number – само когато случаят ги задава и действието е улучено."""
    if case.number is not None:
        try:
            if abs(float(result.get("number")) - float(case.number)) > 0.01:
                # „превключи на третия таб“ – номерът може да е и в query
                if not (result.get("action") == "tab_go"
                        and str(int(case.number)) in str(result.get("query") or "")):
                    return False
        except (TypeError, ValueError):
            if not (result.get("action") == "tab_go" and str(int(case.number)) in str(result.get("query") or "")):
                return False
    if case.query:
        if result.get("action") in ("chat", "none"):
            return True
        q = _plain(str(result.get("query") or ""))
        if not any(_plain(s) in q for s in case.query):
            return False
    return True


def _plain(s: str) -> str:
    """Малки букви, без препинателни знаци и излишни интервали – „Здравей, как си!“ ≈ „здравей как си“."""
    return " ".join("".join(ch if ch.isalnum() or ch in ".-" else " " for ch in s.lower()).split())


def score(results: list[tuple[Case, dict]]) -> dict:
    """Обобщение: точност на действието, точност с полетата, обърквания (очаквано → получено)."""
    n = len(results)
    hit = sum(action_ok(c, r) for c, r in results)
    full = sum(action_ok(c, r) and fields_ok(c, r) for c, r in results)
    confusion: dict[str, int] = {}
    wrong = []
    for c, r in results:
        if not action_ok(c, r):
            key = f"{'|'.join(sorted(c.ok))} → {r.get('action')}"
            confusion[key] = confusion.get(key, 0) + 1
            wrong.append((c.said, sorted(c.ok), r))
        elif not fields_ok(c, r):
            wrong.append((c.said, sorted(c.ok), r))
    by_kind: dict[str, list[int]] = {}
    for c, r in results:
        k = by_kind.setdefault(c.kind, [0, 0])
        k[0] += action_ok(c, r)
        k[1] += 1
    return {"n": n, "action_acc": hit / max(n, 1), "full_acc": full / max(n, 1),
            "confusion": dict(sorted(confusion.items(), key=lambda kv: -kv[1])),
            "by_kind": {k: v[0] / v[1] for k, v in by_kind.items()}, "wrong": wrong}
