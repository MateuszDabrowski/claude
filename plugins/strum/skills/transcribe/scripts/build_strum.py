#!/usr/bin/env python3
"""Build a .strum file from a slot-map spec (JSON).

Usage:
    python3 -I build_strum.py SPEC.json OUT.strum [--columns columns.txt]

--columns cross-checks every bar's notes, in order, against the fret columns
`pdf_frets.py` extracted, and stops on the first mismatch. A grace note is one
column either way: a "g" event with its own slot, or one of a beat's GRACES.

Spec format (gp_to_strum.py writes the same format):

{
  "title": "...", "artist": "...", "bpm": 60, "capoFret": 0,
  "instrument": "ukulele", "tuning": "highG",
  "meter": {"numerator": 8, "denominator": 8, "usesEighths": true},
  "swing": "eighth",                             optional: "", "eighth" or "sixteenth" (Strum 1.12.0+)
  "notes": "free text: arranger, copyright, approximations",
  "stringNames": ["G", "C", "E", "A"],          optional; default per tuning
  "customChords": {"D5": {"presses": [[0, 2], [1, 2]], "open": [], "source": null}},
  "customTuning": {"name": "...", "openStringMIDI": [...],
                   "stringNames": ["g", "B", "E", "A"]},      optional; stringNames are what Strum
                                                 shows on the tab, default the spec's own letters
  "sections": [{"name": "A", "first": 1, "last": 12,
                "meter": {...}, "swing": "", "bpm": 72}],
                                                meter optional, overrides the song's;
                                                swing optional, "" plays the section straight;
                                                bpm optional, the section's own tempo
                                                (Strum 1.12.0+, schema 7)
  "bars": {"1": "0:r:A0,E1,C2,G2@Dm 8:r:A0,E1,C2,G2",
           "2": {"slots": "...", "repeatStart": true, "repeatEnd": false,
                 "repeatCount": 2, "lyrics": null, "activeSlots": null,
                 "endingPasses": 1}}     optional: 1 = 1st time only, 2 = 2nd
                                         time only (Strum 1.12.0+, schema 7)
}

Slot map: space-separated events "SLOT:KIND[MARKS]:[GRACES]NOTES[@CHORD]", slot 0-based.
  KIND  f  pluck (fingerstyle)        g  grace note (a pluck, flagged for --columns)
        r  roll, string 0 -> last     R  roll, last string -> 0
        D  down strum   U  up strum   M  mute / chuck (notes may be dead "x")
        rest   (no NOTES): an explicit rest, which damps every string
  MARKS  optional, after KIND: > accent, . staccato, or both (Strum 1.12.0+, schema 7)
  GRACES optional, before NOTES (Strum 1.12.0+, schema 7): grace notes that take
        no slot, "(A1h,E0)" just before the beat or "[A1h]" on it, in play
        order, at most four; several may share a string. Each is <string
        name><fret>[transition], the transition leading into what follows on
        that string: its next grace, or the beat's note.
  NOTES comma-separated <string name><fret>[transition][ornaments]
        fret: a number, or x for a dead note
        transition (into this note): p pull-off, h hammer-on, u slide up,
                   d slide down, l legato
        ornaments: v vibrato, o harmonic (its fret sets the pitch, spec § 5.6)
  @CHORD  pins a chord name: a built-in id ("Dm", "g-C") or a customChords key.
        Written as a chord sheet spells it ("C", "Bbmaj7", "F#m"), it becomes
        the tuning's id ("g-C" on guitar). With no NOTES, a D, U, f, r or R
        event plays the chord's whole shape: "0:D:@C".
Slots with no event are sustain slots: the previous notes ring on.

Chord-sheet bars: a bar with "chords" and no "slots" is strummed from a
pattern, so a chord-and-lyrics song needs no slot maps at all.
  "strum"   one character per slot: D down, U up, M chuck, - no stroke,
            and nothing else. A sheet's "D DU UDU" is "D-DU-UDU": each gap
            is a missed stroke, written "-". Set it on the song, a section,
            or a bar; the nearest one wins.
  "chords"  the bar split into equal parts, one token each:
            "C" the whole bar; "C G" two halves; "C . . G" four beats, C for
            three. "." keeps the chord before it (across bars too), "N.C."
            stops the sound. Each chord is pinned on its first stroke, and
            again on the bar's first stroke.
  Example: "strum": "D-DU-UDU",
           "bars": {"1": {"chords": "C", "lyrics": "When the night"},
                    "2": {"chords": "Am . F G", "lyrics": "has come"}}
"""
from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path

DEFAULT_NAMES = {
    "highG": "GCEA", "lowG": "GCEA", "baritone": "DGBE",
    "guitarStandard": "EADGBe", "ebStandard": "EADGBe",
    "dropD": "DAdGBE", "dropC": "CGcFAD",
}
KIND_STRUM = {"f": "fingerstyle", "g": "fingerstyle", "r": "arpeggio-down",
              "R": "arpeggio-up", "D": "down", "U": "up", "M": "mute"}
TRANSITIONS = {"p": "pullOff", "h": "hammerOn", "u": "slideUp", "d": "slideDown", "l": "legato"}
ORNAMENTS = {"v": "vibrato", "o": "harmonic"}
NS = uuid.UUID("6f0c3c1e-5a52-4c38-9a8e-1f2d6a7b8c90")
CHORD_PREFIX = {"highG": "", "lowG": "", "baritone": "b-", "guitarStandard": "g-",
                "ebStandard": "g-", "dropD": "dd-", "dropC": "dd-"}
ENHARMONIC = {"C#": "Db", "Db": "C#", "D#": "Eb", "Eb": "D#", "F#": "Gb", "Gb": "F#",
              "G#": "Ab", "Ab": "G#", "A#": "Bb", "Bb": "A#"}
FILL_KINDS = set("DUfrR")
PATTERN_KIND = {"D": "D", "U": "U", "M": "M"}
NO_CHORD = {"N.C.", "NC", "N.C"}
LIBRARY = json.loads((Path(__file__).resolve().parent / "chords.json").read_text(encoding="utf-8"))


def resolve_chord(name, tuning, custom):
    """The id a chord-sheet name pins in this tuning, or None.

    A customChords key wins. Otherwise the name is spelled the library's way
    (Bbmaj7, not B♭Maj7) and given the tuning's prefix; a sharp or flat root
    is tried both ways, since the library holds one spelling of each."""
    if name in custom:
        return name
    ids = set(LIBRARY["tunings"].get(tuning, []))
    if name in ids:
        return name
    n = name.replace("♭", "b").replace("♯", "#").replace(" ", "")
    n = re.sub(r"(7M|Maj7|M7|Δ7?)", "maj7", n).replace("°", "dim").replace("+", "aug")
    n = re.sub(r"^([A-G][#b]?)min", r"\1m", n)
    n = re.sub(r"\((add\d+)\)", r"\1", n)
    n = re.sub(r"sus$", "sus4", n)
    prefix = CHORD_PREFIX.get(tuning, "")
    other = ENHARMONIC.get(n[:2])
    for spelled in (n, other + n[2:] if other else None):
        if spelled and prefix + spelled in ids:
            return prefix + spelled
    return None


def chord_notes(chord, tuning, custom, where):
    """{string: fret} the chord's whole shape sounds, muted strings left out."""
    if chord in custom:
        frets = {}
        for s, f in custom[chord]["presses"]:
            frets[s] = max(f, frets.get(s, 0))
        for s in custom[chord].get("open", []):
            frets.setdefault(s, 0)
        return frets
    cid = resolve_chord(chord, tuning, custom)
    if cid is None:
        sys.exit(f"{where}: {chord!r} is not one of Strum's built-in chords for "
                 f"{tuning or 'a custom tuning'}. "
                 f"Add it to customChords with its frets, or name a chord the library has.")
    return {s: f for s, f in enumerate(LIBRARY["frets"][cid]) if f is not None}


def expand_pattern(pattern, chords, slots, last_chord, names, tuning, custom, where):
    """A chord-sheet bar as a slot map, and the chord still sounding after it."""
    # Spaces are refused, not dropped: a sheet's "D DU UDU" means a missed
    # stroke at each gap, and dropping them shifted every stroke after it.
    strokes = pattern
    if len(strokes) != slots or set(strokes) - set("DUM-"):
        sys.exit(f"{where}: the strum pattern {pattern!r} needs {slots} characters, "
                 f"one per slot, each D, U, M or - (a sheet's \"D DU UDU\" is \"D-DU-UDU\")")
    tokens = chords.split()
    if not tokens or slots % len(tokens):
        sys.exit(f"{where}: {len(tokens)} chords do not split {slots} slots evenly; "
                 f"pad with '.' (\"C . . G\" is four beats)")
    width = slots // len(tokens)
    events, chord, bar_pinned = [], last_chord, False
    for t, token in enumerate(tokens):
        start = t * width
        changed = token != "."
        if token in NO_CHORD:
            chord = None
            events.append(f"{start}:rest")
            continue
        if changed:
            chord = token
        if chord is None:
            if changed or t == 0:
                sys.exit(f"{where}: no chord to strum; the bar needs a chord before '.'")
            continue
        shape = ",".join(f"{names[s]}{f}" for s, f in sorted(chord_notes(chord, tuning, custom, where).items()))
        pinned = False
        for i in range(start, start + width):
            kind = strokes[i]
            if kind == "-":
                continue
            if kind == "M":
                events.append(f"{i}:M:")
                continue
            pin = not pinned and (changed or not bar_pinned)
            events.append(f"{i}:{kind}:{shape}" + (f"@{chord}" if pin else ""))
            pinned = pinned or pin
            bar_pinned = True
        if changed and not pinned:
            sys.exit(f"{where}: {chord} starts at slot {start} but the pattern strums nothing "
                     f"while it lasts; change the pattern or write this bar's slots")
    return " ".join(events), chord


def slot_layout(meter):
    """Slot count and per-slot duration, mirroring Shared/Music/MeterLayout.swift."""
    n, d, e = meter["numerator"], meter["denominator"], meter["usesEighths"]
    compound = d == 8 and n % 3 == 0 and n > 3
    if compound:
        return n, "eighth"
    quarters = (4.0 / d) / (2.0 if e else 1.0)
    unit = {4.0: "whole", 2.0: "half", 1.0: "quarter", 0.5: "eighth",
            0.25: "sixteenth", 0.125: "thirtysecond"}.get(quarters)
    if unit is None:
        sys.exit(f"meter {n}/{d} usesEighths={e} has no Strum slot unit")
    return n * (2 if e else 1), unit


def parse_events(spec_text, names, where, fill):
    note_re = re.compile(rf"([{re.escape(''.join(names))}])(x|\d+)([phudl]?)([vo]*)$")
    grace_re = re.compile(rf"([{re.escape(''.join(names))}])(\d+)([phudl]?)$")
    events = []
    for tok in spec_text.split():
        parts = tok.split(":", 2)
        if len(parts) == 2 and parts[1] == "rest":
            events.append((int(parts[0]), "rest", [], None, "", None))
            continue
        kind_marks = parts[1] if len(parts) == 3 else ""
        kind, marks = kind_marks.rstrip(">."), kind_marks[len(kind_marks.rstrip(">.")):]
        if len(parts) != 3 or kind not in KIND_STRUM:
            sys.exit(f"{where}: bad event {tok!r}")
        slot, rest = parts[0], parts[2]
        graces = None
        # rest[:1], not rest[0] in: "" is in every string, and a chuck "3:M:"
        # has no notes.
        if rest[:1] and rest[0] in "([":
            close = ")" if rest[0] == "(" else "]"
            end = rest.find(close)
            if end < 0:
                sys.exit(f"{where}: unclosed grace notes in {tok!r}")
            gnotes = []
            for gtok in filter(None, rest[1:end].split(",")):
                m = grace_re.match(gtok)
                if not m:
                    sys.exit(f"{where}: bad grace note {gtok!r} in {tok!r}")
                grace = {"string": names.index(m[1]), "fret": int(m[2])}
                if m[3]:
                    grace["transition"] = TRANSITIONS[m[3]]
                gnotes.append(grace)
            if len(gnotes) > 4:
                sys.exit(f"{where}: more than four grace notes in {tok!r}; Strum keeps four")
            graces = {"notes": gnotes}
            if close == "]":
                graces["onBeat"] = True
            rest = rest[end + 1:]
        chord = None
        if "@" in rest:
            rest, chord = rest.split("@", 1)
        notes = []
        for n in filter(None, rest.split(",")):
            m = note_re.match(n)
            if not m:
                sys.exit(f"{where}: bad note {n!r} in {tok!r} (strings are {names})")
            note = {"string": names.index(m[1]), "fret": -1 if m[2] == "x" else int(m[2])}
            if m[3]:
                note["transition"] = TRANSITIONS[m[3]]
            for o in m[4]:
                note["ornament"] = ORNAMENTS[o]
            notes.append(note)
        if not notes and chord and kind in FILL_KINDS:
            notes = [{"string": s, "fret": f} for s, f in sorted(fill(chord, f"{where} {tok!r}").items())]
        if not notes and kind != "M":
            sys.exit(f"{where}: {tok!r} strikes nothing; leave the slot out to sustain")
        events.append((int(slot), kind, notes, chord, marks, graces))
    return events


def load_columns(path, n_strings):
    cols = {}
    for line in open(path, encoding="utf-8"):
        m = re.match(r"m(\d+)\s+(.*)", line)
        if not m:
            continue
        bar = []
        for g, body in re.findall(r"(g?)\s*\d+\[([^\]]*)\]", m[2]):
            d = {s: f for s, f in zip(range(n_strings - 1, -1, -1), body.split())
                 if f != "-" and not f.startswith("(")}
            if d:
                bar.append((g == "g", d))
        cols[int(m[1])] = bar
    return cols


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    out_path = sys.argv[2]
    tuning = spec.get("tuning", "highG")
    names = list(spec.get("stringNames") or DEFAULT_NAMES.get(tuning, ""))
    if not names:
        sys.exit("custom tuning: give stringNames, one distinct letter per string")
    if len(set(names)) != len(names):
        sys.exit(f"stringNames must be distinct letters (case counts): {names}")
    columns = None
    if "--columns" in sys.argv:
        columns = load_columns(sys.argv[sys.argv.index("--columns") + 1], len(names))

    custom = spec.get("customChords") or {}
    custom_id = {k: str(uuid.uuid5(NS, f"{tuning}/{k}")).upper() for k in custom}
    used_custom = set()
    song_meter = spec["meter"]
    sections = []
    # The built-in chords belong to the tuning a custom tuning is not: it
    # pins customChords only.
    chord_tuning = None if spec.get("customTuning") else tuning
    fill = lambda chord, where: chord_notes(chord, chord_tuning, custom, where)
    last_chord = None
    for si, sec in enumerate(spec["sections"]):
        meter = sec.get("meter") or song_meter
        slots, unit = slot_layout(meter)
        if slots > 32:
            sys.exit(f"section {sec['name']!r}: {slots} slots per bar; Strum keeps 32")
        measures = []
        for mi, bar in enumerate(range(sec["first"], sec["last"] + 1)):
            raw = spec["bars"].get(str(bar), "")
            info = raw if isinstance(raw, dict) else {"slots": raw}
            where = f"bar {bar}"
            if "chords" in info and "slots" not in info:
                pattern = info.get("strum") or sec.get("strum") or spec.get("strum")
                if not pattern:
                    sys.exit(f"{where}: a chords bar needs a strum pattern on the song, its section or the bar")
                text, last_chord = expand_pattern(pattern, info["chords"], slots, last_chord,
                                                  names, chord_tuning, custom, where)
                info = dict(info, slots=text)
                events = parse_events(text, names, where, fill)
            else:
                events = parse_events(info.get("slots", ""), names, where, fill)
                for e in events:
                    if e[3]:
                        last_chord = e[3]
            if columns is not None:
                # A grace that takes no slot is still a column in the PDF,
                # just before its beat's: without these a bar holding one
                # never matched and the build stopped.
                mine = []
                for _, k, notes, _, _, graces in events:
                    mine += [(True, {g["string"]: str(g["fret"])}) for g in (graces or {}).get("notes", [])]
                    if notes:
                        mine.append((k == "g", {n["string"]: str(n["fret"]) for n in notes}))
                if mine != columns.get(bar, []):
                    sys.exit(f"{where} does not match the PDF columns:\n  spec {mine}\n  pdf  {columns.get(bar)}")
            used = [e[0] for e in events]
            if used != sorted(set(used)) or any(not 0 <= s < slots for s in used):
                sys.exit(f"{where}: slots {used} must be increasing, unique and inside 0..{slots - 1}")
            by_slot = {e[0]: e for e in events}
            beats = []
            for i in range(slots):
                beat = {"index": i, "duration": unit, "dotted": False, "isRest": False,
                        "isDrumHit": False, "strum": "none", "pinnedChordName": None, "notes": []}
                if i in by_slot:
                    _, kind, notes, chord, marks, graces = by_slot[i]
                    if kind == "rest":
                        beat["isRest"] = True
                    else:
                        strings = [n["string"] for n in notes]
                        if len(strings) != len(set(strings)):
                            sys.exit(f"{where} slot {i}: a string appears twice")
                        beat["strum"] = KIND_STRUM[kind]
                        beat["notes"] = sorted(notes, key=lambda n: n["string"])
                        if ">" in marks:
                            beat["isAccented"] = True
                        if "." in marks:
                            beat["isStaccato"] = True
                        if graces and graces["notes"]:
                            beat["graceNotes"] = graces
                        if chord:
                            if chord in custom:
                                used_custom.add(chord)
                                beat["pinnedChordName"] = f"cc-{custom_id[chord]}"
                            else:
                                # A name the library lacks stays as written,
                                # and validate_strum.py lists it.
                                beat["pinnedChordName"] = resolve_chord(chord, chord_tuning, custom) or chord
                beats.append(beat)
            measure = {
                "index": mi,
                "repeatStart": bool(info.get("repeatStart", False)),
                "repeatEnd": bool(info.get("repeatEnd", False)),
                "repeatCount": int(info.get("repeatCount", 2)),
                "lyrics": info.get("lyrics"),
                "activeBeatSlotCount": info.get("activeSlots"),
                "beats": beats,
            }
            if info.get("endingPasses"):
                measure["endingPasses"] = int(info["endingPasses"])
            measures.append(measure)
        override = sec.get("meter")
        sections.append({
            "index": si, "name": sec["name"], "isCollapsed": False, "strummingPatternID": None,
            "timeSignatureNumerator": override["numerator"] if override else None,
            "timeSignatureDenominator": override["denominator"] if override else None,
            "usesEighths": override["usesEighths"] if override else None,
            "measures": measures,
        })
        if "swing" in sec:
            sections[-1]["swing"] = sec["swing"]
        if sec.get("bpm"):
            sections[-1]["bpm"] = int(round(sec["bpm"]))

    # Schema 7 only when the file uses a 1.12.0 key, so a plain song imports
    # into 1.11.0 without the "details missing" note.
    uses_schema7 = (bool(spec.get("swing")) or any("swing" in s or "bpm" in s for s in sections)
                    or any("endingPasses" in m for s in sections for m in s["measures"])
                    or any(b.get("isAccented") or b.get("isStaccato") or b.get("graceNotes")
                           for s in sections for m in s["measures"] for b in m["beats"]))
    song = {
        "schemaVersion": 7 if uses_schema7 else 6,
        "title": spec["title"], "artist": spec.get("artist", ""),
        "bpm": int(round(spec["bpm"])), "capoFret": spec.get("capoFret", 0),
        "timeSignatureNumerator": song_meter["numerator"],
        "timeSignatureDenominator": song_meter["denominator"],
        "instrument": spec.get("instrument", "ukulele"), "tuning": tuning,
        "usesEighths": song_meter["usesEighths"],
        "strummingPatternID": "freeform", "fingerOverrides": {},
        "notes": spec.get("notes"), "sections": sections,
    }
    if spec.get("swing"):
        song["swing"] = spec["swing"]
    if tuning in ("ebStandard", "dropC"):
        song["minimumReaderVersion"] = 5
    ct = spec.get("customTuning")
    if ct:
        tid = "ct-" + str(uuid.uuid5(NS, "tuning/" + " ".join(map(str, ct["openStringMIDI"])))).upper()
        song["tuning"] = tid
        song["minimumReaderVersion"] = max(3, song.get("minimumReaderVersion", 1))
        song["customTunings"] = [{"id": tid, "name": ct["name"], "instrument": song["instrument"],
                                  "openStringMIDI": ct["openStringMIDI"], "stringNames": ct.get("stringNames", names)}]
    if used_custom:
        song["customChords"] = [{
            "id": custom_id[k], "name": k, "instrument": song["instrument"], "tuning": song["tuning"],
            "presses": [{"string": s, "fret": f, "finger": None} for s, f in custom[k]["presses"]],
            "openStrings": custom[k].get("open", []), "sourceChordID": custom[k].get("source"),
        } for k in sorted(used_custom)]
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(song, f, indent=2, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    strikes = sum(1 for s in sections for m in s["measures"] for b in m["beats"] if b["notes"])
    print(f"wrote {out_path}: {sum(len(s['measures']) for s in sections)} bars in "
          f"{len(sections)} sections, {strikes} strikes"
          + (", every bar matches the PDF columns" if columns is not None else ""))
    # The ids the chord names became, so a name that resolved to the wrong
    # chord, or to none, shows before the file is imported.
    pinned = dict.fromkeys(b["pinnedChordName"] for s in sections for m in s["measures"]
                           for b in m["beats"] if b["pinnedChordName"])
    names_by_id = {f"cc-{v}": k for k, v in custom_id.items()}
    if pinned:
        print("chords: " + ", ".join(names_by_id.get(c, c) + (" (custom)" if c in names_by_id else "")
                                     for c in pinned))


main()
