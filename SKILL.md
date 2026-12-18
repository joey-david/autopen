---
name: autopen
description: Fast web form scanner, hybrid semantic/exact answer retriever, and batch filler for live Safari and Brave tabs. Use when filling online forms, multi-page applications, Google Forms, or saving/searching past form answers.
---

# Autopen

Drive live Safari and Brave tabs via `autopen` (no extensions or separate browser sessions). Uses a local canonical profile (`~/.local/share/autopen/profile.yaml`) plus a SQLite FTS5 + multilingual MiniLM semantic answer dictionary (`~/.local/share/autopen/store.db`).

## Standard Workflow

1. **Plan (1 call):** Scan visible fields, action buttons, and retrieved suggestions:
   ```bash
   autopen plan --browser auto
   ```
   Use `--browser safari` or `--browser brave`, and `--tab <w:t|index|url-substring>` to target a specific tab without touching the foreground tab.

2. **Batch-fill (1 call):** Fill all high-confidence matches and any agent-drafted overrides in one shot:
   ```bash
   autopen fill --browser safari --auto --json '{"f4": "Custom answer here"}'
   ```
   - `--auto` skips already-filled fields by default and reports them under `skipped_already_filled` (pass `--overwrite` to replace them).
   - Built-in validation checks `:invalid`, `aria-invalid`, visible error alerts, and read-back values, retrying automatically (up to `--retries 2`).
   - If `newly_visible` is non-empty (conditional fields revealed), run `autopen plan` and fill them.
   - If `failed` is non-empty, fix the format/option and call `autopen fill --json '{...}'` for only those IDs.

3. **Navigate multi-page forms:**
   ```bash
   autopen click --next --browser safari
   ```
   Or pass `--next` directly to `autopen fill` (fires only when `failed_count == 0`).

4. **Confirm before submitting:**
   `autopen click --submit` and `autopen fill --submit` refuse unless `--confirm-submit` is passed. **Always ask the user before passing `--confirm-submit`.**

5. **Learn from completed forms:**
   Save filled non-sensitive answers back into the semantic dictionary:
   ```bash
   autopen capture --browser safari
   ```
   Use `--dry-run` first to preview what will be stored.

## Commands

| Command | Purpose |
| --- | --- |
| `autopen scan [-b safari\|brave] [-t TAB]` | Inspect fields and buttons without retrieval |
| `autopen plan [-b ...] [-t TAB]` | Scan + tiered retrieval (canonical, exact, FTS5 + multilingual semantic) |
| `autopen fill [--auto] [--json '{...}'] [--next]` | Single-shot batch fill with validation and retry |
| `autopen attach <fN\|auto> <file...>` | Attach local file(s) to a `<input type="file">` via `DataTransfer` |
| `autopen click <b0\|--next\|--prev\|--submit>` | Click a button and return the resulting step's scan |
| `autopen capture [--dry-run]` | Save filled non-sensitive fields from the page to the store |
| `autopen remember --label "..." --answer "..."` | Store an arbitrary Q&A entry directly |
| `autopen search "<query>"` | Hybrid lexical + semantic lookup across profile and history |
| `autopen profile [show\|set K V\|unset K\|import FILE]` | Manage canonical profile facts (`first_name`, `dob`, `address`, etc.) |
| `autopen tabs [-b safari\|brave]` | List open tabs with `window:tab` handles |
| `autopen open <url> [-b safari\|brave] [--background]` | Open a URL in a new tab |
| `autopen close -t TAB [-b safari\|brave]` | Close a specific tab |

## Field Value Conventions

- **Text / email / tel / textarea / contenteditable:** plain string.
- **Date (`type="date"`):** `YYYY-MM-DD` (also auto-coerces `DD/MM/YYYY`).
- **Select / Radio / ARIA Listbox / React-Select:** visible option label or value (supports fuzzy, substring, and EN/FR synonyms like `Male`/`Homme`, `Paris`/`75 - Paris`).
- **Single checkbox:** `true` or `false`.
- **Checkbox group (e.g. Google Forms):** JSON list of option labels, e.g. `["Option A", "Option C"]`.

## Safety & Isolation

- Passwords, OTPs, file inputs, payment cards, IBANs, and SSNs are flagged `sensitive: true`, never auto-filled, and never captured.
- Pass `--data-dir /tmp/some-dir` (or set `AUTOPEN_DATA_DIR`) to isolate test data from `~/.local/share/autopen`.
