"""Търсене в браузъра с глас – песни, видеа в Ютуб, страници, четене – от изречението до действието.

Всичко е с фалшив браузър (нищо не се отваря наистина); проверява се какво би направила Сора."""

import pytest

from test_assistant import FakeBrowser, FakeLLM, make, text


class Web(FakeBrowser):
    """Фалшив браузър, който помни на коя страница е (за „първата песен“ и „напиши в търсачката“)."""

    def __init__(self):
        super().__init__()
        self.url = "about:blank"

    def current_url(self):
        return self.url

    def open(self, url=None):
        super().open(url)
        self.url = url or "https://www.google.com/"

    def search(self, q):
        self.url = "https://www.google.com/search?q=" + q
        return super().search(q)

    def youtube(self, q):
        super().youtube(q)
        self.url = "https://www.youtube.com/results?search_query=" + q

    def youtube_play_first(self):
        self.url = "https://www.youtube.com/watch?v=1"
        return super().youtube_play_first()


def run(*said, llm=None):
    a, sp, _ = make(llm=llm or FakeLLM(route={"action": "none"}), browser=Web())
    for s in said:
        text(a, "Сора, " + s)
    return a, sp


def calls(a, kind):
    return [c for c in a.browser.calls if c[0] == kind]


# ---------------------------------------------------------------- търсене в Гугъл

GOOGLE = [
    ("потърси рецепта за палачинки", "рецепта за палачинки"),
    ("потърси в гугъл времето в София утре", "времето в софия утре"),
    ("намери ми информация за черните дупки", "черните дупки"),
    ("провери курса на еврото", "курса на еврото"),
    ("гугълни най-добрите слушалки за игри", "най-добрите слушалки за игри"),
    ("потърси текста на песента Облаче ле бяло", "текста на песента облаче ле бяло"),
    ("намери кога е следващият мач на Левски", "кога е следващият мач на левски"),
    ("потърси в интернет как се прави баница", "как се прави баница"),
    ("потърси новини за Roblox", "новини за roblox"),
    ("моля те потърси разписание на влаковете София Пловдив", "разписание на влаковете софия пловдив"),
    ("потърси кой е Христо Ботев", "христо ботев"),
    ("търси евтини самолетни билети до Лондон", "евтини самолетни билети до лондон"),
]


@pytest.mark.parametrize("said,query", GOOGLE)
def test_google_search(said, query):
    a, sp = run(said)
    got = calls(a, "search")
    assert got and got[0][1].lower() == query, (said, a.browser.calls)
    assert not calls(a, "youtube") and not a.pc.calls
    assert any("Намерих" in s for s in sp.said)


# ---------------------------------------------------------------- Ютуб: песни и видеа

YOUTUBE = [
    ("пусни Емануела в ютуб", "емануела", True),
    ("пусни ми лофи музика в YouTube", "лофи музика", True),
    ("потърси смешни котки в ютуб", "смешни котки", False),
    ("намери ревю на RTX 5080 в youtube", "ревю на rtx 5080", False),
    ("потърси в ютуб как се връзва вратовръзка", "как се връзва вратовръзка", False),
    ("пусни в ютуб Metallica Nothing Else Matters", "metallica nothing else matters", True),
    ("в търсачката на ютуб напиши Емануела", "емануела", False),
    ("напиши в търсачката на ютуб народна музика", "народна музика", False),
    ("търсачката на YouTube, който се отворил вече в браузъра, напиши Еммануела", "еммануела", False),
    ("след като се отвори YouTube, напиши в търсачката Еммануела", "еммануела", False),
    ("в ютуб потърси трейлър на новия Спайдърмен", None, False),
]


@pytest.mark.parametrize("said,query,plays", YOUTUBE)
def test_youtube_search(said, query, plays):
    a, sp = run(said)
    got = calls(a, "youtube")
    if query is None:                       # непознат словоред → решава езиковият модел; важното: без писане
        assert not a.pc.calls
        return
    assert got and got[0][1].lower() == query, (said, a.browser.calls)
    assert bool(calls(a, "play_first")) is plays
    assert not any(c[0] == "type" for c in a.pc.calls), "не бива да пише на клавиатурата"


FIRST_SONG = [
    ("в търсачката на ютуб напиши Емануела и пусни първата песен", "емануела"),
    ("търсачката на YouTube, който се отворил вече в браузъра, напиши Еммануела и пусни първата песен", "еммануела"),
    ("искам да влезеш в YouTube, да напишеш в търсачката Емануела и да пуснеш първата песен", "емануела"),
    ("искам да вледиш в YouTube, да напишеш тарсачката Еммануела и да пусниш първата песен", "еммануела"),
    ("отвори ютуб, напиши в търсачката лофи музика и пусни първото видео", "лофи музика"),
    ("потърси Азис в ютуб и пусни първия клип", "азис"),
]


@pytest.mark.parametrize("said,query", FIRST_SONG)
def test_youtube_search_and_play_first(said, query):
    a, sp = run(said)
    got = calls(a, "youtube")
    assert got and got[-1][1].lower() == query, (said, a.browser.calls)
    assert calls(a, "play_first"), (said, a.browser.calls)
    assert a.browser.url.endswith("watch?v=1")
    assert not any(c[0] == "type" for c in a.pc.calls)
    assert not calls(a, "open_result"), "първата ПЕСЕН е видео в Ютуб, не резултат от Гугъл"


def test_first_song_right_after_a_youtube_search():
    a, sp = run("потърси Емануела в ютуб", "пусни първата песен")
    assert calls(a, "youtube") and calls(a, "play_first") and "Пускам първото видео." in sp.said


def test_first_song_outside_youtube_opens_first_result():
    a, sp = run("потърси рецепта за мусака", "пусни първото видео")
    assert ("open_result", 1) in a.browser.calls and not calls(a, "play_first")


def test_search_box_on_youtube_page_searches_youtube():
    a, sp = run("отвори ютуб", "напиши в търсачката Графа")
    assert calls(a, "youtube") and calls(a, "youtube")[0][1].lower() == "графа"


def test_search_box_elsewhere_searches_google():
    a, sp = run("напиши в търсачката времето утре")
    assert calls(a, "search") and calls(a, "search")[0][1].lower() == "времето утре"


# ---------------------------------------------------------------- отваряне на страници

SITES = [
    ("отвори ютуб", "https://www.youtube.com"),
    ("отвори уикипедия", "https://bg.wikipedia.org"),
    ("влез в пощата", "https://mail.google.com"),
    ("отвори github", "https://github.com"),
    ("отвори сайта bnr.bg", "https://bnr.bg"),
    ("иди в роблокс", "https://www.roblox.com"),
    ("отвори преводача", "https://translate.google.com"),
    ("сега искам да отвориш YouTube", "https://www.youtube.com"),
    ("можеш ли да отвориш фейсбук", "https://www.facebook.com"),
    ("искам да влезеш в ютуб", "https://www.youtube.com"),
]


@pytest.mark.parametrize("said,url", SITES)
def test_open_site(said, url):
    a, sp = run(said)
    assert ("open", url) in a.browser.calls, (said, a.browser.calls)


def test_open_browser_then_site_in_one_sentence():
    a, sp = run("отвори браузъра и отвори ютуб")
    assert ("open", None) in a.browser.calls and ("open", "https://www.youtube.com") in a.browser.calls


# ---------------------------------------------------------------- резултати и четене

def test_search_open_second_and_read():
    a, sp = run("потърси рецепта за палачинки", "отвори втория резултат", "прочети статията")
    assert ("open_result", 2) in a.browser.calls and ("read",) in a.browser.calls
    assert any("брашно" in s for s in sp.said)


def test_read_first_result_directly():
    a, sp = run("потърси палачинки", "прочети първия резултат")
    assert ("open_result", 1) in a.browser.calls and ("read",) in a.browser.calls


@pytest.mark.parametrize("said", ["прочети статията", "прочети страницата", "прочети ми го", "чети",
                                  "прочети това на глас"])
def test_read_current_page(said):
    a, sp = run("потърси палачинки", said)
    assert ("read",) in a.browser.calls and any("брашно" in s for s in sp.said)


@pytest.mark.parametrize("said", ["обобщи статията", "обобщи страницата", "за какво става въпрос", "разкажи накратко"])
def test_summarize_current_page(said):
    a, sp = run("потърси палачинки", said)
    assert ("read",) in a.browser.calls and sp.said[-1].startswith("Кратко:")


def test_search_and_open_first_in_one_sentence():
    a, sp = run("потърси рецепта за баница и отвори първия резултат")
    assert calls(a, "search") and ("open_result", 1) in a.browser.calls


def test_search_then_read_first_in_one_sentence():
    a, sp = run("потърси рецепта за баница, после прочети първия резултат")
    assert calls(a, "search") and ("open_result", 1) in a.browser.calls and ("read",) in a.browser.calls


def test_read_without_page_says_so():
    a, sp = run("прочети статията")
    assert "Няма отворена страница" in sp.said[-1]


def test_stop_while_reading():
    a, sp = run("потърси палачинки", "прочети статията", "стоп")
    assert sp.stopped >= 1


@pytest.mark.parametrize("said,direction", [("надолу", "down"), ("скролни нагоре", "up"), ("най-долу", "bottom")])
def test_scroll_while_reading(said, direction):
    a, sp = run("потърси палачинки", said)
    assert ("scroll", direction) in a.browser.calls


def test_back_and_forward():
    a, sp = run("потърси палачинки", "назад", "напред", "презареди")
    assert ("back",) in a.browser.calls and ("forward",) in a.browser.calls and ("reload",) in a.browser.calls


def test_dictation_is_not_split_into_commands():
    """«напиши …, отвори …» е един текст за писане, не две команди."""
    a, sp = run("напиши Здравей, отвори вратата и пусни котката")
    typed = [c for c in a.pc.calls if c[0] == "type"]
    assert typed and "отвори вратата" in typed[0][1] and not a.browser.calls


@pytest.mark.parametrize("said,call", [
    ("Утвори браузера", ("open", None)),
    ("Сега отворе YouTube", ("open", "https://www.youtube.com")),
    ("отвари ютуб", ("open", "https://www.youtube.com")),
])
def test_misheard_open_is_understood_without_the_model(said, call):
    """Whisper често пише «утвори/отворе» – това пак е «отвори» и не чака езиковия модел."""
    llm = FakeLLM(route={"action": "none"})
    a, sp = run(said, llm=llm)
    assert call in a.browser.calls and llm.routed == []


@pytest.mark.parametrize("said,query", [
    ("сега в търсачката на YouTube напиша Еммануела", "еммануела"),
    ("в търсачката на ютуб напишеш Графа", "графа"),
    ("в търсачката на ютуб потърся народна музика", "народна музика"),
])
def test_search_box_with_any_verb_form(said, query):
    a, sp = run(said)
    got = calls(a, "youtube")
    assert got and got[0][1].lower() == query and not a.pc.calls


def test_question_about_search_box_is_not_a_search():
    """«Може ли да пишеш в търсачката на YouTube?» е въпрос – не се търси „на youtube“."""
    a, sp = run("може ли да пишеш търсачката на YouTube?", llm=FakeLLM(route={"action": "chat", "reply": "Да."}))
    assert not calls(a, "search") and not calls(a, "youtube")


@pytest.mark.parametrize("garbage,action,q", [
    ("Суша шлеме", "search", "Суша шлеме"),
    ("Слешно", "open_app", "Слешно"),
    ("Маля ку ако тигу казе", "type", "тигу казе"),
    ("ами то така де", "youtube", "така"),
])
def test_model_cannot_act_on_garbage(garbage, action, q):
    """Грешно чуто изречение: моделът може да „познае“ действие, но без ясна дума за него не се изпълнява."""
    a, sp = run(garbage, llm=FakeLLM(route={"action": action, "query": q}))
    assert not a.browser.calls and not a.pc.calls and not a.apps.launched


def test_model_type_in_search_box_becomes_search():
    a, sp = run("ей там в търсачката на ютуб едно Емануела ми трябва",
                llm=FakeLLM(route={"action": "type", "query": "Емануела"}))
    assert calls(a, "youtube") and not a.pc.calls


# ---------------------------------------------------------------- истинска сесия (16.12.2026): точно както ги чу микрофонът

def test_real_session_open_browser():
    a, sp = run("Отвори браузера.")
    assert ("open", None) in a.browser.calls


@pytest.mark.parametrize("said", [
    "Отвори ми хром, отделно не в Brave.",
    "отвори хром отделно",
    "пусни ми Chrome, не в брейв",
    "отвори гугъл хром в отделен прозорец",
])
def test_real_session_pick_chrome_not_brave(said):
    a, sp = run(said)
    assert a.handled and a.handled[-1].intent == "browser_pick" and a.handled[-1].args["which"] == "chrome"
    assert a.cfg["sites_in"] == "own" and ("open", None) in a.browser.calls


@pytest.mark.parametrize("said", ["отвори брейв, не в хром", "пусни Brave отделно", "отвори ми брейв а не хром"])
def test_pick_brave(said):
    a, sp = run(said)
    assert a.handled[-1].intent == "browser_pick" and a.handled[-1].args["which"] == "brave"
    assert a.cfg["sites_in"] == "brave"


def test_real_session_then_youtube_goes_to_the_picked_browser():
    a, sp = run("Отвори ми хром, отделно не в Brave.", "Сега отвори YouTube.")
    assert ("open", "https://www.youtube.com") in a.browser.calls


@pytest.mark.parametrize("said,query", [
    ("сега в YouTube искам да напиша Еммануела в търтачката и да пусниш първата песен!", "еммануела"),
    ("в ютуб напиши Графа в търсачката и пусни първото видео", "графа"),
    ("искам да напишеш лофи музика в търсачката на ютуб и да пуснеш първата песен", "лофи музика"),
])
def test_real_session_search_box_after_the_query_and_first_song(said, query):
    a, sp = run(said)
    got = calls(a, "youtube")
    assert got and got[-1][1].lower() == query, (said, a.browser.calls)
    assert calls(a, "play_first") and not a.pc.calls


def test_whole_real_session_in_order():
    a, sp = run("Отвори браузера.", "Отвори ми хром, отделно не в Brave.", "Сега отвори YouTube.",
                "сега в YouTube искам да напиша Еммануела в търтачката и да пусниш първата песен!")
    kinds = [c[0] for c in a.browser.calls]
    assert kinds.count("open") >= 3 and "youtube" in kinds and "play_first" in kinds
    assert a.browser.url.endswith("watch?v=1") and not a.pc.calls


@pytest.mark.parametrize("said", ["напиши нещо в търсачката", "напиши го в търсачката"])
def test_vague_query_before_search_box_is_not_searched(said):
    a, sp = run(said)
    assert not calls(a, "search") and not calls(a, "youtube")
