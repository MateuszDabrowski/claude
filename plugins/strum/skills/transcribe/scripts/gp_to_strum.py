#!/usr/bin/env python3
"""Convert a Guitar Pro 7/8 file (.gp) into a slot-map spec and a .strum file.

Usage:
    python3 -I gp_to_strum.py SONG.gp OUTDIR [--grid auto|1|2|3|4|8]
                              [--title T] [--artist A] [--bpm N] [--track 0]
                              [--grace-slots] [--write-out-endings]

--grace-slots and --write-out-endings write a file for Strum 1.11.0 and
earlier: a slot per grace note, and 1st/2nd endings unrolled into plain bars.

Writes OUTDIR/<title>.spec.json (editable, see build_strum.py) and
OUTDIR/<title>.strum, then runs validate_strum.py on it. Prints a report of
everything Strum could not hold exactly. Read the report before sending.

A .gp file is a zip; Content/score.gpif is XML holding exact rhythms
(tuplets included), string + fret per note, ties, graces, slides,
hammer/pull pairs, vibrato, rolls, chord diagrams, repeats and sections.
An "edit-locked" .gp (an `editLocked` entry in the zip) has an encrypted
score.gpif: stop and use the PDF route; do not try to break the lock.

The grid: Strum gives every bar one row of equal slots (32 at most) and has no
tuplets. --grid auto scores each candidate (slots per quarter note: 1, 2, 4, 8,
or 3 = triplet grid, written as 12/8 at 1.5x the bpm) by the timing error it
forces on every onset, and keeps the cheapest.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import subprocess
import sys
import zipfile
from fractions import Fraction as F
from pathlib import Path
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
TUNINGS = {
    "highG": [67, 60, 64, 69], "lowG": [55, 60, 64, 69], "baritone": [50, 55, 59, 64],
    "guitarStandard": [40, 45, 50, 55, 59, 64], "dropD": [38, 45, 50, 55, 59, 64],
    "ebStandard": [39, 44, 49, 54, 58, 63], "dropC": [36, 43, 48, 53, 57, 62],
}
# One distinct letter per string (case counts): a spec's slot maps name a
# string by it. Drop D and Drop C use Strum's own labels, whose second D or C
# is lowercase. "DADGBe" and "CGCFAd" named two strings alike, and
# build_strum.py refused every song on those tunings.
DEFAULT_NAMES = {"highG": "GCEA", "lowG": "GCEA", "baritone": "DGBE", "guitarStandard": "EADGBe",
                 "ebStandard": "EADGBe", "dropD": "DAdGBE", "dropC": "CGcFAD"}
CHORD_PREFIX = {"highG": "", "lowG": "", "baritone": "b-", "guitarStandard": "g-",
                "ebStandard": "g-", "dropD": "dd-", "dropC": "dd-"}
NOTE_VALUE = {"Whole": F(4), "Half": F(2), "Quarter": F(1), "Eighth": F(1, 2), "16th": F(1, 4),
              "32nd": F(1, 8), "64th": F(1, 16), "128th": F(1, 32)}
FINGERS = {"Thumb": 5, "Index": 1, "Middle": 2, "Annular": 3, "Ring": 3, "Little": 4, "Pinky": 4}
PITCH = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]


SHARP_NAMES = ["C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B"]
ENHARMONIC = {"C#": "Db", "Db": "C#", "D#": "Eb", "Eb": "D#", "F#": "Gb", "Gb": "F#",
              "G#": "Ab", "Ab": "G#", "A#": "Bb", "Bb": "A#"}


def conventional_string_names(open_midi):
    """`Tuning.conventionalStringNames` (Shared/Models/Enums.swift): each
    string's pitch-class name, lowercase when it is the highest of several
    strings on one pitch class or sounds higher than a string after it."""
    count, highest = {}, {}
    for i, m in enumerate(open_midi):
        pc = m % 12
        count[pc] = count.get(pc, 0) + 1
        if pc not in highest or m > open_midi[highest[pc]]:
            highest[pc] = i
    names = []
    for i, m in enumerate(open_midi):
        pc = m % 12
        octave_duplicate = count[pc] > 1 and highest[pc] == i
        reentrant = any(later < m for later in open_midi[i + 1:])
        names.append(SHARP_NAMES[pc].lower() if octave_duplicate or reentrant else SHARP_NAMES[pc])
    return names


def prop(el, name):
    for p in el.iter("Property"):
        if p.get("name") == name:
            return p
    return None


def harmonic_offset(fret):
    """`NoteOrnament.harmonicOffset`: what a harmonic adds to its fret's pitch."""
    return {12: 0, 19: 0, 24: 0, 7: 12, 16: 12, 5: 19, 9: 19}.get(fret, 12)


# Semitones above the open string that a natural harmonic sounds, by fret.
NATURAL_ABOVE_OPEN = {3: 31, 4: 28, 5: 24, 7: 19, 9: 28, 12: 12, 16: 28, 19: 19, 24: 24}
# Semitones above the fretted note, by how many frets above it the touch is.
TOUCH_INTERVAL = {4: 28, 5: 24, 7: 19, 9: 28, 12: 12, 16: 28, 19: 31, 24: 24}


def harmonic_fret(fret, kind, touched):
    """The fret to write for a Guitar Pro harmonic, and whether Strum then
    plays its true pitch. Guitar Pro marks a harmonic on an open string as
    Artificial at fret 0, touched at fret t: that is a natural harmonic, and
    written at fret t Strum pitches it from the fret."""
    if kind != "Natural" and fret == 0:
        fret, kind = int(touched), "Natural"
    if kind == "Natural":
        return fret, fret + harmonic_offset(fret) == NATURAL_ABOVE_OPEN.get(fret)
    return fret, harmonic_offset(fret) == TOUCH_INTERVAL.get(int(touched))


def load_gpif(path: Path):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if any(n.endswith("editLocked") for n in names):
            sys.exit(f"{path.name} is edit-locked: its score is encrypted. Use the PDF route instead; "
                     "do not try to break the lock.")
        return ET.fromstring(z.read("Content/score.gpif"))


def chord_library():
    """Strum's built-in chords: chords.json next to this script."""
    return json.loads((HERE / "chords.json").read_text(encoding="utf-8"))


def chord_library_ids():
    return collections.defaultdict(set, {t: set(ids) for t, ids in chord_library()["tunings"].items()})


def chord_library_frets():
    """Each built-in chord's frets, in string order, None for a muted string."""
    return chord_library()["frets"]


def meter_for(length: F, g: int):
    """(numerator, denominator, usesEighths) giving `length` quarters as length*g equal slots."""
    slots = length * g
    if slots.denominator != 1 or not 1 <= slots <= 32:
        return None
    slots = int(slots)
    if g == 3:
        return (slots, 8, True) if slots > 3 and slots % 3 == 0 else None
    options = []
    for d in (1, 2, 4, 8, 16):
        for ue in (True, False):
            num = slots // (2 if ue else 1)
            if num < 1 or num > 32 or num * (2 if ue else 1) != slots:
                continue
            compound = d == 8 and num % 3 == 0 and num > 3
            unit = F(4, d) / (2 if ue else 1)
            if compound or unit != F(1, g) or F(num * 4, d) != length:
                continue
            options.append((num, d, ue))
    return options[0] if options else None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("gp", type=Path)
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--grid", default="auto")
    ap.add_argument("--title")
    ap.add_argument("--artist")
    ap.add_argument("--bpm", type=float)
    ap.add_argument("--track", type=int, default=0)
    ap.add_argument("--grace-slots", action="store_true",
                    help="give each grace note its own slot, for Strum 1.11.0 and earlier, "
                         "instead of riding on the beat it leads into (1.12.0)")
    ap.add_argument("--write-out-endings", action="store_true",
                    help="write 1st/2nd endings out as plain bars, for Strum 1.11.0 and earlier")
    a = ap.parse_args()
    root = load_gpif(a.gp)
    report = []

    score = root.find("Score")
    title = a.title or (score.findtext("Title") or a.gp.stem).strip()
    gp_artist = (score.findtext("Artist") or "").strip()
    artist = a.artist or re.sub(r"^(written|arranged|composed)?\s*(and\s+)?(recorded\s+)?by\s+", "",
                                gp_artist, flags=re.I).strip()
    copyright_ = (score.findtext("Copyright") or "").strip()

    tracks = root.findall("Tracks/Track")
    if len(tracks) > 1:
        report.append(f"{len(tracks)} tracks; converted track {a.track} ({tracks[a.track].findtext('Name')}) only")
    track = tracks[a.track]
    staff = track.find("Staves/Staff")
    pitches = [int(x) for x in prop(staff, "Tuning").findtext("Pitches").split()]
    capo = int((prop(staff, "CapoFret").findtext("Fret") if prop(staff, "CapoFret") is not None else 0) or 0)
    n_str = len(pitches)
    instrument = "ukulele" if n_str == 4 else "guitar"

    tuning, custom_tuning, octave_note = None, None, ""
    cands = [k for k, v in TUNINGS.items() if len(v) == n_str]
    for k in cands:
        if TUNINGS[k] == pitches:
            tuning = k
    if tuning is None:
        for k in cands:
            if [p - 12 for p in pitches] == TUNINGS[k]:
                tuning, octave_note = k, "Guitar Pro stores this tuning an octave up; Strum plays it at real pitch. "
    if tuning is None:
        shift = 12 if instrument == "ukulele" and min(pitches) >= 62 and pitches[0] != 67 else 0
        open_midi = [p - shift for p in pitches]
        names = [PITCH[p % 12] for p in open_midi]
        tuning = "custom"
        # The names Strum shows on the tab. The spec's own stringNames are
        # only the letters its slot maps use (a, b, c, d for a custom tuning).
        custom_tuning = {"name": " ".join(names), "openStringMIDI": open_midi,
                         "stringNames": conventional_string_names(open_midi)}
        report.append(f"UNUSUAL TUNING {pitches}: written as a custom tuning {names} "
                      f"{'(an octave down) ' if shift else ''}- check it against the score")
    string_names = list(DEFAULT_NAMES.get(tuning, "abcdef"[:n_str]))

    # Tempo: every mark, as (master bar it applies from, bpm). Strum 1.12.0
    # plays a section's own tempo, so a change starts a section (below). A
    # mark inside a bar applies from the next bar, and a gradual one
    # (rit. / accel., `Linear`) plays as a step to its tempo.
    autos = [x for x in root.findall("MasterTrack/Automations/Automation") if x.findtext("Type") == "Tempo"]
    tempo_marks, mid_bar_marks, gradual_marks = [], [], []
    for x in autos:
        val, unit = (x.findtext("Value") + " 2").split()[:2]
        at = int(x.findtext("Bar") or 0)
        if float(x.findtext("Position") or 0) > 0.001:
            at += 1
            mid_bar_marks.append(at)
        if (x.findtext("Linear") or "").strip().lower() == "true":
            gradual_marks.append(at + 1)
        tempo_marks.append((at, float(val) * {"1": 0.5, "2": 1, "3": 1.5, "4": 2, "5": 3}.get(unit, 1)))
    tempo_marks.sort(key=lambda m: m[0])
    bpm = tempo_marks[0][1] if tempo_marks else 120.0
    if a.bpm:
        # --bpm sets the opening tempo; later marks keep their ratio to it.
        tempo_marks = [(at, v * a.bpm / bpm) for at, v in tempo_marks]
        bpm = a.bpm
    elif bpm == 120:
        report.append("bpm 120 is Guitar Pro's default: the arranger may not have set it; check the video")

    def tempo_of(mi):
        """The tempo master bar `mi` plays at: the last mark at or before it."""
        t = tempo_marks[0][1] if tempo_marks else bpm
        for at, v in tempo_marks:
            if at > mi:
                break
            t = v
        return t

    rhythms = {r.get("id"): r for r in root.findall("Rhythms/Rhythm")}
    beats = {b.get("id"): b for b in root.findall("Beats/Beat")}
    notes = {n.get("id"): n for n in root.findall("Notes/Note")}
    voices = {v.get("id"): v for v in root.findall("Voices/Voice")}
    bars_by_id = {b.get("id"): b for b in root.findall("Bars/Bar")}
    diagrams = {it.get("id"): it for it in staff.iter("Item") if it.find("Diagram") is not None}

    def duration(r):
        d = NOTE_VALUE[r.findtext("NoteValue")]
        dots = r.find("AugmentationDot")
        if dots is not None:
            d *= 2 - F(1, 2 ** int(dots.get("count")))
        t = r.find("PrimaryTuplet")
        if t is not None:
            d *= F(int(t.get("den")), int(t.get("num")))
        return d

    # ---- master bars -> events ------------------------------------------------
    mbars = []
    pitch_errors = 0
    for mi, mb in enumerate(root.findall("MasterBars/MasterBar")):
        num, den = (int(x) for x in mb.findtext("Time").split("/"))
        length = F(num * 4, den)
        rep = mb.find("Repeat")
        alt = mb.findtext("AlternateEndings")
        sec = mb.find("Section")
        info = {
            "num": num, "den": den, "length": length,
            "repeatStart": rep is not None and rep.get("start") == "true",
            "repeatEnd": rep is not None and rep.get("end") == "true",
            "repeatCount": int(rep.get("count")) if rep is not None and rep.get("end") == "true" else 2,
            "alt": {int(x) for x in alt.split()} if alt else set(),
            "section": " ".join(((sec.findtext("Letter") or "") + " " + (sec.findtext("Text") or "")).split()) if sec is not None else None,
            "doubleBar": mb.find("DoubleBar") is not None,
            "tripletFeel": mb.findtext("TripletFeel"),
            "events": [], "graces": [], "rests": [], "lostGraces": 0,
        }
        bar = bars_by_id[mb.findtext("Bars").split()[a.track]]
        for vid in bar.findtext("Voices").split():
            if vid == "-1":
                continue
            t = F(0)
            pending_graces = []
            for bid in (voices[vid].findtext("Beats") or "").split():
                b = beats[bid]
                d = duration(rhythms[b.find("Rhythm").get("ref")])
                grace = b.findtext("GraceNotes")
                nl = []
                for nid in (b.findtext("Notes") or "").split():
                    n = notes[nid]
                    s = int(prop(n, "String").findtext("String"))
                    fret = int(prop(n, "Fret").findtext("Fret"))
                    midi_p = prop(n, "Midi")
                    if midi_p is not None and int(midi_p.findtext("Number")) != pitches[s] + fret + capo and \
                            int(midi_p.findtext("Number")) != pitches[s] + fret:
                        pitch_errors += 1
                    tie = n.find("Tie")
                    slide = prop(n, "Slide")
                    h_type = prop(n, "HarmonicType")
                    h_exact = True
                    if h_type is not None:
                        fret, h_exact = harmonic_fret(fret, h_type.findtext("HType"),
                                                      float(prop(n, "HarmonicFret").findtext("HFret")))
                    nl.append({
                        "string": s, "fret": fret,
                        "tieDest": tie is not None and tie.get("destination") == "true",
                        "vibrato": n.find("Vibrato") is not None,
                        "slide": int(slide.findtext("Flags")) if slide is not None else 0,
                        "hopoDest": prop(n, "HopoDestination") is not None,
                        "muted": prop(n, "Muted") is not None,
                        "harmonic": h_type is not None,
                        "harmonicExact": h_exact,
                        # Guitar Pro's accent bit field: 1 staccato, 4 heavy
                        # accent, 8 accent (16 tenuto has no Strum form).
                        "accent": int(n.findtext("Accent") or 0),
                    })
                leg = b.find("Legato")
                # A strum arrow is Brush, an alternate-picking mark PickStroke.
                ps = prop(b, "PickStroke")
                stroke = ps if ps is not None else prop(b, "Brush")
                ev = {"t": t, "notes": nl, "arpeggio": b.findtext("Arpeggio"),
                      "pick": stroke.findtext("Direction") if stroke is not None else None,
                      "chord": b.findtext("Chord"),
                      "legatoDest": leg is not None and leg.get("destination") == "true",
                      "voice": vid, "text": b.findtext("FreeText")}
                if grace:
                    ev["grace"] = grace
                    pending_graces.append(ev)
                    continue
                for gev in pending_graces:
                    gev["t"] = t
                    info["graces"].append(gev)
                pending_graces = []
                if nl:
                    info["events"].append(ev)
                else:
                    info["rests"].append(t)
                t += d
            # Graces after the voice's last beat lead into the next bar,
            # which this bar's slots cannot hold. Counted, for the report.
            info["lostGraces"] += len(pending_graces)
            if t < length and vid == bar.findtext("Voices").split()[0]:
                info["short"] = t
            if t > length:
                report.append(f"score bar {mi + 1}: voice {vid} holds {t} quarters in a {length}-quarter bar")
        mbars.append(info)
    if pitch_errors:
        report.append(f"{pitch_errors} notes whose Midi pitch disagrees with string + fret: check the tuning")

    # ---- playing order: keep repeats; endings become endingPasses -----------
    # Strum 1.12.0 plays 1st/2nd endings (Measure.endingPasses). Older
    # versions play every bar on every pass, so --write-out-endings unrolls
    # the repeats instead.
    has_alt = any(m["alt"] for m in mbars)
    write_out = has_alt and a.write_out_endings
    order = list(range(len(mbars)))
    if has_alt and not write_out:
        report.append("1st/2nd endings: written as endings, which Strum 1.12.0 and later plays; "
                      "older versions play both each time (--write-out-endings writes the repeats out)")
    if write_out:
        order, i, start, pass_no, jumped = [], 0, 0, 1, False
        guard = 0
        while i < len(mbars) and guard < 10000:
            guard += 1
            m = mbars[i]
            if m["repeatStart"] and not jumped:
                start, pass_no = i, 1
            jumped = False
            if m["alt"] and pass_no not in m["alt"]:
                i += 1
                continue
            order.append(i)
            if m["repeatEnd"] and pass_no < m["repeatCount"]:
                pass_no += 1
                i, jumped = start, True
                continue
            i += 1
        report.append(f"1st/2nd endings: the repeats are written out for older versions "
                      f"({len(mbars)} bars in the score, {len(order)} played)")

    # ---- grid choice ----------------------------------------------------------
    all_simple_quarter = all(m["den"] == 4 for m in mbars)
    candidates = [1, 2, 4, 8] + ([3] if all_simple_quarter else [])
    if a.grid != "auto":
        candidates = [int(a.grid)]
    sec_len = 60 / bpm

    def place(m, g):
        """Map one bar's onsets to slots on grid g.

        Returns (onset -> slot, grace slot -> grace event, timing errors in
        seconds, graces dropped), or None when the onsets do not fit."""
        n_slots = int(m["length"] * g)
        ideal = sorted({e["t"] for e in m["events"]} | set(m["rests"]))
        slots, errs, last = {}, [], -1
        for t in ideal:
            s = max(round(t * g), last + 1)
            if s >= n_slots:
                return None
            slots[t] = s
            errs.append(abs(F(s, g) - t) * F(sec_len).limit_denominator(10 ** 6))
            last = s
        taken = set(slots.values())
        grace_at, grace_on, dropped = {}, {}, 0
        note_times = {e["t"] for e in m["events"]}
        for gev in m["graces"]:
            if not a.grace_slots:
                # Strum 1.12.0: a grace rides on the beat it leads into and
                # takes no slot. One leading into a rest has no note to join.
                if gev["t"] in note_times:
                    grace_on.setdefault(slots[gev["t"]], []).append(gev)
                else:
                    dropped += 1
                continue
            main = slots.get(gev["t"], round(gev["t"] * g))
            if gev.get("grace") == "BeforeBeat" and main - 1 >= 0 and main - 1 not in taken:
                grace_at[main - 1] = gev
                taken.add(main - 1)
            elif main + 1 < n_slots and main + 1 not in taken:
                # On the beat: the grace takes the main note's slot, the note moves one later.
                for t, s in slots.items():
                    if s == main:
                        slots[t] = main + 1
                taken.add(main + 1)
                grace_at[main] = gev
            else:
                dropped += 1
        return slots, grace_at, errs, dropped, grace_on

    best = None
    scores = []
    for g in candidates:
        if any(meter_for(m["length"], g) is None for m in mbars):
            continue
        total, worst, ok = 0.0, 0.0, True
        for m in mbars:
            r = place(m, g)
            if r is None:
                ok = False
                break
            # A dropped grace note costs as much as a 140 ms timing error.
            total += sum(float(e) ** 2 for e in r[2]) + 0.02 * r[3]
            worst = max([worst] + [float(e) for e in r[2]])
        if not ok:
            continue
        cost = total + 1e-6 * g
        scores.append((g, worst, cost))
        if best is None or cost < best[2]:
            best = (g, worst, cost)
    if best is None:
        sys.exit("No Strum grid fits every bar (more than 32 onsets in a bar?). Split bars by hand.")
    g = best[0]
    out_bpm = bpm * 1.5 if g == 3 else bpm  # the opening tempo; the song's is set with the sections
    if g == 3:
        report.append("grid: triplet (each 4/4 bar written as 12/8, bpm x1.5 so the beat keeps its speed)")
    for cg, worst, _ in scores:
        report.append(f"  grid {cg} slots/quarter: worst onset error {worst * 1000:.0f} ms"
                      + ("  <- chosen" if cg == g else ""))

    # ---- build bars ------------------------------------------------------------
    lib = chord_library_ids().get(tuning, set())
    lib_frets, plain_slash = chord_library_frets(), []
    custom_chords, bar_specs, approx_bars, dropped_graces = {}, {}, [], []
    last_pin, last_fret = None, {}
    pending_slide = {}
    off_harmonics = []

    def chord_pin(cid):
        item = diagrams.get(cid)
        if item is None:
            return None
        name = (item.get("name") or "").replace("♭", "b").replace("♯", "#").replace(" ", "")
        name = re.sub(r"(7M|Maj7|M7|Δ7?)", "maj7", name).replace("°", "dim")
        name = re.sub(r"^([A-G][#b]?)min", r"\1m", name)
        name = re.sub(r"\((add\d+)\)", r"\1", name)
        # "A(AC#E)": some arrangers add the chord's notes in brackets.
        name = re.sub(r"\((?:[A-G][#b]?){2,}\)$", "", name)
        name = re.sub(r"sus$", "sus4", name)
        if not name:
            return None
        def built_in(named):
            # The library holds one spelling of each sharp or flat root, and
            # not the same one for every chord (Ab but G#m): try the other.
            other = ENHARMONIC.get(named[:2])
            for spelled in (named, other + named[2:] if other else None):
                if spelled and CHORD_PREFIX.get(tuning, "") + spelled in lib:
                    return CHORD_PREFIX.get(tuning, "") + spelled
            return None

        if built_in(name):
            return built_in(name)
        dg = item.find("Diagram")
        # A diagram writes each fret counted from its baseFret, and 0 for
        # an open string: read as absolute, a chord drawn at the 5th fret
        # came out at the 1st.
        base = max(0, int(dg.get("baseFret") or 0))
        # A slash chord drawn with the plain chord's frets is that chord:
        # Strum names a shape, not a bass note (owner, 2026-11-20). G/D at
        # 0 2 3 2 is the built-in G. A muted or different string keeps it a
        # custom chord, and G6/9 is no slash chord.
        slash = re.fullmatch(r"([^/]+)/[A-G][#b]?", name)
        plain = built_in(slash.group(1)) if slash else None
        if plain:
            drawn = [None] * n_str
            for fr in dg.findall("Fret"):
                s, f = int(fr.get("string")), int(fr.get("fret"))
                if 0 <= s < n_str:
                    drawn[s] = f + base if f > 0 else 0
            if drawn == lib_frets.get(plain):
                written = (item.get("name") or "").strip()
                if written not in plain_slash:
                    plain_slash.append(written)
                return plain
        if name not in custom_chords:
            presses, open_ = [], []
            fingers = {(int(p.get("string")), int(p.get("fret"))): FINGERS.get(p.get("finger"))
                       for p in dg.iter("Position")}
            for fr in dg.findall("Fret"):
                s, f = int(fr.get("string")), int(fr.get("fret"))
                if f == 0:
                    open_.append(s)
                else:
                    presses.append([s, f + base])
            custom_chords[name] = {"presses": presses, "open": sorted(open_), "source": None}
        return name

    for out_i, mi in enumerate(order):
        m = mbars[mi]
        bar_no = out_i + 1
        slots, grace_at, errs, n_dropped, grace_on = place(m, g)
        if n_dropped or m["lostGraces"]:
            dropped_graces.append(bar_no)
        if errs and max(errs) * 1000 > 1:
            approx_bars.append((bar_no, mi + 1, float(max(errs)) * 1000))
        used = {}
        # Merge events from all voices that land on one slot.
        for ev in sorted(m["events"], key=lambda e: e["t"]):
            s = slots[ev["t"]]
            used.setdefault(s, []).append(ev)
        rest_slots = {slots[t] for t in m["rests"]} - set(used)
        tokens = []
        for s in sorted(set(used) | set(grace_at) | rest_slots):
            if s in rest_slots and s not in grace_at:
                tokens.append(f"{s}:rest")
                continue
            evs = [grace_at[s]] if s in grace_at else used[s]
            kind = "g" if s in grace_at else "f"
            pin = None
            strike = {}
            # Grace notes (1.12.0): "(A1h,E0)" before the beat, "[...]" on it,
            # in play order. Several can share a string (a 3-2-0 pull-off run),
            # each linked into what follows on it: its next grace, or the
            # beat's note. Strum keeps four, the ones nearest the beat.
            on_beat = any(gev.get("grace") == "OnBeat" for gev in grace_on.get(s, []))
            all_graces = [n for gev in grace_on.get(s, []) for n in gev["notes"]]
            gnotes = [n for n in all_graces if not n["muted"]]
            if len(gnotes) > 4 or len(gnotes) < len(all_graces):
                dropped_graces.append(bar_no)  # a dead grace has no fret to write
                gnotes = gnotes[-4:]
            mains = {n["string"]: n for ev in evs for n in ev["notes"]
                     if not n["tieDest"] and not n["muted"]}
            legato_into = any(ev["legatoDest"] for ev in evs)
            graces, grace_strings = [], {n["string"] for n in gnotes}
            for gi, n in enumerate(gnotes):
                nxt = next((m for m in gnotes[gi + 1:] if m["string"] == n["string"]),
                           mains.get(n["string"]))
                gtr = ""
                if nxt is not None:
                    if nxt["hopoDest"]:
                        gtr = "h" if nxt["fret"] > n["fret"] else "p"
                    elif n["slide"] & 3:
                        gtr = "u" if nxt["fret"] > n["fret"] else "d"
                    elif nxt is mains.get(n["string"]) and legato_into:
                        gtr = "l"
                graces.append(f"{string_names[n['string']]}{n['fret']}{gtr}")
            grace_prefix = ""
            if graces:
                grace_prefix = ("[{}]" if on_beat else "({})").format(",".join(graces))
            # Accent and staccato are the beat's in Strum (1.12.0): any note
            # carrying one marks the beat, as 89% of the library already does.
            accent_bits = 0
            for ev in evs:
                if ev["arpeggio"]:
                    kind = "r" if ev["arpeggio"] == "Down" else "R"
                elif ev["pick"] and len(ev["notes"]) >= 2 and kind == "f":
                    kind = "D" if ev["pick"] == "Down" else "U"
                if ev["chord"] is not None:
                    pin = chord_pin(ev["chord"])
                for n in ev["notes"]:
                    if n["tieDest"]:
                        continue
                    accent_bits |= n["accent"]
                    fret = "x" if n["muted"] else str(n["fret"])
                    tr = ""
                    # A grace on the string carries the link into this note.
                    if not n["muted"] and n["string"] not in grace_strings:
                        prev = last_fret.get(n["string"])
                        if n["hopoDest"] and prev is not None:
                            tr = "h" if n["fret"] > prev else "p"
                        elif pending_slide.get(n["string"]) and prev is not None:
                            tr = "u" if n["fret"] > prev else "d"
                        elif n["slide"] & 16:
                            tr = "u"
                        elif n["slide"] & 32:
                            tr = "d"
                        elif ev["legatoDest"]:
                            tr = "l"
                        if n["slide"] & (4 | 8):
                            report.append(f"bar {bar_no}: slide out of a note dropped (Strum has no slide-out)")
                    pending_slide[n["string"]] = bool(n["slide"] & 3)
                    orn = ("v" if n["vibrato"] else "") + ("o" if n["harmonic"] else "")
                    if not n["harmonicExact"]:
                        off_harmonics.append(bar_no)
                    strike[n["string"]] = f"{string_names[n['string']]}{fret}{tr}{orn}"
                    if not n["muted"]:
                        last_fret[n["string"]] = n["fret"]
            # Strum keeps graces only on a beat that frets a note: a tied
            # beat strikes nothing and a chuck has no fret to lead into.
            if grace_prefix and all(v[1:2] == "x" for v in strike.values()):
                dropped_graces.append(bar_no)
                grace_prefix = ""
            if not strike:
                continue  # only tied notes: a sustain slot
            if all(v[1:2] == "x" for v in strike.values()) and kind == "f":
                kind = "M"
            body = ",".join(strike[k] for k in sorted(strike))
            if pin and pin != last_pin:
                body += f"@{pin}"
                last_pin = pin
            marks = (">" if accent_bits & (4 | 8) else "") + ("." if accent_bits & 1 else "")
            if marks and kind == "g":
                marks = ""  # a grace takes no marks
            tokens.append(f"{s}:{kind}{marks}:{grace_prefix}{body}")
        spec_bar = {"slots": " ".join(tokens)}
        if not write_out:
            spec_bar.update(repeatStart=m["repeatStart"], repeatEnd=m["repeatEnd"], repeatCount=m["repeatCount"])
            passes = sum(1 << (p - 1) for p in m["alt"] if 1 <= p <= 16)
            if passes:
                spec_bar["endingPasses"] = passes
        if "short" in m and out_i == 0:
            spec_bar["activeSlots"] = max(1, int(m["short"] * g))
            report.append("bar 1 is a pickup: written as a shortened bar")
        bar_specs[str(bar_no)] = spec_bar if len(spec_bar) > 1 else spec_bar["slots"]

    # ---- sections: GP section marks, meter changes, double bars -----------------
    sections = []
    cur = None
    for out_i, mi in enumerate(order):
        m = mbars[mi]
        num, den, ue = meter_for(m["length"], g)
        meter = {"numerator": num, "denominator": den, "usesEighths": ue}
        prev = mbars[order[out_i - 1]] if out_i else None
        tempo = tempo_of(mi)
        new = (cur is None or m["section"] or meter != cur["meter"] or tempo != cur["tempo"]
               or (prev is not None and prev["doubleBar"]) or out_i + 1 - cur["first"] >= 100)
        if new:
            cur = {"name": m["section"] or f"Part {len(sections) + 1}", "first": out_i + 1,
                   "last": out_i + 1, "meter": meter, "tempo": tempo}
            sections.append(cur)
        else:
            cur["last"] = out_i + 1
    if len(sections) > 50:
        sys.exit(f"{len(sections)} sections; Strum keeps 50. Merge some by hand in the spec.")
    meters = collections.Counter(json.dumps(s["meter"], sort_keys=True) for s in sections)
    song_meter = json.loads(meters.most_common(1)[0][0])
    for s in sections:
        if s["meter"] == song_meter:
            del s["meter"]
    if sections and all(s["name"].startswith("Part ") for s in sections) and len(sections) == 1:
        sections[0]["name"] = title
    # The song's tempo is the one most bars play at; a section at another
    # keeps its own (Strum 1.12.0). A triplet grid writes every tempo x1.5.
    tempo_bars = collections.Counter()
    for s in sections:
        tempo_bars[s["tempo"]] += s["last"] - s["first"] + 1
    song_tempo = tempo_bars.most_common(1)[0][0] if tempo_bars else bpm
    grid_scale = 1.5 if g == 3 else 1
    for s in sections:
        tempo = s.pop("tempo")
        if round(tempo * grid_scale) != round(song_tempo * grid_scale):
            s["bpm"] = round(tempo * grid_scale)
    if any("bpm" in s for s in sections):
        where = ", ".join(f"{s['name']} {s['bpm']}" for s in sections if "bpm" in s)
        report.append(f"tempo: {round(song_tempo * grid_scale)} bpm, sections at their own ({where}); "
                      "Strum 1.12.0 and later plays them, older versions play the song's tempo")
    if mid_bar_marks:
        report.append(f"tempo marks inside bars {sorted(set(mid_bar_marks))}: applied from the next bar")
    if gradual_marks:
        report.append(f"gradual tempo changes (rit. or accel.) from bars {sorted(set(gradual_marks))}: "
                      "played as a step to the mark's tempo")

    for bar_no, src, ms in approx_bars:
        report.append(f"bar {bar_no}: onsets moved up to {ms:.0f} ms to fit the grid")
    if dropped_graces:
        report.append(f"grace notes dropped in bars {sorted(set(dropped_graces))}: "
                      + ("no free slot" if a.grace_slots
                         else "no fretted note to lead into (a rest, a tie, a dead note or the next "
                              "bar's first beat), a dead grace, or more than four on a beat"))
    if off_harmonics:
        report.append(f"harmonics Strum cannot pitch exactly in bars {sorted(set(off_harmonics))}")
    # ---- swing: the song's most common feel, a section's own where it differs
    # Strum 1.12.0 plays triplet-feel eighths and sixteenths (`swing`). A
    # triplet grid (g == 3) already spells the swing out in its slots.
    FEELS = {"Triplet8th": "eighth", "Triplet16th": "sixteenth"}
    feel_at = {}
    odd_feel_bars = []
    for out_i, mi in enumerate(order):
        raw = mbars[mi]["tripletFeel"] or ""
        if raw and raw not in FEELS:
            odd_feel_bars.append(out_i + 1)
        feel_at[out_i + 1] = "" if g == 3 else FEELS.get(raw, "")
    song_swing = collections.Counter(feel_at.values()).most_common(1)[0][0] if feel_at else ""
    mixed_sections = []
    for s in sections:
        feels = collections.Counter(feel_at.get(b, "") for b in range(s["first"], s["last"] + 1))
        if len(feels) > 1:
            mixed_sections.append(s["name"])
        feel = feels.most_common(1)[0][0]
        if feel != song_swing:
            s["swing"] = feel
    if song_swing or any("swing" in s for s in sections):
        where = ", ".join(f"{s['name']}: {s['swing'] or 'straight'}" for s in sections if "swing" in s)
        report.append(f"swing: {song_swing or 'straight'}{' (sections ' + where + ')' if where else ''}; "
                      "Strum 1.12.0 and later plays it, older versions play straight")
    if mixed_sections:
        report.append(f"swing changes inside sections {mixed_sections}: each takes its most common feel; "
                      "split the section in the spec to keep the change")
    if odd_feel_bars:
        report.append(f"swing feel Strum has no form for (dotted or Scottish) in bars "
                      f"{odd_feel_bars[:12]}{' …' if len(odd_feel_bars) > 12 else ''}: played straight")
    if custom_chords:
        report.append(f"custom chords (not in Strum's {tuning} library): {', '.join(sorted(custom_chords))}")
    if plain_slash:
        report.append(f"slash chords named as the chord before the slash, which has the same frets: {', '.join(plain_slash)}")

    NOTED = ("bar ", "1st/2nd", "swing", "grid:", "tempo", "gradual tempo")
    notes_txt = "\n\n".join(filter(None, [
        f"{gp_artist}." if gp_artist else None,
        f"© {copyright_}. Personal practice copy, converted from the Guitar Pro file." if copyright_ else
        "Converted from the Guitar Pro file.",
        octave_note.strip() or None,
        "Fitting notes: " + "; ".join(r for r in report if r.startswith(NOTED))
        if any(r.startswith(NOTED) for r in report) else None,
    ]))
    out_bpm = song_tempo * grid_scale
    spec = {"title": title, "artist": artist, "bpm": round(out_bpm), "capoFret": capo, "swing": song_swing,
            "instrument": instrument, "tuning": tuning if tuning != "custom" else "highG",
            "meter": song_meter, "notes": notes_txt, "stringNames": string_names,
            "customChords": custom_chords, "sections": sections, "bars": bar_specs}
    if custom_tuning:
        spec["customTuning"] = custom_tuning
    a.outdir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r'[\\/:*?"<>|]', "-", title)
    spec_path = a.outdir / f"{safe}.spec.json"
    out_path = a.outdir / f"{safe}.strum"
    spec_path.write_text(json.dumps(spec, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{a.gp.name}: {len(order)} bars, tuning {tuning}, {round(out_bpm)} bpm, grid {g}/quarter")
    for r in report:
        print("  " + r)
    sys.stdout.flush()
    subprocess.run([sys.executable, "-I", str(HERE / "build_strum.py"), str(spec_path), str(out_path)], check=True)
    subprocess.run([sys.executable, "-I", str(HERE / "validate_strum.py"), str(out_path)])


main()
