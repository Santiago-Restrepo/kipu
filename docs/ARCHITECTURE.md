# Kipu — Architecture and data model

> Diagrams are Mermaid: they render on GitHub and in VS Code with *Markdown Preview Mermaid Support*.

## In one sentence

Kipu downloads your financial email **as is** into a local SQLite database and **rebuilds everything else**
from it (transactions, statement balances, categories) every time you run `sync` or `parse`.
Improving a parser never requires downloading anything again.

## 1. Overview

```mermaid
flowchart LR
  subgraph Sources["External sources"]
    GM["Gmail (IMAP, read-only)"]
    TRM["datos.gov.co (USD/COP rate)"]
    HAPI["Hapi (Claude connector)"]
    YOU["You (kipu balance set)"]
  end

  subgraph Local["Your machine: ~/.kipu"]
    CFG["config.toml<br/>email, your name"]
    ACC["accounts.toml<br/>your accounts"]
    KC["OS credential store<br/>kipu-imap, kipu-pdf"]
    DB[("kipu.db<br/>SQLite")]
  end

  subgraph Repo["Code (src/kipu)"]
    REG["registry/*.toml<br/>banks, senders, categories"]
    CORE["sync → ledger → queries / networth"]
  end

  GM --> CORE
  TRM --> CORE
  KC --> CORE
  CFG --> CORE
  ACC --> CORE
  REG --> CORE
  CORE <--> DB

  CORE --> CLI["CLI: kipu ..."]
  CORE --> MCP["MCP server: kipu mcp"]
  MCP <--> CLAUDE["Claude"]
  HAPI --> CLAUDE
  YOU --> CLI
```

Key points:

- **Nothing leaves your machine** except the exchange-rate lookup and what you ask Claude.
- Secrets (Gmail app password, the ID number that opens statement PDFs) live in the **OS credential store** (macOS Keychain via `security`, elsewhere the `keyring`
  package), never in files. `kipu init` / `kipu secret` prompt for them on the terminal.
- **Accounts are not a table**: they are declared in `~/.kipu/accounts.toml` and linked to data by text
  (`account_ref`). See §3.
- Claude (over MCP) can only write what its tools allow: balances (`record_balance`, e.g. Hapi),
  category rules (`add_category_rule`, `remove_category_rule`) and trips (`add_trip`, `add_to_trip`).
  It cannot touch the schema or the stored mail.

## 2. Data flow: `kipu sync`

```mermaid
flowchart TD
  subgraph SYNC["1 · Download: sync.py"]
    G["Gmail: from:(registry senders) after:date"] --> Q{"gm_msgid already stored?"}
    Q -- yes --> SKIP["skipped"]
    Q -- no --> RAW[("raw_messages")]
  end

  subgraph REBUILD["2 · Rebuild: ledger.rebuild_all, all in memory"]
    RAW --> EM["parse_emails<br/>regex templates per bank<br/>parsing/co/*.py"]
    RAW --> ST["parse_statements<br/>PDF attachments, decrypted<br/>statements/parsers.py"]
    EM --> ROWS["transaction rows"]
    ST -- "movements, when the statement lists them" --> ROWS
    ST --> BAL["statement balances"]
    ROWS --> A["a · A reconciled statement wins:<br/>emails in its period get duplicate_of"]
    A --> B["b · PSE: the confirmation is marked<br/>duplicate of the bank's email"]
    B --> C["c · Categories:<br/>internal → Interno<br/>trips → Viajes<br/>your rules → registry defaults"]
    C --> D["d · Money with no email (untracked.py):<br/>cash_expense: a transfer to yourself that is a cash payment<br/>untracked_outflows: monthly wallet remainder → estimated row"]
  end

  D --> W["3 · Atomic write:<br/>DELETE + INSERT of derived tables"]
  BAL --> W
  W --> T[("transactions, parse_log,<br/>statement_log,<br/>balance_snapshots origin=statement")]
```

Each transaction is also marked **internal** (`internal = 1`) when it only moves money between your own
accounts. `InternalRules` in [parsing/engine.py](../src/kipu/parsing/engine.py) decides:

| `internal_reason` | When |
|---|---|
| `self` | the counterparty is your name (`owner.names` in `config.toml`) |
| `own:<bank>` | the counterparty is one of your banks (registry `aliases`), e.g. paying your card |
| `loan:<account>` | a transfer with someone declared as a `receivable` account (they owe you) |
| other text | set by the template itself, e.g. opening a Nu CDT → `own investment` |

Internal rows count as neither income nor spending, but they **do** move balances in net worth.

## 3. Data model

### Three kinds of table

This is the most important thing to understand about the database:

| Kind | Tables | On every `parse` |
|---|---|---|
| 🟢 **Source of truth** | `raw_messages`, `balance_snapshots` (origin `manual`/`connector`), `category_rules`, `trips`, `trip_items`, `fx_rates`, `sync_runs` | Always kept |
| 🔵 **Derived** | `transactions`, `parse_log`, `statement_log`, `balance_snapshots` (origin `statement`) | **Deleted and recomputed** |
| ⚪ **Cache** | `message_text`, `attachment_text` | Filled once (parsing HTML or PDF is slow) |

In practice: if a transaction comes out wrong, **don't edit the table**. Fix the template (or add a rule)
and run `kipu parse`.

### Entity-relationship diagram

Solid lines are real foreign keys; dotted lines are logical links by text.

```mermaid
erDiagram
  raw_messages ||--o| message_text : "plain text (cache)"
  raw_messages ||--o{ attachment_text : "decrypted PDF (cache)"
  raw_messages ||--o| parse_log : "email outcome"
  raw_messages ||--o{ statement_log : "outcome per PDF"
  raw_messages ||--o{ transactions : "yields 0..n"
  transactions |o..o| transactions : "duplicate_of"
  raw_messages ||..o{ balance_snapshots : "source = gm_msgid/file"
  ACCOUNTS_TOML ||..o{ transactions : "account_ref in refs"
  ACCOUNTS_TOML ||..o{ balance_snapshots : "account_ref = id or ref"
  category_rules ||..o{ transactions : "sets category"
  trips ||--o{ trip_items : "transactions outside the dates"
  trips ||..o{ transactions : "trip (by dates or trip_items)"

  raw_messages {
    text gm_msgid PK "stable Gmail id, idempotency key"
    text from_addr "sender → bank (entity)"
    text subject
    text sent_at "ISO UTC"
    text attachments "JSON with name and type"
    blob raw "the full RFC 822 message"
  }
  transactions {
    int id PK
    text gm_msgid FK
    int seq "0..n in emails; 1000+ from a statement; 3000 estimated"
    text entity "lulo, nu, nequi, bancolombia, pse..."
    text account_ref "as the bank names it: 1234, debit:5678, nu:cuenta"
    text template "template that produced it"
    text occurred_at "Bogotá time"
    text occurred_on "YYYY-MM-DD"
    text direction "in | out"
    int amount_minor "cents, always positive"
    int fee_minor
    text currency
    text kind "purchase, transfer, payment, payroll, untracked..."
    text counterparty
    text reference "CUS, transaction id"
    int internal "1 = between your accounts"
    text internal_reason "self | own:bank | loan:account"
    text duplicate_of "NULL = live row"
    text category
    text category_source "default | user | claude | internal | trip | cash_expense | inferred"
    text trip "trip name, if it belongs to one"
  }
  balance_snapshots {
    int id PK
    text account_ref
    text as_of "Bogotá time"
    int balance_minor
    text currency
    text origin "statement | manual | connector"
    text source "gm_msgid/file, cli, hapi"
  }
  category_rules {
    int id PK
    text pattern "matched against the normalized counterparty"
    text category
    text direction "empty = any"
    text kind "empty = any"
    text source "user | claude"
  }
  trips {
    int id PK
    text name "Lisboa 2026"
    text start_on "YYYY-MM-DD, inclusive"
    text end_on
  }
  trip_items {
    int trip_id FK
    text tx_key "gm_msgid:seq, stable across rebuilds"
  }
  ACCOUNTS_TOML {
    text id "lulo, nu, hapi, prestamo-ana"
    text entity
    text type "savings, credit_card, brokerage, receivable..."
    list refs "the account's names in emails and statements"
    bool track_flows "every movement is emailed"
    int max_age_days "after this the balance is stale"
    list receives_from "other accounts that send money here"
    list counterparty "receivable only: who owes you"
    bool untracked_outflows "money leaves without email (Nequi): the remainder is estimated"
    table cash_expense "separate block: transfers to yourself that are cash payments"
  }
  parse_log {
    text gm_msgid PK
    text status "parsed | ignored | unmatched | failed"
    text template
  }
  statement_log {
    text gm_msgid PK
    text filename PK
    text status "parsed | ignored | unmatched | failed | locked"
    text parser
  }
  fx_rates {
    text day PK
    text pair PK "USD/COP"
    text rate
  }
```

`sync_runs` (a log of each download) relates to nothing.

### Six concepts you need to read `transactions`

1. **Live rows.** Duplicates are not deleted: they get `duplicate_of`. Every query filters
   `duplicate_of IS NULL`. The value points to the canonical row (`<gm_msgid>:<seq>`) or to
   `statement:<file>` when a statement covers that period.
2. **Amounts.** `amount_minor` is in cents and always positive; `direction` gives the sign.
3. **One account, many names.** Each bank names the same account differently (`1234` in the email,
   `nu:cuenta` in the statement). `accounts.toml` ties them together with `refs`. `kipu accounts` lists refs
   no account claims.
4. **Reimbursements.** Money friends pay you back is categorized `Reembolsos` (incoming) and netted out of
   spending in `spending` and `cashflow`; it is not income.
5. **Estimated rows.** What never reaches email is estimated rather than ignored: a transfer to yourself the
   size of the rent that ends up as cash (`[[cash_expense]]`) counts as spending, and money that enters an
   `untracked_outflows` wallet and is not seen leaving becomes, when the month closes, one row with
   `kind = 'untracked'`, category `Gastos sin detalle` (`category_source = 'inferred'`). A month a
   reconciled statement covers needs no estimate, and there the rent is the withdrawal or transfer that
   paid it, not the transfer that funded the wallet.
6. **Trips.** A trip is a name and a date range. Inside it, purchases and cash withdrawals are `Viajes` and
   carry `trip`; payments only when no rule claims them; transfers to people never. Things bought outside
   the dates (flights, currency) are attached with `kipu trip include`.

### Example: the life of a payment

You pay $90,000 to CLARO via PSE from your Nu account. Two emails arrive and, the next month, the statement:

```mermaid
sequenceDiagram
  participant Nu as Nu email
  participant PSE as PSE email
  participant X as Nu statement (PDF)
  participant T as transactions
  Nu->>T: template nu.payment → row A: out, 9000000, CLARO
  PSE->>T: template pse.approved → row B: out, 9000000, CLARO, CUS
  Note over T: no statement yet: B gets duplicate_of = A<br/>(same CUS, or same amount and day)
  X->>T: the statement arrives and reconciles → row C, seq 1000+
  Note over T: A gets duplicate_of = C (C inherits A's exact time and kind)<br/>B gets duplicate_of = C
  Note over T: only live row: C. Its counterparty is the statement's text, or A's<br/>when the statement cuts or masks it; if it says CLARO, the default rule gives Telecomunicaciones
```

Since everything is rebuilt on every `parse`, the live row changes by itself when the statement arrives;
nothing needs migrating.

## 4. Net worth (`kipu networth`)

Net worth is **not** computed by summing transactions from the beginning. For each account Kipu takes the
**latest snapshot** of its balance and, only when reliable, adds the movements after it.

```mermaid
flowchart TD
  A["Account in accounts.toml"] --> S{"Any balance_snapshot<br/>for one of its refs?"}
  S -- no --> U["unknown"]
  S -- "yes: the most recent<br/>(ties: statement > connector > manual)" --> AN["anchor balance"]
  AN --> F["+ later movements, only if:<br/>track_flows: the account's emails<br/>receives_from: transfers from your other accounts<br/>receivable: loans and repayments"]
  F --> ST{"Status"}
  ST -- "nothing added" --> V["verified"]
  ST -- "movements added" --> E["estimated"]
  ST -- "snapshot older than max_age_days" --> SL["stale"]
  V & E & SL --> FX["USD × rate → COP<br/>cards and loans subtract"]
  FX --> TOT["total_cop"]
```

## 5. Code map

| Module | Responsibility |
|---|---|
| [mail/imap.py](../src/kipu/mail/imap.py), [sync.py](../src/kipu/sync.py) | Read-only download from Gmail into `raw_messages` |
| [registry/co.toml](../src/kipu/registry/co.toml) | Banks: senders, domains and aliases |
| [parsing/](../src/kipu/parsing/) | Regex templates per bank (`co/*.py`) and the engine that applies them |
| [statements/](../src/kipu/statements/) | PDF decryption, statement balances and movements |
| [ledger.py](../src/kipu/ledger.py) | Orchestrates the full rebuild (§2) |
| [categories.py](../src/kipu/categories.py), [registry/co_categories.toml](../src/kipu/registry/co_categories.toml) | Taxonomy, default rules, your rules and trips |
| [untracked.py](../src/kipu/untracked.py) | Money that leaves without email: cash payments and wallet remainders |
| [accounts.py](../src/kipu/accounts.py), [networth.py](../src/kipu/networth.py), [fx.py](../src/kipu/fx.py) | Declared accounts, net worth and exchange rate |
| [queries.py](../src/kipu/queries.py) | Read queries (spending, cashflow) shared by CLI and MCP |
| [cli.py](../src/kipu/cli.py), [mcp_server.py](../src/kipu/mcp_server.py) | The two interfaces |
| [store.py](../src/kipu/store.py) | SQLite schema and migrations (`PRAGMA user_version`) |

## 6. Explore the database yourself

```sh
sqlite3 ~/.kipu/kipu.db
.tables
-- This month's live transactions, internal ones excluded
SELECT occurred_on, entity, direction, amount_minor/100.0, counterparty, category
FROM transactions
WHERE duplicate_of IS NULL AND internal = 0 AND occurred_on >= '2026-11-01'
ORDER BY occurred_at;
-- Which emails did no template understand?
SELECT status, COUNT(*) FROM parse_log GROUP BY status;
```
