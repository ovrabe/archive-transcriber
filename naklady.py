"""Měření spotřeby tokenů a ceny za stranu."""
import csv
import io
from dataclasses import dataclass
from datetime import date
from pathlib import Path

# USD za 1 milion tokenů (vstup, výstup). Výstup zahrnuje i „přemýšlení“ modelu – účtuje se stejně.
# Stav 12/2026:
# - Gemini: ai.google.dev/gemini-api/docs/pricing (Gemini 3.8 Flash má úvodní cenu do 31. 12. 2026,
#   od 1. 1. 2027 je 1.50 / 7.50).
# - Claude: platform.claude.com/docs/en/about-claude/pricing (Haiku 5.5 platí pro vstupy do 100 tis. tokenů).
# Model, který tu chybí, se změří jen v tokenech – cenu doplň podle ceníku.
PRICES_PER_MILLION = {
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-3.8-flash": (0.75, 3.75),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}

CSV_HEADER = ["datum", "soubor", "model", "vstupni_tokeny", "vystupni_tokeny", "cena_usd"]


@dataclass
class Usage:
    model: str
    input_tokens: int
    output_tokens: int
    batch: bool = False

    @property
    def cost_usd(self):
        prices = lookup_prices(self.model)
        if prices is None:
            return None
        factor = 0.5 if self.batch else 1.0
        return factor * (self.input_tokens * prices[0] + self.output_tokens * prices[1]) / 1_000_000


def lookup_prices(model: str):
    """Najde cenu pro přesný název modelu, případně verzi se snapshotovým příponovým datem."""
    if model in PRICES_PER_MILLION:
        return PRICES_PER_MILLION[model]
    for base, prices in sorted(PRICES_PER_MILLION.items(), key=lambda item: len(item[0]), reverse=True):
        if model.startswith(base + "-"):
            return prices
    return None


def page_cost(usages: list):
    """Cena jedné strany; None, když u některého modelu cenu neznáme."""
    costs = [usage.cost_usd for usage in usages]
    return None if None in costs else sum(costs)


def format_usage(usages: list) -> str:
    parts = []
    for usage in usages:
        cost = f"{usage.cost_usd:.4f} USD" if usage.cost_usd is not None else "cena neznámá"
        parts.append(f"{usage.model}: {usage.input_tokens} + {usage.output_tokens} tokenů = {cost}")
    return "; ".join(parts)


def append_to_log(log_path: Path, image_name: str, usages: list, *, log_date: str = "") -> None:
    """Jeden řádek na model a stranu – CSV jde otevřít v Excelu a sečíst."""
    if not usages:
        return
    row_date = log_date or date.today().isoformat()
    is_new = not log_path.exists()
    with log_path.open("a", newline="", encoding="utf-8") as log_file:
        writer = csv.writer(log_file)
        if is_new:
            writer.writerow(CSV_HEADER)
        for usage in usages:
            cost = "" if usage.cost_usd is None else f"{usage.cost_usd:.6f}"
            writer.writerow([row_date, safe_csv_cell(image_name), usage.model,
                             usage.input_tokens, usage.output_tokens, cost])


def ensure_logged_from_record(
    log_path: Path,
    record: dict,
    *,
    force_if_pending: bool = False,
    cost_byte_offset: int | None = None,
) -> bool:
    """Doplní chybějící řádky spotřeby z uloženého JSON záznamu bez vytváření duplicit."""
    raw_usages = record.get("usage")
    image_name = str(record.get("image") or "")
    if not image_name or not isinstance(raw_usages, list) or not raw_usages:
        return False

    row_date = str(record.get("processed") or date.today().isoformat())
    safe_img = safe_csv_cell(image_name)
    expected_rows: list[list[str]] = []
    for item in raw_usages:
        if not isinstance(item, dict) or "model" not in item:
            continue
        model = str(item["model"])
        in_tok = int(item.get("input_tokens") or 0)
        out_tok = int(item.get("output_tokens") or 0)
        raw_cost = item.get("cost_usd")
        cost_val = float(raw_cost) if raw_cost is not None else Usage(model, in_tok, out_tok).cost_usd
        cost_str = "" if cost_val is None else f"{cost_val:.6f}"
        expected_rows.append([row_date, safe_img, model, str(in_tok), str(out_tok), cost_str])
    if not expected_rows:
        return False

    if force_if_pending:
        tail_rows: list[list[str]] = []
        if log_path.is_file():
            raw_bytes = log_path.read_bytes()
            offset = max(0, int(cost_byte_offset)) if isinstance(cost_byte_offset, int) else 0
            slice_bytes = raw_bytes[offset:] if offset <= len(raw_bytes) else b""
            enc = "utf-8-sig" if offset == 0 else "utf-8"
            decoded = slice_bytes.decode(enc, errors="replace")
            parsed = [row for row in csv.reader(io.StringIO(decoded, newline="")) if row]
            if parsed and parsed[0] == CSV_HEADER:
                parsed = parsed[1:]
            tail_rows = parsed
        n = len(expected_rows)
        if isinstance(cost_byte_offset, int):
            if any(tail_rows[i:i + n] == expected_rows for i in range(0, max(0, len(tail_rows) - n + 1))):
                return False
        elif len(tail_rows) >= n and tail_rows[-n:] == expected_rows:
            return False
    elif log_path.is_file():
        with log_path.open("r", newline="", encoding="utf-8-sig", errors="replace") as log_file:
            reader = csv.reader(log_file)
            next(reader, None)
            if any(len(row) >= 2 and row[1] in (safe_img, image_name) for row in reader if row):
                return False

    is_new = not log_path.exists()
    with log_path.open("a", newline="", encoding="utf-8") as log_file:
        writer = csv.writer(log_file)
        if is_new:
            writer.writerow(CSV_HEADER)
        writer.writerows(expected_rows)
    return True


def safe_csv_cell(value) -> str:
    """Ochrana proti vyhodnocení buněk začínajících =, +, -, @ jako vzorce v Excelu."""
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def summary(pages: list) -> str:
    """pages: seznam stran, každá strana je seznam Usage (jeden za každý model)."""
    if not pages:
        return ""
    known = [cost for cost in (page_cost(page) for page in pages) if cost is not None]
    lines = [f"Zpracováno stran: {len(pages)}"]
    if known:
        average = sum(known) / len(known)
        lines.append(f"Cena celkem: {sum(known):.3f} USD, průměr na stranu: {average:.4f} USD")
        is_batch = all(usage.batch for page in pages for usage in page)
        note = "dávková cena −50 %" if is_batch else "v dávkovém režimu by to bylo zhruba o polovinu méně"
        lines.append(f"Odhad pro 1000 stran: {average * 1000:.0f} USD ({note})")
    if len(known) < len(pages):
        lines.append("U některého modelu chybí cena v naklady.py – u těch stran jsou jen tokeny.")
    return "\n".join(lines)
