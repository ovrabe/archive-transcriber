"""Měření spotřeby tokenů a ceny za stranu."""
import csv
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


def append_to_log(log_path: Path, image_name: str, usages: list) -> None:
    """Jeden řádek na model a stranu – CSV jde otevřít v Excelu a sečíst."""
    is_new = not log_path.exists()
    with log_path.open("a", newline="", encoding="utf-8") as log_file:
        writer = csv.writer(log_file)
        if is_new:
            writer.writerow(CSV_HEADER)
        for usage in usages:
            cost = "" if usage.cost_usd is None else f"{usage.cost_usd:.6f}"
            writer.writerow([date.today().isoformat(), safe_csv_cell(image_name), usage.model,
                             usage.input_tokens, usage.output_tokens, cost])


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
