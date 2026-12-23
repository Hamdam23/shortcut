"""Transcript -> report. Every call to Claude is saved as a step, so a restart continues where it stopped."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

from . import db, llm, proc
from .config import PARALLEL, hms, parse_hms

STR = {"type": "string"}
VERDICTS = ["correct", "partly correct", "wrong", "not answered"]


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def arr(item):
    return {"type": "array", "items": item}


class Ctx:
    """The job being worked on: saved steps, progress and cancelling."""

    def __init__(self, job, task_id):
        self.job, self.id, self.task_id = job, job["id"], task_id

    def stage(self, name, detail="", frac=0.0):
        proc.check(self.id)
        db.update("tasks", self.task_id, stage=name, detail=detail, frac=frac)

    def cached(self, key, make):
        value = db.get_step(self.id, key)
        if value is None:
            proc.check(self.id)
            value = make()
            db.put_step(self.id, key, value)
        return value

    def each(self, stage, items, key, make):
        """make(item) for every item, a few at a time. Finished ones are kept even if another fails."""
        self.stage(stage, f"0 of {len(items)}")
        done = 0
        with ThreadPoolExecutor(PARALLEL) as pool:
            futures = [pool.submit(self.cached, key(x), lambda x=x: make(x)) for x in items]
            try:
                out = []
                for f in futures:
                    out.append(f.result())
                    done += 1
                    self.stage(stage, f"{done} of {len(items)}", done / len(items))
                return out
            except BaseException:
                pool.shutdown(wait=True, cancel_futures=True)
                raise


# ---------- transcript helpers ----------

def to_lines(segments, max_sec=12, max_chars=220):
    """Join short segments into readable lines, breaking at the end of a sentence."""
    out = []
    for s in segments:
        last = out[-1] if out else None
        if (last and s["t"] - last["e"] < 1.5 and s["e"] - last["t"] <= max_sec
                and len(last["x"]) + len(s["x"]) <= max_chars
                and not (re.search(r"[.?!…]$", last["x"]) and s["e"] - last["t"] > max_sec / 2)):
            last["x"] += " " + s["x"]
            last["e"] = s["e"]
            last["low"] = last["low"] or bool(s.get("low"))
        else:
            out.append({"t": s["t"], "e": s["e"], "x": s["x"], "low": bool(s.get("low"))})
    return out


def text_of(lines, a=0, b=float("inf")):
    return "\n".join(f"[{hms(l['t'])}] {l['x']}{' (?)' if l['low'] else ''}" for l in lines if a <= l["t"] < b)


def chunks(a, b, size, overlap):
    """Overlapping [from, to] ranges covering a..b, without a tiny last one."""
    out, start = [], a
    while start < b:
        end = min(start + size, b)
        if b - end < size / 3:
            end = b
        out.append((round(start), round(end) if end < b else b))
        if end >= b:
            break
        start = end - overlap
    return out


def similar(a, b):
    a, b = re.findall(r"\w+", a.lower()), re.findall(r"\w+", b.lower())
    return SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0.0


def locate(lines, sec, quote, reach=90):
    """Find where a Russian quote is really said near sec. Returns (seconds, share of its words found)."""
    want = [w for w in re.findall(r"\w+", quote.lower()) if len(w) > 2]
    if not want:
        return sec, 0.0
    best = (0.0, 0.0, sec)
    near = [l for l in lines if sec - reach <= l["t"] <= sec + reach]
    for i, line in enumerate(near):
        joined = [set(re.findall(r"\w+", " ".join(l["x"] for l in near[i:i + n]).lower())) for n in (1, 3)]
        first, three = (sum(w in s for w in want) / len(want) for s in joined)
        best = max(best, (round(three + first, 3), -abs(line["t"] - sec), line["t"], three))[:4]
    if best[0] < 0.6:
        return sec, best[0] / 2
    return best[2], best[3]


# ---------- steps ----------

def find_bounds(ctx, lines, duration):
    schema = obj(is_interview={"type": "boolean"}, title_en=STR, summary=STR, interview_start=STR, interview_end=STR,
                 people=arr(obj(name=STR, role=STR, evidence=STR)))
    use = lines
    while sum(len(l["x"]) for l in use) > 450_000:  # 8+ hours: every other line is enough to find the borders
        use = use[::2]
    r = llm.ask(ctx.id, f"""Video title: {ctx.job['title']}
Channel: {ctx.job['channel']}
Length: {hms(duration)}

Decide whether this video contains a job interview or mock interview, where one person is asked questions to test their \
knowledge. A podcast or a talk with a guest is not one.
- interview_start: the first line of the interview itself (the interviewer turns to the candidate, asks them to introduce \
themselves or asks the first question). Streamer talk, news, promo and viewer questions before that are not part of it.
- interview_end: the first line after the last interview question is finished, where feedback, discussion of the result, \
or viewer questions begin.
- people: everyone who speaks, with their role (interviewer, candidate, host, viewer...) and how you know. Use names only \
if they are said or are in the title.
- summary: 3-5 sentences on what the video is.
If it is not an interview, set both times to 0:00:00.""", text_of(use), schema, effort="high")
    a, b = parse_hms(r["interview_start"]) or 0, parse_hms(r["interview_end"]) or 0
    if r["is_interview"] and not 0 <= a < b:
        b = duration
    r["start"], r["end"] = (a, min(b, duration)) if r["is_interview"] else (0, 0)
    return r


def about(bounds):
    people = "; ".join(f"{p['name'] or 'unnamed'}: {p['role']}" for p in bounds["people"])
    return f"About the video: {bounds['summary']}\nPeople: {people}\n"


PARTS = dict(timestamp=STR, title=STR, promo={"type": "boolean"}, details=STR, advice=arr(STR),
             viewer_questions=arr(obj(timestamp=STR, asked_by=STR, question=STR, answered_by=STR, answer=STR)))
TOPIC = obj(**PARTS)
MISSED = obj(existing_topic=STR, **PARTS)
FEEDBACK = obj(timestamp=STR, kind={"type": "string", "enum": ["strength", "weakness", "level", "study", "other"]},
               said_by=STR, text=STR)


def section(ctx, stage, prefix, lines, bounds, a, b, what, feedback=False):
    """A detailed report of everything outside the interview questions, part by part, with a second look for misses."""
    if b - a < 5 or not text_of(lines, a, b):
        return {"topics": [], "feedback": []}
    schema = obj(topics=arr(TOPIC), **({"feedback": arr(FEEDBACK)} if feedback else {}))
    rules = f"""{about(bounds)}
You are reporting on {what}. Go through this part line by line and list every topic in order.
- details: who said what, with all facts, numbers, examples and reasons. Someone who has not seen the video must not miss \
anything. Add a timestamp when a new point starts.
- advice: every piece of advice or recommendation given in this topic, one per item, with who gave it.
- viewer_questions: every question from chat or viewers, each as its own item with its full answer. Never merge or skip \
them, even short ones. Do not repeat them in details. If it was not answered, say so.
- promo: true for advertising (courses, sponsors, Telegram channels, "subscribe"). Then write only one short sentence."""
    if feedback:
        rules += """
- feedback: every statement about how the candidate did: strengths, weaknesses, the level given (junior/middle/senior, \
hire or not), what they should study. One item per point, with who said it. Also describe the discussion in topics."""

    def data(span):
        x, y = span
        return (f"--- before, only for context ---\n{text_of(lines, max(a, x - 90), x)}\n"
                f"--- THE PART TO REPORT ON: {hms(x)} to {hms(y)} ---\n{text_of(lines, x, y)}\n"
                f"--- after, only to finish a thought that started above ---\n{text_of(lines, y, min(b, y + 90))}")

    def keep(r, span):
        x, y = span
        for t in r["topics"]:
            t["s"] = parse_hms(t["timestamp"])
            t["s"] = x if t["s"] is None else t["s"]
        for f in r.get("feedback", []):
            f["s"] = parse_hms(f["timestamp"]) or x
        # What starts outside this part belongs to the neighbour.
        r["topics"] = [t for t in r["topics"] if x - 20 <= t["s"] < y + 5]
        r["feedback"] = [f for f in r.get("feedback", []) if x - 20 <= f["s"] < y + 5]
        return r

    def first(span):
        return keep(llm.ask(ctx.id, rules + "\nReport only what starts inside THE PART TO REPORT ON.", data(span), schema), span)

    def check(span):
        have = db.get_step(ctx.id, f"{prefix}:{span[0]:06d}")
        notes = json.dumps([{k: v for k, v in x.items() if k != "s"} for x in have["topics"] + have["feedback"]],
                           ensure_ascii=False, indent=1)
        extra = {**schema, "properties": {**schema["properties"], "topics": arr(MISSED)}}
        return keep(llm.ask(ctx.id, rules + """

This part was already reported on. That report is in the data after ALREADY REPORTED. Read the transcript again, line by \
line, and return ONLY what the report does not say yet. Leave out everything it already has, even if you would word it \
differently. Return empty lists if nothing is missing; that is the normal case.
- existing_topic: the exact title of the reported topic the missing facts belong to, "" only for a topic that is missing completely.
- details: only the missing facts, as normal report text for the reader, "" if none. Never mention the report, notes or what was missing.""",
                            data(span) + "\n--- ALREADY REPORTED ---\n" + notes, extra), span)

    spans = chunks(a, b, 600, 0)
    found = ctx.each(stage, spans, lambda s: f"{prefix}:{s[0]:06d}", first)
    missed = ctx.each(stage + ": second look", spans, lambda s: f"{prefix}-check:{s[0]:06d}", check)
    return add_missed({k: [x for r in found for x in r[k]] for k in ("topics", "feedback")},
                      {k: [x for r in missed for x in r[k]] for k in ("topics", "feedback")})


def add_missed(have, missed):
    """Put what the second look found into the topic it belongs to, without repeating what is there."""
    questions = [v for t in have["topics"] for v in t["viewer_questions"]]
    advice = [a for t in have["topics"] for a in t["advice"]]

    def new_question(v):
        s = parse_hms(v["timestamp"]) or 0
        return not any(abs(s - (parse_hms(o["timestamp"]) or 0)) <= 60 and similar(v["question"], o["question"]) > 0.5
                       for o in questions)

    for t in missed["topics"]:
        t["viewer_questions"] = [v for v in t["viewer_questions"] if new_question(v)]
        t["advice"] = [a for a in t["advice"] if not any(similar(a, o) > 0.6 for o in advice)]
        if not (t["details"].strip() or t["viewer_questions"] or t["advice"]):
            continue
        home = next((o for o in have["topics"] if o["title"] == t["existing_topic"]), None)
        if home is None:
            have["topics"].append(t)
        else:
            home["details"] = (home["details"] + "\n\n" + t["details"]).strip()
            home["advice"] += t["advice"]
            home["viewer_questions"] = sorted(home["viewer_questions"] + t["viewer_questions"],
                                              key=lambda v: parse_hms(v["timestamp"]) or 0)
    have["feedback"] += [f for f in missed["feedback"] if not any(similar(f["text"], o["text"]) > 0.6 for o in have["feedback"])]
    return {k: sorted(v, key=lambda x: x["s"]) for k, v in have.items()}


QUESTION = obj(timestamp=STR, question_ru=STR, question_en=STR, asked_by=STR, topic=STR,
               kind={"type": "string", "enum": ["question", "follow-up", "task", "code review"]})
QUESTION_RULES = """What counts as a question: everything the candidate is asked to answer, explain, solve or review. That \
includes follow-ups, "why?" and "what if" questions, hints phrased as a question, coding tasks, code reviews and requests like \
"tell me about yourself". Each one is its own item: never merge two questions, never skip a small one. Leave out only filler \
that asks for nothing ("right?", "can you hear me?") and a question repeated word for word at once.
Also list questions the candidate asks the interviewer, with asked_by = candidate.
- timestamp: the line where the question starts.
- question_ru: the question in Russian, as it was said, with misheard technical terms repaired.
- question_en: a clear English translation. topic: 2-5 words.
- kind: follow-up if it digs into the same subject as the question before it."""


def list_questions(ctx, lines, bounds):
    a, b = bounds["start"], bounds["end"]
    schema = obj(questions=arr(QUESTION))

    def one(span):
        r = llm.ask(ctx.id, f"{about(bounds)}\nThis is one part of the interview. List every question in it, in order.\n"
                    + QUESTION_RULES, text_of(lines, *span), schema, effort="high")
        return clean(r["questions"], lines, *span)

    spans = chunks(a, b, 480, 120)
    found = ctx.each("Listing the interview questions", spans, lambda s: f"questions:{s[0]:06d}", one)
    return sorted(({**x, "chunk": i} for i, part in enumerate(found) for x in part), key=lambda x: (x["s"], x["chunk"]))


def clean(questions, lines, a, b):
    """Move each question to the line where its Russian text is really said."""
    out = []
    for x in questions:
        sec = parse_hms(x["timestamp"])
        if sec is None:
            sec = a
        x["s"], x["match"] = locate(lines, min(max(sec, a), b), x["question_ru"])
        x["s"] = int(x["s"])
        out.append(x)
    return out


def drop_duplicates(ctx, found):
    """Overlapping parts list some questions twice."""
    def make():
        listing = "\n".join(f"#{i} part {x['chunk']} [{hms(x['s'])}] {x['question_ru']} | {x['question_en']}"
                            for i, x in enumerate(found))
        r = llm.ask(ctx.id, """These interview questions were collected from overlapping parts of one transcript, so a \
question near a border can be listed twice, by two different parts. Find those pairs: the same moment of the interview, \
listed by two parts, maybe worded differently. Different questions on the same subject are NOT duplicates. When in doubt, \
leave them. keep = the more complete one.""", listing,
                    obj(duplicates=arr(obj(keep={"type": "integer"}, drop={"type": "integer"}))))
        drop = set()
        for d in r["duplicates"]:
            k, x = d["keep"], d["drop"]
            if not (0 <= k < len(found) and 0 <= x < len(found)) or k == x or k in drop:
                continue
            # Only an overlap can produce a duplicate: two parts, about the same time.
            if found[k]["chunk"] != found[x]["chunk"] and abs(found[k]["s"] - found[x]["s"]) <= 60:
                drop.add(x)
        for i, x in enumerate(found):  # the obvious ones, in case the answer above missed them
            for j in range(i):
                if j not in drop and i not in drop and found[j]["chunk"] != x["chunk"] and abs(found[j]["s"] - x["s"]) <= 15 \
                        and similar(found[j]["question_ru"], x["question_ru"]) > 0.75:
                    drop.add(i)
        return [x for i, x in enumerate(found) if i not in drop]
    ctx.stage("Removing duplicates")
    return with_ids(ctx.cached("questions", make))


def with_ids(questions):
    seen = {}
    for x in questions:
        n = seen[x["s"]] = seen.get(x["s"], 0) + 1
        x["id"] = f"{x['s']:06d}-{n}"
    return questions


ANSWER = obj(answer=STR, reaction=STR, verdict={"type": "string", "enum": VERDICTS}, verdict_reason=STR, senior_answer=STR,
             code=STR, code_language=STR, screen_from=STR, screen_to=STR)


def write_answers(ctx, lines, bounds, questions, todo, stage):
    def one(x):
        i = questions.index(x)
        later = questions[i + 1:]
        main = next((y["s"] for y in later if y["kind"] != "follow-up" and y["s"] > x["s"]), bounds["end"])
        after = next((y["s"] for y in later if y["s"] > x["s"]), bounds["end"])
        end = min(max(min(main, x["s"] + 900), after) + 75, bounds["end"] + 120)
        around = "\n".join(f"{'>>> ' if y is x else '    '}[{hms(y['s'])}] ({y['kind']}) {y['question_en']}"
                           for y in questions[max(0, i - 4):i + 7])
        return llm.ask(ctx.id, f"""{about(bounds)}
Write the report entry for ONE interview question, asked at {hms(x['s'])}:
RU: {x['question_ru']}
EN: {x['question_en']}
Asked by: {x['asked_by']}

The questions around it are in the data; they have their own entries. Report only what belongs to the one marked >>>, but \
include later remarks that correct or add to this answer.

- answer: the full answer to it, by the person who was asked, in their order: every point, example, number and mistake, \
including wrong turns, guesses, "I don't know" and self-corrections. Report mistakes as they were said, without fixing them \
here. Add timestamps for the main points. If the audio is unclear, write [unclear h:mm:ss].
- reaction: what the interviewer said to it: agreement, hints, corrections, their own explanation, with timestamps. If \
nothing, write "No reaction."
- verdict and verdict_reason: judge the technical content in 1-2 sentences. For questions without a right answer \
(background, experience) use correct if it was answered properly. "not answered" if there was no real answer.
- senior_answer: the answer a strong senior engineer would give. This is your own knowledge, not from the video. Be exact \
and practical, 80-250 words, and point out what was missing or wrong. For personal questions: what a good answer contains.
- code: a short example for senior_answer if it helps, else "". Only code, no fences. code_language: e.g. java, sql, else "".
- screen_from, screen_to: if they discuss code or a schema that is shown on screen, the time range where it is visible \
and discussed, else "" for both.""",
                       f"QUESTIONS:\n{around}\n\nTRANSCRIPT:\n{text_of(lines, max(0, x['s'] - 45), end)}", ANSWER)
    ctx.each(stage, todo, lambda x: f"answer:{x['id']}", one)


def find_missed(ctx, lines, bounds, questions):
    schema = obj(missed=arr(QUESTION))

    def one(span):
        a, b = span
        known = "\n".join(f"[{hms(x['s'])}] {x['question_ru']} | {x['question_en']}" for x in questions if a - 30 <= x["s"] <= b + 30)
        r = llm.ask(ctx.id, f"""{about(bounds)}
The data has one part of the interview and the list of questions already found in it. Read the transcript again, line by \
line, and return ONLY the questions that are missing from the list. A question is missing if no item covers that moment, even \
if a similar one was asked at another time. Return an empty list if none is missing.
{QUESTION_RULES}""", f"ALREADY FOUND:\n{known}\n\nTRANSCRIPT:\n{text_of(lines, a, b)}", schema, effort="high")
        return clean(r["missed"], lines, a, b)

    # Other borders than the first time, so nothing is always at an edge.
    spans = chunks(bounds["start"], bounds["end"], 400, 60)
    found = ctx.each("Checking for missed questions", spans, lambda s: f"missed:{s[0]:06d}", one)
    new = []
    for x in sorted((x for part in found for x in part), key=lambda x: x["s"]):
        # Not in the transcript at all, or already known: not a missed question.
        if x["match"] < 0.35 or any(abs(x["s"] - y["s"]) <= 40 and similar(x["question_ru"], y["question_ru"]) > 0.6
                                    for y in questions + new):
            continue
        new.append(x)
    return new


def write_summary(ctx, bounds, questions, before, after):
    answers = db.steps(ctx.id, "answer:")
    data = ["QUESTIONS AND VERDICTS:"]
    for x in questions:
        a = answers[f"answer:{x['id']}"]
        data.append(f"[{hms(x['s'])}] {x['question_en']} -> {a['verdict']}: {a['verdict_reason']}")
    data.append("\nFEEDBACK GIVEN IN THE VIDEO:")
    data += [f"[{f['timestamp']}] {f['kind']} ({f['said_by']}): {f['text']}" for f in after["feedback"]]
    for name, part in (("BEFORE", before), ("AFTER", after)):
        data.append(f"\nPROMO {name}:")
        data += [f"[{t['timestamp']}] {t['title']}: {t['details']}" for t in part["topics"] if t["promo"]]
    point = arr(obj(timestamp=STR, text=STR))
    return llm.ask(ctx.id, about(bounds) + """
Finish the report from these notes.
- overview: 4-6 sentences: who was interviewed, on what, how it went, the result.
- promo_before, promo_after: all promo of that part together, 2-3 lines at most. "" if there is none.
- strengths, weaknesses, study: only what people in the video said about the candidate. Merge repeats of the same point, \
keep who said it and the timestamp. Empty lists if nothing was said.
- level: the level or hiring decision given in the video, with who gave it and when. "Not stated in the video." if there is none.
- top10: the 10 most important things to study, judged from the wrong and incomplete answers and the feedback, most \
important first. why: what went wrong and what exactly to learn. timestamps: the questions it comes from. Exactly 10 if the \
notes support that many.""", "\n".join(data),
                   obj(overview=STR, promo_before=STR, promo_after=STR, strengths=point, weaknesses=point, study=point,
                       level=STR, top10=arr(obj(topic=STR, why=STR, timestamps=arr(STR)))), effort="high")


def write_topic_summary(ctx, bounds, part):
    data = "\n".join(f"[{t['timestamp']}] {'(promo) ' if t['promo'] else ''}{t['title']}: {t['details']}" for t in part["topics"])
    return llm.ask(ctx.id, about(bounds) + """
Finish the report from these notes.
- overview: 5-8 sentences on what the video covers and concludes.
- promo: all promo together, 2-3 lines at most. "" if there is none.
- takeaways: the 5-10 most useful points, with the timestamp they come from.""", data,
                   obj(overview=STR, promo=STR, takeaways=arr(obj(timestamp=STR, text=STR))), effort="high")


def report(ctx, transcript, screen_code):
    """screen_code(questions) adds what was on screen; it is optional and must not raise."""
    lines, duration = to_lines(transcript["segments"]), transcript["duration"]
    ctx.stage("Finding where the interview starts and ends")
    bounds = ctx.cached("bounds", lambda: find_bounds(ctx, lines, duration))

    if not bounds["is_interview"]:
        part = section(ctx, "Writing the report by topic", "topics", lines, bounds, 0, duration + 1, "the whole video")
        ctx.stage("Writing the summary")
        ctx.cached("summary", lambda: write_topic_summary(ctx, bounds, part))
        ctx.cached("sections", lambda: {"topics": part})
        return

    before = section(ctx, "Part 1: before the interview", "before", lines, bounds, 0, bounds["start"],
                     "the part BEFORE the interview starts")
    questions = drop_duplicates(ctx, list_questions(ctx, lines, bounds))
    write_answers(ctx, lines, bounds, questions, questions, "Part 2: writing the answers")
    missed = find_missed(ctx, lines, bounds, questions)
    everything = with_ids(sorted(questions, key=lambda x: x["id"]) + missed)
    everything.sort(key=lambda x: x["id"])
    write_answers(ctx, lines, bounds, everything, [x for x in everything if x not in questions],
                  "Part 2: answers to the missed questions")
    after = section(ctx, "Part 3: after the interview", "after", lines, bounds, bounds["end"], duration + 1,
                    "the part AFTER the interview", feedback=True)
    screen_code(everything)
    ctx.stage("Part 4: summary")
    ctx.cached("summary", lambda: write_summary(ctx, bounds, everything, before, after))
    ctx.cached("sections", lambda: {"before": before, "after": after, "questions": everything})


def translate(ctx, transcript):
    rows = to_lines(transcript["segments"], max_sec=35, max_chars=600)
    spans = [(i, rows[i:i + 25]) for i in range(0, len(rows), 25)]

    def one(span):
        start, part = span
        data = "\n".join(f"#{start + k} {r['x']}" for k, r in enumerate(part))
        got = {}
        for _ in range(3):
            r = llm.ask(ctx.id, "Translate every numbered line of this Russian transcript into natural English. One item per "
                        "line, with its number (id). Do not merge, skip or shorten lines. Translate what is said even if it is a "
                        "fragment. [unclear] only where the Russian makes no sense.", data,
                        obj(lines=arr(obj(id={"type": "integer"}, en=STR))), effort="low")
            got.update({x["id"]: x["en"] for x in r["lines"]})
            if all(start + k in got for k in range(len(part))):
                break
        return [{"t": r["t"], "ru": r["x"], "en": got.get(start + k, "[not translated]")} for k, r in enumerate(part)]

    ctx.each("Translating the transcript", spans, lambda s: f"translation:{s[0]:06d}", one)
