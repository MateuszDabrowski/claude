#!/usr/bin/env python3
"""List every tab fret in an engraved PDF, bar by bar, with its string.

Usage:
    python3 -I pdf_frets.py SCORE.pdf [--strings 4] [--tuning highG]
                            [--pitches] [--out columns.txt]

Output, one line per bar, columns left to right, strings top line first:
    m9      95[  -  0  1  2]   162[  -  0  1  2] g 209[  1  -  -  -]
"g" marks a grace note (small font). "(5)" is a tied fret, not a new strike.
With --pitches each column also prints its sounding pitches, so you can check
them against the standard notation before trusting the string assignment.

How it works: `pdftotext -bbox` gives every number's box. The tab staff lines
come from the page itself (rendered as greyscale by `pdftoppm`), so a fret's
string is the line its centre sits on. Anchoring on the lines matters: a
system that never uses one string has fewer rows of numbers than strings, and
anchoring on the numbers alone shifts every fret in it by one string.

Bars come from the engraver's measure numbers: the font height whose numbers
run 1, 2, 3, ... in reading order.

Needs poppler (pdftotext, pdftoppm). No Python packages.
"""
from __future__ import annotations

import argparse
import collections
import re
import subprocess
import sys
import tempfile
from pathlib import Path

TUNINGS = {
    "highG": [67, 60, 64, 69], "lowG": [55, 60, 64, 69], "baritone": [50, 55, 59, 64],
    "guitarStandard": [40, 45, 50, 55, 59, 64], "dropD": [38, 45, 50, 55, 59, 64],
    "ebStandard": [39, 44, 49, 54, 58, 63], "dropC": [36, 43, 48, 53, 57, 62],
}
NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]
WORD = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>')
NUM = re.compile(r"^\(?\d+\)?$")


def words_by_page(pdf: Path, tmp: Path):
    out = tmp / "bbox.html"
    subprocess.run(["pdftotext", "-bbox", str(pdf), str(out)], check=True)
    pages = out.read_text(encoding="utf-8").split("<page ")[1:]
    return [[(float(a), float(b), float(c), float(d), t) for a, b, c, d, t in WORD.findall(p)]
            for p in pages]


def staff_lines(pdf: Path, page: int, tmp: Path, min_frac=0.5):
    """y (pt) of every long horizontal rule on the page, from a 72 dpi greyscale render.

    Counts dark pixels per row rather than the longest dark run: engravers
    blank the line behind each fret number, so a tab line is many short runs."""
    stem = tmp / f"p{page}"
    subprocess.run(["pdftoppm", "-gray", "-r", "72", "-f", str(page), "-l", str(page),
                    "-singlefile", str(pdf), str(stem)], check=True)
    data = (tmp / f"p{page}.pgm").read_bytes()
    # P5 header: magic, width, height, maxval, then raw bytes.
    parts = data.split(maxsplit=4)
    w, h, body = int(parts[1]), int(parts[2]), parts[4]
    lines = []
    for y in range(h):
        row = body[y * w:(y + 1) * w]
        if sum(1 for v in row if v < 140) >= min_frac * w:
            lines.append(y + 0.5)
    merged = []
    for y in lines:
        if merged and y - merged[-1][-1] <= 1.5:
            merged[-1].append(y)
        else:
            merged.append([y])
    return [sum(g) / len(g) for g in merged]


def mode(values):
    return collections.Counter(values).most_common(1)[0][0]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--strings", type=int, default=4)
    ap.add_argument("--tuning", default="highG")
    ap.add_argument("--pitches", action="store_true")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    n = a.strings
    tmp = Path(tempfile.mkdtemp(prefix="pdf_frets_"))
    pages = words_by_page(a.pdf, tmp)

    nums = [(pi, w) for pi, ws in enumerate(pages, 1) for w in ws if NUM.match(w[4])]
    if not nums:
        sys.exit("No numbers in the text layer. The PDF is scanned or outlined: read it visually.")
    h_of = lambda w: round(w[3] - w[1], 2)
    fret_h = mode(h_of(w) for _, w in nums)

    # Measure numbers: the font height whose plain numbers run 1, 2, 3, ...
    best_h, best_run = None, 0
    for h in {h_of(w) for _, w in nums} - {fret_h}:
        toks = sorted(((pi, round(w[1]), w[0], w[4]) for pi, w in nums if h_of(w) == h and w[4].isdigit()))
        run = 0
        for t in toks:
            if int(t[3]) == run + 1:
                run += 1
        if run > best_run:
            best_h, best_run = h, run
    if best_run < 2:
        sys.exit("No measure-number sequence found. Number the bars by hand from the images.")

    bars = collections.defaultdict(list)
    warnings = []
    for pi, ws in enumerate(pages, 1):
        frets = [w for w in ws if NUM.match(w[4]) and h_of(w) == fret_h]
        if not frets:
            continue
        lines = staff_lines(a.pdf, pi, tmp)
        # Row pitch: the commonest gap between neighbouring fret rows.
        rows = sorted({round((w[1] + w[3]) / 2, 1) for w in frets})
        gaps = [round(b - c, 1) for c, b in zip(rows, rows[1:]) if b - c > 2]
        pitch = mode(round(g) for g in gaps if g < 3 * min(gaps)) if gaps else 10
        # Tab staves: runs of n lines spaced by ~pitch.
        staves = []
        i = 0
        while i + n <= len(lines):
            grp = lines[i:i + n]
            if all(abs((grp[k + 1] - grp[k]) - pitch) < 0.25 * pitch for k in range(n - 1)):
                staves.append(grp)
                i += n
            else:
                i += 1
        mnums = sorted((w for w in ws if w[4].isdigit() and h_of(w) == best_h), key=lambda w: (w[1], w[0]))
        # Grace notes: any smaller number sitting on a string line. Some engravers
        # print them in the bar-number font, so position, not size, tells them apart.
        small = [w for w in ws if NUM.match(w[4]) and h_of(w) < fret_h * 0.95]
        for staff in staves:
            top, bot = staff[0] - 0.6 * pitch, staff[-1] + 0.6 * pitch
            # This staff's bar numbers: the nearest row of them above the staff.
            above = [w for w in mnums if w[3] <= staff[0] + 0.3 * pitch and staff[0] - w[3] < 14 * pitch]
            if not above:
                warnings.append(f"page {pi}: staff at y={staff[0]:.0f} has no bar numbers above it; skipped")
                continue
            ry = max(w[1] for w in above)
            starts = sorted((w[0], int(w[4])) for w in above if abs(w[1] - ry) < 0.3 * pitch)
            for w in frets + [w for w in small if w not in above]:
                cy = (w[1] + w[3]) / 2
                if not top <= cy <= bot:
                    continue
                line = min(range(n), key=lambda k: abs(staff[k] - cy))
                if abs(staff[line] - cy) > 0.45 * pitch:
                    continue
                bar = None
                for x, num in starts:
                    if w[0] >= x - 1.2 * pitch:
                        bar = num
                if bar is None:
                    warnings.append(f"page {pi}: fret {w[4]} at x={w[0]:.0f} sits left of the first bar number; skipped")
                    continue
                grace = w in small
                bars[bar].append((w[0], n - 1 - line, w[4], grace))

    tuning = TUNINGS.get(a.tuning)
    out_lines = []
    for bar in sorted(bars):
        cols = []
        for x, s, f, g in sorted(bars[bar]):
            if cols and abs(x - cols[-1][0]) < 0.3 * pitch and g == cols[-1][2]:
                cols[-1][1][s] = f
            else:
                cols.append([x, {s: f}, g])
        parts = []
        for x, d, g in cols:
            body = "".join(f"{d.get(k, '-'):>4}" for k in range(n - 1, -1, -1))
            part = ("g" if g else " ") + f"{x:5.0f}[{body}]"
            if a.pitches and tuning:
                ps = [NAMES[(tuning[k] + int(d[k].strip('()'))) % 12] + str((tuning[k] + int(d[k].strip('()'))) // 12 - 1)
                      for k in sorted(d) if d[k].strip("()").isdigit()]
                part += "{" + " ".join(ps) + "}"
            for f in d.values():
                if f.strip("()").isdigit() and int(f.strip("()")) > 24:
                    warnings.append(f"m{bar}: fret {f} is probably merged digits (e.g. '0135' = 0,1,3,5); "
                                    "read the bar from the image or the other PDF")
            parts.append(part)
        out_lines.append(f"m{bar:<4}" + " ".join(parts))
    text = "\n".join(out_lines) + "\n"
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    print(text, end="")
    expected = set(range(1, max(bars) + 1)) if bars else set()
    missing = sorted(expected - set(bars))
    if missing:
        warnings.append(f"bars with no frets found: {missing} (rests, or a staff the line finder missed)")
    print(f"\n{len(bars)} bars, fret font {fret_h}pt, bar-number font {best_h}pt, row pitch {pitch}pt",
          file=sys.stderr)
    for w in warnings:
        print("WARNING:", w, file=sys.stderr)


main()
