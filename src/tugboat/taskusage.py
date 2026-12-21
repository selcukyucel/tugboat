"""Local, itemized host usage. Only exclusive charges may contribute to totals."""

import re
from collections import defaultdict
from decimal import Decimal

from tugboat import secretscan
from tugboat.errors import DataError
from tugboat.reportpage import Table, Text
from tugboat.strict_json import read_json_file
from tugboat.validate import require_choice, require_exact_fields, require_int, require_list, require_object, require_text, validate_date

SCHEMA = "tug.task-usage/1"
TOKENS = ("input", "output", "cached", "other")
REQUIRED = frozenset({"id", "actor", "model", "scope"})
PRICE = frozenset({"amount", "currency", "basis", "source", "date"})
METRICS = ("repeated_input", "cache_hits", "latency_ms")
OPTIONAL = PRICE | frozenset(TOKENS + METRICS) | {"parent"}


def validate(data):
    document = require_object(data, "usage")
    require_exact_fields(document, required=frozenset({"schema", "entries"}), label="usage")
    if document["schema"] != SCHEMA:
        raise DataError("Unsupported usage schema.")
    entries = require_list(document["entries"], "entries", minimum=1, maximum=500)
    seen = set()
    for entry in entries:
        require_object(entry, "usage entry")
        require_exact_fields(entry, required=REQUIRED, optional=OPTIONAL, label="usage entry")
        for name in entry:
            if name in TOKENS + METRICS:
                require_int(entry[name], name, minimum=0, maximum=10**15)
            else:
                value = require_text(entry[name], name, 160)
                if entry[name] != value or secretscan.find(value) or secretscan.looks_like_transcript(value):
                    raise DataError("Unsafe usage metadata.")
        require_choice(entry["scope"], "scope", frozenset({"exclusive", "inclusive", "reused"}))
        if entry["id"] in seen:
            raise DataError("A usage ID cannot appear twice.")
        seen.add(entry["id"])
        if PRICE.intersection(entry):
            if not PRICE.issubset(entry):
                raise DataError("Give amount, currency, basis, source and date together.")
            if not re.fullmatch(r"[A-Z]{3}", entry["currency"]) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10})?", entry["amount"]):
                raise DataError("Use a currency code and a nonnegative decimal string.")
            require_choice(entry["basis"], "basis", frozenset({"actual", "estimated"}))
            validate_date(entry["date"], "price date")
    return entries


def read(folder, run):
    file = folder / f"{run}.usage.json"
    if not file.is_file() or file.is_symlink():
        return []
    try:
        return validate(read_json_file(file))
    except DataError:
        return []


class Costs:
    def __init__(self):
        self.seen = set()
        self.totals = defaultdict(Decimal)

    def add(self, stage, entries):
        rows = []
        for item in entries:
            scope = item["scope"]
            amount = "Unavailable"
            if "amount" in item:
                amount = f"{item['amount']} {item['currency']} ({item['basis']})"
                if scope == "exclusive":
                    if item["id"] in self.seen:
                        scope = "duplicate"
                    else:
                        self.seen.add(item["id"])
                        self.totals[stage, item["currency"], item["basis"]] += Decimal(item["amount"])
            price = f"{item['source']} · {item['date']}" if "source" in item else "Unavailable"
            rows.append((item["actor"], item["model"], item["id"], item.get("parent", "Unknown"),
                         *(str(item.get(k, "Unknown")) for k in TOKENS + METRICS), amount, scope, price))
        return Table(("Actor", "Model", "Usage ID", "Parent", "Input", "Output", "Cached", "Other", "Repeated input", "Cache hits", "Latency (ms)", "Cost", "Scope", "Price source"), tuple(rows))

    def summary(self):
        if not self.totals:
            return [Text("Task cost unavailable. No itemized exclusive charges recorded.")]
        totals = defaultdict(Decimal)
        rows = []
        for (stage, currency, basis), amount in sorted(self.totals.items()):
            totals[currency, basis] += amount
            rows.append((stage, currency, basis, str(amount)))
        rows.extend(("All listed stages", currency, basis, str(amount)) for (currency, basis), amount in sorted(totals.items()))
        return [Text("Partial costs. Only unique exclusive charges count. Inclusive, reused and duplicate amounts are excluded."),
                Table(("Stage", "Currency", "Basis", "Partial cost"), tuple(rows))]
