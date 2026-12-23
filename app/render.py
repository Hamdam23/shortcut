"""Saved steps -> Markdown -> HTML."""
import re

from markdown_it import MarkdownIt

from . import db
from .config import hms, parse_hms

ICON = {"correct": "✅", "partly correct": "🟡", "wrong": "❌", "not answered": "⬜"}
TIME = re.compile(r"\[(\d{1,2}:\d{2}:\d{2})\](?!\()|(?<!\d)(?<!\d:)(\d{1,2}:\d{2}:\d{2})(?!:?\d|\]\()")


class Writer:
    def __init__(self, job, duration):
        self.job, self.duration, self.out = job, duration, []

    def link(self, sec):
        return f"[{hms(sec)}](https://www.youtube.com/watch?v={self.job['video_id']}&t={int(sec)}s)"

    def text(self, md):
        """Text written by the model: link its timestamps and keep it from adding headings."""
        def link(m):
            sec = parse_hms(m.group(1) or m.group(2))
            return self.link(sec) if sec is not None and sec <= self.duration + 5 else m.group(0)

        parts = re.split(r"(```.*?(?:```|\Z)|`[^`\n]*`)", (md or "").strip(), flags=re.S)
        for i in range(0, len(parts), 2):
            parts[i] = TIME.sub(link, re.sub(r"^#+\s*(.+)$", r"**\1**", parts[i], flags=re.M))
        return "".join(parts)

    def line(self, md):
        return " ".join(self.text(md).split())

    def add(self, *blocks):
        self.out += [b for b in blocks if b]

    def bullets(self, items):
        self.add("\n".join("- " + i for i in items))


def fence(code, language=""):
    ticks = "```"
    while ticks in code:
        ticks += "`"
    return f"{ticks}{re.sub(r'[^a-z0-9+#-]', '', language.lower())}\n{code.strip(chr(10))}\n{ticks}"


def quote(md):
    return "\n".join(("> " + l).rstrip() for l in md.splitlines())


def cell(md):
    return md.replace("|", "\\|")


def topics(w, part, promo):
    promos = [t for t in part["topics"] if t["promo"]]
    for t in part["topics"]:
        if t["promo"]:
            continue
        w.add(f"### {w.link(t['s'])} {' '.join(t['title'].split())}", w.text(t["details"]))
        if t["advice"]:
            w.add("**Advice**")
            w.bullets(w.line(a) for a in t["advice"])
        for v in t["viewer_questions"]:
            w.add(f"**Viewer question** {w.line(v['timestamp'])} ({w.line(v['asked_by']) or 'viewer'}): {w.line(v['question'])}",
                  f"**Answer** ({w.line(v['answered_by']) or 'speaker unsure'}): {w.text(v['answer'])}")
    if promos and promo:
        text = w.text(promo)
        w.add("### Promo", text if "](https" in text else text + " (" + ", ".join(w.link(t["s"]) for t in promos) + ")")


def points(w, title, items):
    w.add(f"### {title}")
    if items:
        w.bullets(f"{w.line(x['timestamp'])} {w.line(x['text'])}" for x in items)
    else:
        w.add("Nothing was said about this in the video.")


def question(w, n, x, a, screens):
    w.add(f"### Q{n}. {w.link(x['s'])} {' '.join(x['question_en'].split())}")
    asked = w.line(x["asked_by"])
    note = "" if x.get("match", 1) >= 0.35 else " *(the exact wording could not be found in the transcript)*"
    w.add(f"*{x['kind'].capitalize()} · {w.line(x['topic'])}{' · asked by ' + asked if asked else ''}*",
          f"**In Russian:** {w.line(x['question_ru'])}{note}")
    for s in screens:
        if not s["found"]:
            why = "this piece of the video could not be fetched" if s.get("error") else "no code could be read there"
            w.add(f"*The screen was discussed at {w.link(s['from'])}-{w.link(s['to'])}, but {why}.*")
        for snip in s["snippets"]:
            w.add(f"**Code on screen** ({w.link(s['from'])}-{w.link(s['to'])}) {w.line(snip['name'])}",
                  fence(snip["code"], snip["language"]), w.text(snip["notes"]))
    w.add(f"**{'Answer' if 'candidate' in x['asked_by'].lower() else 'Candidate’s answer'}**", w.text(a["answer"]),
          "**Interviewer’s reaction**", w.text(a["reaction"]),
          f"**Verdict: {ICON[a['verdict']]} {a['verdict']}.** {w.line(a['verdict_reason'])}")
    senior = "**Senior-level answer** *(written by AI, not from the video)*\n\n" + (a["senior_answer"] or "").strip()
    if a["code"].strip():
        senior += "\n\n" + fence(a["code"], a["code_language"] or "java")
    w.add(quote(senior))


def markdown(job):
    s = db.steps(job["id"])
    transcript, bounds, summary, sec = s["transcript"], s["bounds"], s["summary"], s["sections"]
    segs, duration = transcript["segments"], transcript["duration"]
    w = Writer(job, duration)
    w.add(f"# {' '.join((bounds['title_en'] or job['title'] or 'Report').split())}",
          "\n".join([f"- Video: [{cell(' '.join((job['title'] or job['url']).split()))}]({job['url']})"
                     + (f" ({job['channel']})" if job["channel"] else ""),
                     f"- Length: {hms(duration)}. Transcript: {w.link(segs[0]['t'])} to {w.link(segs[-1]['e'])}, "
                     f"from {transcript['source']}"]
                    + ([f"- Interview: {w.link(bounds['start'])} to {w.link(bounds['end'])}"] if bounds["is_interview"] else [])
                    + [f"- {p['name'] or 'Unnamed'}: {w.line(p['role'])}" for p in bounds["people"]]),
          w.text(summary["overview"]))
    if transcript.get("unclear"):
        w.add(f"*Speech recognition had trouble in {transcript['unclear']} place(s); they are marked [unclear].*")

    if not bounds["is_interview"]:
        w.add("## Topics")
        topics(w, sec["topics"], summary["promo"])
        w.add("## Key takeaways")
        w.bullets(f"{w.line(x['timestamp'])} {w.line(x['text'])}" for x in summary["takeaways"])
        return "\n\n".join(w.out) + "\n"

    w.add("## Part 1. Before the interview")
    if sec["before"]["topics"]:
        topics(w, sec["before"], summary["promo_before"])
    else:
        w.add("The video starts with the interview.")

    w.add("## Part 2. The interview")
    screens = [x for k, x in s.items() if k.startswith("screen:")]
    answers = [(x, s[f"answer:{x['id']}"]) for x in sec["questions"]]
    for n, (x, a) in enumerate(answers, 1):
        question(w, n, x, a, [c for c in screens if x["id"] in c["questions"]])

    w.add("## Part 3. After the interview")
    w.add("### Level given", w.text(summary["level"]))
    points(w, "Strengths", summary["strengths"])
    points(w, "Weaknesses", summary["weaknesses"])
    points(w, "What to study (said in the video)", summary["study"])
    topics(w, sec["after"], summary["promo_after"])

    w.add("## Part 4. Summary", "### All questions")
    rows = ["| # | Time | Topic | Verdict |", "|---|---|---|---|"]
    for n, (x, a) in enumerate(answers, 1):
        rows.append(f"| {n} | {w.link(x['s'])} | {cell(w.line(x['topic']))} "
                    f"| {ICON[a['verdict']]} {a['verdict']} |")
    w.add("\n".join(rows))
    count = {v: sum(a["verdict"] == v for _, a in answers) for v in ICON}
    w.add(", ".join(f"{ICON[v]} {n} {v}" for v, n in count.items()))
    w.add("### The 10 most important things to study")
    w.add("\n".join(f"{i}. **{w.line(t['topic'])}.** {w.line(t['why'])} "
                    f"({', '.join(w.line(x) for x in t['timestamps'])})" for i, t in enumerate(summary["top10"], 1)))
    return "\n\n".join(w.out) + "\n"


def html(md):
    """(html, table of contents). Raw HTML in the text is escaped, not rendered."""
    parser = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens, toc = parser.parse(md), []
    for i, t in enumerate(tokens):
        if t.type == "heading_open" and t.tag in ("h2", "h3"):
            t.attrSet("id", f"s{i}")
            label = "".join(c.content for c in tokens[i + 1].children or [] if c.type in ("text", "code_inline"))
            toc.append({"id": f"s{i}", "level": int(t.tag[1]), "text": label})
        for c in t.children or []:
            if c.type == "link_open":
                c.attrSet("target", "_blank")
                c.attrSet("rel", "noopener")
    return parser.renderer.render(tokens, parser.options, {}), toc
