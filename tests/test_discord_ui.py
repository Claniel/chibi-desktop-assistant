"""Четенето на Discord (в кой войс си и с кого) – върху имена като тези от истинския Discord."""

from pixie.discord_ui import parse_voice_item, voice_status

NAMES = [
    "Unread messages, GameNight Network, Voice call active",
    "︳      🎲・Настолни игри (voice channel), Private Channel (locked)",
    "︳🎮・Игри (voice channel), Alex, Sam, Private Channel (locked)",
    "︳💤・AFK (voice channel)",
    "Voice Details Voice Connected",
    "Voice Connected",
    "Disconnect",
    "In voice (︳🎮・Игри)",
]


def test_parse_voice_item():
    assert parse_voice_item("︳🎮・Игри (voice channel), Alex, Sam, Private Channel (locked)") == (
        "︳🎮・Игри", ["Alex", "Sam"])
    assert parse_voice_item("General (voice channel)") == ("General", [])
    assert parse_voice_item("general (text channel)") == ("", [])


def test_voice_status():
    st = voice_status(NAMES)
    assert st == {"connected": True, "server": "GameNight Network", "channel": "︳🎮・Игри",
                  "members": ["Alex", "Sam"]}


def test_not_in_voice():
    st = voice_status(["︳💤・AFK (voice channel)", "General (text channel)"])
    assert not st["connected"] and st["members"] == []


def test_activities_and_statuses_are_not_people():
    """След хората Discord изрежда какво правят („Active activities in … channel: игра, Spotify“) – не са хора."""
    item = ("Лоби (voice channel), Alex, Sam_99, Мария 🌸, Active activities in Лоби channel: Rocket League, Spotify, "
            "Private Channel (locked)")
    assert parse_voice_item(item) == ("Лоби", ["Alex", "Sam_99", "Мария 🌸"])
    item = "Лоби (voice channel), Alex, Playing Minecraft, Sam, Listening to Spotify, Muted, Deafened, Streaming"
    assert parse_voice_item(item) == ("Лоби", ["Alex", "Sam"])


def test_names_are_cleaned_for_the_voice():
    from pixie.discord_ui import spoken_name
    cases = {"Alex": "Алекс", "Sam_99": "Сам", "Мария 🌸": "Мария", "DarkWolf": "Дарк Уолф", "Mike": "Майк", "Kate": "Кейт", "Chris": "Крис",
             "Michael": "Майкъл", "GameNight": "Гейм Найт",
             "Charlie": "Чарли", "xX_Shadow_Xx": "Шадоу", "★Niko★": "Нико", "Joseph": "Джосеф", "Yuki": "Юки"}
    for raw, said in cases.items():
        assert spoken_name(raw) == said, raw
    assert spoken_name("DarkWolf", cyrillic=False) == "Dark Wolf"            # за глас, който чете латиница
    assert spoken_name("🔥🔥") == ""                                          # само украшения – няма какво да каже
