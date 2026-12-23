"""Transcribes out/source.* into out/transcript.json for Jot:
{"language", "model", "speakers"?, "segments": [{start, end, text, speaker?}]}.

Lines are cut like the apps' whisper.cpp settings (about 64 characters, on word boundaries, preferring the end of a
sentence), so a cloud transcript reads the same as one made on the phone or the Mac.

When more than one voice is heard, each line also gets a `speaker` (0, 1, 2… in the order they first talk) and a
line never runs across two voices. Telling voices apart is sherpa-onnx running pyannote's segmentation model and a
speaker-embedding model, both downloaded from sherpa-onnx's GitHub releases (no account). If that fails for any
reason the transcript is kept without speakers.

Each voice heard also gets a print (`prints`, one per speaker: a short base64 string of float16s from the same
embedding model), which the phone keeps when you tick "Remember this voice". Voices you've remembered come in as
JOT_VOICES (one "name<TAB>print" per line); a speaker whose print is close enough to one of them is named for you
(`names`, "" where nobody matched)."""
import base64
import glob
import json
import os
import sys
import tarfile
import urllib.request

import numpy as np

from faster_whisper import WhisperModel, decode_audio

out = sys.argv[1]
audio = next(p for p in glob.glob(f"{out}/source.*") if not p.endswith(".json"))
# The caption names the things said (design terms, places, people), which helps Whisper spell them.
hint = None
try:
    meta = json.load(open(f"{out}/source.info.json"))
    hint = " ".join((meta.get("description") or meta.get("title") or "").split())[:400] or None
except (OSError, ValueError):
    pass
# small is the quick first pass. Listen again asks for large-v3-turbo and searches harder (beam 5),
# which costs a few times the compute but hears fast, mumbled or noisy speech far better.
name = os.environ.get("WHISPER_MODEL") or "small"
careful = name != "small"
model = WhisperModel(name, device="cpu", compute_type="int8")
segments, info = model.transcribe(audio, language="en", vad_filter=True, word_timestamps=True,
                                  beam_size=5 if careful else 1, condition_on_previous_text=False, initial_prompt=hint)
words, ends = [], set()  # ends: where Whisper's own segments end, which also end a line
for seg in segments:
    words += seg.words or []
    ends.add(len(words) - 1)

# MARK: Who's speaking

MODELS = os.path.expanduser(os.environ.get("JOT_SPEAKER_MODELS") or "~/.cache/jot-speakers")
RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
SEGMENTATION = f"{RELEASES}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
EMBEDDING = f"{RELEASES}/speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
# Cosine distance at which two stretches of speech count as different people. Lower finds more people.
THRESHOLD = float(os.environ.get("JOT_SPEAKER_THRESHOLD") or 0.6)
# How alike (cosine similarity) a speaker and a remembered voice must be to put that name on them. Kept high:
# a stranger in a reel wrongly named as a friend is worse than a "Speaker 2" you rename.
MATCH = float(os.environ.get("JOT_VOICE_MATCH") or 0.6)


def speaker_models():
    os.makedirs(MODELS, exist_ok=True)
    seg = f"{MODELS}/sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
    emb = f"{MODELS}/embedding.onnx"
    if not os.path.exists(seg):
        archive = f"{MODELS}/segmentation.tar.bz2"
        urllib.request.urlretrieve(SEGMENTATION, archive)
        with tarfile.open(archive) as t:
            t.extractall(MODELS, filter="data")
        os.remove(archive)
    if not os.path.exists(emb):
        urllib.request.urlretrieve(EMBEDDING, emb + ".part")
        os.rename(emb + ".part", emb)
    return seg, emb


def turns():
    """[(start, end, speaker)] for the whole clip, or [] when it can't tell."""
    import sherpa_onnx
    seg, emb = speaker_models()
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=seg), num_threads=4),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=emb, num_threads=4),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=THRESHOLD),
        min_duration_on=0.3, min_duration_off=0.5)
    if not config.validate():
        return []
    sd = sherpa_onnx.OfflineSpeakerDiarization(config)
    samples = decode_audio(audio, sampling_rate=sd.sample_rate)
    return [(t.start, t.end, t.speaker) for t in sd.process(samples).sort_by_start_time()]


def print_of(spans, rate=16000, most=60.0):
    """One voice print from a speaker's turns (up to a minute of them), unit length."""
    import sherpa_onnx
    _, emb = speaker_models()
    ex = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=emb, num_threads=4))
    samples = decode_audio(audio, sampling_rate=rate)
    parts, total = [], 0.0
    for start, end in sorted(spans, key=lambda s: s[0] - s[1]):  # longest turns first: cleanest speech
        if total >= most:
            break
        parts.append(samples[int(start * rate):int(end * rate)])
        total += end - start
    stream = ex.create_stream()
    stream.accept_waveform(sample_rate=rate, waveform=np.concatenate(parts))
    stream.input_finished()
    v = np.array(ex.compute(stream), dtype=np.float32)
    return v / (np.linalg.norm(v) or 1)


def encode(v):
    return base64.b64encode(v.astype("<f2").tobytes()).decode()


def decode(text):
    v = np.frombuffer(base64.b64decode(text), dtype="<f2").astype(np.float32)
    return v / (np.linalg.norm(v) or 1)


def remembered():
    """[(name, print)] from JOT_VOICES, skipping anything malformed."""
    known = []
    for line in (os.environ.get("JOT_VOICES") or "").splitlines():
        name, _, text = line.partition("\t")
        try:
            if name.strip() and text:
                known.append((name.strip(), decode(text)))
        except ValueError:
            pass
    return known


def match(prints, known):
    """Names for each speaker: the closest remembered voice over MATCH, each name used once, best pairs first."""
    names = [""] * len(prints)
    pairs = sorted(((float(p @ k), i, n) for i, p in enumerate(prints) for n, k in known if len(k) == len(p)),
                   reverse=True)
    used = set()
    for score, i, n in pairs:
        if score >= MATCH and not names[i] and n not in used:
            names[i] = n
            used.add(n)
    return names


def speaker_of(w, spans):
    """The voice that covers most of a word; for a word between turns, the nearest one."""
    best, overlap = None, 0.0
    for start, end, who in spans:
        o = min(end, w.end) - max(start, w.start)
        if o > overlap:
            best, overlap = who, o
    if best is not None:
        return best
    mid = (w.start + w.end) / 2
    return min(spans, key=lambda s: min(abs(mid - s[0]), abs(mid - s[1])))[2]


def smooth(raw):
    """A word or two under another voice for under a second is almost always a blip at a turn's edge
    ("And" given to the interviewer mid-answer): hand it back to the voice around it."""
    runs, i = [], 0
    while i < len(raw):
        j = i
        while j < len(raw) and raw[j] == raw[i]:
            j += 1
        runs.append([i, j, raw[i]])
        i = j
    for k, (i, j, who) in enumerate(runs):
        if len(runs) > 1 and j - i <= 2 and words[j - 1].end - words[i].start < 1.0:
            runs[k][2] = runs[k - 1][2] if k > 0 else runs[k + 1][2]
    return [who for i, j, who in runs for _ in range(i, j)]


voices = [None] * len(words)
prints, names = [], []
try:
    spans = turns()
    if spans and len({s[2] for s in spans}) > 1:
        raw = smooth([speaker_of(w, spans) for w in words])
        order = list(dict.fromkeys(raw))  # 0, 1, 2… in the order people first talk
        if len(order) > 1:
            voices = [order.index(v) for v in raw]
            try:
                prints = [print_of([(a, b) for a, b, who in spans if who == v]) for v in order]
                known = remembered()
                names = match(prints, known) if known else []
            except Exception as e:
                print(f"Couldn't make voice prints: {e}")
                prints, names = [], []
except Exception as e:  # speakers are a bonus; never lose the transcript over them
    print(f"Couldn't tell the voices apart: {e}")

# MARK: Lines

lines = []


def flush(chunk, who):
    text = "".join(w.word for w in chunk).strip()
    # A new speaker's line starts a new sentence, as does the line after a full stop.
    if text and (not lines or lines[-1]["text"][-1:] in ".?!" or lines[-1].get("speaker") != who):
        text = text[:1].upper() + text[1:]
    if text:
        line = {"start": round(chunk[0].start, 2), "end": round(chunk[-1].end, 2), "text": text}
        if who is not None:
            line["speaker"] = who
        lines.append(line)


chunk, who = [], None
for i, (w, v) in enumerate(zip(words, voices)):
    length = len("".join(x.word for x in chunk).strip())
    if chunk and (v != who or length + len(w.word) > 64):
        flush(chunk, who)
        chunk = []
    who = v
    chunk.append(w)
    length = len("".join(x.word for x in chunk).strip())
    if i in ends or (length >= 24 and w.word.rstrip()[-1:] in ".?!"):
        flush(chunk, who)
        chunk = []
if chunk:
    flush(chunk, who)

result = {"language": info.language, "model": f"faster-whisper-{name}", "segments": lines}
heard = sorted({l["speaker"] for l in lines if "speaker" in l})
if len(heard) > 1:
    result["speakers"] = len(heard)
    if len(prints) == len(heard):
        result["prints"] = [encode(p) for p in prints]
        if any(names):
            result["names"] = names
with open(f"{out}/transcript.json", "w") as f:
    json.dump(result, f)
named = sum(1 for n in names if n)
print(f"{len(lines)} lines, {info.duration:.0f}s of audio, {max(len(heard), 1)} voice(s)"
      + (f", {named} recognised" if named else ""))
