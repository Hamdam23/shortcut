import sys
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import db, frames, llm, pipeline, proc, render, server, share, speech, worker, youtube
from app.config import hms, parse_hms


# ---------- times and links ----------

def test_times():
    assert hms(1992) == "0:33:12" and parse_hms("[0:33:12]") == 1992 and parse_hms("33:12") == 1992
    assert parse_hms("soon") is None and parse_hms("") is None


@pytest.mark.parametrize("url,ok", [
    ("https://www.youtube.com/watch?v=Lyw2rz4m-Nw", True), ("youtu.be/Lyw2rz4m-Nw?t=5", True),
    ("https://m.youtube.com/watch?app=desktop&v=Lyw2rz4m-Nw&list=x", True), ("https://www.youtube.com/live/Lyw2rz4m-Nw", True),
    ("https://evil.com/watch?v=Lyw2rz4m-Nw", False), ("--exec rm", False), ("", False),
    ("https://www.youtube.com/watch?v=short", False)])
def test_video_id(url, ok):
    assert youtube.video_id(url) == ("Lyw2rz4m-Nw" if ok else None)


# ---------- YouTube ----------

def test_captions_choice():
    pick = youtube.pick_captions
    assert pick({"subtitles": {"en": 1, "ru": 1}, "automatic_captions": {"ru-orig": 1}}) == ("ru", False)
    assert pick({"automatic_captions": {"ru": 1, "ru-orig": 1}}) == ("ru-orig", True)
    assert pick({"automatic_captions": {"ru-orig": 1}}, allow_auto=False) is None
    assert pick({"language": "en", "automatic_captions": {"ru": 1}}) is None  # machine translation
    assert pick({"subtitles": {"run": 1}}) is None


def test_json3():
    segs = youtube.parse_json3({"events": [
        {"tStartMs": 0, "dDurationMs": 5000, "segs": [{"utf8": "Всем "}, {"utf8": "привет"}]},
        {"tStartMs": 2000, "segs": [{"utf8": "\n"}]}, {"tStartMs": 3000, "dDurationMs": 2000, "segs": [{"utf8": "начнём"}]}]})
    assert segs == [{"t": 0, "e": 3, "x": "Всем привет"}, {"t": 3, "e": 5, "x": "начнём"}]


def test_refusals():
    e = youtube.explain("WARNING: x\nERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies")
    assert isinstance(e, youtube.NeedsFile) and "file instead" in str(e)
    assert isinstance(youtube.explain("ERROR: Private video"), youtube.NeedsFile)
    assert isinstance(youtube.explain("ERROR: nsig extraction failed"), RuntimeError)
    assert "could not be reached" in str(youtube.explain("ERROR: Unable to download API page: Failed to resolve 'www.youtube.com'"))


# ---------- speech ----------

def test_loops():
    assert speech.is_loop(["Спасибо за внимание."] * 3)
    assert speech.is_loop(["Ну давай так.", "Хорошо, понял."] * 3)
    assert speech.is_loop(["и вот мы делаем так " * 5])
    assert not speech.is_loop(["Да.", "Да.", "Да."])  # people do say this
    assert not speech.is_loop(["HashMap хранит бакеты, в бакете лежит список или дерево.", "А что будет, если hashCode всегда возвращает один?"])


def test_hint_echo():
    assert speech.is_hint_echo(["Spring, Hibernate, Kafka, flatMap, outbox"])
    assert not speech.is_hint_echo(["Мы используем Spring и Hibernate, а сообщения шлём через Kafka"])


def test_windows_skip_silence():
    w = speech.pack([[0, 10], [10.5, 20], [21, 27], [27.5, 40], [60, 65]])
    assert w == [[0, 27], [27.5, 40], [60, 65]]


def test_redo_ladder():
    class Fake(speech.Transcriber):
        def __init__(self, answers):
            self.answers, self.calls = answers, []

        def once(self, a, b, hint, temperature):
            self.calls.append((a, b, bool(hint)))
            return [{"t": a, "e": b, "x": x} for x in self.answers.pop(0)]

    loop, good = ["Продолжаем разговор."] * 4, ["Что такое volatile?"]
    t = Fake([good])
    assert t.window(0, 28)[1] == 0
    t = Fake([loop, good])
    assert t.window(0, 28) == ([{"t": 0, "e": 28, "x": good[0]}], 1) and t.calls[1] == (0, 28, False)
    t = Fake([loop, loop, good, ["Это про видимость."]])
    segs, how = t.window(0, 28)
    assert how == 2 and [s["t"] for s in segs] == [0, 14]
    t = Fake([loop] * 4)
    segs, how = t.window(0, 28)
    assert how == 3 and len(segs) == 1 and segs[0]["x"].endswith("[unclear]")
    t = Fake([["Что такое volatile?"], ["Это про видимость."]])  # the same text as the window before
    assert t.window(28, 56, "что такое volatile")[1] == 1


def test_lines_after_the_sound_ends_are_dropped():
    def hear(audio, hint, temperature):
        assert len(audio) == 10 * speech.RATE and audio.dtype == np.float32
        return [(0, 9, "Что такое volatile?", 0, -0.2), (9, 29, " Это про видимость.", 0, -0.2), (10, 12, "Этого никто не говорил.", 0, -0.2)]

    segs = speech.Transcriber(np.zeros(20 * speech.RATE, np.int16), hear).once(5, 15, None, 0)
    assert [(s["t"], s["e"]) for s in segs] == [(5, 14), (14, 15)]


# ---------- transcript ----------

def fake_lines(minutes):
    return pipeline.to_lines([{"t": i * 5, "e": i * 5 + 5, "x": f"слово{i} говорит номер{i} про тему{i}."} for i in range(minutes * 12)])


def test_chunks_cover_a_long_video():
    lines = fake_lines(144)
    for size, overlap in ((480, 120), (400, 60), (600, 0)):
        spans = pipeline.chunks(1380, 4860, size, overlap)
        assert spans[0][0] == 1380 and spans[-1][1] == 4860
        assert all(b[0] == a[1] - overlap for a, b in zip(spans, spans[1:]))
        text = "\n".join(pipeline.text_of(lines, *s) for s in spans)
        assert all(f"[{hms(l['t'])}]" in text for l in lines if 1380 <= l["t"] < 4860)
    assert pipeline.chunks(0, 30, 480, 120) == [(0, 30)]


def test_lines_keep_every_word():
    segs = [{"t": i, "e": i + 1, "x": f"w{i}"} for i in range(500)]
    assert " ".join(l["x"] for l in pipeline.to_lines(segs)).split() == [f"w{i}" for i in range(500)]


def test_locate_fixes_a_wrong_timestamp():
    lines = fake_lines(5)
    target = lines[20]
    sec, share = pipeline.locate(lines, target["t"] - 40, target["x"])
    assert sec == target["t"] and share > 0.9
    assert pipeline.locate(lines, 100, "совсем другие слова тут") == (100, 0.0)


# ---------- Claude ----------

def test_limits_and_login():
    with pytest.raises(llm.UsageLimit) as e:
        llm.raise_for({"is_error": True, "result": "You've hit your session limit · resets 3pm"}, 1798065600, "")
    assert e.value.reset_at == 1798065600
    with pytest.raises(llm.LoginNeeded):
        llm.raise_for({"is_error": True, "result": "Not logged in · Please run /login"}, None, "")
    with pytest.raises(RuntimeError):
        llm.raise_for(None, None, "socket closed")


def test_no_api_key_and_no_tools(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
    assert "ANTHROPIC_API_KEY" not in llm.child_env()
    cmd = llm.command({})
    assert cmd[cmd.index("--tools") + 1] == ""


def make_job():
    job_id = db.add_job("https://www.youtube.com/watch?v=Lyw2rz4m-Nw", "Lyw2rz4m-Nw", "normal")
    job = db.one("select * from jobs where id=?", job_id)
    return pipeline.Ctx(job, db.one("select id from tasks where job_id=?", job_id)["id"])


def test_duplicates_only_across_parts(monkeypatch):
    def x(chunk, s, ru):
        return {"chunk": chunk, "s": s, "question_ru": ru, "question_en": ru}
    found = [x(0, 100, "что такое поток"), x(0, 110, "что такое процесс"), x(1, 112, "а процесс это что"), x(1, 900, "что такое поток")]
    # The model wants to drop far too much; only the pair from two parts at the same time may go.
    monkeypatch.setattr(llm, "ask", lambda *a, **k: {"duplicates": [{"keep": 0, "drop": 1}, {"keep": 1, "drop": 2},
                                                                   {"keep": 0, "drop": 3}, {"keep": 1, "drop": 99}]})
    left = pipeline.drop_duplicates(make_job(), found)
    assert [q["s"] for q in left] == [100, 110, 900]


def test_resume_does_not_repeat_finished_steps():
    ctx, calls = make_job(), []

    def flaky(i):
        calls.append(i)
        if i == 3 and calls.count(3) == 1:
            raise llm.UsageLimit("limit", None)
        return i * 10
    with pytest.raises(llm.UsageLimit):
        ctx.each("x", range(6), lambda i: f"k:{i}", flaky)
    assert ctx.each("x", range(6), lambda i: f"k:{i}", flaky) == [0, 10, 20, 30, 40, 50]
    assert all(calls.count(i) == 1 for i in (0, 1, 2))


# ---------- report ----------

def test_report_text_is_safe_and_linked():
    w = render.Writer({"video_id": "Lyw2rz4m-Nw"}, 8640)
    md = w.text("# Big\nAt 0:33:12: and [0:40:00], [unclear 0:41:00], not 9:99:99 `0:33:12`\n<script>alert(1)</script> [x](javascript:alert(1))")
    assert md.count("&t=1992s") == 1 and "&t=2400s" in md and "&t=2460s" in md and "**Big**" in md
    html, _ = render.html(md)
    assert "<script>" not in html and 'href="javascript' not in html and 'target="_blank"' in html
    assert render.fence("a\n```\nb").startswith("````")


def test_second_look_adds_only_new_things():
    def topic(title, s, details="", advice=(), vq=(), **more):
        return {"title": title, "timestamp": hms(s), "s": s, "promo": False, "details": details, "advice": list(advice),
                "viewer_questions": [{"timestamp": hms(t), "question": x, "asked_by": "", "answered_by": "", "answer": ""} for t, x in vq], **more}
    have = {"topics": [topic("Chat", 100, "Old.", ["Learn SQL first"], [(120, "Is Kotlin worth learning in 2026?")])], "feedback": []}
    missed = {"topics": [topic("Chat", 100, "", ["Learn SQL first"], [(121, "Is Kotlin worth learning now?")], existing_topic="Chat"),
                         topic("x", 105, "New fact.", [], [(110, "Do juniors need English?")], existing_topic="Chat"),
                         topic("Resume", 50, "Use numbers.", existing_topic="")], "feedback": []}
    topics = pipeline.add_missed(have, missed)["topics"]
    assert [t["title"] for t in topics] == ["Resume", "Chat"]
    assert topics[1]["details"] == "Old.\n\nNew fact." and topics[1]["advice"] == ["Learn SQL first"]
    assert [v["question"] for v in topics[1]["viewer_questions"]] == ["Do juniors need English?", "Is Kotlin worth learning in 2026?"]


def test_screen_ranges_are_shared():
    qs = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    ans = {"answer:a": {"screen_from": "0:33:00", "screen_to": "0:36:00"}, "answer:b": {"screen_from": "0:34:00", "screen_to": "0:38:00"},
           "answer:c": {"screen_from": "", "screen_to": ""}}
    assert frames.groups(qs, ans, 8640) == [[1975, 2280, ["a", "b"]]]


# ---------- server ----------

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(worker, "start", lambda: None)
    monkeypatch.setattr(proc, "stop_all", lambda: None)
    with TestClient(server.app, base_url="http://127.0.0.1:8765") as c:
        yield c


def test_api(client):
    assert client.post("/api/jobs", json={"url": "https://example.com"}).status_code == 400
    job = client.post("/api/jobs", json={"url": "https://youtu.be/aaaaaaaaaaa"}).json()["id"]
    assert client.post("/api/jobs", json={"url": "https://youtu.be/aaaaaaaaaaa"}).json()["id"] == job  # no double work
    assert client.get(f"/api/jobs/{job}/report").status_code == 409
    assert client.put(f"/api/jobs/{job}/file?name=a.mp3", content=b"x").status_code == 409
    db.q("update tasks set status='needs_file' where job_id=?", job)
    assert client.put(f"/api/jobs/{job}/file?name=../../a.mp3", content=b"not audio").status_code == 400
    assert client.delete(f"/api/jobs/{job}").status_code == 200 and client.get(f"/api/jobs/{job}").status_code == 404
    assert client.get("/").status_code == 200


def test_other_websites_are_blocked(client):
    assert client.get("/api/jobs", headers={"host": "evil.com"}).status_code == 403
    assert client.post("/api/jobs", json={"url": "x"}, headers={"origin": "https://evil.com"}).status_code == 403


def test_other_devices_need_the_password(client):
    async def outside(scope, receive, send):
        await server.app({**scope, "from_outside": True}, receive, send)

    state = share.load()
    share.new_password(state)
    share.save({**state, "on": True})
    old = state["password"]
    phone = TestClient(outside, base_url="http://192.168.1.20:8766")
    job = client.post("/api/jobs", json={"url": "https://youtu.be/bbbbbbbbbbb"}).json()["id"]
    assert phone.get("/").status_code == 200
    for method, path in (("GET", "/api/jobs"), ("GET", "/api/share"), ("DELETE", f"/api/jobs/{job}"), ("GET", "/api/health")):
        assert phone.request(method, path).status_code == 401
    assert phone.get("/api/jobs", headers={"Host": "127.0.0.1", "Cookie": "session=9999999999.ab"}).status_code == 401
    assert phone.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert phone.post("/api/login", json={"password": old.upper()}).status_code == 200  # phones like to start with a capital
    assert job in [j["id"] for j in phone.get("/api/jobs").json()]
    assert phone.get("/api/share").status_code == 403 and phone.post("/api/share", json={"on": False}).status_code == 403
    assert phone.post(f"/api/jobs/{job}/retry", headers={"Origin": "http://evil.example"}).status_code == 403
    share.new_password(state)
    share.save({**state, "on": True})
    assert phone.get("/api/jobs").status_code == 401  # a new password logs everybody out
    codes = [phone.post("/api/login", json={"password": old}).status_code for _ in range(share.TRIES + 1)]
    assert codes[0] == 401 and codes[-1] == 429
    assert phone.post("/api/login", json={"password": state["password"]}).status_code == 429
    assert client.get("/api/jobs").status_code == 200  # this computer never needs it


def test_delete_stops_a_running_job():
    ctx = make_job()
    import threading
    threading.Timer(0.5, worker.delete, [ctx.id]).start()
    began = time.time()
    with pytest.raises(proc.Cancelled):
        proc.run(ctx.id, ["sleep", "30"])
    assert time.time() - began < 5 and db.one("select 1 from jobs where id=?", ctx.id) is None
