# Kipu

Local-first personal finance engine built on your inbox. Your financial email is downloaded read-only into a local SQLite database and statements are decrypted in memory; nothing leaves your machine except what you ask Claude about.

Kipu reads Colombian banks today (Lulo Bank, Nu, Nequi, Bancolombia, Protección, PSE, Hapi alerts).
Other banks and countries are added as templates; see [Adding a bank](#adding-a-bank).

## Install

Requirements: a Gmail account where your bank notifications arrive, and [uv](https://docs.astral.sh/uv/).
Runs on macOS, Linux and Windows.

```sh
uv tool install git+https://github.com/Santiago-Restrepo/kipu
kipu init
```

`kipu init` asks for:

1. **Your Gmail address.**
2. **Your full name as banks write it** (e.g. `ANA MARIA PEREZ GOMEZ`). Transfers to or from it are internal.
3. **A Gmail app password**: turn on 2-Step Verification, then create one at
   https://myaccount.google.com/apppasswords. Kipu only reads mail (read-only IMAP); it never sends, moves or labels.
4. **Your statement password** (optional): Colombian banks lock PDF statements with your ID number (cédula).

Both passwords go into your system's credential store (macOS Keychain, Windows Credential Manager, or the Linux
Secret Service), never into files. Replace them later with `kipu secret imap` or `kipu secret pdf`.

Then:

```sh
kipu sync            # downloads a year of bank mail and builds the ledger
kipu cashflow        # income and spending per month
```

For net worth, declare your accounts in `~/.kipu/accounts.toml` (start from `~/.kipu/accounts.example.toml`;
`kipu accounts` lists the account refs found in your mail) and record balances the mail cannot see with
`kipu balance set <account> <amount>`.

Data lives in `~/.kipu/` (override with `KIPU_HOME`).

## Commands

| Command | What it does |
|---|---|
| `kipu init` | Guided setup: config, passwords, database, Gmail check |
| `kipu secret imap\|pdf` | Store or replace the Gmail app password / statement password |
| `kipu discover [--months 12] [--all]` | Scans headers only and lists senders that look financial |
| `kipu sync [--since YYYY-MM-DD]` | Downloads mail from the senders in `src/kipu/registry/co.toml` (idempotent), then rebuilds transactions |
| `kipu parse` | Rebuilds transactions from stored mail (after editing a template) |
| `kipu tx [--month YYYY-MM] [--last N] [--search X] [--internal]` | Lists transactions |
| `kipu spending [--month] [--by category\|counterparty\|kind\|entity\|account\|month] [--direction in]` | Where money went (or came from), net of reimbursements |
| `kipu cashflow` | Income / spending / reimbursed / net per month |
| `kipu compare [YYYY-MM] [--months 6]` | A month against the average of the previous ones: savings rate, categories that moved, new and rising charges |
| `kipu categories` | The category taxonomy |
| `kipu categorize [--last 365]` | Biggest uncategorized counterparties |
| `kipu rule add <pattern> <category> [--direction in\|out] [--kind K]` / `rule list` / `rule rm <id>` | Your categorization rules (apply to past and future) |
| `kipu trip add <name> <start> <end>` / `trip list` / `trip rm <id>` | Trips: purchases in those dates become Viajes, tagged with the trip and totaled |
| `kipu networth` | Net worth: each account's balance, source, age and status (verified / estimated / stale / unknown) |
| `kipu balance set <account> <amount>` / `kipu balance history <account>` | Record a balance from the bank's app / see snapshots |
| `kipu accounts` | Declared accounts and refs no account claims |
| `kipu unparsed` | Mail and PDFs no template handled, to write the next one |
| `kipu mcp` | MCP server on stdio |
| `kipu senders` | Inventory of stored mail: volume, dates, subject templates |
| `kipu messages [--sender X] [--subject Y]` | Lists stored messages |
| `kipu show <id> [--raw]` | Prints one message as text |

## Use it from Claude

```sh
claude mcp add kipu --scope user -- kipu mcp
```

(In Claude Desktop, add a server whose command is `kipu` with argument `mcp`; use the full path from `which kipu`.)

Tools: `get_net_worth`, `get_balance_history`, `record_balance`, `list_transactions`, `spending_summary`,
`monthly_cashflow`, `data_status`, `list_categories`, `list_uncategorized`, `add_category_rule`,
`list_category_rules`, `remove_category_rule`, `list_trips`, `add_trip`, `add_to_trip`, `compare_month`, `sync_now`.

**Monthly review:** pick the `monthly_review` prompt (or ask for "my monthly review"). Claude syncs, compares the
last closed month with the previous six, points out what stood out, clears uncategorized spending with you and
checks net worth. Ask Claude to "categorize my uncategorized spending":
it classifies businesses itself and asks you about people. With the Hapi connector also enabled, Claude records the
portfolio value into Kipu (`record_balance`) before answering net-worth questions.
Transfers between your own accounts are excluded by default; each summary lists the blind spots email cannot see.

## How the ledger is built

Every `sync`/`parse` rebuilds derived data from the stored mail: emails and PDF statements become transactions;
inside a period covered by a statement that reconciles (Nu, Nequi), the statement is the record and replaces the emails;
PSE confirmations are deduplicated against the bank's email; then categories are applied
(your rules, then Claude's, then the defaults in `src/kipu/registry/co_categories.toml`).

Internal movements (excluded from income and spending): transfers to/from your own name, payments to your own
banks or funds, and transfers with people who owe you money, declared as `type = "receivable"` accounts
(see `accounts.example.toml`). Money friends pay back after splitting a bill is categorized `Reembolsos`
and netted out of spending.

Money that leaves without an email: mark the wallet `untracked_outflows = true` (its monthly remainder becomes
estimated spending) and declare cash payments funded by transfers to yourself as `[[cash_expense]]`.
Nequi statements fill that gap: request them in the app (they arrive by email from
`somos@notificaciones.nequi.com.co`); a month with a statement shows every movement instead of the estimate.

## Daily sync

Run `kipu sync` once a day; logs are up to you. Use the full path from `which kipu` (`where kipu` on Windows).

- **macOS** (runs at 7:00 and at login, since launchd skips runs missed while the Mac was off): save as `~/Library/LaunchAgents/com.kipu.sync.plist`, then
  `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kipu.sync.plist`:
  ```xml
  <?xml version="1.0" encoding="UTF-8"?>
  <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
  <plist version="1.0"><dict>
    <key>Label</key><string>com.kipu.sync</string>
    <key>ProgramArguments</key><array><string>/Users/YOU/.local/bin/kipu</string><string>sync</string></array>
    <key>StartCalendarInterval</key><dict><key>Hour</key><integer>7</integer><key>Minute</key><integer>0</integer></dict>
    <key>RunAtLoad</key><true/>
    <key>StandardOutPath</key><string>/Users/YOU/.kipu/sync.log</string>
    <key>StandardErrorPath</key><string>/Users/YOU/.kipu/sync.log</string>
  </dict></plist>
  ```
- **Linux**: `crontab -e` and add `0 7 * * * $HOME/.local/bin/kipu sync >> $HOME/.kipu/sync.log 2>&1`.
  Cron jobs may not reach a locked Secret Service; a systemd user timer inside your session works.
- **Windows**: `schtasks /Create /SC DAILY /ST 07:00 /TN kipu-sync /TR "%USERPROFILE%\.local\bin\kipu.exe sync"`

## Adding a bank

Clone the repo and run it with `uv run kipu ...`. Run `kipu discover`, find the bank's transactional sender, add it to
`senders` in `src/kipu/registry/co.toml`, then `kipu sync`. Write templates for its emails in
`src/kipu/parsing/co/<bank>.py` and use `kipu unparsed` to see what is left. The full steps, and the rule that test
fixtures never contain real data, are in [AGENTS.md](AGENTS.md).

## Development

How it works inside: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Conventions for contributors
(and for coding agents): [AGENTS.md](AGENTS.md).


```sh
uv run pytest
```

## License

MIT. See [LICENSE](LICENSE).
