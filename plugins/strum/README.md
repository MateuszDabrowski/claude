# Strum for Claude

Ask Claude to put a song into [Strum](https://mateuszdabrowski.pl/strum/), the ukulele and guitar tab app for iPhone, iPad and Mac, and get back a `.strum` file that opens in the app.

## What you can ask for

- **From a chord sheet:** chords over lyrics, a chord chart or a ChordPro file. Claude writes the chords, a strum pattern and your lyrics, bar by bar.
- **From a Guitar Pro file (`.gp`):** every note, rhythm, technique, chord diagram, repeat and section, with a report of what Strum could not hold exactly.
- **From a PDF tab,** with or without standard notation. Every fret is read from the PDF itself, and the build stops on any bar that does not match it.
- **From an image or a text tab:** Claude reads it bar by bar.
- **Which version to use:** given several files of one song, Claude says which is best to transcribe and where they disagree.

Try: "Make a Strum file from this chord sheet for low-G ukulele", or "Convert every Guitar Pro file in this folder for Strum".

## Without Claude

The `.strum` format is documented in [one file written for AI models](https://mateuszdabrowski.pl/strum/llm-spec.md). Hand it to any assistant with your song and it can write the file by hand. This plugin includes that file and adds three things: scripts that read Guitar Pro files and PDF tabs exactly, a short way to write each bar that the scripts expand into the full file, and a check against Strum's import rules before you import. With Claude, use the plugin. With another assistant, use the file.

## What runs on your machine

Python 3 scripts in `skills/transcribe/scripts/`, with no packages to install. They read the files you give Claude and write the `.strum` file. Reading a PDF tab also needs poppler (`pdftotext` and `pdftoppm`). Claude asks before installing it. Nothing is sent anywhere: the plugin has no server and makes no network requests.

## Install and update

**Claude Desktop or claude.ai:** open **Plugins**, then **Add > Add marketplace**, enter `MateuszDabrowski/claude`, and install **Strum**.

**Claude Code:**

```bash
claude plugin marketplace add MateuszDabrowski/claude
claude plugin install strum@mateuszdabrowski
```

To update, run `claude plugin update strum@mateuszdabrowski`, or turn on auto-update for the marketplace under Marketplaces in `/plugin`.

## Your songs

A transcription of someone else's song or arrangement is for your own practice. Claude adds the source and its copyright line to the song's notes, and takes lyrics only from what you give it.

## Licence

European Union Public Licence 1.2 (EUPL-1.2). See `LICENSE`. The licence covers this plugin, not the Strum app.
