# Kipu

Your bank already emails you about every purchase, transfer and statement. Kipu reads those emails (read-only),
turns them into a ledger on your own computer, and lets your AI assistant answer questions about your money.

You don't use Kipu by typing commands. You connect it to an assistant that speaks MCP (Claude Code, Claude
Desktop, Antigravity or any other MCP client) and ask:

> **You:** How did November go?
>
> **Assistant:** You earned 8.2M and spent 5.9M, a 28% savings rate (your 6-month average is 21%).
> Restaurants were 640k, up 45% from your average; most of it is 3 dinners at the same place. There's a new
> recurring charge, STREAMFLIX at 38k/month. Twelve transfers aren't categorized yet. Who is ANA PEREZ?
>
> **You:** My sister.
>
> **Assistant:** Filed as Familia, for past and future transfers. Your net worth is 74.3M; the pension fund's
> balance is 3 months old, so that part is an estimate.

Kipu reads Colombian banks today: Lulo Bank, Nu, Nequi, Bancolombia, Protección, PSE and Hapi alerts.
Other banks are added as templates; see [Adding a bank](#adding-a-bank).

## Set up

You need a Gmail account where your bank notifications arrive, and [uv](https://docs.astral.sh/uv/).
Runs on macOS, Linux and Windows.

**1. Install and configure.**

```sh
uv tool install git+https://github.com/Santiago-Restrepo/kipu
kipu init
```

`kipu init` asks for:

- **Your Gmail address.**
- **Your full name as banks write it** (e.g. `ANA MARIA PEREZ GOMEZ`). Transfers to or from it are internal.
- **A Gmail app password**: turn on 2-Step Verification, then create one at
  https://myaccount.google.com/apppasswords. Kipu only reads mail; it never sends, moves or labels.
- **Your statement password** (optional): Colombian banks lock PDF statements with your ID number (cédula).

Both passwords go into your system's credential store (macOS Keychain, Windows Credential Manager or the Linux
Secret Service), never into files. Replace them later with `kipu secret imap` or `kipu secret pdf`.

**2. Download your mail.**

```sh
kipu sync            # a year of bank mail; takes a few minutes the first time
```

**3. Connect your assistant.**

| Assistant | How |
|---|---|
| Claude Code | `claude mcp add kipu --scope user -- kipu mcp` |
| Antigravity | `agy mcp add kipu kipu mcp` |
| Claude Desktop, or any other MCP client | Add a stdio server whose command is the full path of `kipu` (`which kipu`, or `where kipu` on Windows) and whose argument is `mcp`. Restart the app. |

**4. Keep it current.** Schedule `kipu sync` once a day; see [Daily sync](#daily-sync).

## What to ask

- **"Do my monthly review."** Your assistant syncs, compares the last closed month with the average of the
  previous six, points out what moved (categories, new or rising charges), clears uncategorized spending with you
  and checks your net worth. Clients that list MCP prompts also offer it as the `monthly_review` prompt.
- **"Categorize my uncategorized spending."** It classifies businesses itself and asks you about people
  (family, friends, partner...). Each answer becomes a rule that applies to past and future transactions.
- **"What did I spend on restaurants in October?"**, **"Where did my money go this year?"**
- **"What's my net worth?"** Each account comes with how sure Kipu is of its balance: verified, estimated,
  stale or unknown.
- **"I went to Cartagena from March 3 to 9. How much did it cost?"** The trip's purchases become `Viajes`.
- **"My Nequi balance is 1.2M"**: it records balances the mail can't see.

Transfers between your own accounts are left out of income and spending. Summaries list the blind spots email
can't see instead of presenting totals as complete.

If your assistant also has Hapi's connector (available in Claude), it stores your portfolio value in Kipu before answering
net-worth questions.

## Privacy

Your mail, statements and database stay in `~/.kipu/` on your computer (override with `KIPU_HOME`). Gmail is read
with `BODY.PEEK` on a read-only mailbox; PDF statements are decrypted in memory.

What you ask your assistant is different: the results of the queries it runs go to that assistant's provider
(Anthropic, Google...), the same as anything else you tell it. Totals by default; transactions and counterparty
names when the question needs them.

## What the mail can't see

Kipu only knows what reaches your inbox. Tell it about the rest in `~/.kipu/accounts.toml`
(start from `~/.kipu/accounts.example.toml`; `kipu accounts` lists the account refs found in your mail):

- **Accounts and their types** (savings, credit card, fund, brokerage), so net worth adds up.
- **Money people owe you**: a `type = "receivable"` account. Transfers with them count as loans and repayments,
  not as spending or income.
- **Wallets where money leaves without an email** (Nequi): `untracked_outflows = true`, and the monthly remainder
  becomes estimated spending. A Nequi statement (request it in the app; it arrives by email) replaces the
  estimate with every movement.
- **Cash payments** funded by transfers to yourself (rent paid in cash, for example): `[[cash_expense]]`.
- **Balances** the mail never shows: ask your assistant, or `kipu balance set <account> <amount>`.

Money friends pay back after splitting a bill is categorized `Reembolsos` and netted out of spending.
How the ledger is built, step by step: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Daily sync

Run `kipu sync` once a day. Use the full path from `which kipu` (`where kipu` on Windows).

- **macOS** (runs at 7:00 and at login, since launchd skips runs missed while the Mac was off): save as
  `~/Library/LaunchAgents/com.kipu.sync.plist`, then `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kipu.sync.plist`:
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

Your assistant can also sync on demand when you ask about something very recent.

## The command line

The CLI is for setting Kipu up, checking what it read and adding banks. The same questions your assistant answers
are available here too, for scripts or a quick look.

| Command | What it does |
|---|---|
| `kipu init` | Guided setup: config, passwords, database, Gmail check |
| `kipu secret imap\|pdf` | Store or replace the Gmail app password / statement password |
| `kipu sync [--since YYYY-MM-DD]` | Downloads mail from known bank senders (idempotent), then rebuilds the ledger |
| `kipu parse` | Rebuilds the ledger from stored mail (after editing a template) |
| `kipu mcp` | The MCP server, on stdio (your assistant starts it) |
| `kipu accounts` | Declared accounts, and account numbers no declared account claims |
| `kipu unparsed` | Mail and PDFs no template handled |
| `kipu discover [--months 12] [--all]` | Scans headers only and lists senders that look financial |
| `kipu senders` | Inventory of stored mail: volume, dates, subject templates |
| `kipu messages [--sender X] [--subject Y]` / `kipu show <id> [--raw]` | Lists stored messages / prints one as text |
| `kipu tx [--month YYYY-MM] [--last N] [--search X] [--internal]` | Lists transactions |
| `kipu spending [--month] [--by category\|counterparty\|kind\|entity\|account\|month] [--direction in]` | Where money went (or came from), net of reimbursements |
| `kipu cashflow` | Income / spending / reimbursed / net per month |
| `kipu compare [YYYY-MM] [--months 6]` | A month against the average of the previous ones |
| `kipu networth` | Each account's balance, source, age and status |
| `kipu balance set <account> <amount>` / `kipu balance history <account>` | Record a balance / see its snapshots |
| `kipu categories` / `kipu categorize [--last 365]` | The category taxonomy / biggest uncategorized counterparties |
| `kipu rule add <pattern> <category> [--direction in\|out] [--kind K]` / `rule list` / `rule rm <id>` | Categorization rules |
| `kipu trip add <name> <start> <end>` / `trip list` / `trip rm <id>` | Trips |

## Adding a bank

Clone the repo and run it with `uv run kipu ...`. Run `kipu discover`, find the bank's transactional sender, add it to
`senders` in `src/kipu/registry/co.toml`, then `kipu sync`. Write templates for its emails in
`src/kipu/parsing/co/<bank>.py` and use `kipu unparsed` to see what is left. The full steps, and the rule that test
fixtures never contain real data, are in [AGENTS.md](AGENTS.md). A coding agent can do most of this with you:
AGENTS.md is written for it too.

## Development

How it works inside: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Conventions for contributors
(and for coding agents): [AGENTS.md](AGENTS.md).

```sh
uv run pytest
```

## License

MIT. See [LICENSE](LICENSE).
