#!/usr/bin/env python3
"""Assemble the static Pages document from renderer output on stdin."""

from __future__ import annotations

import base64
import json
import sys


DEMO_STYLES = """
  .demo-session-note { flex: 0 0 auto; margin-left: auto; font-size: var(--t-sm); white-space: nowrap; }
  .demo-session-note strong { font-weight: 650; }
  .demo-audit ol, .demo-decision-summary ol { margin: var(--s-2) 0 0; padding-left: 1.4em; }
  .demo-audit li, .demo-decision-summary li { margin: 3px 0; font-size: var(--t-sm); }
  .demo-decision-summary { padding: var(--s-4) var(--gutter); border-top: 1px solid var(--line); }
  body[data-demo-mode="mock"] .privacy-state,
  body[data-demo-mode="mock"] .tools-toggle,
  body[data-demo-mode="mock"] .bookmark-action,
  body[data-demo-mode="mock"] .record-group,
  body[data-demo-mode="mock"] [data-action="open-bookmark"] { display: none; }
  .demo-hidden { display: none !important; }
  @media (max-width: 1100px) { .source-title { display: none; } }
  @media (max-width: 760px) { .demo-session-note span { display: none; } }
"""


def main() -> int:
    encoded = sys.stdin.buffer.read()
    payload = json.loads(base64.b64decode(encoded))
    panels = "\n".join(
        (
            f'<template data-demo-panel="{panel["name"]}">'
            f'{panel["markup"]}</template>'
        )
        for panel in payload["panels"]
    )
    contexts = "\n".join(
        (
            f'<template data-demo-context="{context["name"]}">'
            f'{context["markup"]}</template>'
        )
        for context in payload["contexts"]
    )
    review_contexts = "\n".join(
        f'<template data-demo-review-context="{context["id"]}">{context["markup"]}</template>'
        for context in payload["reviewContexts"]
    )
    document = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="color-scheme" content="light dark">
    <meta name="theme-color" content="#e2e2e2">
    <meta http-equiv="Content-Security-Policy"
      content="default-src 'self'; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; img-src 'self' data:; media-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'">
    <meta name="description" content="Browser-only mock lesson data rendered with the NoteWitness workbench interface.">
    <title>NoteWitness demo</title>
    <link rel="icon" href="/assets/notewitness-mark.svg" type="image/svg+xml">
    <link rel="stylesheet" href="/assets/app.css">
    <style>{DEMO_STYLES}</style>
  </head>
  <body data-demo-mode="mock">
    <a class="skip-link" href="#workbench-main">Skip to workspace</a>
    <div id="app">{payload["workbench"]}</div>
    <p class="demo-session-note" role="note"><strong>Demo with made-up data.</strong> <span>Changes reset on reload.</span> <a href="./tour.html">Screenshots</a></p>
    {panels}
    {contexts}
    {review_contexts}
    <template data-demo-review-context="empty">{payload["emptyReviewContext"]}</template>
    <noscript>
      This mock lesson interface needs JavaScript for browser-session interactions.
    </noscript>
    <script type="module" src="/assets/pages-demo.js"></script>
  </body>
</html>"""
    sys.stdout.write(document)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
