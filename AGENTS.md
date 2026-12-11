# Kipu

Local-first personal finance engine for Colombia: reads bank emails (and PDF statements) read-only from
Gmail into SQLite, rebuilds a ledger from them, and serves it over a CLI and an MCP server.

- How to use it: [README.md](README.md)
- How it works (data flow, data model, code map): [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Read it
  before changing the schema or the ledger.
- Where it is going: [ROADMAP.md](ROADMAP.md)

## Rules

1. **No personal data in the repo.** Real names, account numbers, amounts and email bodies live only in
   `~/.kipu/` (`config.toml`, `accounts.toml`, `kipu.db`). Tests and examples use invented data
   (Ana Pérez, account 1234). When a template is built from a real email, rewrite its names, numbers and
   amounts before it becomes a test fixture.
2. **Never ask for secrets in chat.** The Gmail app password and the PDF password (ID number) go into the
   OS credential store (`kipu-imap`, `kipu-pdf`) through `kipu init` or `kipu secret imap|pdf`, typed by the
   user in their own terminal. Never run those commands for the user: they need a terminal to type into.
3. **Gmail is read-only** (`BODY.PEEK`, readonly select). Kipu never sends, moves or labels mail.
4. **`raw_messages` is the source of truth.** Derived tables are rebuilt on every `kipu parse`; fix a wrong
   transaction by fixing the template or adding a rule, never by editing `transactions`.
5. **Schema changes are additive.** Append a new entry to `store.MIGRATIONS`; never edit an existing one.
   User-intent data (`category_rules`, `trips`, `trip_items`, manual/connector `balance_snapshots`,
   `accounts.toml`) cannot be rebuilt: treat it with care.
6. **New concepts are discussed first.** A new table, account type, `accounts.toml` block or category
   needs the owner's agreement before it is built. Templates, rules and bug fixes don't.
7. **Money:** `amount_minor` in cents, always positive, `direction` gives the sign. Dates in Bogotá time.
8. **Language:** code, comments, docs and CLI output in English. Bank text in templates and the category
   taxonomy (`registry/co_categories.toml`) stay in Spanish: they are data.
9. **Git:** commit only with tests green, and stage files by name (not `git add -A`): the working tree may
   hold another session's work.

## Commands

```sh
uv run pytest              # all tests; synthetic data, isolated KIPU_HOME
uv run kipu parse          # rebuild the ledger from stored mail (after changing templates or rules)
uv run kipu unparsed       # emails and PDFs no template handled
uv run kipu discover       # senders in the inbox that look financial
```

## Adding a bank (or a new email format)

1. `kipu discover` to find the sender; add the entity to `src/kipu/registry/co.toml`
   (`senders`, `domains`, `aliases`), then `kipu sync`.
2. `kipu senders` and `kipu unparsed` show its subjects; `kipu show <id>` prints one email as text.
3. Write templates in `src/kipu/parsing/co/<bank>.py` and import the module in `co/__init__.py`:
   - `rx(entity, name, kind=..., direction=..., subject=..., body=...)` with named groups
     `amount`, `counterparty`, `account`, `date`, `time`, `ref`, `fee`, `key`, `card`
     (see `nequi.py` for a small example);
   - `ignore(...)` for known emails with no money in them; `custom(...)` for emails with several transactions.
4. Add a test with a synthetic body (rule 1) next to the existing ones in `tests/`.
5. `kipu parse` until the bank shows 0 unmatched and 0 failed.

PDF statements: parsers live in `src/kipu/statements/parsers.py` (`@statement` to parse, `skip` for known
documents with no balance).
