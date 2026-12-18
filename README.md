<p align="center">
  <strong>autopen</strong> fills web forms in your live Safari and Brave tabs from a local profile and multilingual semantic answer store.
</p>

## Quickstart

Requires macOS, Python 3.11+, [uv](https://docs.astral.sh/uv/), and **Allow JavaScript from Apple Events** enabled in Safari (`Develop`) or Brave (`View → Developer`).

```bash
git clone https://github.com/joey-david/autopen.git
cd autopen
uv tool install -e .
autopen profile set first_name "Alex"
autopen plan
```

Fill matched fields in one batch, step through multi-page forms, search past answers, or install `SKILL.md` for Claude Code and Codex:

```bash
autopen fill --auto                      # batch-fill with validation and retry
autopen fill --json '{"f4": "Paris"}'    # fill specific fields by scan id
autopen attach auto receipt.pdf          # attach local file(s) to a file input
autopen click --next                     # click Next and scan the next step
autopen capture                          # save filled answers to the local store
autopen search "date de naissance"       # hybrid lexical + semantic lookup
ln -s "$PWD" ~/.claude/skills/autopen    # optional agent skill link
```

Your profile and SQLite index stay local in `~/.local/share/autopen/` (override with `AUTOPEN_DATA_DIR`); passwords, file inputs, and payment fields are never auto-filled or saved, and submit buttons require `--confirm-submit`.
