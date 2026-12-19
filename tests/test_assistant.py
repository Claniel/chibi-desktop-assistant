"""Диригентът с фалшиви части: цели разговори без микрофон, модел и браузър."""

import time

import numpy as np
import pytest

from pixie.assistant import Assistant
from pixie.config import DEFAULTS


class FakeSpeaker:
    def __init__(self):
        self.said = []
        self.mic = []
        self.speaking = False
        self.volume = 0.9
        self.stopped = 0

        class E:
            speed = 1.0
        self.engine = E()

    mic_available = True

    def say(self, text, to_mic=False):
        self.said.append(text)
        if to_mic:
            self.mic.append(text)

    def stop(self):
        self.stopped += 1

    def wait(self, timeout=0):
        pass


class FakeSTT:
    """Аудиото е масив, чийто първи елемент е индекс в списъка с фрази."""

    def __init__(self, phrases):
        self.phrases = phrases
        self.calls = 0

    def transcribe(self, audio, beam=1, language=None):
        self.calls += 1
        return self.phrases[int(audio[0])]


class FakeLLM:
    def __init__(self, route=None, answer="Аз съм Сора и обичам облаци."):
        self.route_result = route or {"action": "chat"}
        self.answer = answer
        self.history_seen = None
        self.routed = []

    def route(self, said, context=""):
        self.routed.append((said, context))
        return dict(self.route_result)

    def chat_stream(self, history, max_tokens=300):
        self.history_seen = list(history)
        for s in self.answer.split(". "):
            yield s

    def summarize(self, text, max_tokens=220):
        return "Кратко: " + text[:20]


class FakeBrowser:
    def __init__(self, fail=False):
        self.calls = []
        self.results = []
        self.is_open = False
        self.fail = fail

    def current_url(self):
        return "https://example.com"

    def open(self, url=None):
        self.calls.append(("open", url))
        self.is_open = True

    def search(self, q):
        if self.fail:
            raise RuntimeError("мрежата падна")
        self.calls.append(("search", q))
        self.is_open = True
        self.results = [{"title": "Палачинки – рецепта", "url": "https://a.bg/1"},
                        {"title": "Още палачинки", "url": "https://b.bg/2"}]
        return self.results

    def youtube(self, q):
        self.calls.append(("youtube", q))
        self.is_open = True

    def youtube_play_first(self):
        self.calls.append(("play_first",))
        return True

    def open_result(self, n):
        self.calls.append(("open_result", n))
        if not self.results:
            return None
        return self.results[n - 1] if 0 < n <= len(self.results) else (self.results[-1] if n == -1 else None)

    def read_page(self):
        self.calls.append(("read",))
        return "Палачинки", "Смесете брашно, мляко и яйца. Изпечете на тиган. Сервирайте с мед. " * 5

    def scroll(self, d):
        self.calls.append(("scroll", d))

    def close(self):
        self.calls.append(("close",))
        self.is_open = False

    def back(self): self.calls.append(("back",))
    def forward(self): self.calls.append(("forward",))
    def reload(self): self.calls.append(("reload",))
    def new_tab(self): self.calls.append(("new_tab",))
    def close_tab(self): self.calls.append(("close_tab",))


class FakeApps:
    def __init__(self):
        self.launched = []

    def find(self, name):
        return {"name": "Discord", "id": "d"} if "дискорд" in name else None

    def launch(self, item):
        self.launched.append(item["name"])


class FakePC:
    def __init__(self):
        self.calls = []
        self.vol = 40

    def type_text(self, t): self.calls.append(("type", t))
    def press(self, k): self.calls.append(("press", k))
    def change_volume(self, d):
        self.vol = max(0, min(100, self.vol + d))
        return self.vol
    def set_volume(self, v):
        self.vol = v
        return v
    def set_mute(self, on): self.calls.append(("mute", on))
    def media(self, k): self.calls.append(("media", k))
    def close_app(self, n): return ["Discord"] if "дискорд" in n else []


class FakeUI:
    def __init__(self):
        self.events = []

    def state(self, s): self.events.append(("state", s))
    def bubble(self, t, w): self.events.append(("bubble", w, t))
    def side(self, s): self.events.append(("side", s))
    def visible(self, on): self.events.append(("visible", on))
    def quit(self): self.events.append(("quit",))


def make(phrases=(), llm=None, browser=None, **cfg):
    c = dict(DEFAULTS)
    c["wake_words"] = ["сора", "sora", "сорa", "сура", "сорра", "соро", "зора", "sorah", "soura"]
    c["name"] = "Сора"
    c.update(cfg)
    sp = FakeSpeaker()
    stt = FakeSTT(list(phrases))
    a = Assistant(c, sp, stt, stt, llm or FakeLLM(), browser or FakeBrowser(), FakeApps(), FakePC(), FakeUI())
    return a, sp, stt


def feed(a, *idx):
    for i in idx:
        a.on_phrase(np.array([i], dtype=np.float32))
        a.q.join()


def text(a, t, addressed=False):
    a.on_text(t, addressed)
    a.q.join()


def test_ignores_speech_without_name():
    a, sp, _ = make(["отвори ютуб", "днес е хубав ден"])
    feed(a, 0, 1)
    assert sp.said == []
    assert a.browser.calls == []


def test_name_plus_command():
    a, sp, _ = make(["Сора, отвори ютуб"])
    feed(a, 0)
    assert ("open", "https://www.youtube.com") in a.browser.calls
    assert any("Отварям" in s for s in sp.said)


def test_name_only_then_follow_up_without_name():
    a, sp, _ = make(["Сора?", "колко е часът"])
    feed(a, 0)
    assert sp.said == [] and ("bubble", "me", "Слушам…") in a.ui.events   # без глас – не губи началото
    feed(a, 1)
    assert "Часът е" in sp.said[-1]


def test_follow_up_window_expires():
    a, sp, _ = make(["Сора?", "колко е часът"], follow_up_s=0.05)
    feed(a, 0)
    a.awake_until = time.monotonic() - 1
    n = len(sp.said)
    feed(a, 1)
    assert len(sp.said) == n


def test_click_listens_without_name():
    a, sp, _ = make(["потърси рецепта за палачинки"])
    a.listen_now()
    feed(a, 0)
    assert ("search", "рецепта за палачинки") in a.browser.calls
    assert any("Първият е: Палачинки" in s for s in sp.said)


def test_search_then_open_second_result():
    a, sp, _ = make()
    text(a, "Сора, потърси рецепта за палачинки")
    text(a, "Сора, отвори втория резултат")
    assert ("open_result", 2) in a.browser.calls
    assert any("Още палачинки" in s for s in sp.said)


def test_open_result_without_search():
    a, sp, _ = make()
    text(a, "Сора, отвори първия резултат")
    assert "Нямам такъв резултат" in sp.said[-1]


def test_read_page_speaks_sentences():
    a, sp, _ = make()
    text(a, "Сора, потърси палачинки")
    text(a, "Сора, прочети първия резултат")
    assert ("read",) in a.browser.calls
    assert any("брашно" in s for s in sp.said)


def test_summarize_uses_llm():
    a, sp, _ = make()
    a.browser.is_open = True
    text(a, "Сора, обобщи статията")
    assert sp.said[-1].startswith("Кратко:")


def test_unknown_goes_to_router_then_chat_with_history():
    llm = FakeLLM()
    a, sp, _ = make(llm=llm)
    text(a, "Сора, кажи ми нещо за облаците")
    assert llm.routed and llm.routed[0][0] == "кажи ми нещо за облаците"
    assert llm.history_seen[-1] == {"role": "user", "content": "кажи ми нещо за облаците"}
    assert any("облаци" in s for s in sp.said)
    assert a.history[-1]["role"] == "assistant"


def test_router_search_action():
    llm = FakeLLM(route={"action": "search", "query": "рецепта мусака"})
    a, sp, _ = make(llm=llm)
    text(a, "Сора, а ще ми кажеш ли как се прави мусака")
    assert ("search", "рецепта мусака") in a.browser.calls


def test_router_open_app_action():
    llm = FakeLLM(route={"action": "open_app", "query": "дискорд"})
    a, sp, _ = make(llm=llm)
    text(a, "Сора, искам да си пиша с приятелите")
    assert a.apps.launched == ["Discord"]


def test_router_none_does_nothing():
    llm = FakeLLM(route={"action": "none"})
    a, sp, _ = make(llm=llm)
    text(a, "Сора, ъъъ мда")
    assert sp.said == []


def test_router_context_mentions_browser():
    llm = FakeLLM()
    a, sp, _ = make(llm=llm)
    a.browser.is_open = True
    text(a, "Сора, какво мислиш за това")
    assert "example.com" in llm.routed[0][1]


def test_type_keeps_original_text():
    a, sp, _ = make()
    text(a, "Сора, напиши Здравей, Мария!")
    assert ("type", "Здравей, Мария!") in a.pc.calls


def test_volume_commands():
    a, sp, _ = make()
    text(a, "Сора, усили звука с 20")
    assert a.pc.vol == 60 and "60 процента" in sp.said[-1]
    text(a, "Сора, звука на 15")
    assert a.pc.vol == 15


def test_sleep_mode_ignores_until_wake():
    a, sp, _ = make()
    text(a, "Сора, заспивай")
    assert a.sleeping
    n = len(sp.said)
    text(a, "Сора, отвори ютуб")
    assert len(sp.said) == n and not a.browser.calls
    text(a, "Сора, събуди се")
    assert not a.sleeping and "Събудих се" in sp.said[-1]


def test_stop_stops_speaker():
    a, sp, _ = make()
    text(a, "Сора, стоп")
    assert sp.stopped >= 1


def test_timer_fires():
    a, sp, _ = make()
    a.handle("сложи таймер за 1 секунди")
    a.handle("напомни ми след 1 секунди да пия вода")
    assert "Слагам таймер" in sp.said[0]
    time.sleep(1.6)
    assert "Времето изтече!" in sp.said
    assert "Напомняне: пия вода!" in sp.said
    a.handle("спри таймера")
    assert "Няма пуснати таймери" in sp.said[-1] or "Спрях" in sp.said[-1]


def test_side_and_hide_go_to_ui():
    a, sp, _ = make()
    text(a, "Сора, иди вляво")
    text(a, "Сора, скрий се")
    ev = a.ui.events
    assert ("side", "left") in ev and ("visible", False) in ev


def test_quit():
    a, sp, _ = make()
    text(a, "Сора, изключи се")
    assert ("quit",) in a.ui.events


def test_browser_error_is_reported_not_crash():
    a, sp, _ = make(browser=FakeBrowser(fail=True))
    text(a, "Сора, потърси рецепта за баница")     # („потърси нещо“ вече е твърде неясно и отива при модела)
    assert "Опа" in sp.said[-1]
    text(a, "Сора, колко е часът")       # продължава да работи
    assert "Часът е" in sp.said[-1]


def test_open_unknown_app_offers_search():
    a, sp, _ = make()
    text(a, "Сора, отвори фотошоп")
    assert "Не намерих програма" in sp.said[-1]


def test_open_app_and_close_app():
    a, sp, _ = make()
    text(a, "Сора, отвори дискорд")
    assert a.apps.launched == ["Discord"]
    text(a, "Сора, затвори дискорд")
    assert "Затворих Discord" in sp.said[-1]


def test_youtube_play():
    a, sp, _ = make()
    text(a, "Сора, пусни лофи музика в ютуб")
    assert ("youtube", "лофи музика") in a.browser.calls and ("play_first",) in a.browser.calls


def test_bubbles_show_both_sides():
    a, sp, _ = make()
    text(a, "Сора, колко е часът")
    kinds = [e[1] for e in a.ui.events if e[0] == "bubble"]
    assert "you" in kinds and "me" in kinds


def test_queue_does_not_grow_unbounded():
    a, sp, stt = make(["нещо"] * 10)
    for _ in range(20):
        a.on_phrase(np.array([0], dtype=np.float32))
    assert a.q.qsize() <= 5
    a.q.join()


def test_emoji_and_markdown_not_spoken():
    llm = FakeLLM(answer="**Здравей**! 😀 Аз съм Сора ✨")
    a, sp, _ = make(llm=llm)
    text(a, "Сора, здрасти")
    joined = " ".join(sp.said)
    assert "*" not in joined and "😀" not in joined and "✨" not in joined


@pytest.mark.parametrize("phrase", ["помощ", "какво можеш"])
def test_help(phrase):
    a, sp, _ = make()
    text(a, "Сора, " + phrase)
    assert "Гугъл" in sp.said[-1]


# ---------------------------------------------------------------- твоя Brave


class FakeBrave(FakeBrowser):
    def __init__(self):
        super().__init__()
        self.available = True
        self.vol = 70
        self.tabs_list = [{"id": 1, "title": "Lofi – YouTube", "url": "https://www.youtube.com/watch?v=1"},
                          {"id": 2, "title": "GitHub", "url": "https://github.com"}]

    def tabs(self):
        return self.tabs_list

    def go_tab(self, q):
        self.calls.append(("go_tab", q))
        return self.tabs_list[0] if q in ("ютуб", 1) else None

    def video_volume(self, level=None, delta=None):
        self.vol = max(0, min(100, level if level is not None else self.vol + delta))
        return self.vol, self.tabs_list[0]

    def video(self, action, seconds=0):
        self.calls.append(("video", action, seconds))
        return self.tabs_list[0]

    def close_tab(self, q=None):
        self.calls.append(("close_tab", q))
        return {"title": "GitHub"} if q else True


def make_brave(**cfg):
    a, sp, stt = make(**cfg)
    a.brave = FakeBrave()
    return a, sp


def test_sites_open_in_brave_when_connected():
    a, sp = make_brave()
    text(a, "Сора, отвори ютуб")
    assert ("open", "https://www.youtube.com") in a.brave.calls and a.browser.calls == []


def test_sites_fall_back_to_own_browser_when_not_connected():
    a, sp = make_brave()
    a.brave.available = False
    text(a, "Сора, отвори ютуб")
    assert ("open", "https://www.youtube.com") in a.browser.calls


def test_sites_in_own_setting():
    a, sp = make_brave(sites_in="own")
    text(a, "Сора, потърси палачинки")
    assert any(c[0] == "search" for c in a.browser.calls) and not any(c[0] == "search" for c in a.brave.calls)


def test_youtube_volume_percent():
    a, sp = make_brave()
    text(a, "Сора, намали ютуб на 30 процента")
    assert a.brave.vol == 30 and "Ютуб е на 30 процента" in sp.said[-1]
    text(a, "Сора, усили ютуб с 10")
    assert a.brave.vol == 40


def test_youtube_volume_without_brave_changes_system_for_relative():
    a, sp, _ = make()
    text(a, "Сора, намали ютуб")
    assert a.pc.vol == 25 and "общия звук" in sp.said[-1]
    text(a, "Сора, ютуб на 30")
    assert "Brave" in sp.said[-1]


def test_tab_switch_and_list():
    a, sp = make_brave()
    text(a, "Сора, отиди на таба с ютуб")
    assert ("go_tab", "ютуб") in a.brave.calls and "Lofi" in sp.said[-1]
    text(a, "Сора, отиди на таба с фейсбук")
    assert "Не намирам" in sp.said[-1]
    text(a, "Сора, кои табове са отворени")
    assert "2 таба" in sp.said[-1] and "GitHub" in sp.said[-1]


def test_media_goes_to_youtube_in_brave():
    a, sp = make_brave()
    text(a, "Сора, пауза")
    text(a, "Сора, превърти напред 30 секунди")
    assert ("video", "pause", 0) in a.brave.calls and ("video", "seek", 30) in a.brave.calls
    assert ("media", "pause") not in a.pc.calls


def test_media_keys_without_brave():
    a, sp, _ = make()
    text(a, "Сора, пауза")
    assert ("media", "pause") in a.pc.calls


def test_close_named_tab_in_brave():
    a, sp = make_brave()
    text(a, "Сора, затвори таба с гитхъб")
    assert ("close_tab", "гитхъб") in a.brave.calls and "Затворих GitHub" in sp.said[-1]


def test_brave_is_never_closed():
    a, sp = make_brave()
    text(a, "Сора, затвори браузъра")
    assert "не го затварям" in sp.said[-1]


def test_monitor_command_reaches_ui():
    a, sp, _ = make()
    a.ui.monitor = lambda w: a.ui.events.append(("monitor", w))
    text(a, "Сора, иди на другия монитор")
    assert ("monitor", "next") in a.ui.events


def test_follow_up_window_starts_when_speech_ends():
    a, sp, _ = make(["Сора, кажи ми нещо", "а ти какво мислиш"], follow_up_s=5)
    feed(a, 0)
    a.awake_until = time.monotonic() - 1        # дългият ѝ отговор „изяде“ прозореца
    a.speech_ended()                            # но тя току-що спря да говори
    feed(a, 1)
    assert a.llm.routed[-1][0] == "а ти какво мислиш"


def test_speech_ended_without_conversation_does_not_listen():
    a, sp, _ = make()
    a.speech_ended()
    assert a.awake_until < time.monotonic()


def test_chat_answer_is_capped_to_two_sentences():
    llm = FakeLLM(answer="Едно. Две. Три. Четири. Пет")
    a, sp, _ = make(llm=llm)
    text(a, "Сора, какво мислиш за облаците")
    assert a.history[-1]["content"] == "Едно Две"


def test_chat_longer_when_asked():
    llm = FakeLLM(answer="Едно. Две. Три. Четири. Пет")
    a, sp, _ = make(llm=llm)
    text(a, "Сора, разкажи ми подробно за облаците")
    assert a.history[-1]["content"].count(" ") >= 3



# ---------------------------------------------------------------- говорене в микрофона (Discord)


def test_mic_say_literal_keeps_text():
    a, sp, _ = make()
    a.on_text("Сора, кажи в Дискорд: Здравейте на всички!", False)
    a.q.join()
    assert sp.mic == ["Здравейте на всички!"]


def test_mic_say_generates_joke():
    llm = FakeLLM(answer="Защо програмистите обичат тъмното. Защото светлината привлича бъгове")
    a, sp, _ = make(llm=llm)
    text(a, "Сора, кажи им виц")
    assert sp.mic and "програмистите" in sp.mic[0]
    assert "Приятелите ми" in llm.history_seen[-1]["content"]


def test_mic_mode_on_off():
    a, sp, _ = make()
    text(a, "Сора, говори в дискорд")
    assert a.mic_mode
    text(a, "Сора, колко е часът")
    assert any("Часът е" in m for m in sp.mic)
    text(a, "Сора, спри да говориш в дискорд")
    assert not a.mic_mode
    n = len(sp.mic)
    text(a, "Сора, колко е часът")
    assert len(sp.mic) == n


def test_mic_say_without_cable():
    a, sp, _ = make()
    sp.mic_available = False
    text(a, "Сора, кажи им чао")
    assert sp.mic == [] and "VB-CABLE" in sp.said[-1]


# ---------------------------------------------------------------- Discord: отворени програми и съобщения


class DiscordPC(FakePC):
    def __init__(self, running=True, foreground_ok=True):
        super().__init__()
        self.running = running
        self.fg = None
        self.foreground_ok = foreground_ok

    def focus_app(self, name):
        if self.running and "дискорд" in name or (self.running and "discord" in name.lower()):
            self.fg = 77 if self.foreground_ok else None
            return 77, "Discord"
        return None

    def wait_for_app(self, name, timeout=12):
        self.running = True
        return self.focus_app(name)

    def is_foreground(self, hwnd):
        return self.fg == hwnd

    def focus_window(self, hwnd):
        self.fg = hwnd if self.foreground_ok else None
        return self.fg == hwnd


def make_discord(**kw):
    a, sp, _ = make()
    a.pc = DiscordPC(**kw)
    return a, sp


def test_open_app_already_running_is_not_launched_again():
    a, sp = make_discord()
    text(a, "Сора, отвори дискорд")
    assert a.apps.launched == [] and "вече е отворен" in sp.said[-1]


def test_discord_message_typed_then_sent_on_yes():
    a, sp = make_discord()
    a.on_text("Сора, пиши на Иван в Дискорд: Здравей, как си?", False)
    a.q.join()
    calls = a.pc.calls
    assert ("press", "Control+k") in calls and ("type", "иван") in calls and ("type", "Здравей, как си?") in calls
    assert ("press", "Enter") in calls                    # само за избора на разговор
    n_enter = calls.count(("press", "Enter"))
    assert "Да го пратя ли" in sp.said[-1]
    a.listen_now()
    text(a, "да", addressed=True)
    assert a.pc.calls.count(("press", "Enter")) == n_enter + 1 and "Пратих" in sp.said[-1]


def test_discord_message_cancel_on_no():
    a, sp = make_discord()
    text(a, "Сора, отговори му в дискорд че идвам")
    assert ("type", "идвам") in a.pc.calls and not any(c == ("press", "Control+k") for c in a.pc.calls)
    text(a, "не", addressed=True)
    assert ("press", "Control+a") in a.pc.calls and "изтрих" in sp.said[-1]


def test_discord_message_not_sent_if_something_else_said():
    a, sp = make_discord()
    text(a, "Сора, отговори му в дискорд че идвам")
    enters = a.pc.calls.count(("press", "Enter"))
    text(a, "колко е часът", addressed=True)
    assert a.pending is None and a.pc.calls.count(("press", "Enter")) == enters


def test_discord_message_not_sent_if_discord_lost_focus():
    a, sp = make_discord()
    text(a, "Сора, отговори му в дискорд че идвам")
    a.pc.foreground_ok = False
    a.pc.fg = None
    enters = a.pc.calls.count(("press", "Enter"))
    text(a, "да", addressed=True)
    assert a.pc.calls.count(("press", "Enter")) == enters and "не пратих" in sp.said[-1]


def test_discord_message_expires():
    a, sp = make_discord()
    text(a, "Сора, отговори му в дискорд че идвам")
    a.pending["until"] = time.monotonic() - 1
    enters = a.pc.calls.count(("press", "Enter"))
    text(a, "да", addressed=True)
    assert a.pc.calls.count(("press", "Enter")) == enters


def test_voice_who(monkeypatch):
    from pixie import discord_ui
    monkeypatch.setattr(discord_ui, "current_voice", lambda me="": {
        "connected": True, "server": "GameNight Network", "channel": "︳🎮⭐", "members": ["Sam", "Ivan"]})
    a, sp, _ = make()
    text(a, "Сора, с кого говоря")
    assert sp.said[-1] == "Говориш във войс канал в Гейм Найт Нетуорк с Сам и Иван."     # на кирилица – за гласа


def test_voice_who_leaves_out_activities_and_decorations(monkeypatch):
    from pixie import discord_ui
    names = ["Лоби, Voice call active",
             "Лоби (voice channel), Alex, xX_Shadow_Xx, Active activities in Лоби channel: Rocket League, Spotify",
             "In voice (Лоби)"]
    monkeypatch.setattr(discord_ui, "read_names", lambda *a, **k: names)
    a, sp, _ = make()
    text(a, "Сора, с кого говоря")
    said = sp.said[-1]
    assert "Алекс" in said and "Шадоу" in said
    assert "Spotify" not in said and "League" not in said and "Лийг" not in said


def test_voice_who_in_english_keeps_latin_names(monkeypatch):
    from pixie import discord_ui, i18n
    monkeypatch.setattr(discord_ui, "current_voice", lambda me="": {
        "connected": True, "server": "", "channel": "Lobby", "members": ["DarkWolf", "Sam_99"]})
    a, sp, _ = make()
    i18n.set_language("en")
    try:
        text(a, "Сора, с кого говоря")
        assert "Dark Wolf" in sp.said[-1] and "Sam" in sp.said[-1] and "99" not in sp.said[-1]
    finally:
        i18n.set_language("bg")


def test_voice_who_not_connected(monkeypatch):
    from pixie import discord_ui
    monkeypatch.setattr(discord_ui, "current_voice", lambda me="": {"connected": False})
    a, sp, _ = make()
    text(a, "Сора, в кой войс съм")
    assert "Не виждам" in sp.said[-1]


def test_router_none_pouts_silently():
    llm = FakeLLM(route={"action": "none"})
    a, sp, _ = make(llm=llm)
    text(a, "Сора, глобус зелено тичам")      # думи без смисъл стигат до модела; само «ъъъ ммм» се пропуска тихо
    assert sp.said == [] and ("state", "pout") in a.ui.events and ("bubble", "me", "Не разбрах…") in a.ui.events


def test_router_mic_say_strips_instruction():
    llm = FakeLLM(route={"action": "mic_say", "query": "Кажи на момчетата че идвам след малко"})
    a, sp, _ = make(llm=llm)
    text(a, "Сора, ей трябва някак да им се каже че идвам")      # без „каж…“ в изречението не говори в микрофона
    assert sp.mic == ["идвам след малко"]



def test_compound_command_runs_both():
    a, sp, _ = make()
    text(a, "Сора, отвори браузъра и отвори ютуб")
    assert ("open", None) in a.browser.calls and ("open", "https://www.youtube.com") in a.browser.calls


def test_search_bar_uses_youtube_when_on_youtube():
    a, sp, _ = make()
    a.browser.current_url = lambda: "https://www.youtube.com/watch?v=1"
    a.browser.is_open = True
    text(a, "Сора, напиши в търсачката лофи")
    assert ("youtube", "лофи") in a.browser.calls


def test_search_bar_uses_google_elsewhere():
    a, sp, _ = make()
    text(a, "Сора, напиши в търсачката лофи")
    assert ("search", "лофи") in a.browser.calls


def test_router_type_ignores_ui_words():
    llm = FakeLLM(route={"action": "type", "query": "трасачката"})
    a, sp, _ = make(llm=llm)
    text(a, "Сора, сега искам трасачката да напишеш")
    assert not any(c[0] == "type" for c in a.pc.calls)


@pytest.mark.parametrize("fragment", ["и...", "ами", "ъъъ", "и", "а, да", "но"])
def test_unfinished_fragment_is_ignored_not_routed(fragment):
    """«и…» след команда не е молба: моделът не се пита и нищо не се изпълнява втори път."""
    llm = FakeLLM(route={"action": "browser_open"})
    a, sp, _ = make(llm=llm)
    a.on_text(fragment, True)
    a.q.join()
    assert llm.routed == [] and a.browser.calls == [] and sp.said == []


def test_youtube_search_box_then_first_song():
    """«В търсачката на Ютуб… напиши X и пусни първата песен» → търсене в Ютуб + първото видео, без писане."""
    a, sp, _ = make()
    a.browser.current_url = lambda: "https://www.youtube.com/results?search_query=x"
    text(a, "Сора, търсачката на YouTube, който се отворил вече в браузъра, напиши Еммануела и пусни първата песен")
    assert ("youtube", "еммануела") in a.browser.calls and ("play_first",) in a.browser.calls
    assert not any(c[0] == "type" for c in a.pc.calls)


def test_hide_command_peeks_when_the_ui_can():
    a, sp, _ = make()
    a.ui.peek = lambda on: a.ui.events.append(("peek", on))
    text(a, "Сора, скрий се")
    assert ("peek", True) in a.ui.events and ("visible", False) not in a.ui.events
    text(a, "Сора, покажи се")
    assert ("visible", True) in a.ui.events
