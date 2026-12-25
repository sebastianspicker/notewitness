#!/usr/bin/env python3
"""Emit the static Pages screenshot tour document on stdout.

The captures only ever show the synthetic lesson fixture under
``docs/screenshots``. Keep private media and real-lesson captures out of the
tour; the Pages demo build re-checks the artifact for private residue.
"""

from __future__ import annotations

import html
import sys


TOUR = (
    (
        "review-queue.png",
        "Review queue",
        "Suggestions wait here until a person accepts, revises, or rejects "
        "them. The chosen span is marked in the tracks, in the list, and "
        "beside the decision.",
    ),
    (
        "review-decision.png",
        "After a decision",
        "The accepted suggestion turns into a solid block and the next one is "
        "selected. The original suggestion is kept.",
    ),
    (
        "transcript.png",
        "Transcript",
        "Speech, notes, pitch, and music in the order they were heard, each "
        "with its time and the person it belongs to.",
    ),
    (
        "lesson-notes.png",
        "Lesson notes",
        "Key moments, feedback, practice tasks, and bookmarks, each with the "
        "time it refers to.",
    ),
    (
        "dark-theme.png",
        "Dark theme",
        "The same layout for dark rooms.",
    ),
    (
        "mobile-review.png",
        "Phone",
        "The decision comes first and playback stays at the bottom edge.",
    ),
)

STYLES = """
  body { margin: 0; background: var(--surface); color: var(--ink); font: var(--t-body) / 1.5 var(--sans); }
  .tour-header { background: var(--bench); }
  .tour-header > div, .tour-page { box-sizing: border-box; max-width: 1240px; margin: 0 auto; padding: 0 var(--s-6); }
  .tour-header > div { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-3); min-height: 64px; }
  .tour-header img { width: 28px; height: 28px; }
  .tour-title { margin: 0; font-size: var(--t-title); font-weight: 650; }
  .tour-demo-link { margin-left: auto; color: var(--ink); font-weight: 600; text-underline-offset: .22em; }
  .tour-lede { max-width: var(--measure); margin: var(--s-8) 0; }
  .tour-shot { display: grid; grid-template-columns: 240px minmax(0, 1fr); gap: var(--s-6); margin: 0; padding: var(--s-6) 0; border-top: 1px solid var(--line); }
  .tour-shot img { display: block; width: 100%; height: auto; outline: 1px solid var(--edge); }
  .tour-shot img.is-narrow { max-width: 390px; }
  .tour-shot strong { display: block; font-size: var(--t-read); }
  .tour-foot { max-width: var(--measure); margin: 0; padding: var(--s-6) 0 var(--s-8); border-top: 1px solid var(--line); color: var(--ink-3); font-size: var(--t-sm); }
  @media (max-width: 760px) {
    .tour-header > div, .tour-page { padding-inline: var(--s-4); }
    .tour-shot { grid-template-columns: minmax(0, 1fr); gap: var(--s-3); }
  }
"""


def main() -> int:
    figures = "\n".join(
        f"""      <figure class="tour-shot">
        <figcaption><strong>{html.escape(title)}</strong> {html.escape(caption)}</figcaption>
        <img src="./assets/screenshots/{name}" alt="Screenshot: {html.escape(title)}"{' class="is-narrow"' if name.startswith("mobile") else ""}>
      </figure>"""
        for name, title, caption in TOUR
    )
    document = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="color-scheme" content="light">
    <meta name="theme-color" content="#e2e2e2">
    <meta http-equiv="Content-Security-Policy"
      content="default-src 'self'; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; img-src 'self' data:; media-src 'none'; style-src 'self' 'unsafe-inline'">
    <meta name="description" content="Screenshot tour of the NoteWitness workbench rendered from a synthetic lesson.">
    <title>Screenshot tour of NoteWitness</title>
    <link rel="icon" href="./assets/notewitness-mark.svg" type="image/svg+xml">
    <link rel="stylesheet" href="./assets/styles/tokens.css">
    <style>{STYLES}</style>
  </head>
  <body>
    <header class="tour-header"><div>
      <img src="./assets/notewitness-mark.svg" alt="">
      <h1 class="tour-title">NoteWitness: Screenshot tour</h1>
      <a class="tour-demo-link" href="./index.html">Open the demo</a>
    </div></header>
    <main class="tour-page">
      <p class="tour-lede">
        These pictures come from the demo, which shows the real workbench interface
        with a made-up violin lesson. They contain no private lesson data.
      </p>
{figures}
      <p class="tour-foot">
        The pictures show the interface only. They say nothing about the quality of
        transcription models or about browser support. NoteWitness is licensed
        AGPL-3.0-or-later.
      </p>
    </main>
  </body>
</html>"""
    sys.stdout.write(document)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
