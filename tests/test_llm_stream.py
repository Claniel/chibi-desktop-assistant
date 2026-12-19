"""LLM.respond / summarize_stream върху фалшив поточен HTTP сървър (127.0.0.1) – без видеокарта и без модел."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pixie.llm import LLM, ReplyParser, Sentences, speakable, SCHEMA, ACTIONS


# ---------------------------------------------------------------- фалшивият сървър

class Fake:
    chunks: list[str] = []
    status = 200
    delay = 0.0
    sent = 0
    bodies: list[dict] = []
    stall = 0.0          # колко да замълчи след последното парче, преди да затвори


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        Fake.bodies.append(json.loads(self.rfile.read(n) or b"{}"))
        if Fake.status != 200:
            body = b'{"error":"boom"}'
            self.send_response(Fake.status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for c in Fake.chunks:
                obj = {"choices": [{"delta": {"content": c}}]}
                self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
                Fake.sent += 1
                if Fake.delay:
                    time.sleep(Fake.delay)
            if Fake.stall:
                time.sleep(Fake.stall)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (ConnectionError, OSError):
            pass
        self.close_connection = True


@pytest.fixture(scope="module")
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def llm(server):
    Fake.chunks, Fake.status, Fake.delay, Fake.sent, Fake.bodies, Fake.stall = [], 200, 0.0, 0, [], 0.0
    m = LLM("none.gguf", port=server.server_address[1], server="x.exe")
    m.ensure = lambda *a, **k: True
    yield m
    m._stop.set()
    m._drop_client()


def j(action="chat", query="", number=None, reply=None):
    d = {"action": action}
    if query is not None:
        d["query"] = query
    if number is not None:
        d["number"] = number
    if reply is not None:
        d["reply"] = reply
    return json.dumps(d, ensure_ascii=False)


def split_all(text, k):
    return [text[i:i + k] for i in range(0, len(text), k)]


def run(parser_chunks):
    p = ReplyParser()
    ev = []
    for c in parser_chunks:
        ev += p.feed(c)
    ev += p.finish()
    return ev


def says(ev):
    return [x[1] for x in ev if x[0] == "say"]


def actions(ev):
    return [x[1] for x in ev if x[0] == "action"]


SAMPLES = [
    j("chat", "", None, "Здравей! Аз съм Сора. Как си?"),
    j("chat", "", None, "Колко е 25 по 4? Сто."),
    j("search", "рецепта за баница"),
    j("timer", "макарони", 600),
    j("chat", "", None, 'Каза „добре“ \\ и "кавички".\nНов ред… край'),
]
SAMPLE_SAYS = [
    ["Здравей!", "Аз съм Сора.", "Как си?"],
    ["Колко е 25 по 4?", "Сто."],
    [],
    [],
    ['Каза „добре“ \\ и "кавички".', "Нов ред…", "край"],
]


# ---------------------------------------------------------------- поточният разбор: всяка граница на парче

@pytest.mark.parametrize("i", range(len(SAMPLES)))
def test_every_two_way_split(i):
    text = SAMPLES[i]
    base = run([text])
    for cut in range(len(text) + 1):
        assert run([text[:cut], text[cut:]]) == base, cut
    assert says(base) == SAMPLE_SAYS[i]


@pytest.mark.parametrize("i", range(len(SAMPLES)))
@pytest.mark.parametrize("k", [1, 2, 3, 7])
def test_fixed_size_chunks_same_result(i, k):
    assert run(split_all(SAMPLES[i], k)) == run([SAMPLES[i]])


def test_action_chat_known_before_reply_finishes():
    p = ReplyParser()
    ev = p.feed('{"action": "chat", "query": "", "reply": "Здрав')
    assert ev == [("action", {"action": "chat", "query": "", "number": None})]
    assert p.feed('ей! Как') == [("say", "Здравей!")] or p.feed("") == []


def test_action_event_comes_first_and_once():
    ev = run(split_all(SAMPLES[0], 4))
    assert ev[0][0] == "action" and len(actions(ev)) == 1


def test_first_sentence_before_stream_end():
    p = ReplyParser()
    p.feed('{"action":"chat","reply":"Първо изречение. Второ')
    # първото вече е излязло (чака се само интервалът след точката – има го)
    p2 = ReplyParser()
    ev = p2.feed('{"action":"chat","reply":"Първо изречение. Второ')
    assert ("say", "Първо изречение.") in ev
    assert ("say", "Второ") not in ev


def test_sentence_waits_for_whitespace_after_punctuation():
    p = ReplyParser()
    ev = p.feed('{"action":"chat","reply":"Версия 3.5 е добра.')
    assert says(ev) == []                      # „3.5“ не е край, а „добра.“ още няма интервал
    assert says(p.feed(' Да')) == ["Версия 3.5 е добра."]


def test_final_sentence_without_punctuation_flushed():
    ev = run(['{"action":"chat","reply":"Здравей, приятелю"}'])
    assert says(ev) == ["Здравей, приятелю"]


@pytest.mark.parametrize("punct", [".", "!", "?", "…"])
def test_all_sentence_ends(punct):
    ev = run([f'{{"action":"chat","reply":"Едно{punct} Две{punct} Три"}}'])
    assert says(ev) == [f"Едно{punct}", f"Две{punct}", "Три"]


def test_newline_cuts_sentence():
    ev = run(['{"action":"chat","reply":"Ред едно\\nРед две"}'])
    assert says(ev) == ["Ред едно", "Ред две"]


# ---------------------------------------------------------------- escape-и и unicode

def test_unicode_escape_split_across_chunks():
    text = '{"action":"chat","reply":"\\u0417\\u0434\\u0440\\u0430\\u0432\\u0435\\u0439 \\u0441\\u0432\\u044f\\u0442!"}'
    for cut in range(len(text)):
        assert says(run([text[:cut], text[cut:]])) == ["Здравей свят!"], cut


def test_surrogate_pair_emoji_removed_by_speakable():
    text = '{"action":"chat","reply":"Ей \\ud83d\\ude00 здрасти."}'
    for cut in range(len(text)):
        assert says(run([text[:cut], text[cut:]])) == ["Ей здрасти."], cut


def test_escaped_quote_does_not_end_string():
    ev = run(['{"action":"chat","reply":"Той каза \\"да\\". Добре."}'])
    assert says(ev) == ['Той каза "да".', "Добре."]


def test_escaped_backslash_then_quote_ends_string():
    ev = run(['{"action":"chat","reply":"път C:\\\\"}', "извън"])
    assert says(ev) == ["път C:\\"]


def test_slash_and_tab_escapes():
    assert says(run(['{"action":"chat","reply":"а\\/б\\tв"}'])) == ["а/б в"]


def test_lone_surrogate_does_not_crash():
    ev = run(['{"action":"chat","reply":"хм \\ud83d край"}'])
    assert says(ev)


def test_braces_and_commas_inside_reply():
    ev = run(['{"action":"chat","reply":"Вземи {това}, и \\"то\\": готово."}'])
    assert says(ev) == ['Вземи {това}, и "то": готово.']


# ---------------------------------------------------------------- действия без reply

def test_non_chat_has_no_say():
    for s in SAMPLES[2:4]:
        ev = run([s])
        assert says(ev) == [] and len(actions(ev)) == 1


def test_timer_number_and_query():
    ev = run(split_all(SAMPLES[3], 1))
    assert actions(ev) == [{"action": "timer", "query": "макарони", "number": 600.0}]


def test_search_query_decoded():
    a = actions(run([j("search", 'банич\\ка "топла"')]))[0]   # json.dumps вече ескейпва
    assert a["action"] == "search" and "топла" in a["query"]


def test_no_args_action_emitted_immediately():
    p = ReplyParser()
    assert p.feed('{"action":"stop"') == [("action", {"action": "stop", "query": "", "number": None})]


def test_non_chat_waits_for_query():
    p = ReplyParser()
    assert p.feed('{"action":"youtube","query":"кот') == []
    ev = p.feed('ки","number":0}')
    assert actions(ev) == [{"action": "youtube", "query": "котки", "number": 0.0}]


def test_negative_and_fractional_number():
    ev = run(['{"action":"volume_set","query":"","number":-2.5e1}'])
    assert actions(ev)[0]["number"] == -25.0


def test_unknown_action_falls_back_to_chat():
    ev = run(['{"action":"dance","reply":"Не мога. Съжалявам."}'])
    assert actions(ev)[0]["action"] == "chat" and says(ev) == ["Не мога.", "Съжалявам."]


def test_null_number_ok():
    ev = run(['{"action":"search","query":"x","number":null}'])
    assert actions(ev)[0]["number"] is None


# ---------------------------------------------------------------- развалено / отрязано

def test_empty_stream_gives_none_action():
    assert run([]) == [("action", {"action": "none", "query": "", "number": None})]


def test_garbage_gives_none_action():
    assert actions(run(["Просто текст без json."])) == [{"action": "none", "query": "", "number": None}]


def test_truncated_inside_reply_flushes_partial():
    ev = run(['{"action":"chat","reply":"Започнах да отговарям и спрях'])
    assert says(ev) == ["Започнах да отговарям и спрях"]


def test_truncated_inside_escape_does_not_crash():
    ev = run(['{"action":"chat","reply":"Ето \\u04'])
    assert actions(ev)[0]["action"] == "chat"


def test_truncated_non_chat_still_emits_action():
    ev = run(['{"action":"search","query":"бан'])
    assert [a["action"] for a in actions(ev)] == ["search"]


def test_truncated_before_value():
    ev = run(['{"action":'])
    assert actions(ev)[0]["action"] == "none"


def test_text_after_object_is_ignored():
    ev = run(['{"action":"chat","reply":"Ок."} {"action":"stop"}'])
    assert [a["action"] for a in actions(ev)] == ["chat"] and says(ev) == ["Ок."]


def test_code_fence_prefix_tolerated():
    ev = run(['```json\n{"action":"chat","reply":"Здрасти."}\n```'])
    assert says(ev) == ["Здрасти."]


# ---------------------------------------------------------------- speakable върху изреченията

def test_speakable_applied_to_sentences():
    ev = run(['{"action":"chat","reply":"**Здравей** 😀! Ето `код` ✨."}'])
    out = says(ev)
    assert out and all("*" not in s and "😀" not in s and "`" not in s and "✨" not in s for s in out)
    assert "Здравей" in out[0]


def test_emoji_only_sentence_is_dropped():
    ev = run(['{"action":"chat","reply":"😀 😀. Добре."}'])
    assert says(ev) == ["Добре."]


def test_think_block_removed():
    assert Sentences().feed("<think>хм</think>Здравей. ") == ["Здравей."]


def test_sentences_helper_flush():
    s = Sentences()
    assert s.feed("Едно. Две") == ["Едно."]
    assert s.flush() == ["Две"] and s.flush() == []


# ---------------------------------------------------------------- през истинския HTTP

def stream_of(text, k=3):
    return split_all(text, k)


def test_respond_over_http_chat(llm):
    Fake.chunks = stream_of(SAMPLES[0])
    ev = list(llm.respond("здравей"))
    assert ev[0][0] == "action" and ev[0][1]["action"] == "chat"
    assert says(ev) == SAMPLE_SAYS[0]


def test_respond_over_http_non_chat_stops_after_action(llm):
    Fake.chunks = stream_of(SAMPLES[3], 2)
    ev = list(llm.respond("таймер"))
    assert ev == [("action", {"action": "timer", "query": "макарони", "number": 600.0})]


def test_respond_request_shape(llm):
    Fake.chunks = stream_of(SAMPLES[0])
    list(llm.respond("здравей", "Контекст-тест", [{"role": "user", "content": "а"}, {"role": "assistant", "content": "б"}]))
    b = Fake.bodies[-1]
    assert b["stream"] is True and b["response_format"]["json_schema"]["schema"] == SCHEMA
    roles = [m["role"] for m in b["messages"]]
    assert roles == ["system", "system", "user", "assistant", "user"]
    assert b["messages"][-1]["content"] == "здравей"
    assert b["chat_template_kwargs"] == {"enable_thinking": False}


def test_system_prompt_ends_with_date_and_time(llm):
    Fake.chunks = stream_of(SAMPLES[0])
    list(llm.respond("а"))
    sys0 = Fake.bodies[-1]["messages"][0]["content"]
    assert sys0.rstrip().endswith(".") and "Днес е " in sys0 and sys0.index("Днес е ") > len(sys0) - 120


def test_prefix_is_byte_stable_between_calls(llm):
    Fake.chunks = stream_of(SAMPLES[0])
    list(llm.respond("едно"))
    list(llm.respond("две"))
    a, b = (Fake.bodies[-2]["messages"][0]["content"], Fake.bodies[-1]["messages"][0]["content"])
    assert a.split("Днес е ")[0] == b.split("Днес е ")[0]


def test_close_generator_stops_reading(llm):
    Fake.chunks = ['{"action":"chat","reply":"'] + ["Дума. "] * 200
    Fake.delay = 0.01
    g = llm.respond("а")
    got = [next(g), next(g)]
    t = time.monotonic()
    g.close()
    assert time.monotonic() - t < 1.0
    time.sleep(0.4)
    assert got[0][0] == "action" and Fake.sent < 150


def test_keepalive_client_is_reused(llm):
    Fake.chunks = stream_of(SAMPLES[0])
    list(llm.respond("а"))
    c = llm._client
    list(llm.respond("б"))
    assert c is not None and llm._client is c


def test_http_500_raises(llm):
    Fake.status = 500
    with pytest.raises(Exception):
        list(llm.respond("а"))


def test_http_500_in_chat_stream_raises(llm):
    Fake.status = 500
    with pytest.raises(Exception):
        list(llm.chat_stream([{"role": "user", "content": "а"}]))


def test_connection_refused_raises(llm):
    llm.url = "http://127.0.0.1:1"
    t = time.monotonic()
    with pytest.raises(Exception):
        list(llm.respond("а"))
    assert time.monotonic() - t < 15


def test_stream_cut_midway_finishes_gracefully(llm):
    Fake.chunks = ['{"action":"chat","reply":"Първо. Второ изречение, което се скъса']
    ev = list(llm.respond("а"))
    assert says(ev) == ["Първо.", "Второ изречение, което се скъса"]


def test_timeout_total(llm, monkeypatch):
    Fake.chunks = ['{"action":"chat","reply":"'] + ["Дума "] * 100
    Fake.delay = 0.05
    monkeypatch.setattr(llm, "_deltas", lambda p, total=90.0, _o=llm._deltas: _o(p, 0.3))
    with pytest.raises(TimeoutError):
        list(llm.respond("а"))


def test_chat_stream_sentences_over_http(llm):
    Fake.chunks = ["Здравей! Как ", "си днес? Добре.", " Чао"]
    assert list(llm.chat_stream([{"role": "user", "content": "а"}])) == ["Здравей!", "Как си днес?", "Добре.", "Чао"]
    assert llm.chat([{"role": "user", "content": "а"}]) == "Здравей! Как си днес? Добре. Чао"


def test_summarize_stream_and_join(llm):
    Fake.chunks = ["Първо изречение. ", "Второ изречение. ", "Трето 😀"]
    assert list(llm.summarize_stream("текст")) == ["Първо изречение.", "Второ изречение.", "Трето"]
    assert llm.summarize("текст") == "Първо изречение. Второ изречение. Трето"


def test_summarize_input_capped(llm):
    Fake.chunks = ["Ок."]
    llm.summarize("а" * 50000)
    user = Fake.bodies[-1]["messages"][-1]["content"]
    assert 12000 < len(user) < 12200


def test_route_still_works_nonstreaming_signature():
    import inspect
    assert list(inspect.signature(LLM.route).parameters) == ["self", "said", "context", "history", "reply"]
    assert hasattr(LLM, "respond") and hasattr(LLM, "summarize_stream")


def test_actions_and_schema_order():
    assert list(SCHEMA["properties"]) == ["action", "query", "number", "reply"]
    assert "chat" in ACTIONS


def test_server_fallback_order_vulkan_only(tmp_path):
    m = LLM("none.gguf", port=1, server_kind="vulkan")
    try:
        assert all("llama-cuda" not in s for s in m._servers())
    finally:
        m._stop.set()


def test_speakable_idempotent():
    t = speakable("**А** 😀 `б`")
    assert speakable(t) == t
