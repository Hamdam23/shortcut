"""The finished report as something to look at: tiles, practice cards and step-by-step pictures."""
import json

from . import db, llm, render
from .config import hms, parse_hms
from .pipeline import STR, about, arr, obj

INT = {"type": "integer"}
BOOL = {"type": "boolean"}
PICTURES = 10  # at most, each one is a question to Claude
COLORS = ["plain", "active", "good", "bad", "waiting", "faded"]
KINDS = ["text", "cells", "stacks", "tree", "table", "code"]
SIMPLE = "Write simple, short English: the reader is learning English. Use `code` for names from code."


# ---------- short texts ----------

def make_plan(ctx, bounds, summary, rows):
    data = [f"LEVEL GIVEN IN THE VIDEO: {summary['level']}"]
    data += [f"{name}: {x['text']}" for name in ("strengths", "weaknesses") for x in summary[name]]
    data.append("\nQUESTIONS:")
    data += [f"{n}. ({x['kind']}, asked by {x['asked_by']}) {x['topic']}: {x['question_en']} -> {a['verdict']}. {a['verdict_reason']}"
             for n, (x, a) in enumerate(rows, 1)]
    data.append("\nTHINGS TO STUDY:")
    data += [f"{i}. {t['topic']}: {t['why']}" for i, t in enumerate(summary["top10"], 1)]
    return llm.ask(ctx.id, f"""{about(bounds)}
These notes are from a finished report about the interview. Prepare a page that shows it at a glance. {SIMPLE}
- headline: the result of the interview in at most 8 words, like a newspaper, in sentence case: the level if one was given, and the main \
weakness or strength. Only what the notes say. No names.
- sections: split the questions into sections by subject, in the order they were asked, each with a name of 1-2 words \
(Collections, Threads, Database) and the number of its first question. The first one starts at question 1. At least 2 \
questions in most sections, at most 12 sections.
- tiles: for every question a label of 1-4 words, at most 24 characters, that says what this question is about and differs \
from its neighbours. technical: false for small talk, background, and questions the candidate asks.
- study: for every thing to study one line, at most 15 words.
- pictures: up to {PICTURES} drawings that would explain something better than text, most useful first. Choose what the \
candidate got wrong, incomplete or did not answer, where something moves or changes step by step: threads and shared \
memory, locks, data structures, requests between services, transactions, queues, caches, proxies, garbage collection, \
the state of variables while code runs. Not for definitions, lists, opinions or experience. One drawing per idea: put all \
questions it explains in questions, the best match first. name: 1-3 words, at most 18 characters. show: the \
one thing the drawing should make clear, at most 20 words.""", "\n".join(data),
                   obj(headline=STR, sections=arr(obj(name=STR, first=INT)), tiles=arr(obj(n=INT, label=STR, technical=BOOL)),
                       study=arr(obj(n=INT, line=STR)), pictures=arr(obj(questions=arr(INT), name=STR, show=STR))), effort="high")


def shorten(ctx, bounds, part):
    data = "\n\n".join(f"#{n} QUESTION: {x['question_en']}\nANSWER IN THE VIDEO: {a['answer']}\nVERDICT: {a['verdict']}. "
                       f"{a['verdict_reason']}\nSENIOR ANSWER: {a['senior_answer']}" for n, x, a in part)
    r = llm.ask(ctx.id, f"""{about(bounds)}
Shorten these report entries for a practice card. One item per question, with its number. {SIMPLE}
- said: what was answered in the video, at most 35 words. Keep its mistakes as they were said, without correcting them. \
No timestamps.
- good: the senior answer in at most 45 words. It must be a complete answer to the question by itself, for someone who \
sees nothing else: do not mention the candidate, the video or what was missing.""", data,
                obj(items=arr(obj(n=INT, said=STR, good=STR))))
    return {str(x["n"]): x for x in r["items"]}


# ---------- pictures ----------

ITEM = obj(text=STR, color={"type": "string", "enum": COLORS})
PICTURE = obj(
    title=STR,
    boxes=arr(obj(id=STR, label=STR, kind={"type": "string", "enum": KINDS}, row=INT,
                  place={"type": "string", "enum": ["left", "right", "full"]})),
    steps=arr(obj(say=STR, values=arr(obj(box=STR, text=STR, items=arr(ITEM))),
                  colors=arr(obj(box=STR, color={"type": "string", "enum": COLORS})),
                  arrows=arr(obj(start=STR, end=STR, label=STR, color={"type": "string", "enum": COLORS})),
                  moves=arr(obj(start=STR, end=STR, text=STR)))))


def value(box, text="", *items):
    return {"box": box, "text": text, "items": [{"text": t, "color": c} for t, c in items]}


def color(**boxes):
    return [{"box": b, "color": c} for b, c in boxes.items()]


def arrow(start, end, label, c="active"):
    return {"start": start, "end": end, "label": label, "color": c}


EXAMPLE = {
    "title": "Why volatile does not save count++",
    "boxes": [{"id": "a", "label": "Thread A has", "kind": "text", "row": 1, "place": "left"},
              {"id": "b", "label": "Thread B has", "kind": "text", "row": 1, "place": "right"},
              {"id": "m", "label": "In memory", "kind": "text", "row": 2, "place": "full"}],
    "steps": [
        {"say": "The count is 5. Two threads want to add 1 at the same moment. The right result is 7.",
         "values": [value("a", "nothing"), value("b", "nothing"), value("m", "count = 5")], "colors": color(m="active"), "arrows": [], "moves": []},
        {"say": "Thread A reads the count and gets 5.", "values": [value("a", "5")], "colors": color(a="active"),
         "arrows": [arrow("m", "a", "read")], "moves": [{"start": "m", "end": "a", "text": "5"}]},
        {"say": "Thread B reads it too, before A has written anything. It also gets 5.", "values": [value("b", "5")],
         "colors": color(b="active"), "arrows": [arrow("m", "b", "read")], "moves": [{"start": "m", "end": "b", "text": "5"}]},
        {"say": "Each thread adds 1 on its own. Both now have 6.", "values": [value("a", "5 + 1 = 6"), value("b", "5 + 1 = 6")],
         "colors": color(a="active", b="active"), "arrows": [], "moves": []},
        {"say": "Thread A writes 6.", "values": [value("m", "count = 6")], "colors": color(m="active"),
         "arrows": [arrow("a", "m", "write")], "moves": [{"start": "a", "end": "m", "text": "6"}]},
        {"say": "Thread B writes 6 on top of it. Two adds, but the count grew by one. One add is lost.", "values": [],
         "colors": color(m="bad"), "arrows": [arrow("b", "m", "write", "bad")], "moves": [{"start": "b", "end": "m", "text": "6"}]},
        {"say": "With AtomicInteger, read, add and write are one step. B has to use the new value, so the result is 7.",
         "values": [value("a", "done"), value("b", "done"), value("m", "count = 7")], "colors": color(a="good", b="good", m="good"),
         "arrows": [], "moves": []}]}

RULES = f"""Draw a picture that explains one interview question step by step. The reader presses Next and sees the boxes \
change. {SIMPLE}

The reader has the long answer already and now wants to SEE the idea, with little to read. Show ONE idea: no settings, \
no exceptions, no second case. The example below has the right size.

title: what the picture shows, at most 45 characters.

boxes: 2 to 4 boxes, 5 only if it cannot be done with less, on a grid with two columns and up to 3 rows. place is left, right or full (both columns). One box per \
place. A box never moves. id: a short unique word. label: what the box is, at most 20 characters (full: 40). kind:
- text: one short value, set with text (at most 14 characters, full: 32). For threads, services, locks, variables.
- cells: a row of cells, one item each. For arrays, queues, partitions, connection pools. At most 12 cells in a full box, 5 in \
half. The text of all cells together is at most 36 characters (half: 14). Text may be "".
- stacks: columns that grow up, one item each, its text is the height as a number 0-10. For HashMap buckets, load. At most 16 \
in a full box, 8 in half.
- tree: a binary tree, items level by level from the root, text "" where a node is missing. At most 15 items, 3 characters each.
- table: rows of a database table, one item each, cells split by " | ", the first row is the header. Full only. At most 5 rows, 3 \
columns, 14 characters a cell.
- code: one item per line of code, at most 9 lines of 38 characters. Full only. Show with a color which line runs now. \
Use it only if the order of the lines is the idea.
For every kind but text the content is in items, and text is "".

steps: 4 to 7. Start with the situation, show the mistake or the difficult moment, end with the right way.
- say: what happens in this step, one or two short sentences, at most 130 characters. It must match what the boxes show.
- values: only boxes whose content changes in this step. Content stays until it is changed. Step 1 sets every box.
- colors: for this step only. active = look here, good, bad, waiting, faded = not used now, plain.
- arrows: for this step only. Between boxes next to each other, or in the same column with no box between them. label: 1-2 words, \
at most 14 characters, 7 if both boxes are in the same row. At most one arrow between two boxes, and arrows must not cross.
- moves: a small token that flies along an arrow of this step when something is sent, read or written. text: at most 10 characters.

Everything must be technically exact. Check every number and every state again before you answer.

An example of a good picture:
{json.dumps(EXAMPLE)}"""


def problems(p):
    """What would look broken on the page. An empty list means the picture can be shown."""
    out, boxes = [], {b["id"]: b for b in p["boxes"]}
    full = {b["id"]: b["place"] == "full" for b in p["boxes"]}

    def columns(b):
        return {"left", "right"} if b["place"] == "full" else {b["place"]}

    def long(what, text, limit):
        if len(text) > limit:
            out.append(f"{what} is longer than {limit} characters: {text}")

    if len(boxes) != len(p["boxes"]):
        out.append("two boxes have the same id")
    if not 2 <= len(boxes) <= 6:
        out.append("there must be 2 to 5 boxes")
    if not 3 <= len(p["steps"]) <= 8:
        out.append("there must be 4 to 7 steps")
    long("title", p["title"], 60)
    taken = set()
    for b in p["boxes"]:
        for spot in ((b["row"], c) for c in sorted(columns(b))):
            if spot in taken:
                out.append(f"box {b['id']} is on top of another box")
            taken.add(spot)
        if not 1 <= b["row"] <= 4:
            out.append(f"box {b['id']}: row must be 1 to 3")
        if b["kind"] in ("table", "code") and b["place"] != "full":
            out.append(f"box {b['id']}: a {b['kind']} must be full")
        long(f"label of {b['id']}", b["label"], 44 if full[b["id"]] else 24)

    def check_value(where, v, b):
        items, wide = [i["text"] for i in v["items"]], full[b["id"]]
        if b["kind"] == "text":
            long(f"{where}, text of {b['id']}", v["text"], 38 if wide else 18)
            return
        most = {"cells": 12 if wide else 6, "stacks": 16 if wide else 8, "tree": 15, "table": 6, "code": 10}[b["kind"]]
        if not items:
            out.append(f"{where}: {b['id']} is a {b['kind']} box and needs items")
        if len(items) > most:
            out.append(f"{where}: {b['id']} has more than {most} items")
        if b["kind"] == "cells" and sum(map(len, items)) > (42 if wide else 18):
            out.append(f"{where}: the cells of {b['id']} have too much text")
        for t in items:
            if b["kind"] == "stacks" and not (t.strip().isdigit() and int(t) <= 12):
                out.append(f"{where}: {b['id']} needs numbers from 0 to 10, not {t!r}")
            elif b["kind"] == "tree":
                long(f"{where}, a node of {b['id']}", t, 4)
            elif b["kind"] == "code":
                long(f"{where}, a line of {b['id']}", t, 46)
            elif b["kind"] == "table":
                if t.count("|") > 2:
                    out.append(f"{where}: {b['id']} has more than 3 columns")
                for c in t.split("|"):
                    long(f"{where}, a cell of {b['id']}", c.strip(), 18)

    def check_arrow(where, start, end):
        a, b = boxes[start], boxes[end]
        if start == end:
            return out.append(f"{where}: an arrow from {start} to itself")
        low, high = sorted((a["row"], b["row"]))
        path = columns(a) & columns(b) or {"left", "right"}
        for c in p["boxes"]:
            if low < c["row"] < high and columns(c) & path:
                out.append(f"{where}: the arrow from {start} to {end} goes through box {c['id']}")

    ready = set()
    for i, s in enumerate(p["steps"], 1):
        where = f"step {i}"
        long(f"{where}, say", s["say"], 170)
        used = [v["box"] for v in s["values"] + s["colors"]] + [x for a in s["arrows"] + s["moves"] for x in (a["start"], a["end"])]
        unknown = {x for x in used if x not in boxes}
        if unknown:
            out.append(f"{where}: there is no box {', '.join(sorted(unknown))}")
            continue
        for v in s["values"]:
            check_value(where, v, boxes[v["box"]])
            ready.add(v["box"])
        if i == 1 and ready != set(boxes):
            out.append(f"step 1 must set {', '.join(sorted(set(boxes) - ready))}")
        pairs = [frozenset((a["start"], a["end"])) for a in s["arrows"]]
        if len(set(pairs)) != len(pairs):
            out.append(f"{where}: two arrows between the same boxes")
        for a in s["arrows"]:
            check_arrow(where, a["start"], a["end"])
            long(f"{where}, arrow label", a["label"], 9 if boxes[a["start"]]["row"] == boxes[a["end"]]["row"] else 18)
        slanted = [{(boxes[x]["row"], boxes[x]["place"]) for x in pair} for pair in pairs
                   if {boxes[x]["place"] for x in pair} == {"left", "right"} and len({boxes[x]["row"] for x in pair}) == 2]
        if any(x != y and {r for r, _ in x} == {r for r, _ in y} for x in slanted for y in slanted):
            out.append(f"{where}: two arrows cross. Put the boxes in other places")
        for m in s["moves"]:
            long(f"{where}, moving text", m["text"], 14)
            if m["start"] == m["end"]:
                out.append(f"{where}: a move from {m['start']} to itself")
    return out


def draw(ctx, bounds, wish, rows):
    x, a = rows[wish["questions"][0] - 1]
    data = (f"QUESTION: {x['question_en']}\nWHAT WAS ANSWERED ({a['verdict']}): {a['answer']}\nWHY: {a['verdict_reason']}\n"
            f"RIGHT ANSWER: {a['senior_answer']}\nCODE: {a['code']}\nTHE PICTURE SHOULD SHOW: {wish['show']}")
    try:
        picture = llm.ask(ctx.id, RULES, data, PICTURE, effort="high")
        wrong = problems(picture)
        if wrong:
            picture = llm.ask(ctx.id, RULES, data + "\n\nYOUR FIRST TRY:\n" + json.dumps(picture, ensure_ascii=False)
                              + "\n\nWHAT TO FIX IN IT:\n- " + "\n- ".join(wrong), PICTURE, effort="high")
            wrong = problems(picture)
        if not wrong:
            return picture
        print("picture left out:", wish["name"], wrong, flush=True)
    except (RuntimeError, TimeoutError) as e:  # one picture less, the rest is still useful
        print("picture failed:", wish["name"], e, flush=True)


# ---------- the task, and what the page gets ----------

def answered(steps):
    return [(x, steps[f"answer:{x['id']}"]) for x in steps["sections"]["questions"]]


def wishes(plan, count):
    """The pictures to draw, without questions that do not exist and without drawing for one question twice."""
    out, used = [], set()
    for w in plan["pictures"]:
        numbers = [n for n in dict.fromkeys(w["questions"]) if 1 <= n <= count and n not in used]
        if numbers and len(out) < PICTURES:
            used.update(numbers)
            out.append({**w, "questions": numbers})
    return out


def make(ctx):
    steps = db.steps(ctx.id)
    bounds, rows = steps["bounds"], answered(steps)
    ctx.stage("Making the overview")
    plan = ctx.cached("visual:plan", lambda: make_plan(ctx, bounds, steps["summary"], rows))
    numbered = [(n, x, a) for n, (x, a) in enumerate(rows, 1)]
    parts = [numbered[i:i + 10] for i in range(0, len(numbered), 10)]
    ctx.each("Making short answers", parts, lambda p: f"visual:short:{p[0][0]:04d}", lambda p: shorten(ctx, bounds, p))
    todo = wishes(plan, len(rows))
    if todo:
        ctx.each("Drawing the pictures", todo, lambda w: f"visual:picture:{w['questions'][0]:04d}", lambda w: draw(ctx, bounds, w, rows))


def view(job):
    """Everything the page needs. Works without the short texts too: then the long ones are used."""
    steps = db.steps(job["id"])
    bounds, summary, duration = steps["bounds"], steps["summary"], steps["transcript"]["duration"]
    if not bounds["is_interview"]:
        return {"is_interview": False}
    w, rows, plan = render.Writer(job, duration), answered(steps), steps.get("visual:plan")
    short = {k: v for key, part in steps.items() if key.startswith("visual:short:") for k, v in (part or {}).items()}
    tiles = {t["n"]: t for t in plan["tiles"]} if plan else {}
    lines = {x["n"]: x["line"] for x in plan["study"]} if plan else {}

    def html(md):
        return render.html(w.text(md))[0]

    questions = []
    for n, (x, a) in enumerate(rows, 1):
        own, tile, s = "candidate" in x["asked_by"].lower(), tiles.get(n), short.get(str(n), {})
        questions.append({
            "id": x["id"], "s": x["s"], "time": hms(x["s"]), "en": x["question_en"], "ru": x["question_ru"], "verdict": a["verdict"],
            "label": tile["label"] if tile else x["topic"], "topic": x["topic"], "own": own,
            "technical": not own and (tile is None or tile["technical"]),
            "said": s.get("said", ""), "good": s.get("good", ""), "reason": html(a["verdict_reason"]),
            "said_long": html(a["answer"]),
            "good_long": html(a["senior_answer"] + ("\n\n" + render.fence(a["code"], a["code_language"] or "java") if a["code"].strip() else ""))})

    def numbers(times):
        return [n for n, (x, _) in enumerate(rows, 1) if any(abs(x["s"] - (parse_hms(t) or -99)) <= 1 for t in times)]

    def points(name):
        return [html(f"{x['timestamp']} {x['text']}") for x in summary[name]]

    pictures = []
    for wish in wishes(plan, len(rows)) if plan else []:
        picture = steps.get(f"visual:picture:{wish['questions'][0]:04d}")
        if picture:
            pictures.append({**picture, "name": wish["name"], "questions": wish["questions"]})
    starts = {max(1, x["first"]): x["name"] for x in reversed(plan["sections"])} if plan else {}
    if starts and 1 not in starts:
        starts[1] = starts.pop(min(starts))
    return {"is_interview": True, "made": bool(plan) and bool(short), "title": bounds["title_en"] or job["title"],
            "headline": plan["headline"] if plan else "", "level": html(summary["level"]),
            "candidate": next((p["name"] for p in bounds["people"] if "candidate" in p["role"].lower() and p["name"]), ""),
            "duration": duration, "start": bounds["start"], "end": bounds["end"], "questions": questions,
            "sections": [{"first": n, "name": starts[n]} for n in sorted(starts) if n <= len(rows)],
            "study": [{"topic": t["topic"], "line": lines.get(i, ""), "why": html(t["why"]), "questions": numbers(t["timestamps"])}
                      for i, t in enumerate(summary["top10"], 1)],
            "strengths": points("strengths"), "weaknesses": points("weaknesses"), "pictures": pictures}
