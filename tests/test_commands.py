"""Командният двигател: стотици начини да се каже едно и също."""

import pytest

from pixie.commands import parse, match_site

CASES = [
    # стоп
    ("стоп", "stop", {}), ("спри", "stop", {}), ("тихо", "stop", {}), ("млъкни", "stop", {}),
    ("стига толкова", "stop", {}), ("спри да четеш", "stop", {}), ("достатъчно", "stop", {}), ("Stop.", "stop", {}),
    ("моля те спри", "stop", {}),
    # помощ, повтори, отказ
    ("какво можеш", "help", {}), ("какво умееш", "help", {}), ("какво можеш да правиш?", "help", {}),
    ("помощ", "help", {}), ("повтори", "repeat", {}), ("кажи пак", "repeat", {}), ("не те чух", "repeat", {}),
    ("няма значение", "cancel", {}), ("забрави", "cancel", {}), ("нищо", "cancel", {}),
    # час и дата
    ("колко е часът", "time", {}), ("колко е часът?", "time", {}), ("кой час е", "time", {}),
    ("коя дата сме", "date", {}), ("какъв ден е днес", "date", {}), ("Коя дата е днес?", "date", {}),
    # Сора
    ("иди вляво", "pixie_side", {"side": "left"}), ("иди наляво", "pixie_side", {"side": "left"}),
    ("премести се вдясно", "pixie_side", {"side": "right"}), ("отиди от другата страна", "pixie_side", {"side": "other"}),
    ("мини надясно", "pixie_side", {"side": "right"}), ("иди в лаво", "pixie_side", {"side": "left"}),
    ("колко часът", "time", {}), ("скрий се", "pixie_hide", {}), ("покажи се", "pixie_show", {}),
    ("заспивай", "pixie_sleep", {}), ("не слушай", "pixie_sleep", {}), ("събуди се", "pixie_wake", {}),
    ("изключи се", "pixie_quit", {}), ("затвори се", "pixie_quit", {}),
    ("говори по-силно", "voice_louder", {}), ("говори по-тихо", "voice_quieter", {}),
    ("говори по-бавно", "voice_slower", {}), ("говори по бързо", "voice_faster", {}),
    # звук
    ("усили звука", "volume_up", {"step": 10}), ("увеличи звука с 20", "volume_up", {"step": 20}),
    ("усили звука с двайсет", "volume_up", {"step": 20}), ("намали звука", "volume_down", {"step": 10}),
    ("намали звука с пет", "volume_down", {"step": 5}), ("по-тихо", "volume_down", {"step": 10}),
    ("звука на 50", "volume_set", {"level": 50}), ("сложи звука на 30 процента", "volume_set", {"level": 30}),
    ("звука на двайсет и пет", "volume_set", {"level": 25}), ("силата на звука на сто", "volume_set", {"level": 100}),
    ("звука на максимум", "volume_set", {"level": 100}), ("спри звука", "mute", {}), ("заглуши", "mute", {}),
    ("пусни звука", "unmute", {}),
    # медия
    ("пауза", "media_pause", {}), ("спри музиката", "media_pause", {}), ("следваща песен", "media_next", {}),
    ("следващата", "media_next", {}), ("предишната песен", "media_prev", {}), ("пусни музиката", "media_play", {}),
    # таймери
    ("сложи таймер за 5 минути", "timer", {"seconds": 300}), ("таймер 10 секунди", "timer", {"seconds": 10}),
    ("сложи таймер за пет минути", "timer", {"seconds": 300}), ("таймер за един час", "timer", {"seconds": 3600}),
    ("пусни таймер за двайсет минути", "timer", {"seconds": 1200}),
    ("таймер за пет и половина минути", "timer", {"seconds": 330}),
    ("сложи аларма за 2 часа", "timer", {"seconds": 7200}),
    ("напомни ми след 10 минути да изключа фурната", "remind", {"seconds": 600, "what": "изключа фурната"}),
    ("напомни ми след една минута", "remind", {"seconds": 60}),
    ("спри таймера", "timer_cancel", {}), ("махни алармата", "timer_cancel", {}),
    # браузър
    ("отвори браузъра", "browser_open", {}), ("отвори брауз", "browser_open", {}), ("отвори бра", "browser_open", {}),
    ("отвори браузера", "browser_open", {}), ("пусни хрома", "browser_open", {}), ("отвори chrome", "browser_open", {}),
    ("затвори браузъра", "browser_close", {}), ("затвори таба", "tab_close", {}), ("нов таб", "tab_new", {}),
    ("назад", "back", {}), ("върни се назад", "back", {}), ("напред", "forward", {}), ("презареди", "reload", {}),
    ("обнови страницата", "reload", {}),
    ("надолу", "scroll", {"dir": "down"}), ("скролни надолу", "scroll", {"dir": "down"}),
    ("нагоре", "scroll", {"dir": "up"}), ("качи се нагоре", "scroll", {"dir": "up"}),
    ("най-долу", "scroll", {"dir": "bottom"}), ("скролни", "scroll", {"dir": "down"}),
    # търсене
    ("потърси рецепта за палачинки", "search", {"query": "рецепта за палачинки"}),
    ("потърси в гугъл времето в софия", "search", {"query": "времето в софия"}),
    ("намери ми информация за черни дупки", "search", {"query": "черни дупки"}),
    ("търси какво е фотосинтеза", "search", {"query": "фотосинтеза"}),
    ("гугълни най-добрите игри 2026", "search", {"query": "най-добрите игри 2026"}),
    ("потърси в интернет за евтини слушалки", "search", {"query": "евтини слушалки"}),
    ("можеш ли да потърсиш", None, None),
    ("потърси кой е илон мъск", "search", {"query": "илон мъск"}),
    ("search for cheap flights", "search", {"query": "cheap flights"}),
    ("моля те потърси времето утре", "search", {"query": "времето утре"}),
    ("провери курса на долара", "search", {"query": "курса на долара"}),
    # Ютуб
    ("пусни лофи музика в ютуб", "youtube", {"query": "лофи музика"}),
    ("потърси котета в youtube", "youtube", {"query": "котета"}),
    ("пусни в ютуб смешни клипове", "youtube", {"query": "смешни клипове"}),
    ("намери ми ревю на rtx 5080 в ютуб", "youtube", {"query": "ревю на rtx 5080"}),
    # сайтове
    ("отвори ютуб", "open_site", {"url": "https://www.youtube.com"}),
    ("отвори youtube", "open_site", {"url": "https://www.youtube.com"}),
    ("отвори фейсбук", "open_site", {"url": "https://www.facebook.com"}),
    ("влез в пощата", "open_site", {"url": "https://mail.google.com"}),
    ("отвори имейла", "open_site", {"url": "https://mail.google.com"}),
    ("отвори github", "open_site", {"url": "https://github.com"}),
    ("отвори гитхъб", "open_site", {"url": "https://github.com"}),
    ("иди в роблокс", "open_site", {"url": "https://www.roblox.com"}),
    ("отвори чат джипити", "open_site", {"url": "https://chatgpt.com"}),
    ("отвори уикипедия", "open_site", {"url": "https://bg.wikipedia.org"}),
    ("отвори сайта example.com", "open_site", {"url": "https://example.com"}),
    ("отвори example точка com", "open_site", {"url": "https://example.com"}),
    ("отвори преводача", "open_site", {"url": "https://translate.google.com"}),
    ("намери ютуб", "open_site", {"url": "https://www.youtube.com"}),
    ("отвори тикток", "open_site", {"url": "https://www.tiktok.com"}),
    # резултати
    ("пусни първата песен", "yt_first", {}),
    ("отвори ми хром отделно не в brave", "browser_pick", {"which": "chrome"}),
    ("отвори първия резултат", "open_result", {"n": 1}), ("отвори втория линк", "open_result", {"n": 2}),
    ("отвори третия", "open_result", {"n": 3}), ("кликни на втория резултат", "open_result", {"n": 2}),
    ("отвори последния резултат", "open_result", {"n": -1}), ("отвори номер 4", "open_result", {"n": 4}),
    ("отвори резултат номер три", "open_result", {"n": 3}),
    ("прочети първия резултат", "read_result", {"n": 1}), ("прочети ми втората статия", "read_result", {"n": 2}),
    # четене
    ("прочети", "read", {}), ("прочети ми статията", "read", {}), ("прочети страницата", "read", {}),
    ("чети", "read", {}), ("прочети това на глас", "read", {}), ("Прочети ми го.", "read", {}),
    ("обобщи", "summarize", {}), ("обобщи статията", "summarize", {}), ("за какво става въпрос", "summarize", {}),
    ("какво пише тук", "summarize", {}), ("разкажи накратко", "summarize", {}),
    # писане и клавиши
    ("напиши здравей как си", "type", {"text": "здравей как си"}),
    ("натисни ентър", "press", {"key": "Enter"}), ("натисни таб", "press", {"key": "Tab"}),
    ("натисни escape", "press", {"key": "Escape"}), ("натисни контрол c", "press", {"key": "Control+c"}),
    # програми
    ("отвори калкулатора", "open_app", {"name": "калкулатора"}), ("пусни стийм", "open_app", {"name": "стийм"}),
    ("отвори дискорд", "open_app", {"name": "дискорд"}), ("стартирай обс", "open_app", {"name": "обс"}),
    ("отвори бележника", "open_app", {"name": "бележника"}), ("пусни спотифай", "open_app", {"name": "спотифай"}),
    ("отвори програмата paint", "open_app", {"name": "paint"}),
    ("затвори дискорд", "close_app", {"name": "дискорд"}), ("затвори калкулатора", "close_app", {"name": "калкулатора"}),
    # твоя Brave: табове, видео, монитори
    ("намали ютуб на 30", "yt_volume", {"level": 30}), ("сложи ютуб на 30 процента", "yt_volume", {"level": 30}),
    ("звука на ютуб на 20", "yt_volume", {"level": 20}), ("намали музиката на 25", "yt_volume", {"level": 25}),
    ("ютуб на петдесет", "yt_volume", {"level": 50}), ("намали ютуб", "yt_volume", {"delta": -15}),
    ("усили ютуб с 10", "yt_volume", {"delta": 10}), ("намали малко ютуб", "yt_volume", {"delta": -15}),
    ("звука на 40", "volume_set", {"level": 40}), ("намали звука", "volume_down", {"step": 10}),
    ("превърти напред 30 секунди", "yt_seek", {"seconds": 30}), ("върни 10 секунди", "yt_seek", {"seconds": -10}),
    ("превърти 2 минути назад", "yt_seek", {"seconds": -120}), ("прескочи 15 секунди", "yt_seek", {"seconds": 15}),
    ("отиди на таба с ютуб", "tab_go", {"query": "ютуб"}), ("превключи на гитхъб", "tab_go", {"query": "гитхъб"}),
    ("таб 3", "tab_go", {"n": 3}), ("отиди на третия таб", "tab_go", {"n": 3}), ("таб номер две", "tab_go", {"n": 2}),
    ("отвори таба с имейла", "tab_go", {"query": "имейла"}), ("кои табове са отворени", "tab_list", {}),
    ("покажи ми табовете", "tab_list", {}), ("затвори таба с ютуб", "tab_close", {"query": "ютуб"}),
    ("иди на другия монитор", "pixie_monitor", {"which": "next"}), ("иди на втория монитор", "pixie_monitor", {"which": "2"}),
    ("отиди на монитор 2", "pixie_monitor", {"which": "2"}), ("ела на главния монитор", "pixie_monitor", {"which": "main"}),
    ("премести се на левия екран", "pixie_monitor", {"which": "prev"}),
    # говорене в микрофона
    ("кажи в дискорд здравейте", "mic_say", {"text": "здравейте", "generate": False}),
    ("кажи им виц", "mic_say", {"generate": True}), ("кажи на всички нещо смешно", "mic_say", {"generate": True}),
    ("кажи им че идвам", "mic_say", {"text": "идвам", "generate": False}),
    ("кажи в микрофона добро утро", "mic_say", {"text": "добро утро", "generate": False}),
    ("говори в дискорд", "mic_mode_on", {}), ("отговаряй в микрофона", "mic_mode_on", {}),
    ("спри да говориш в дискорд", "mic_mode_off", {}), ("не говори в микрофона", "mic_mode_off", {}),
    # гласът на стопанина, екранът, бутоните
    ("не ме слушай постоянно", "listen_mode", {"mode": "click"}), ("слушай ме постоянно", "listen_mode", {"mode": "always"}),
    ("стани голяма", "pixie_look", {"which": "big"}), ("стани малка", "pixie_look", {"which": "small"}),
    ("танцувай", "pixie_act", {"act": "dance"}),
    ("затанцувай", "pixie_act", {"act": "dance"}),
    ("седни долу", "pixie_act", {"act": "sit"}),
    ("помахай", "pixie_act", {"act": "wave"}),
    ("радвай се", "pixie_act", {"act": "cheer"}),
    ("запомни гласа ми", "voice_id", {"do": "learn"}),
    ("запомни си гласа ми", "voice_id", {"do": "learn"}),
    ("слушай само моя глас", "voice_id", {"do": "on"}),
    ("спри да слушаш само мен", "voice_id", {"do": "off"}),
    ("какво има на екрана", "screen_look", {}),
    ("погледни екрана", "screen_look", {}),
    ("какво виждаш", "screen_look", {}),
    ("цъкни на настройки", "ui_click", {"name": "настройки"}),
    ("кликни на файл", "ui_click", {"name": "файл"}),
    ("цъкни върху линка изтегляния", "ui_click", {"name": "изтегляния"}),
    # съобщения в Discord
    ("пиши на иван в дискорд здравей", "discord_msg", {"who": "иван", "text": "здравей"}),
    ("отговори му в дискорд че идвам", "discord_msg", {"who": "", "text": "идвам"}),
    ("напиши на мария в discord ще закъснея", "discord_msg", {"who": "мария", "text": "ще закъснея"}),
    ("в кой войс съм", "voice_who", {}), ("с кого говоря", "voice_who", {}), ("кои са във войса", "voice_who", {}),
    # търсачката
    ("напиши в търсачката лофи музика", "site_search", {"q": "лофи музика"}),
    ("потърси в търсачката котки", "site_search", {"q": "котки"}),
    ("напиши в трасачката metallica", "site_search", {"q": "metallica"}),
    ("напиши в търсачката на ютуб ozzy osbourne", "youtube", {"query": "ozzy osbourne"}),
    # неща за модела (не са команди)
    ("разкажи ми виц", None, None), ("как си днес", None, None), ("какво е черна дупка", None, None),
    ("обичаш ли котки", None, None), ("благодаря ти", None, None), ("", None, None), ("ъъъ", None, None),
]


@pytest.mark.parametrize("text,intent,args", CASES)
def test_parse(text, intent, args):
    cmd = parse(text)
    if intent is None:
        assert cmd is None, f"{text!r} → {cmd}"
        return
    assert cmd is not None, f"{text!r} не е разбрано"
    assert cmd.intent == intent, f"{text!r} → {cmd.intent} {cmd.args}"
    for k, v in args.items():
        assert cmd.args.get(k) == v, f"{text!r}: {k}={cmd.args.get(k)!r}, очаквах {v!r}"


def test_type_keeps_case_and_punctuation():
    cmd = parse("напиши Здравей, Иван!", raw="Напиши Здравей, Иван!")
    assert cmd.intent == "type"
    assert cmd.args["text"] == "Здравей, Иван!"


def test_type_strips_quotes():
    cmd = parse("напиши „Добро утро“", raw="Напиши „Добро утро“")
    assert cmd.args["text"] == "Добро утро"


@pytest.mark.parametrize("name,url", [
    ("ютуб", "https://www.youtube.com"), ("ютюб", "https://www.youtube.com"), ("YouTube", "https://www.youtube.com"),
    ("гугъл", "https://www.google.com"), ("github.com", "https://github.com"),
    ("bnr.bg/news", "https://bnr.bg/news"), ("сайта на фейсбук", "https://www.facebook.com"),
    ("калкулатор", None), ("стийм", None), ("дискорд", None), ("", None),
])
def test_match_site(name, url):
    assert match_site(name) == url


def test_every_rule_reachable():
    """Всяко намерение от таблицата е постижимо поне веднъж (няма „мъртви“ правила)."""
    from pixie.commands import _RULES
    seen = {c[1] for c in CASES if c[1]}
    names = {i for i, _ in _RULES} - {"open"}  # „open“ се превръща в open_site/open_app/browser_open
    assert names - seen - {"press"} == set() or names - seen <= {"press"}



def test_source_has_no_control_characters():
    """Пазим се от „невидими“ символи (напр. backslash-b, превърнат в backspace) в кода."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    allowed = {9, 10, 13}
    files = list((root / "pixie").glob("*.py")) + list((root / "tools").glob("*.py")) + \
        list((root / "brave_ext").glob("*.js")) + list((root / "tests").glob("*.py"))
    for f in files:
        text = f.read_text(encoding="utf-8")
        bad = [hex(ord(c)) for c in text if ord(c) < 32 and ord(c) not in allowed]
        assert not bad, f"{f.name}: {bad[:5]}"


def test_fuzzy_knows_whisper_mishearing_of_mute():
    """Whisper чува „спри звука“ като „с призвука“ – FUZZY има mute/unmute за това."""
    from pixie.commands import FUZZY, fuzzy_fixed
    assert FUZZY["mute"] == ("спри звука", "изключи звука")
    assert FUZZY["unmute"] == ("пусни звука", "включи звука")
    assert parse("с призвука").intent == "mute"
    assert fuzzy_fixed("спри звукa") is not None
    assert parse("пусни звукa").intent == "unmute"


def test_parse_speed_and_adversarial_input():
    """2000 разбора на смесен вход под 2 s; 5000 символа враждебен низ – под 1 s."""
    import time
    samples = ["спри", "отвори ютуб", "усили звука на 80", "таймер за 1 час и 30 минути", "какво е времето утре",
               "Напиши: здравей", "затвори ли таба", "говори в дискорд", "кажи им в дискорд че идвам",
               "върни се след 5 минути", "иди на втората минута", "потърси рецепта за палачинки"]
    t0 = time.perf_counter()
    for i in range(2000):
        parse(samples[i % len(samples)], raw=samples[i % len(samples)])
    assert time.perf_counter() - t0 < 2.0
    for evil in ("спри " * 1000, "." * 5000, "отвори " + "а" * 4990, "напиши " + "ми " * 1650, "!" * 2500 + "?" * 2500):
        t0 = time.perf_counter()
        parse(evil, raw=evil)
        assert time.perf_counter() - t0 < 1.0, evil[:20]


@pytest.mark.parametrize("said,intent,args", [
    ("търсачката на youtube който се отворил вече в браузъра напиши еммануела", "youtube", {"query": "еммануела"}),
    ("в търсачката на ютуб напиши лофи музика", "youtube", {"query": "лофи музика"}),
    ("в търсачката напиши времето утре", "site_search", {"q": "времето утре"}),
    ("пусни първата песен", "yt_first", {}),
    ("пусни ми първото видео", "yt_first", {}),
    ("отвори първия клип", "yt_first", {}),
    ("напиши в търсачката лофи музика", "site_search", {"q": "лофи музика"}),
    ("отвори първия резултат", "open_result", {"n": 1}),
])
def test_search_box_any_word_order_and_first_song(said, intent, args):
    cmd = parse(said)
    assert cmd is not None and cmd.intent == intent, (said, cmd)
    for k, v in args.items():
        assert cmd.args.get(k) == v
