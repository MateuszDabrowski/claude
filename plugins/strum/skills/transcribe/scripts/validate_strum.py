#!/usr/bin/env python3
"""Check a .strum file against the import rules and the playback traps.

Usage:
    python3 -I validate_strum.py FILE.strum [--key D-minor]

Exit status 1 on a PROBLEM (the importer would refuse, repair or drop
something). WARNINGs are traps that import fine but sound or draw wrong:
  * a rolled chord whose last-rolled string is re-plucked before it has rung
    (Strum spreads a roll over 60% of its slot in string order, at most
    150 ms a string and at most a third of its shortest string's ring);
  * a hammer/pull/slide/legato with no drawable origin (renders as a stub);
  * a pitch outside the key, listed for a by-ear check (--key);
  * a fret above 24 (often two merged PDF digits);
  * an accent or staccato on a beat with no attack (Strum 1.12.0, schema 7).

The schema 7 fields are checked too: `swing`, `rowVisibility`, a section's
`bpm`, a bar's `endingPasses`, and a beat's `graceNotes` (four at most, on a
beat that frets a note).

Built-in chord ids are read from chords.json next to this script.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TUNINGS = {
    "highG": [67, 60, 64, 69], "lowG": [55, 60, 64, 69], "baritone": [50, 55, 59, 64],
    "guitarStandard": [40, 45, 50, 55, 59, 64], "dropD": [38, 45, 50, 55, 59, 64],
    "ebStandard": [39, 44, 49, 54, 58, 63], "dropC": [36, 43, 48, 53, 57, 62],
}
NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]
DUR = {"whole": 4, "half": 2, "quarter": 1, "eighth": .5, "sixteenth": .25, "thirtysecond": .125}
STRUMS = {"none", "down", "up", "fingerstyle", "arpeggio-up", "arpeggio-down", "mute", "drum", "preserve"}
TRANSITIONS = {"hammerOn", "pullOff", "slideUp", "slideDown", "legato"}
SWINGS = {"eighth", "sixteenth"}          # schema 7; "" only as a section override
ROWS = {"staff", "chords", "beatCounter", "tab", "strum", "lyrics"}
SCALES = {"major": [0, 2, 4, 5, 7, 9, 11], "minor": [0, 2, 3, 5, 7, 8, 10, 11, 9]}  # minor incl. harmonic/melodic 6-7


def chord_ids():
    lib = json.loads((HERE / "chords.json").read_text(encoding="utf-8"))
    return {t: set(ids) for t, ids in lib["tunings"].items()}


def harmonic_offset(fret):
    """`NoteOrnament.harmonicOffset`: what a harmonic adds to its fret's pitch."""
    return {12: 0, 19: 0, 24: 0, 7: 12, 16: 12, 5: 19, 9: 19}.get(fret, 12)


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    path = sys.argv[1]
    key = sys.argv[sys.argv.index("--key") + 1] if "--key" in sys.argv else None
    song = json.load(open(path, encoding="utf-8"))
    problems, warnings = [], []
    tuning = song["tuning"]
    custom_t = {t["id"]: t["openStringMIDI"] for t in song.get("customTunings") or []}
    open_midi = custom_t.get(tuning) or TUNINGS.get(tuning)
    if open_midi is None:
        problems.append(f"tuning {tuning!r} is neither built in nor in customTunings")
        open_midi = TUNINGS["highG"]
    if tuning.startswith("ct-") and song.get("minimumReaderVersion", 1) < 3:
        problems.append("a custom tuning needs minimumReaderVersion 3")
    if tuning in ("ebStandard", "dropC") and song.get("minimumReaderVersion", 1) < 5:
        problems.append(f"{tuning} needs minimumReaderVersion 5")
    capo = song.get("capoFret") or 0
    bpm = song["bpm"]
    if not 40 <= bpm <= 300:
        problems.append(f"bpm {bpm} outside 40..300 (clamped on import)")
    if song.get("swing") not in (None, *SWINGS):
        problems.append(f"swing {song['swing']!r} is not eighth or sixteenth (plays straight)")
    for entry in filter(None, (song.get("rowVisibility") or "").split(",")):
        row, _, value = entry.strip().partition("=")
        if row not in ROWS or value not in ("show", "hide"):
            problems.append(f"rowVisibility entry {entry!r} is dropped on import")
    builtins = chord_ids().get(tuning, set())
    custom_ids = {"cc-" + c["id"] for c in song.get("customChords") or []}

    flat = []  # (bar label, slot, beat, start seconds, slot seconds)
    t = 0.0
    bar_no = 0
    for si, sec in enumerate(song["sections"]):
        num = sec.get("timeSignatureNumerator") or song["timeSignatureNumerator"]
        den = sec.get("timeSignatureDenominator") or song["timeSignatureDenominator"]
        ue = sec["usesEighths"] if sec.get("usesEighths") is not None else song["usesEighths"]
        compound = den == 8 and num % 3 == 0 and num > 3
        slots = num if compound else num * (2 if ue else 1)
        bar_len = num * 4 / den
        if sec.get("swing") not in (None, "", *SWINGS):
            problems.append(f"section {si + 1}: swing {sec['swing']!r} (follows the song)")
        sbpm = sec.get("bpm") or bpm
        if not 40 <= sbpm <= 300:
            problems.append(f"section {si + 1}: bpm {sbpm} outside 40..300 (clamped on import)")
        if len(sec["measures"]) > 100:
            problems.append(f"section {si + 1} has {len(sec['measures'])} bars; the importer keeps 100")
        for m in sec["measures"]:
            bar_no += 1
            label = f"bar {bar_no}"
            ending = m.get("endingPasses") or 0
            if not 0 <= ending < 1 << 16:
                problems.append(f"{label}: endingPasses {ending} outside 0..65535")
            if len(m["beats"]) != slots:
                problems.append(f"{label}: {len(m['beats'])} slots, its meter wants {slots}")
            total = sum(DUR.get(b["duration"], 1) * (1.5 if b["dotted"] else 1) for b in m["beats"])
            if abs(total - bar_len) > 1e-9:
                problems.append(f"{label}: slot durations sum to {total}, the bar is {bar_len}")
            for i, b in enumerate(m["beats"]):
                sec_len = DUR.get(b["duration"], 1) * (1.5 if b["dotted"] else 1) * 60 / sbpm
                flat.append((label, i + 1, b, t, sec_len))
                t += sec_len
                if b["strum"] not in STRUMS:
                    problems.append(f"{label} slot {i + 1}: strum {b['strum']!r}")
                if b["isDrumHit"] and (b["notes"] or b.get("pinnedChordName")):
                    problems.append(f"{label} slot {i + 1}: a drum hit with notes or a chord")
                if b["notes"] and b["strum"] == "none":
                    problems.append(f"{label} slot {i + 1}: notes with strum none")
                if not b["notes"] and b["strum"] not in ("none", "mute", "drum"):
                    problems.append(f"{label} slot {i + 1}: a {b['strum']} stroke with no notes is silent")
                strings = [n["string"] for n in b["notes"]]
                if len(strings) != len(set(strings)):
                    problems.append(f"{label} slot {i + 1}: a string appears twice")
                for n in b["notes"]:
                    if not 0 <= n["string"] < len(open_midi):
                        problems.append(f"{label} slot {i + 1}: string {n['string']} is not on {tuning}")
                    if not -1 <= n["fret"] <= 30:
                        problems.append(f"{label} slot {i + 1}: fret {n['fret']} outside -1..30")
                    elif n["fret"] > 24:
                        warnings.append(f"{label} slot {i + 1}: fret {n['fret']}; merged PDF digits?")
                    if n.get("transition") not in (None, *TRANSITIONS):
                        problems.append(f"{label} slot {i + 1}: transition {n['transition']!r}")
                    if n.get("ornament") not in (None, "vibrato", "harmonic"):
                        problems.append(f"{label} slot {i + 1}: ornament {n['ornament']!r}")
                # An attack is a drum hit, a mute or chuck, or a fretted note
                # (`Beat.hasAttack`).
                if (b.get("isAccented") or b.get("isStaccato")) and (b["isRest"] or not (
                        b["isDrumHit"] or b["strum"] == "mute" or any(n["fret"] >= 0 for n in b["notes"]))):
                    warnings.append(f"{label} slot {i + 1}: an accent or staccato on a beat with no attack "
                                    "is neither drawn nor played")
                graces = (b.get("graceNotes") or {}).get("notes") or []
                if graces and (b["isDrumHit"] or not any(n["fret"] >= 0 for n in b["notes"])):
                    problems.append(f"{label} slot {i + 1}: grace notes on a beat with no fretted note "
                                    "are dropped on import")
                elif graces and b["isRest"]:
                    # The importer keeps them (the beat kept a fretted note),
                    # as the app does for a strum-pattern rest on a chord.
                    warnings.append(f"{label} slot {i + 1}: grace notes on a resting beat are kept "
                                    "but neither drawn nor played")
                if len(graces) > 4:
                    problems.append(f"{label} slot {i + 1}: {len(graces)} grace notes (Strum keeps four)")
                for g in graces:
                    if not 0 <= g["string"] < len(open_midi):
                        problems.append(f"{label} slot {i + 1}: grace on string {g['string']}, not on {tuning}")
                    if not 0 <= g["fret"] <= 30:
                        problems.append(f"{label} slot {i + 1}: grace fret {g['fret']} outside 0..30")
                    if g.get("transition") not in (None, *TRANSITIONS):
                        problems.append(f"{label} slot {i + 1}: grace transition {g['transition']!r}")
                pin = b.get("pinnedChordName")
                if pin and pin not in builtins and pin not in custom_ids:
                    problems.append(f"{label} slot {i + 1}: chord {pin!r} is not a built-in {tuning} id "
                                    "or a customChords entry")

    # Connectives: the origin must be a 1-2 string beat at most 3 slots or a
    # dotted crotchet back, whichever reaches further (spec 5.6).
    for idx, (label, slot, b, _, _) in enumerate(flat):
        for n in b["notes"]:
            if not n.get("transition"):
                continue
            ok = False
            quarters = 0.0
            for j in range(idx - 1, -1, -1):
                o = flat[j][2]
                quarters += DUR.get(o["duration"], 1) * (1.5 if o["dotted"] else 1)
                if idx - j > 3 and quarters > 1.5:
                    break
                if o["isRest"] or o["isDrumHit"] or len(o["notes"]) >= 3:
                    break
                same = [x for x in o["notes"] if x["string"] == n["string"]]
                if same:
                    ok = same[0]["fret"] >= 0
                    break
            if not ok:
                warnings.append(f"{label} slot {slot}: {n['transition']} has no drawable origin "
                                "(origin is a 3+ string chord or too far back); it draws as a stub")

    # Rolls: Strum spreads a roll over 60% of its slot in string order
    # (PlaybackEngine.melodicSchedule), at most 150 ms a string, and the
    # whole roll over at most a third of the shortest ring among its strings
    # (until that string is plucked again or damped, at most 4 beats).
    def ring_s(idx, string, start):
        for j in range(idx + 1, len(flat)):
            nb = flat[j][2]
            if nb["isRest"] or nb["strum"] == "mute" or any(x["string"] == string for x in nb["notes"]):
                return min(flat[j][3] - start, 4 * 60 / bpm)
        return 4 * 60 / bpm

    for idx, (label, slot, b, start, slot_s) in enumerate(flat):
        if b["strum"] not in ("arpeggio-down", "arpeggio-up") or len(b["notes"]) < 2:
            continue
        order = sorted(b["notes"], key=lambda n: n["string"], reverse=b["strum"] == "arpeggio-up")
        gaps = len(order) - 1
        ring = min(ring_s(idx, n["string"], start) for n in order)
        per = min(0.6 * slot_s / gaps, 0.150, ring / 3 / gaps)
        for k, n in enumerate(order):
            onset = start + k * per
            for j in range(idx + 1, len(flat)):
                nb = flat[j][2]
                if nb["isRest"] or any(x["string"] == n["string"] for x in nb["notes"]):
                    rang = flat[j][3] - onset
                    if rang < 0.15 and k == gaps:
                        warnings.append(
                            f"{label} slot {slot}: the roll's last string ({n['string']}) sounds "
                            f"{(onset - start) * 1000:.0f} ms late and is cut after {rang * 1000:.0f} ms "
                            f"at {flat[j][0]} slot {flat[j][1]}; move that next note a slot later")
                    break

    pcs = {}
    for label, slot, b, _, _ in flat:
        for n in b["notes"]:
            if n["fret"] >= 0 and 0 <= n["string"] < len(open_midi):
                midi = open_midi[n["string"]] + n["fret"] + capo + (harmonic_offset(n["fret"]) if n.get("ornament") == "harmonic" else 0)
                pcs.setdefault(midi % 12, []).append(f"{label}.{slot}")
    print(f"{bar_no} bars, {sum(1 for f in flat if f[2]['notes'])} strikes, "
          f"{t:.0f} s at {bpm} bpm (without repeats)")
    print("pitch classes:", ", ".join(f"{NAMES[k]}×{len(v)}" for k, v in sorted(pcs.items())))
    if key:
        tonic, mode = key.split("-")
        root = NAMES.index(tonic)
        allowed = {(root + s) % 12 for s in SCALES[mode]}
        for k, v in sorted(pcs.items()):
            if k not in allowed:
                warnings.append(f"{NAMES[k]} is outside {key}: {', '.join(v[:8])}"
                                + (" …" if len(v) > 8 else "") + " (check against the score)")
    for w in warnings:
        print("WARNING:", w)
    for p in problems:
        print("PROBLEM:", p)
    print("no problems" if not problems else f"{len(problems)} problems")
    sys.exit(1 if problems else 0)


main()
