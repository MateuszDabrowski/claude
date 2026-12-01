# Claude plugins by Mateusz Dąbrowski

A plugin marketplace for Claude: add it once, then install and update the plugins below from inside Claude.

| Plugin | What it does |
|---|---|
| [Diagramforce](https://github.com/MateuszDabrowski/diagramforce/tree/main/claude-plugin/diagramforce) | Describe a diagram, or point Claude at your Salesforce org, and get an editable [Diagramforce](https://diagramforce.com) diagram back: architecture, data models, Data 360 mappings, Salesforce Flows, org charts, Gantt timelines, sequence diagrams and SQL-join Venns. |
| [SQL Studio](https://github.com/MateuszDabrowski/sqlstudio/tree/main/plugin/sql-studio) | Write SQL for Marketing Cloud Engagement Query Activities with Claude: each query is checked against [SQL Studio](https://mateuszdabrowski.pl/sql-studio/)'s lint rules, with the safe fixes applied and the result formatted, and Claude knows the System Data Views and their fields. |
| [Strum](plugins/strum) | Put a song into [Strum](https://mateuszdabrowski.pl/strum/), the ukulele and guitar tab app for iPhone, iPad and Mac: Claude turns a chord sheet with lyrics, a Guitar Pro file, or a PDF or image of a tab into a `.strum` file and checks it against Strum's import rules. Without Claude, hand [the format's spec](https://mateuszdabrowski.pl/strum/llm-spec.md) to any assistant instead. |

## Add the marketplace

**Claude Desktop or claude.ai:** open Plugins, choose **Add**, then **Add marketplace**, and enter:

```
MateuszDabrowski/claude
```

Then install a plugin from the list. Plugins you add are saved to your Claude account.

**Claude Code:**

```bash
claude plugin marketplace add MateuszDabrowski/claude
claude plugin install diagramforce@mateuszdabrowski
claude plugin install sql-studio@mateuszdabrowski
claude plugin install strum@mateuszdabrowski
```

## Updates

Diagramforce and SQL Studio come from their own repositories, so a new release reaches this marketplace as soon as it
is published there. Strum's plugin lives in this repository, under `plugins/strum`. Claude Code checks for updates
when you ask (`claude plugin update diagramforce@mateuszdabrowski`), or on its own once you turn on auto-update for
this marketplace under Marketplaces in `/plugin`.
