"""kipu command line."""

from __future__ import annotations

import json
import shutil
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import typer
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn
from rich.table import Table

from kipu import accounts as accounts_mod
from kipu import categories, config, networth, queries, registry, secrets, store
from kipu.parsing.values import BOGOTA, parse_amount
from kipu.discover import discover as run_discover
from kipu.mail import message
from kipu.mail.imap import Gmail, ImapError
from kipu.parsing.engine import rebuild
from kipu.sync import sync as run_sync

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Local-first personal finance from your inbox.")
console = Console()

DEFAULT_BACKFILL_DAYS = 365


def _fail(msg: str) -> None:
    console.print(f"[red]{msg}[/red]")
    raise typer.Exit(1)


def _cfg() -> config.Config:
    try:
        return config.load()
    except config.ConfigError as e:
        _fail(str(e))


def _gmail(cfg: config.Config) -> Gmail:
    try:
        password = secrets.get_password(cfg.keychain_service, cfg.email)
    except secrets.SecretNotFound as e:
        _fail(str(e))
    return Gmail(cfg.email, password)


def _parse_since(since: str | None, months: int | None = None) -> date:
    if since:
        return date.fromisoformat(since)
    if months:
        return date.today() - timedelta(days=30 * months)
    return date.today() - timedelta(days=DEFAULT_BACKFILL_DAYS)


def _progress() -> Progress:
    return Progress(
        TextColumn("{task.description}"), BarColumn(), MofNCompleteColumn(), console=console, transient=True
    )


def _day(iso: str | None) -> str:
    return iso[:10] if iso else "-"


@app.command()
def init(
    email: str = typer.Option(None, help="Gmail address to read from (asked if missing)."),
    name: list[str] = typer.Option(None, help="Your full name as banks write it (repeatable; asked if missing)."),
) -> None:
    """Set up Kipu: config, Gmail app password, statement password, database; then check Gmail."""
    try:
        previous = config.load()
    except config.ConfigError:
        previous = None
    if not email:
        email = typer.prompt("Gmail address", default=previous.email if previous else None)
    names = name or (previous.owner_names if previous else [])
    if not names:
        console.print("Your full name as banks write it (e.g. ANA MARIA PEREZ GOMEZ). Transfers to or from it are internal.")
        names = [n.strip() for n in typer.prompt("Full name (separate variants with ;)").split(";") if n.strip()]
    cfg = config.Config(email=email, owner_names=names)
    if previous:
        cfg.keychain_service, cfg.country = previous.keychain_service, previous.country
    path = config.save(cfg)
    store.connect(config.db_path()).close()
    example = config.home() / "accounts.example.toml"
    if not example.exists():
        example.write_text((Path(__file__).parent / "accounts.example.toml").read_text())
    console.print(f"Config: {path}\nDatabase: {config.db_path()}")

    if not secrets.has_password(cfg.keychain_service, cfg.email):
        console.print(
            "Kipu reads Gmail with an app password (Google account > Security > 2-Step Verification > App passwords:\n"
            "https://myaccount.google.com/apppasswords). It is kept in your system's credential store."
        )
        _store_secret(cfg.keychain_service, cfg.email, "Gmail app password")
    if not secrets.has_password(secrets.PDF_SERVICE, secrets.PDF_ACCOUNT) and typer.confirm(
        "Colombian banks lock PDF statements with your ID number (cédula). Store it now?", default=True
    ):
        _store_secret(secrets.PDF_SERVICE, secrets.PDF_ACCOUNT, "Statement password (cédula)")

    try:
        with _gmail(config.load()) as gmail:
            console.print(f"[green]Connected[/green] to {gmail.all_mail} ({gmail.total:,} messages).")
    except ImapError as e:
        _fail(str(e))
    console.print(_next_steps(example.name), markup=False, highlight=False, soft_wrap=True)


def _next_steps(example_name: str) -> str:
    """What to do after `kipu init`. Kipu is meant to be used through an AI assistant over MCP."""
    kipu = shutil.which("kipu") or "kipu"
    return (
        "\nNext:\n"
        "  1. kipu sync    downloads a year of bank mail and builds the ledger.\n"
        "  2. Connect your AI assistant. Kipu is meant to be used by asking it questions:\n"
        "       Claude Code:     claude mcp add kipu --scope user -- kipu mcp\n"
        "       Antigravity:     agy mcp add kipu kipu mcp\n"
        f"       Claude Desktop or any other MCP client: command {kipu}, argument mcp\n"
        '  3. Ask it: "what did I spend last month?", "categorize my uncategorized spending",\n'
        '     "do my monthly review", "what is my net worth?"\n'
        f"Accounts the mail cannot see (cash, money people owe you): {accounts_mod.path()}"
        f" (start from {example_name}).\n"
    )


def _store_secret(service: str, account: str, label: str) -> None:
    try:
        secrets.prompt_and_store(service, account, label)
    except secrets.SecretStoreError as e:
        _fail(str(e))
    console.print(f"[green]Stored[/green] the {label}.")


@app.command()
def secret(
    which: str = typer.Argument(..., help="imap (Gmail app password) or pdf (statement password)."),
) -> None:
    """Store or replace a password in the system credential store (typed here, never saved in files)."""
    if which == "imap":
        cfg = _cfg()
        _store_secret(cfg.keychain_service, cfg.email, "Gmail app password")
    elif which == "pdf":
        _store_secret(secrets.PDF_SERVICE, secrets.PDF_ACCOUNT, "Statement password (cédula)")
    else:
        _fail("Use `kipu secret imap` or `kipu secret pdf`.")


@app.command()
def discover(
    months: int = typer.Option(12, help="How far back to scan."),
    show_all: bool = typer.Option(False, "--all", help="Also list senders that don't look financial."),
    limit: int = typer.Option(60, help="Max rows to show."),
) -> None:
    """Scan inbox headers (no bodies) to find financial senders."""
    cfg = _cfg()
    since = _parse_since(None, months)
    with _gmail(cfg) as gmail, _progress() as progress:
        task = progress.add_task(f"Scanning headers since {since}", total=None)
        stats = run_discover(gmail, since, lambda done, total: progress.update(task, completed=done, total=total))

    rows = [s for s in stats if show_all or s.looks_financial]
    table = Table(title=f"Senders since {since}", show_lines=False)
    for col in ("", "Sender", "Name", "Entity", "Msgs", "Tx-like", "Last", "Top subject"):
        table.add_column(col, overflow="fold")
    for s in rows[:limit]:
        top = s.templates.most_common(1)[0][0] if s.templates else ""
        table.add_row(
            "[green]✓[/green]" if s.tracked else "",
            s.addr,
            s.name or "",
            s.entity or "",
            str(s.count),
            str(s.tx_subjects),
            s.last.date().isoformat() if s.last else "-",
            top[:70],
        )
    console.print(table)
    console.print("✓ = already synced. Add new transactional senders to src/kipu/registry/co.toml.")


@app.command()
def sync(
    since: str = typer.Option(None, help="YYYY-MM-DD. Defaults to one year ago."),
) -> None:
    """Download new emails from the tracked senders, then rebuild transactions."""
    cfg = _cfg()
    senders = registry.tracked_senders(cfg.country)
    start = _parse_since(since)
    db = store.connect(config.db_path())
    with _gmail(cfg) as gmail, _progress() as progress:
        task = progress.add_task("Downloading", total=None)
        result = run_sync(
            db, gmail, senders, start, lambda done, total: progress.update(task, completed=done, total=total)
        )
    console.print(
        f"Matched {result.matched:,} messages since {start}; "
        f"{result.new:,} new, {result.fetched:,} stored."
    )
    _rebuild_all(db, cfg)


def _rebuild_all(db, cfg) -> None:
    with console.status("Parsing emails and statements"):
        stats = rebuild(db, cfg.owner_names, cfg.country)
    _print_rebuild(stats)


def _print_rebuild(stats) -> None:
    s, st = stats.status, stats.statements
    console.print(
        f"Emails: {s['parsed']:,} parsed, {s['ignored']:,} ignored"
        + (f", [yellow]{s['unmatched']} unmatched, {s['failed']} failed[/yellow]" if s["unmatched"] or s["failed"] else "")
        + f". Statements: {stats.balances} balances, {stats.statement_movements} movements from {st['parsed']} PDFs"
        + (f", [yellow]{st['unmatched']} unmatched, {st['failed']} failed, {st['locked']} locked[/yellow]"
           if st["unmatched"] or st["failed"] or st["locked"] else "")
        + "."
    )
    console.print(
        f"Ledger: {stats.transactions:,} transactions ({stats.internal:,} internal); "
        f"{stats.duplicates} PSE duplicates and {stats.superseded} emails covered by statements dropped; "
        f"{stats.uncategorized:,} uncategorized."
    )
    if st["locked"]:
        console.print("[yellow]Some statements are locked: store their password with `kipu secret pdf`.[/yellow]")


@app.command()
def parse() -> None:
    """Rebuild transactions and statement balances from stored emails (after changing a template or config)."""
    cfg = _cfg()
    db = store.connect(config.db_path())
    _rebuild_all(db, cfg)


@app.command()
def unparsed(examples: int = typer.Option(1, help="Example bodies to print per group.")) -> None:
    """Emails and PDFs that no template/parser handled (unmatched), or that broke one (failed, locked)."""
    db = store.connect(config.db_path())
    pdfs = db.execute(
        "SELECT status, parser, filename, detail FROM statement_log WHERE status IN ('unmatched', 'failed', 'locked')"
    ).fetchall()
    for p in pdfs:
        console.print(f"[bold]PDF {p['status']}[/bold] {p['filename']} · {p['parser'] or '-'} · {p['detail'] or ''}")
    rows = db.execute(
        """
        SELECT p.status, p.template, p.detail, r.from_addr, r.subject, r.gm_msgid, t.text
        FROM parse_log p JOIN raw_messages r USING (gm_msgid) LEFT JOIN message_text t USING (gm_msgid)
        WHERE p.status IN ('unmatched', 'failed') ORDER BY r.received_at DESC
        """
    ).fetchall()
    if not rows:
        console.print("[green]Every stored email is either parsed or knowingly ignored.[/green]")
        return
    groups: dict[tuple, list] = defaultdict(list)
    for r in rows:
        groups[(r["status"], r["template"] or "-", r["from_addr"], message.subject_template(r["subject"]))].append(r)
    for (status, template, sender, subject), items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        console.print(f"\n[bold]{status}[/bold] {len(items)}× {sender} · {subject} · {template}")
        for r in items[:examples]:
            console.print(f"  [dim]{r['gm_msgid']}[/dim] {(r['text'] or '')[:300]}", highlight=False)


def _cop(x: float) -> str:
    """Colombian style, whole pesos: -1234567.8 -> '-$1.234.568'."""
    return ("-" if x < 0 else "") + "$" + f"{abs(x):,.0f}".replace(",", ".")


def _period_opts(month: str | None, last: int | None) -> tuple[str, str]:
    if last:
        return (date.today() - timedelta(days=last)).isoformat(), date.today().isoformat()
    return queries.period(month or date.today().strftime("%Y-%m"))


@app.command()
def tx(
    month: str = typer.Option(None, help="YYYY-MM. Default: current month."),
    last: int = typer.Option(None, help="Last N days instead of a month."),
    entity: str = typer.Option(None),
    kind: str = typer.Option(None),
    direction: str = typer.Option(None, help="in | out"),
    search: str = typer.Option(None, help="Substring of counterparty / description / key."),
    internal: bool = typer.Option(False, "--internal", help="Include transfers between your own accounts."),
    limit: int = typer.Option(40),
) -> None:
    """List transactions."""
    start, end = _period_opts(month, last)
    db = store.connect(config.db_path())
    rows = queries.list_transactions(
        db, start=start, end=end, entity=entity, kind=kind, direction=direction, search=search,
        include_internal=internal, limit=limit,
    )
    table = Table(title=f"Transactions {start} → {end}")
    for col in ("When", "Bank", "Account", "Kind", "Amount", "Counterparty", "Internal"):
        table.add_column(col, overflow="fold", justify="right" if col == "Amount" else "left")
    for r in rows:
        sign = "[green]+[/green]" if r["direction"] == "in" else "[red]−[/red]"
        table.add_row(
            r["when"][:16].replace("T", " "), r["entity"], r["account"] or "", r["kind"],
            f"{sign}{_cop(r['amount'])}", r["counterparty"] or "", r.get("internal", ""),
        )
    console.print(table)


@app.command()
def spending(
    month: str = typer.Option(None, help="YYYY-MM. Default: current month."),
    last: int = typer.Option(None, help="Last N days instead of a month."),
    by: str = typer.Option("category", help="category | counterparty | kind | entity | account | month"),
    direction: str = typer.Option("out", help="out = spending, in = income"),
    top: int = typer.Option(15),
) -> None:
    """Where the money went (or came from) in a period, excluding internal transfers."""
    start, end = _period_opts(month, last)
    db = store.connect(config.db_path())
    s = queries.summary(db, start=start, end=end, group_by=by, direction=direction, top=top)
    label = "Spent" if direction == "out" else "Received"
    table = Table(title=f"{label} {start} → {end}: {_cop(s['total'])} in {s['count']} transactions")
    for col in (by.capitalize(), "Count", "Total", "Share"):
        table.add_column(col, justify="left" if col == by.capitalize() else "right")
    for g in s["groups"]:
        table.add_row(str(g[by]), str(g["count"]), _cop(g["total"]), f"{g['share']:.0%}")
    console.print(table)
    if s.get("reimbursed"):
        console.print(f"Reimbursed by others: {_cop(s['reimbursed'])} → net spending {_cop(s['net_of_reimbursements'])}")


@app.command()
def cashflow(months: int = typer.Option(12, help="How many months back.")) -> None:
    """Money in, out and net per month, excluding internal transfers."""
    start = (date.today().replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1).isoformat()
    db = store.connect(config.db_path())
    table = Table(title="Monthly cashflow (internal transfers excluded)")
    for col in ("Month", "Income", "Spending", "(reimbursed)", "Net"):
        table.add_column(col, justify="right")
    for m in queries.cashflow(db, start=start, end=date.today().isoformat()):
        net = f"[green]{_cop(m['net'])}[/green]" if m["net"] >= 0 else f"[red]{_cop(m['net'])}[/red]"
        table.add_row(m["month"], _cop(m["in"]), _cop(m["out"]), _cop(m["reimbursed"]) if m["reimbursed"] else "", net)
    console.print(table)


@app.command()
def compare(
    month: str = typer.Argument(None, help="YYYY-MM. Defaults to the last closed month."),
    months: int = typer.Option(6, help="How many previous months make the average."),
) -> None:
    """A month against the average of the months before it: what was unusual."""
    db = store.connect(config.db_path())
    try:
        r = queries.compare_month(db, month or queries.last_closed_month(), months)
    except ValueError as e:
        _fail(str(e))
    cf, avg = r["cashflow"]["this_month"], r["cashflow"]["average"]
    base = f"{r['baseline_months'][0]}..{r['baseline_months'][-1]}"
    table = Table(title=f"{r['month']} vs average of {base}" + ("" if r["complete"] else " (month not over)"))
    for col in ("", r["month"], "Average", "Change"):
        table.add_column(col, justify="right")
    for label, key in (("Income", "in"), ("Spending", "out"), ("Net", "net")):
        table.add_row(label, _cop(cf[key]), _cop(avg[key]), _cop(cf[key] - avg[key]))
    pct = lambda x: f"{x:.0%}" if x is not None else "-"
    table.add_row("Savings rate", pct(cf["savings_rate"]), pct(avg["savings_rate"]), "")
    console.print(table)

    table = Table(title="Spending by category, biggest changes first")
    for col in ("Category", r["month"], "Average", "Change", "%"):
        table.add_column(col, justify="right" if col != "Category" else "left")
    for c in r["categories"][:15]:
        change = f"[red]{_cop(c['change'])}[/red]" if c["change"] > 0 else f"[green]{_cop(c['change'])}[/green]"
        table.add_row(c["category"], _cop(c["this_month"]), _cop(c["average"]), change, pct(c["change_pct"]))
    console.print(table)
    if r["recurring_up"]:
        console.print("Recurring, higher than usual: " + "; ".join(
            f"{c['counterparty']} {_cop(c['this_month'])} (usual {_cop(c['usual'])})" for c in r["recurring_up"]))
    if r["new_counterparties"]:
        console.print("New this month: " + "; ".join(
            f"{c['counterparty']} {_cop(c['this_month'])}" for c in r["new_counterparties"][:8]))


balance_app = typer.Typer(help="Record and inspect account balances.", no_args_is_help=True)
app.add_typer(balance_app, name="balance")


def _accounts() -> list[accounts_mod.Account]:
    try:
        return accounts_mod.load()
    except accounts_mod.AccountsError as e:
        _fail(str(e))


@balance_app.command("set")
def balance_set(
    account: str = typer.Argument(..., help="Account id from accounts.toml"),
    amount: str = typer.Argument(..., help="e.g. 1250000 or 1.250.000,50"),
    as_of: str = typer.Option(None, help="YYYY-MM-DD[THH:MM]. Default: now."),
) -> None:
    """Record a balance you read in the bank's app (anchors estimates from here on)."""
    accts = _accounts()
    acct = accounts_mod.find(accts, account)
    when = datetime.fromisoformat(as_of).replace(tzinfo=BOGOTA) if as_of else None
    db = store.connect(config.db_path())
    networth.record(db, acct, parse_amount(amount), as_of=when, origin="manual", source="cli")
    console.print(f"Recorded {acct.name}: {_money(float(parse_amount(amount)), acct.currency)}")


@balance_app.command("history")
def balance_history(account: str, limit: int = typer.Option(24)) -> None:
    """Balance snapshots for one account, newest first."""
    acct = accounts_mod.find(_accounts(), account)
    db = store.connect(config.db_path())
    table = Table(title=acct.name)
    for col in ("As of", "Balance", "Origin", "Source"):
        table.add_column(col, justify="right" if col == "Balance" else "left")
    for h in networth.history(db, acct, limit):
        table.add_row(h["as_of"][:16].replace("T", " "), _money(h["balance"], h["currency"]), h["origin"], h["source"] or "")
    console.print(table)


def _money(x: float, currency: str) -> str:
    return _cop(x) if currency == "COP" else f"US${x:,.2f}"


@app.command("networth")
def networth_cmd(offline: bool = typer.Option(False, help="Don't fetch today's TRM.")) -> None:
    """Net worth today: every account with its balance, source, age and confidence."""
    db = store.connect(config.db_path())
    nw = networth.net_worth(db, _accounts(), refresh_fx=not offline)
    colors = {"verified": "green", "estimated": "yellow", "stale": "red", "unknown": "red"}
    table = Table(title=f"Net worth {_cop(nw['total_cop'])}")
    for col in ("Account", "Balance", "In COP", "Status", "As of", "Source", "Flows since"):
        table.add_column(col, justify="right" if col in ("Balance", "In COP") else "left")
    for p in nw["positions"]:
        flows = p.get("flows_since_anchor")
        table.add_row(
            p["name"],
            _money(p["balance"], p["currency"]) if p["balance"] is not None else "—",
            _cop(p["balance_cop"]) if p["balance_cop"] is not None else "—",
            f"[{colors[p['status']]}]{p['status']}[/]",
            (p["as_of"] or "")[:10],
            p["source"] or "",
            f"{_cop(flows['net'])} ({flows['count']})" if flows else "",
        )
    console.print(table)
    if nw["fx"]:
        console.print(f"USD/COP {nw['fx']['USD/COP']:,.2f} (TRM {nw['fx']['day']})")
    if nw["missing"]:
        console.print(f"[yellow]No balance yet for: {', '.join(nw['missing'])}[/yellow] → `kipu balance set <account> <amount>`")


@app.command("accounts")
def accounts_cmd() -> None:
    """Declared accounts, and refs seen in transactions/statements that no account claims."""
    accts = _accounts()
    db = store.connect(config.db_path())
    table = Table(title=f"Accounts ({accounts_mod.path()})")
    for col in ("Id", "Name", "Type", "Currency", "Refs", "Flows"):
        table.add_column(col)
    for a in accts:
        table.add_row(a.id, a.name, a.type, a.currency, ", ".join(a.refs), "tracked" if a.track_flows else "")
    console.print(table)
    claimed = {(a.entity, r) for a in accts for r in a.all_refs}
    claimed_refs = {r for a in accts for r in a.all_refs}
    rows = db.execute(
        """SELECT entity, account_ref, COUNT(*) n, MAX(occurred_on) last FROM transactions
           WHERE duplicate_of IS NULL AND account_ref IS NOT NULL GROUP BY 1, 2"""
    ).fetchall()
    loose = [r for r in rows if (r["entity"], r["account_ref"]) not in claimed]
    snaps = db.execute("SELECT account_ref, COUNT(*) n, MAX(as_of) last FROM balance_snapshots GROUP BY 1").fetchall()
    loose_snaps = [s for s in snaps if s["account_ref"] not in claimed_refs]
    if loose or loose_snaps:
        console.print("\n[bold]Unclaimed refs[/bold] (closed products, or add them to an account's refs):")
        for r in loose:
            console.print(f"  transactions  {r['entity']}:{r['account_ref']}  {r['n']} tx, last {r['last']}")
        for s in loose_snaps:
            console.print(f"  statements    {s['account_ref']}  {s['n']} balances, last {s['last'][:10]}")


rule_app = typer.Typer(help="Your categorization rules.", no_args_is_help=True)
app.add_typer(rule_app, name="rule")


@rule_app.command("add")
def rule_add(
    pattern: str = typer.Argument(..., help="Text the counterparty contains, e.g. EURO"),
    category: str = typer.Argument(..., help="See `kipu categories`"),
    direction: str = typer.Option(None, help="in | out"),
    kind: str = typer.Option(None, help="purchase | transfer | payment | ..."),
) -> None:
    """Categorize every transaction whose counterparty contains PATTERN (past and future)."""
    db = store.connect(config.db_path())
    try:
        r = categories.add_rule(db, pattern, category, direction=direction, kind=kind, source="user")
    except categories.CategoryError as e:
        _fail(str(e))
    console.print(f"Rule saved. {r['uncategorized']:,} of {r['transactions']:,} transactions still uncategorized.")


@rule_app.command("list")
def rule_list() -> None:
    """Rules you or Claude added (defaults live in the registry)."""
    db = store.connect(config.db_path())
    table = Table()
    for col in ("Id", "Pattern", "Category", "Direction", "Kind", "Source"):
        table.add_column(col)
    for r in categories.user_rules(db):
        table.add_row(str(r.id), r.pattern, r.category, r.direction or "", r.kind or "", r.source)
    console.print(table)


@rule_app.command("rm")
def rule_rm(rule_id: int) -> None:
    """Delete a rule."""
    db = store.connect(config.db_path())
    try:
        categories.remove_rule(db, rule_id)
    except categories.CategoryError as e:
        _fail(str(e))
    console.print("Removed.")


trip_app = typer.Typer(help="Trips: spending abroad between two dates counts as Viajes.", no_args_is_help=True)
app.add_typer(trip_app, name="trip")


@trip_app.command("add")
def trip_add(
    name: str = typer.Argument(..., help='e.g. "Lisboa 2026"'),
    start: str = typer.Argument(..., help="YYYY-MM-DD"),
    end: str = typer.Argument(..., help="YYYY-MM-DD"),
) -> None:
    """Purchases and withdrawals between START and END (inclusive) become Viajes, tagged with the trip."""
    db = store.connect(config.db_path())
    try:
        r = categories.add_trip(db, name, start, end)
    except categories.CategoryError as e:
        _fail(str(e))
    console.print(f"{r['trip']}: {r['transactions']} transactions, {_cop(r['total'])}")


@trip_app.command("list")
def trip_list() -> None:
    """Trips and what each cost."""
    db = store.connect(config.db_path())
    table = Table()
    for col in ("Id", "Trip", "From", "To", "Count", "Total"):
        table.add_column(col, justify="right" if col in ("Count", "Total") else "left")
    for t in categories.load_trips(db):
        r = categories.trip_summary(db, t.name)
        table.add_row(str(t.id), t.name, t.start, t.end, str(r["transactions"]), _cop(r["total"]))
    console.print(table)


@trip_app.command("include")
def trip_include(
    name: str = typer.Argument(..., help="Trip name"),
    search: str = typer.Option(..., help="Text in the counterparty, e.g. AVIANCA"),
    on: str = typer.Option(..., help="Day of the transaction, YYYY-MM-DD"),
) -> None:
    """Add a purchase made outside the trip's dates (a flight, currency bought before leaving)."""
    db = store.connect(config.db_path())
    try:
        r = categories.add_to_trip(db, name, search, on)
    except categories.CategoryError as e:
        _fail(str(e))
    for a in r["added"]:
        console.print(f"  + {a['counterparty']}  {_cop(a['amount'])}")
    console.print(f"{r['trip']}: {r['transactions']} transactions, {_cop(r['total'])}")


@trip_app.command("rm")
def trip_rm(trip_id: int) -> None:
    """Delete a trip (its transactions go back to their usual categories)."""
    db = store.connect(config.db_path())
    try:
        categories.remove_trip(db, trip_id)
    except categories.CategoryError as e:
        _fail(str(e))
    console.print("Removed.")


@app.command("categories")
def categories_cmd() -> None:
    """The category taxonomy."""
    tax = categories.taxonomy()
    console.print("[bold]Out:[/bold] " + ", ".join(tax["out"]))
    console.print("[bold]In:[/bold] " + ", ".join(tax["in"]))


@app.command()
def categorize(
    last: int = typer.Option(365, help="Days back."),
    limit: int = typer.Option(30),
) -> None:
    """Counterparties still uncategorized, biggest first. Add rules with `kipu rule add`."""
    db = store.connect(config.db_path())
    start = (date.today() - timedelta(days=last)).isoformat()
    rows = categories.uncategorized(db, start, date.today().isoformat(), limit)
    table = Table(title=f"Uncategorized since {start}")
    for col in ("Counterparty", "Dir", "Kind", "Count", "Total", "Last"):
        table.add_column(col, justify="right" if col in ("Count", "Total") else "left")
    for r in rows:
        table.add_row(r["counterparty"] or "?", r["direction"], r["kind"], str(r["count"]), _cop(r["total"]), r["last"])
    console.print(table)


@app.command()
def mcp() -> None:
    """Run the Kipu MCP server on stdio (for Claude Code / Claude Desktop)."""
    from kipu.mcp_server import main

    main()


@app.command()
def senders(templates: int = typer.Option(6, help="Subject templates to show per sender.")) -> None:
    """Inventory of what is stored: per sender volume, dates and subject templates."""
    db = store.connect(config.db_path())
    rows = db.execute(
        """
        SELECT from_addr, COUNT(*) AS n, MIN(received_at) AS first, MAX(received_at) AS last,
               SUM(attachments != '[]') AS with_att, SUM(size) AS bytes
        FROM raw_messages GROUP BY from_addr ORDER BY n DESC
        """
    ).fetchall()
    if not rows:
        console.print("Nothing stored yet. Run `kipu sync`.")
        return

    table = Table(title="Stored financial email")
    for col in ("Entity", "Sender", "Msgs", "With PDF/att", "First", "Last", "MB"):
        table.add_column(col)
    for r in rows:
        ent = registry.entity_for(r["from_addr"])
        table.add_row(
            ent.name if ent else "?",
            r["from_addr"],
            str(r["n"]),
            str(r["with_att"]),
            _day(r["first"]),
            _day(r["last"]),
            f"{r['bytes'] / 1e6:.1f}",
        )
    console.print(table)

    if templates <= 0:
        return
    by_sender: dict[str, Counter] = defaultdict(Counter)
    for r in db.execute("SELECT from_addr, subject FROM raw_messages"):
        by_sender[r["from_addr"]][message.subject_template(r["subject"])] += 1
    for r in rows:
        console.print(f"\n[bold]{r['from_addr']}[/bold]")
        counts = by_sender[r["from_addr"]]
        for tpl, n in counts.most_common(templates):
            console.print(f"  {n:>5}  {tpl}")
        if len(counts) > templates:
            console.print(f"  [dim]… {len(counts) - templates} more templates[/dim]")


@app.command("messages")
def list_messages(
    sender: str = typer.Option(None, help="Filter by sender address (substring)."),
    subject: str = typer.Option(None, help="Filter by subject (substring)."),
    limit: int = typer.Option(20),
) -> None:
    """List stored messages, newest first."""
    db = store.connect(config.db_path())
    sql = "SELECT gm_msgid, received_at, from_addr, subject, attachments FROM raw_messages WHERE 1=1"
    args: list = []
    if sender:
        sql += " AND from_addr LIKE ?"
        args.append(f"%{sender}%")
    if subject:
        sql += " AND subject LIKE ?"
        args.append(f"%{subject}%")
    sql += " ORDER BY received_at DESC LIMIT ?"
    args.append(limit)
    table = Table()
    for col in ("Id", "Received", "From", "Subject", "Att"):
        table.add_column(col, overflow="fold")
    for r in db.execute(sql, args):
        table.add_row(
            r["gm_msgid"], _day(r["received_at"]), r["from_addr"], r["subject"],
            str(len(json.loads(r["attachments"]))) if r["attachments"] != "[]" else "",
        )
    console.print(table)


@app.command()
def show(gm_msgid: str, raw: bool = typer.Option(False, help="Print the raw RFC 822 source.")) -> None:
    """Print one stored message as readable text."""
    db = store.connect(config.db_path())
    row = db.execute("SELECT * FROM raw_messages WHERE gm_msgid = ?", (gm_msgid,)).fetchone()
    if row is None:
        _fail(f"No message {gm_msgid}")
    if raw:
        console.out(row["raw"].decode(errors="replace"), highlight=False)
        return
    msg = message.parse_bytes(row["raw"])
    console.print(f"[bold]From:[/bold] {row['from_name'] or ''} <{row['from_addr']}>")
    console.print(f"[bold]Subject:[/bold] {row['subject']}")
    console.print(f"[bold]Date:[/bold] {row['sent_at']}")
    for a in json.loads(row["attachments"]):
        console.print(f"[bold]Attachment:[/bold] {a['filename']} ({a['content_type']}, {a['size']:,} B)")
    console.print()
    console.out(message.body_text(msg), highlight=False)


if __name__ == "__main__":
    app()
