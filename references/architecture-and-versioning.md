# Architecture and version detection

Treat Jianying project support as capability detection, not a version-number table.

## Probe order

1. Resolve the supplied path and confirm it is a directory.
2. Inventory known anchors without assuming they all exist: root content and metadata files, timeline indexes, layout files, per-timeline content, and template-style content files.
3. For each content candidate, try UTF-8 JSON parsing after BOM and whitespace removal.
4. If parsing fails, mark it `encrypted-or-unknown`; on Windows, test the supported Jianying DLL backend. A decryption failure remains `unknown`.
5. Classify the observed layout as `legacy-single`, `multi-timeline`, `hybrid`, or `unknown`.

App release numbers are evidence, not the adapter selector. Old projects may retain old layouts after the app is upgraded.

## Active timeline resolution

Collect candidates and their evidence from `timeline_layout.json`, the timeline index main/default reference, a root content ID matching an indexed timeline, and the sole non-deleted timeline.

When candidates disagree, report the conflict. Do not silently choose the newest directory or final index entry. Mutation requires an explicit timeline ID/name unless one active candidate is unambiguous.

## Finalization and export canary

Before declaring a multi-timeline draft done (or exporting), confirm which timeline the app itself treats as canonical, because JianYing can disagree with where the finished work actually lives:

- The polished timeline is not necessarily the one JianYing opens/exports first. Cross-check `timeline_layout.json` activeTimeline, the timeline index `main_timeline_id`, and the root active-mirror content ID. When the finished result sits on a timeline that is none of these, the draft is internally ambiguous and export/cover may silently target a stale timeline.
- A timeline cloned or written by the operations layer is not promoted automatically: writes to a non-primary timeline do not refresh the root active-mirror. Promotion is an explicit, approved action, never an assumption.
- Surface the mismatch as a review item with the offending IDs and the recommended target; do not auto-promote and do not rewrite an index the user did not ask to change.

## Replica association

Associate a file with a timeline only when it lives under that timeline's indexed directory, its decoded content ID equals the timeline ID, or the active-mirror rule is supported by matching active references and content IDs.

Do not assume a fixed number of replicas. Write only associated files that already exist, except the primary file of a newly cloned timeline.

A draft folder may also contain the app's own AI-editing-agent state — for example `deepagent/` (a non-SQLite encrypted blob), a top-level adoption ledger (`.db` tables for before/after action digests and adoption status), and a `subdraft/` tree of nested per-timeline drafts. These are application runtime artifacts, not timeline replicas and not content sources: never decode them as timeline content, never associate them with a timeline, and never write or delete them. An empty adoption ledger simply means the app-side agent made no attributable edits; it is not evidence about which timeline is final.

## Encryption backend

Encrypted support is detected by a successful call to Jianying's installed `videoeditor.dll` exports and a verified encrypt/decrypt round trip. The backend is Windows-only. Plaintext projects remain readable and writable on other platforms.

If exported symbols change, stop after read-only probing. Do not guess a cipher, key, or container format.

