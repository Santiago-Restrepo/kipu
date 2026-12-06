# Roadmap

Kipu grows in short phases, each usable on its own.

| Phase | Delivers | Status |
|---|---|---|
| 0. Ingestion | `kipu init / discover / sync / senders / messages / show`: bank mail stored raw in SQLite | done |
| 1. Movements | Templates turn mail into transactions; internal transfers and PSE duplicates marked; `tx`, `spending`, `cashflow`, `unparsed`; MCP server | done |
| 2. Net worth | Balances from PDF statements, manual entry and Claude connectors (Hapi); USD/COP rate; per-account confidence | done |
| 3. Intelligence | Mirror debits, categories (rules + Claude), reimbursements, receivables, cash expenses, trips | done |
| 4. For others | Cross-platform secrets, guided `kipu init`, `uv tool install`, CI on macOS/Linux/Windows | in progress |
| Monthly review | `monthly_review` MCP prompt and `compare_month` / `kipu compare`: a closed month against the average of the previous ones | done |
| 4c. Onboarding | Claude interviews a new user over MCP and drafts `accounts.toml` (receivables, cash, wallets) | next |
| 4d. More banks | An "add a bank" workflow for contributors, written while adding the next real bank | next |

## Open questions

- History window: 12 months by default (`kipu sync --since` goes further back).
- Privacy towards the LLM: the MCP returns aggregates by default; counterparty names on demand.
- Mail providers other than Gmail (IMAP search uses Gmail's `X-GM-RAW`).
