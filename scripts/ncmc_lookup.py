#!/usr/bin/env python3
"""Read an NCMC Reader app JSON export, look its operators and readers up in
the database, and add anything new.

Steps
  1. Load the export and keep ONLY an allowlist of fields (PII filter, below).
  2. Show the transaction history with the date/time the app recorded.
  3. Look every operator and reader ID up in data/ncmc.db (wildcard patterns
     such as 323??? are honoured; the most specific match wins).
  4. For anything unknown, ask for an operator name, mode (BUS, METRO, ...)
     time zone (IST or UTC) and fare unit, or a station name, propose a wildcard
     pattern for the reader ID, ask which line(s) the stop is on (several =
     interchange; a new line asks for its RGB hex colour), and save on
     confirmation.

An operator ID is the acquirer ID (1 byte) followed by the operator ID
(2 bytes): acquirerId 0x0B + operatorId 0x177D -> 0x0B177D.

Usage:
  python scripts/ncmc_lookup.py export.json
  python scripts/ncmc_lookup.py export.json --no-prompt    # report only, never writes

Only operator IDs, reader IDs, modes, time zones, fare units and the names you type are written to
the database.  Timestamps, amounts and balances are shown on screen but are
never stored.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from ncmc_common import (
    ACQUIRER_NIBBLES, DEFAULT_DB, DEFAULT_FARE_UNIT, FARE_UNITS, MODES,
    OPERATOR_NIBBLES, READER_NIBBLES,
    TIMEZONES, add_line, add_operator, add_station, connect, find_line, find_overlaps,
    fmt_hex, fmt_time, get_operator, join_operator_id, link_station_line,
    lookup_station, normalize_colour, normalize_mode, normalize_pattern,
    normalize_timezone,
    operator_lines, pattern_matches, specificity,
    split_operator_id, station_lines, suggest_pattern, to_hex,
)

# ===========================================================================
# 1. PII filter - ALLOWLIST
# ---------------------------------------------------------------------------
# Only the keys listed here are ever read from the export.  Everything else
# (PAN, card title, expiry date, balances, raw hex, ...) is ignored, including
# fields this script has never heard of.  Add a key here only if it is certain
# not to identify a person.
# ===========================================================================
CARD_KEYS = {"ticketHistory"}
TXN_KEYS = {
    "ticketType", "timestamp", "amount", "acquirerId", "operatorId", "terminalId",
    "decodedOperatorName", "decodedStationName",   # the app's guesses, shown as hints
}
# Deliberately NOT allowed: balance, currentBalance, pan, rawHex, and anything
# not listed above.
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M"
# Operators that need a different suggested mask: {operator id: wildcard digits}.
# Delhi Metro uses 4 characters for the station, so only the last 2 are masked.
OPERATOR_WILDCARDS = {"041783": 2}
# Values the app uses when it has no real name to offer.
NO_HINT = {"", "unknown", "bus ticket"}


@dataclass
class Location:
    """Where/when something happened.  IDs are normalised uppercase hex.

    ``terminal`` is the reader ID (terminalId in the export).
    """
    acquirer: Optional[str]
    operator: Optional[str]
    terminal: Optional[str]
    when: Optional[datetime]

    @property
    def valid(self) -> bool:
        return None not in (self.acquirer, self.operator, self.terminal)

    @property
    def operator_id(self) -> Optional[str]:
        """Acquirer + operator as one 6-digit ID, e.g. '0B177D'."""
        if self.acquirer is None or self.operator is None:
            return None
        return join_operator_id(self.acquirer, self.operator)


@dataclass
class Txn:
    index: int
    location: Location
    ticket_type: Optional[str] = None     # "Entry", "Exit" or "Ticket"
    amount: object = None                 # as shown by the app (rupees)
    operator_hint: Optional[str] = None
    station_hint: Optional[str] = None


@dataclass
class SafeDump:
    transactions: list = field(default_factory=list)
    ignored_card_keys: list = field(default_factory=list)
    ignored_txn_keys: list = field(default_factory=list)


def _scalar(value):
    """Only plain scalars survive; nested structures are dropped."""
    return value if isinstance(value, (int, str, float)) and not isinstance(value, bool) else None


def _hint(value) -> Optional[str]:
    if not isinstance(value, str) or value.strip().lower() in NO_HINT:
        return None
    return value.strip()


def _timestamp(value) -> Optional[datetime]:
    try:
        return datetime.strptime(value, TIMESTAMP_FORMAT)
    except (TypeError, ValueError):
        return None


def find_cards(data) -> list:
    """The export is a list of cards (a single card object is also accepted)."""
    items = data if isinstance(data, list) else [data]
    return [c for c in items
            if isinstance(c, dict) and isinstance(c.get("ticketHistory"), list)]


def sanitize(cards: list) -> SafeDump:
    """Copy the allowlisted fields out of every card's ticket history."""
    ignored_card: set = set()
    ignored_txn: set = set()
    transactions: list = []

    for card in cards:
        ignored_card |= set(card) - CARD_KEYS
        for raw in card["ticketHistory"]:
            if not isinstance(raw, dict):
                continue
            ignored_txn |= set(raw) - TXN_KEYS
            transactions.append(Txn(
                index=len(transactions) + 1,
                location=Location(
                    acquirer=to_hex(raw.get("acquirerId"), ACQUIRER_NIBBLES),
                    operator=to_hex(raw.get("operatorId"), OPERATOR_NIBBLES),
                    terminal=to_hex(raw.get("terminalId"), READER_NIBBLES),
                    when=_timestamp(raw.get("timestamp")),
                ),
                ticket_type=_scalar(raw.get("ticketType")),
                amount=_scalar(raw.get("amount")),
                operator_hint=_hint(raw.get("decodedOperatorName")),
                station_hint=_hint(raw.get("decodedStationName")),
            ))

    return SafeDump(
        transactions=transactions,
        ignored_card_keys=sorted(ignored_card),
        ignored_txn_keys=sorted(ignored_txn),
    )


# ===========================================================================
# 2. History display
# ===========================================================================

def describe(conn, loc: Location) -> tuple[str, str]:
    """(operator text, stop text) for a location."""
    if not loc.valid:
        return "Invalid IDs", "?"
    operator = get_operator(conn, loc.operator_id)
    if operator is None:
        return f"Unknown operator ({fmt_hex(loc.operator_id)})", "?"
    station = lookup_station(conn, loc.operator_id, loc.terminal)
    if station is None:
        return operator["name"], "unknown station"
    name = station["stop_name"] or "unnamed station"
    lines = station_lines(conn, station["id"])
    if lines:
        name += "  [" + ", ".join(
            f"{l['name']} #{l['colour']}" if l["colour"] else l["name"]
            for l in lines) + "]"
    return operator["name"], name


def matched_pattern_note(conn, loc: Location) -> str:
    if not loc.valid:
        return ""
    station = lookup_station(conn, loc.operator_id, loc.terminal)
    if station and station["reader_id"] != loc.terminal:
        return f"  [matches 0x{station['reader_id']}]"
    return ""


def print_history(conn, dump: SafeDump, title: str = "NCMC TRANSACTION HISTORY") -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)
    print(f"Transactions: {len(dump.transactions)}")

    for txn in dump.transactions:
        loc = txn.location
        operator, station = describe(conn, loc)
        print(f"\n#{txn.index:<3} {fmt_time(loc.when)}   {operator} / {station}")
        print(f"      reader {fmt_hex(loc.terminal)}{matched_pattern_note(conn, loc)}"
              f"   (operator {fmt_hex(loc.operator_id)})")
        extras = [f"{label} {value}" for label, value in (
            ("type", txn.ticket_type), ("amount", txn.amount)) if value is not None]
        if extras:
            print("      " + " | ".join(extras))


# ===========================================================================
# 3 + 4. Discovery and interactive update
# ===========================================================================

class Prompter:
    """Thin wrapper around input() so tests can script the answers."""

    def ask(self, text: str, default: str = "") -> str:
        answer = input(text).strip()
        return answer or default


@dataclass
class Seen:
    txn_index: int
    role: str                 # ticket type: "Entry", "Exit", "Ticket"
    when: str
    operator_hint: Optional[str] = None
    station_hint: Optional[str] = None


@dataclass
class Report:
    new_operators: list = field(default_factory=list)    # (id, name, mode, timezone, fare_unit)
    new_stations: list = field(default_factory=list)     # (operator name, pattern, name, lines)
    new_lines: list = field(default_factory=list)        # (operator name, line name, colour)
    named_stations: list = field(default_factory=list)   # (operator name, pattern, name)
    unresolved: list = field(default_factory=list)       # (operator id, reader, reason)
    invalid: list = field(default_factory=list)          # (txn index, ticket type, Location)

    @property
    def changed(self) -> bool:
        return bool(self.new_operators or self.new_stations or self.named_stations
                    or self.new_lines)


def collect_locations(dump: SafeDump):
    """Unique valid (operator id, reader) pairs in order of first appearance,
    each with where it was seen; plus the invalid records."""
    seen: dict = {}
    invalid = []
    for txn in dump.transactions:
        loc = txn.location
        role = txn.ticket_type or "transaction"
        if not loc.valid:
            invalid.append((txn.index, role, loc))
            continue
        seen.setdefault((loc.operator_id, loc.terminal), []).append(Seen(
            txn.index, role, fmt_time(loc.when), txn.operator_hint, txn.station_hint))
    return seen, invalid


def context(occurrences: list) -> str:
    parts = [f"#{o.txn_index} {o.role} {o.when}" for o in occurrences[:3]]
    if len(occurrences) > 3:
        parts.append(f"+{len(occurrences) - 3} more")
    return "; ".join(parts)


def print_hint(occurrences: list, attribute: str) -> None:
    """Show the app's own name(s) for this ID.  A hint only, never a default."""
    names = dict.fromkeys(getattr(o, attribute) for o in occurrences)
    names.pop(None, None)
    if names:
        print(f"  app calls it: {', '.join(names)} (unverified)")


def ask_mode(prompter) -> str:
    """Show the mode menu and keep asking until a valid mode is chosen."""
    print("  Mode:")
    cells = [f"{i:>2}. {mode:<16}" for i, mode in enumerate(MODES, start=1)]
    for start in range(0, len(cells), 3):
        print("    " + "".join(cells[start:start + 3]).rstrip())
    while True:
        answer = prompter.ask("  Select mode (number or name): ")
        mode = normalize_mode(answer)
        if mode is not None:
            return mode
        print(f"  Enter a number 1-{len(MODES)} or one of the names above.")


def ask_timezone(prompter) -> str:
    """Show the time-zone menu and keep asking until a valid one is chosen."""
    print("  Time zone:")
    for i, tz in enumerate(TIMEZONES, start=1):
        print(f"    {i}. {tz}")
    while True:
        answer = prompter.ask("  Select time zone (number or name): ")
        timezone = normalize_timezone(answer)
        if timezone is not None:
            return timezone
        print(f"  Enter a number 1-{len(TIMEZONES)} or one of the names above.")


def ask_operator(conn, prompter, operator_id, occurrences) -> Optional[tuple]:
    """Prompt for a new operator.  Returns (name, mode, timezone, fare_unit), or None to skip."""
    acquirer, operator = split_operator_id(operator_id)
    print(f"\nUnknown operator: {fmt_hex(operator_id)} "
          f"(acquirer 0x{acquirer}, operator 0x{operator})")
    print(f"  seen in: {context(occurrences)}")
    print_hint(occurrences, "operator_hint")
    name = prompter.ask("  Operator name (Enter to skip): ")
    if not name:
        return None
    mode = ask_mode(prompter)
    timezone = ask_timezone(prompter)
    while True:
        answer = prompter.ask("  Units per rupee (10 = ten paise, 100 = one paisa) [10]: ",
                              str(DEFAULT_FARE_UNIT))
        if answer in {str(unit) for unit in FARE_UNITS}:
            fare_unit = int(answer)
            break
        print("  Enter 10 or 100.")
    add_operator(conn, operator_id, name, mode, timezone, fare_unit)
    return name, mode, timezone, fare_unit


def ask_pattern(conn, prompter, operator_id, reader,
                ignore_id: Optional[int] = None) -> str:
    """Prompt for the reader-ID pattern to store (must match ``reader``)."""
    suggestion = (suggest_pattern(reader, OPERATOR_WILDCARDS[operator_id])
                  if operator_id in OPERATOR_WILDCARDS else suggest_pattern(reader))
    while True:
        answer = prompter.ask(
            f"  Reader ID pattern [{fmt_hex(suggestion)}]  "
            f"(Enter = accept, 'exact' = {fmt_hex(reader)}, or type your own; "
            "? = any digit): ",
            suggestion)
        pattern = reader if answer.lower() == "exact" else normalize_pattern(answer)
        if pattern is None:
            print(f"  Need {READER_NIBBLES} hex digits, ? = wildcard (e.g. 0x323???).")
            continue
        if not pattern_matches(pattern, reader):
            print(f"  {fmt_hex(pattern)} does not match the observed {fmt_hex(reader)}.")
            continue
        overlaps = find_overlaps(conn, operator_id, pattern, ignore_id)
        if overlaps:
            for other in overlaps:
                print(f"  note: overlaps 0x{other['reader_id']} "
                      f"({other['stop_name'] or 'unnamed'})")
            if prompter.ask("  Use it anyway? [y/N]: ").lower() != "y":
                continue
        return pattern


def ask_colour(prompter) -> Optional[str]:
    """Ask for an RGB hex colour; Enter = none.  Keeps asking until valid."""
    while True:
        answer = prompter.ask("    Colour as RGB hex, e.g. #0072BC (Enter = none): ")
        if not answer:
            return None
        colour = normalize_colour(answer)
        if colour is not None:
            return colour
        print("    Need exactly six hex digits (RRGGBB).")


def ask_lines(conn, prompter, operator_id, op_name, report) -> list:
    """Ask which line(s) a stop is on; returns line rows (several = interchange).

    Unknown names create a new line after asking for its colour.
    """
    existing = operator_lines(conn, operator_id)
    if existing:
        print("  Lines of this operator: " + ", ".join(
            f"{l['name']} (#{l['colour']})" if l["colour"] else l["name"]
            for l in existing))
    answer = prompter.ask("  Line(s), comma-separated for an interchange (Enter = none): ")
    chosen: list = []
    for spec in (s.strip() for s in answer.split(",")):
        if not spec:
            continue
        matches = find_line(conn, operator_id, spec)
        if len(matches) == 1:
            line = matches[0]
        elif len(matches) > 1:
            print(f"  {spec!r} is ambiguous ({', '.join(m['name'] for m in matches)}) - skipped.")
            continue
        else:
            if prompter.ask(f"  New line {spec!r} for {op_name}. Create it? [Y/n]: ",
                            "y").lower() != "y":
                continue
            colour = ask_colour(prompter)
            line_id = add_line(conn, operator_id, spec, colour)
            line = conn.execute("SELECT * FROM lines WHERE id = ?", (line_id,)).fetchone()
            report.new_lines.append((op_name, line["name"], colour))
        if all(line["id"] != c["id"] for c in chosen):
            chosen.append(line)
    return chosen


def discover(conn, dump: SafeDump, prompter: Optional[Prompter]) -> Report:
    """Look everything up; when ``prompter`` is given, ask about the unknowns."""
    report = Report()
    seen, invalid = collect_locations(dump)
    report.invalid = invalid
    declined_operators: set = set()

    for (operator_id, reader), occurrences in seen.items():
        op_row = get_operator(conn, operator_id)

        # --- operator ----------------------------------------------------
        if op_row is None:
            if prompter is None or operator_id in declined_operators:
                report.unresolved.append((operator_id, reader, "unknown operator"))
                continue
            answer = ask_operator(conn, prompter, operator_id, occurrences)
            if answer is None:
                declined_operators.add(operator_id)
                report.unresolved.append((operator_id, reader, "operator skipped"))
                continue
            report.new_operators.append((operator_id, *answer))
            op_row = get_operator(conn, operator_id)

        # --- station -----------------------------------------------------
        station = lookup_station(conn, operator_id, reader)
        if station is not None and station["stop_name"]:
            continue                                   # fully known

        if prompter is None:
            reason = "unnamed station" if station else "unknown station"
            report.unresolved.append((operator_id, reader, reason))
            continue

        if station is not None:                        # known ID, no name yet
            print(f"\n{op_row['name']}: reader {fmt_hex(reader)} is in the database "
                  f"as 0x{station['reader_id']} but has no name.")
            print(f"  seen in: {context(occurrences)}")
            print_hint(occurrences, "station_hint")
            name = prompter.ask("  Stop name (Enter to skip): ")
            if not name:
                report.unresolved.append((operator_id, reader, "name skipped"))
                continue
            pattern = station["reader_id"]
            if specificity(pattern) == READER_NIBBLES:        # exact ID: offer a mask
                pattern = ask_pattern(conn, prompter, operator_id, reader,
                                      ignore_id=station["id"])
            try:
                conn.execute("UPDATE stations SET stop_name = ?, reader_id = ? WHERE id = ?",
                             (name, pattern, station["id"]))
            except sqlite3.IntegrityError:
                print("  Another row already uses that pattern - keeping the original ID.")
                pattern = station["reader_id"]
                conn.execute("UPDATE stations SET stop_name = ? WHERE id = ?",
                             (name, station["id"]))
            if not station_lines(conn, station["id"]):
                for line in ask_lines(conn, prompter, operator_id, op_row["name"], report):
                    link_station_line(conn, station["id"], line["id"])
            report.named_stations.append((op_row["name"], pattern, name))
            continue

        print(f"\n{op_row['name']}: new reader {fmt_hex(reader)}")
        print(f"  seen in: {context(occurrences)}")
        print_hint(occurrences, "station_hint")
        name = prompter.ask("  Stop name (Enter to skip): ")
        if not name:
            report.unresolved.append((operator_id, reader, "name skipped"))
            continue
        pattern = ask_pattern(conn, prompter, operator_id, reader)
        lines = ask_lines(conn, prompter, operator_id, op_row["name"], report)
        comments = prompter.ask("  Comments (optional, kept in the database only, "
                                "e.g. '? ID estimated'): ")
        station_id = add_station(conn, operator_id, pattern, name, comments)
        for line in lines:
            link_station_line(conn, station_id, line["id"])
        report.new_stations.append((op_row["name"], pattern, name,
                                    ", ".join(l["name"] for l in lines)))

    return report


def print_summary(report: Report, prompted: bool) -> None:
    print("\n" + "=" * 72)
    print("SUMMARY")
    print("=" * 72)

    def section(title, items, render):
        print(f"\n{title}: {len(items) or 'none'}")
        for item in items:
            print("  - " + render(item))

    section("New operators", report.new_operators,
            lambda i: f"{i[1]} [{i[2]}, {i[3]}, {i[4]} units/INR] ({fmt_hex(i[0])})")
    section("New lines", report.new_lines,
            lambda i: f"{i[0]}: {i[1]} ({'#' + i[2] if i[2] else 'no colour'})")
    section("New stations", report.new_stations,
            lambda i: f"{i[0]}: {fmt_hex(i[1])} = {i[2]}"
                      + (f"  [{i[3]}]" if i[3] else ""))
    section("Stations named", report.named_stations,
            lambda i: f"{i[0]}: {fmt_hex(i[1])} = {i[2]}")
    section("Not resolved" + ("" if prompted else " (report-only mode)"), report.unresolved,
            lambda i: f"operator {fmt_hex(i[0])}, reader {fmt_hex(i[1])} - {i[2]}")
    section("Records with unreadable IDs", report.invalid,
            lambda i: f"transaction #{i[0]} ({i[1]})")


def print_ignored(dump: SafeDump) -> None:
    ignored = dump.ignored_card_keys + dump.ignored_txn_keys
    if ignored:
        print("Ignored (not on the allowlist, never displayed or stored): "
              + ", ".join(ignored))


# ===========================================================================
# Main
# ===========================================================================

def run(conn, dump: SafeDump, interactive: bool, prompter: Optional[Prompter] = None) -> Report:
    """Whole workflow on an already-open connection (used by main and tests)."""
    print_history(conn, dump)
    prompter = (prompter or Prompter()) if interactive else None
    report = discover(conn, dump, prompter)

    if report.changed:
        print_summary(report, prompted=True)
        answer = prompter.ask("\nSave these changes to the database? [Y/n]: ", "y").lower()
        if answer.startswith("y"):
            conn.commit()
            print("Saved.  Regenerate the CSVs with:  python scripts/export_csv.py")
            print_history(conn, dump, "UPDATED HISTORY")
        else:
            conn.rollback()
            print("Discarded - database unchanged.")
    else:
        print_summary(report, prompted=interactive)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dump", help="NCMC Reader app JSON export")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--no-prompt", action="store_true",
                        help="only report; never ask questions or write to the database")
    args = parser.parse_args(argv)

    path = Path(args.dump)
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as error:
        print(f"[!] Cannot read {path}: {error}", file=sys.stderr)
        return 1
    except json.JSONDecodeError as error:
        print(f"[!] Invalid JSON: {error}", file=sys.stderr)
        return 1

    cards = find_cards(data)
    if not cards:
        print("[!] No card with a ticketHistory found in this export.", file=sys.stderr)
        return 1
    dump = sanitize(cards)
    del data, cards                     # nothing else from the file is used
    print_ignored(dump)

    interactive = not args.no_prompt and sys.stdin.isatty()
    if not args.no_prompt and not interactive:
        print("(stdin is not a terminal - running in report-only mode)")

    conn = connect(args.db)
    try:
        run(conn, dump, interactive)
    except (KeyboardInterrupt, EOFError):
        conn.rollback()
        print("\nInterrupted - database unchanged.")
        return 130
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())