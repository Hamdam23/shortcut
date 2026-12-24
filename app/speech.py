"""Speech to text with faster-whisper. Runs as its own process, so its memory is freed afterwards.

stdin:  {"audio": path, "model": name, "windows": null or [[from, to], ...], "done": number already transcribed}
stdout: one JSON object per line
"""
import json
import os
import re
import subprocess
import sys
import zlib

import numpy as np

RATE = 16000
WINDOW = 28.0   # Whisper looks at 30 s at a time
MAX_GAP = 2.0   # a longer silence is skipped
HINT = "Собеседование Java-разработчика: Spring, Hibernate, Kafka, flatMap, outbox, deadlock, volatile, HashMap."
# Whisper learned these from subtitle files and writes them over silence and music.
CREDITS = re.compile(r"DimaTorzok|Субтитры (сделал|создал|подготов|добавил|и субтитр)|Редактор субтитров|Корректор А\.", re.I)
FILLER = re.compile(r"^(продолжение следует|спасибо за просмотр|подпишись на канал)\W*$", re.I)


def words(text):
    return re.findall(r"\w+", text.lower())


def is_loop(lines):
    """True if Whisper got stuck repeating itself."""
    norm = [" ".join(words(x)) for x in lines]
    norm = [n for n in norm if n]
    for size in (1, 2, 3):  # A A A, A B A B A B, ...
        for i in range(len(norm) - 3 * size + 1):
            unit = norm[i:i + size]
            if unit == norm[i + size:i + 2 * size] == norm[i + 2 * size:i + 3 * size] and len(" ".join(unit)) > 5:
                return True
    w = words(" ".join(lines))
    for size in range(1, 9):  # the same phrase many times inside a line
        need = 8 if size == 1 else 4
        for i in range(len(w) - need * size + 1):
            if all(w[i:i + size] == w[i + k * size:i + (k + 1) * size] for k in range(1, need)):
                return True
    raw = " ".join(lines).encode()
    return len(raw) > 200 and len(raw) / len(zlib.compress(raw)) > 3.2


def is_hint_echo(lines):
    """True if Whisper just repeated the hint list instead of hearing speech."""
    w, hint = words(" ".join(lines)), set(words(HINT))
    return len(w) >= 4 and sum(x in hint for x in w) / len(w) > 0.85


def collapse(segments):
    """Last resort for a loop that survived every retry: keep it once, marked unclear."""
    out = []
    for s in segments:
        if out and words(out[-1]["x"]) == words(s["x"]):
            out[-1]["e"] = s["e"]
            continue
        out.append(s)
    for s in out:
        s["x"], s["low"] = re.sub(r"(\b.{2,80}?)(?:[\s,.]+\1){2,}", r"\1", s["x"], flags=re.S) + " [unclear]", 1
    return out


def pack(speech):
    """Join speech pieces into windows of up to WINDOW seconds, leaving out long silences."""
    out = []
    for a, b in speech:
        if out and a - out[-1][1] <= MAX_GAP and b - out[-1][0] <= WINDOW:
            out[-1][1] = b
        else:
            out.append([a, b])
    return out


def load_audio(path):
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vn", "-f", "s16le", "-ac", "1",
                          "-ar", str(RATE), "-"], stdout=subprocess.PIPE, check=True).stdout
    return np.frombuffer(raw, np.int16)


def as_float(audio):
    return audio.astype(np.float32) / 32768


def find_speech(audio):
    """Where people speak, found ten minutes at a time to keep the memory use low."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    options = VadOptions(threshold=0.35, min_silence_duration_ms=400, speech_pad_ms=200, max_speech_duration_s=WINDOW - 1)
    out, block = [], 600 * RATE
    for start in range(0, len(audio), block):
        for s in get_speech_timestamps(as_float(audio[start:start + block]), options):
            out.append([round((start + s["start"]) / RATE, 2), round((start + s["end"]) / RATE, 2)])
    return out


def load_model(name):
    import ctranslate2
    from faster_whisper import WhisperModel, download_model
    path = name
    if not os.path.isdir(name):
        try:
            path = download_model(name, local_files_only=True)
        except Exception:
            emit(note="Downloading the Whisper model (first time only)")
            path = download_model(name)
    if ctranslate2.get_cuda_device_count():
        return WhisperModel(path, device="cuda", compute_type="float16"), 5
    # Without a GPU: 8-bit weights on all cores, and no beam search, which would double the decoding time.
    return WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=os.cpu_count()), 1


def emit(**obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


class Transcriber:
    def __init__(self, audio, model, beam):
        self.audio, self.model, self.beam = audio, model, beam

    def once(self, a, b, hint, temperature):
        found, _ = self.model.transcribe(
            as_float(self.audio[int(a * RATE):int(b * RATE)]), language="ru", initial_prompt=hint,
            condition_on_previous_text=False, temperature=temperature, beam_size=self.beam)
        found, out = list(found), []
        for s in found:
            text = s.text.strip()
            if a + s.start >= b - 0.05:  # dated after the sound ends: invented
                continue
            if not words(text) or CREDITS.search(text):
                continue
            if FILLER.match(text) and (s.no_speech_prob > 0.3 or len(found) == 1):
                continue
            seg = {"t": round(min(a + s.start, b), 2), "e": round(min(a + s.end, b), 2), "x": text}
            if s.avg_logprob < -0.9:
                seg["low"] = 1
            out.append(seg)
        return out

    def window(self, a, b, previous=""):
        """Transcribe one window and redo it when the result is a loop or an echo of the hint."""
        def bad(segs):
            lines = [s["x"] for s in segs]
            same = len(words(previous)) > 2 and words(" ".join(lines)) == words(previous)
            return is_loop(lines) or is_hint_echo(lines) or same

        segs = self.once(a, b, HINT, (0.0, 0.2, 0.4, 0.6, 0.8, 1.0))
        if not bad(segs):
            return segs, 0
        retry = self.once(a, b, None, (0.2, 0.4, 0.6, 0.8))
        if not bad(retry):
            return retry, 1
        mid = (a + b) / 2
        halves = [s for x, y in ((a, mid), (mid, b)) for s in self.once(x, y, None, (0.0, 0.4, 0.8))]
        if not bad(halves):
            return halves, 2
        if is_hint_echo([s["x"] for s in halves]):
            return [], 3
        return collapse(halves), 3


def main():
    req = json.load(sys.stdin)
    audio = load_audio(req["audio"])
    windows = req.get("windows")
    if windows is None:
        windows = pack(find_speech(audio))
    emit(duration=len(audio) / RATE, windows=windows)
    if req["done"] >= len(windows):
        return
    t = Transcriber(audio, *load_model(req["model"]))
    previous = ""
    for i, (a, b) in enumerate(windows):
        if i < req["done"]:
            continue
        segs, redone = t.window(a, b, previous)
        previous = " ".join(s["x"] for s in segs)
        emit(i=i, to=b, segments=segs, redone=redone)


if __name__ == "__main__":
    main()
