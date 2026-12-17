"""Vykreslí přehledové schéma architektury pro README (docs/architecture-light.svg a dark).

Kreslí čisté SVG karty, ikony a očíslované šipky v jednom skriptu, aby světlá i tmavá
varianta pro GitHub zobrazovaly totéž a nedeformovaly se jim popisky.

Spuštění:
    .venv/bin/python scripts/build_architecture_diagram.py
"""
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs"

THEMES = {
    "light": {
        "page": "#faf7f1",
        "text": "#2b2620",
        "muted": "#6e6459",
        "line": "#8a5a2b",
        "card": "#ffffff",
        "card_stroke": "#e0d6c7",
        "panel": "#f3ece1",
        "panel_stroke": "#d8cab5",
        "accent": "#8a5a2b",
        "accent_fill": "#f6ede2",
        "accent_stroke": "#dfc9ae",
        "secret": "#784f00",
        "secret_fill": "#fbf1d9",
        "secret_stroke": "#d9b766",
        "badge": "#8a5a2b",
        "badge_text": "#ffffff",
        "api": "#2f5d3a",
    },
    "dark": {
        "page": "#0d1117",
        "text": "#e6edf3",
        "muted": "#9198a1",
        "line": "#c58f58",
        "card": "#161b22",
        "card_stroke": "#30363d",
        "panel": "#11161d",
        "panel_stroke": "#30363d",
        "accent": "#e0a96d",
        "accent_fill": "#271d14",
        "accent_stroke": "#6e4923",
        "secret": "#e3b341",
        "secret_fill": "#2b2110",
        "secret_stroke": "#8a671a",
        "badge": "#b87939",
        "badge_text": "#ffffff",
        "api": "#6ec284",
    },
}

FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

ICONS = {
    "folder": (
        '<path d="M2.5 5.5a1.5 1.5 0 0 1 1.5-1.5h4l2 2h6a1.5 1.5 0 0 1 1.5 1.5v7.5'
        'a1.5 1.5 0 0 1-1.5 1.5H4a1.5 1.5 0 0 1-1.5-1.5z"/>'
    ),
    "browser": (
        '<rect x="1.5" y="3" width="17" height="14" rx="2.5"/><path d="M1.5 7.5h17"/>'
        '<circle cx="4.5" cy="5.25" r=".7" fill="currentColor" stroke="none"/>'
        '<circle cx="6.8" cy="5.25" r=".7" fill="currentColor" stroke="none"/>'
    ),
    "gear": (
        '<circle cx="10" cy="10" r="3"/><path d="M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2'
        'M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M15.3 4.7l-1.4 1.4M6.1 13.9l-1.4 1.4"/>'
    ),
    "database": (
        '<ellipse cx="10" cy="4.5" rx="7" ry="2.75"/>'
        '<path d="M3 4.5v11c0 1.5 3.1 2.75 7 2.75s7-1.25 7-2.75v-11'
        'M3 10c0 1.5 3.1 2.75 7 2.75s7-1.25 7-2.75"/>'
    ),
    "sparkle": (
        '<path d="M10 1.5c.6 4.4 2.6 6.9 7.5 8.5-4.9 1.6-6.9 4.1-7.5 8.5'
        '-.6-4.4-2.6-6.9-7.5-8.5 4.9-1.6 6.9-4.1 7.5-8.5z"/>'
    ),
    "lock": (
        '<rect x="3.5" y="8.5" width="13" height="10" rx="2"/>'
        '<path d="M6.5 8.5V6a3.5 3.5 0 0 1 7 0v2.5M10 12.5v2"/>'
    ),
    "cloud": (
        '<path d="M5.5 15.5h9.5a3.5 3.5 0 0 0 .4-6.98A4.8 4.8 0 0 0 6.2 7.2'
        ' 3.5 3.5 0 0 0 5.5 15.5z"/>'
    ),
}


def _icon(name: str, x: int, y: int, color: str) -> str:
    return (
        f'<g transform="translate({x} {y})" fill="none" stroke="{color}" '
        f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" color="{color}">'
        f"{ICONS[name]}</g>"
    )


def _text(x: float, y: float, content: str, *, size: int = 13, weight: int = 400, color: str, anchor: str = "start", family: str = "") -> str:
    fam = f' font-family="{family}"' if family else ""
    return f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{color}" text-anchor="{anchor}"{fam}>{escape(content)}</text>'


def _card(
    t: dict,
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    icon_name: str,
    title: str,
    lines: list[str],
    fill: str | None = None,
    stroke: str | None = None,
    title_color: str | None = None,
    icon_color: str | None = None,
    detail_color: str | None = None,
) -> str:
    parts = [
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{fill or t["card"]}" stroke="{stroke or t["card_stroke"]}"/>',
        _icon(icon_name, x + 16, y + 16, icon_color or t["accent"]),
        _text(x + 44, y + 31, title, size=15, weight=600, color=title_color or t["text"]),
    ]
    for idx, line in enumerate(lines):
        parts.append(_text(x + 16, y + 58 + idx * 19, line, size=12.5, color=detail_color or t["muted"]))
    return "\n".join(parts)


def _chip(t: dict, x: int, y: int, w: int, label: str) -> str:
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="30" rx="7" fill="{t["accent_fill"]}" stroke="{t["accent_stroke"]}"/>\n'
        + _text(x + w / 2, y + 19.5, label, size=12, weight=500, color=t["accent"], anchor="middle", family=MONO)
    )


def _arrow(t: dict, *, path: str, tip: tuple[int, int], direction: str, badge: tuple[int, int], step: int, label: list[str], label_at: tuple[int, int], anchor: str = "middle", color: str | None = None) -> str:
    tx, ty = tip
    heads = {
        "right": f"M{tx - 8} {ty - 4.5}L{tx} {ty}L{tx - 8} {ty + 4.5}z",
        "left": f"M{tx + 8} {ty - 4.5}L{tx} {ty}L{tx + 8} {ty + 4.5}z",
        "down": f"M{tx - 4.5} {ty - 8}L{tx} {ty}L{tx + 4.5} {ty - 8}z",
        "up": f"M{tx - 4.5} {ty + 8}L{tx} {ty}L{tx + 4.5} {ty + 8}z",
    }
    bx, by = badge
    lx, ly = label_at
    parts = [
        f'<path d="{path}" stroke="{t["line"]}" stroke-width="1.6" fill="none"/>',
        f'<path d="{heads[direction]}" fill="{t["line"]}"/>',
        f'<circle cx="{bx}" cy="{by}" r="10" fill="{color or t["badge"]}"/>',
        _text(bx, by + 4, str(step), size=11.5, weight=700, color=t["badge_text"], anchor="middle"),
    ]
    for idx, line in enumerate(label):
        parts.append(_text(lx, ly + idx * 15, line, size=12, color=t["muted"], anchor=anchor))
    return "\n".join(parts)


def render_diagram(t: dict) -> str:
    parts = [
        # Vlevo: lokální soubory a prohlížeč
        _card(
            t, x=36, y=72, w=250, h=144, icon_name="lock", title="inbox/ (lokálně)",
            lines=["Fotky listin (JPG, PNG, HEIC)", "Nikdy neodchází do Gitu (.gitignore)", "Zůstávají beze změny"],
            fill=t["secret_fill"], stroke=t["secret_stroke"], title_color=t["secret"], icon_color=t["secret"], detail_color=t["secret"],
        ),
        _card(
            t, x=36, y=350, w=250, h=202, icon_name="browser", title="Web a exporty",
            lines=[
                "prohlizec.py --web (lokální API):",
                "• Listiny + FTS5 fulltext",
                "• Síť vztahů a aliasy",
                "• Časová osa a částky",
                "• GraphRAG „Zeptej se archivu“",
                "• Export: Word (.docx), .md, .csv",
            ],
        ),
        # Střední panel: lokální pipeline & korpus
        f'<rect x="356" y="34" width="474" height="568" rx="16" fill="{t["panel"]}" stroke="{t["panel_stroke"]}" stroke-width="1.5"/>',
        _text(378, 65, "Tvůj počítač · Python 3.12", size=15.5, weight=700, color=t["text"]),
        _text(582, 65, "· klíče jen v .env", size=12.5, color=t["muted"]),

        # Skripty pipeline
        f'<rect x="378" y="84" width="430" height="196" rx="12" fill="{t["card"]}" stroke="{t["card_stroke"]}"/>',
        _icon("gear", 394, 100, t["accent"]),
        _text(422, 115, "Zpracování a indexace", size=15, weight=600, color=t["text"]),
        _text(792, 115, "prompts/*.md + struktura.py", size=11.5, color=t["muted"], anchor="end"),
        _chip(t, 394, 134, 192, "prepis.py / davka.py"),
        _chip(t, 600, 134, 192, "vztahy.py"),
        _chip(t, 394, 174, 192, "korpus.py"),
        _chip(t, 600, 174, 192, "rag.py"),
        _chip(t, 394, 214, 192, "export_docx.py"),
        _chip(t, 600, 214, 192, "rejstrik.py / export_md.py"),
        _text(394, 265, "Dávkové API šetří 50 % ceny · testy běží jen v tmp_path", size=12, color=t["muted"]),

        # Lokální úložiště hotovo/
        f'<rect x="378" y="324" width="430" height="252" rx="12" fill="{t["card"]}" stroke="{t["card_stroke"]}"/>',
        _icon("database", 394, 340, t["accent"]),
        _text(422, 355, "hotovo/ (jen lokálně, v .gitignore)", size=15, weight=600, color=t["text"]),
        _text(394, 384, "Zdroj pravdy: ke každé listině JSON + čitelný Markdown", size=12.5, color=t["muted"]),
        _chip(t, 394, 398, 192, "<listina>.json + .md"),
        _chip(t, 600, 398, 192, "aliasy.json + naklady.csv"),
        _chip(t, 394, 444, 398, "korpus.db  (SQLite + FTS5 + graf + embeddingy)"),
        _text(394, 496, "• FTS5 fulltext bez diakritiky přes překlad, regest a entity", size=12, color=t["muted"]),
        _text(394, 516, "• Uzly a hrany vztahů „kdo – jak – komu“ s citacemi", size=12, color=t["muted"]),
        _text(394, 536, "• Kosinová podobnost přes numpy (bez externího serveru)", size=12, color=t["muted"]),
        _text(394, 556, "• Obnovitelné kdykoli znovu bez volání placených API", size=12, color=t["muted"]),

        # Vpravo: placená AI API
        _card(
            t, x=906, y=72, w=258, h=198, icon_name="sparkle", title="Google Gemini API",
            lines=[
                "1. Hrubý přepis fotky (HIGH)",
                "2. Volitelně celá pipeline",
                "   (--jen-gemini / --usporny)",
                "3. Dávkové API (−50 % ceny)",
                "4. Embeddingy pro GraphRAG",
                "   a rychlá odpověď (/api/ask)",
            ],
            icon_color=t["api"],
        ),
        _card(
            t, x=906, y=318, w=258, h=188, icon_name="sparkle", title="Anthropic Claude API",
            lines=[
                "1. Kontrola přepisu proti fotce,",
                "   rozepsání zkratek a překlad",
                "   (Opus / Sonnet)",
                "2. Entity, částky, data a vztahy",
                "   jen nad textem (Haiku)",
                "3. Message Batches (−50 % ceny)",
            ],
            icon_color=t["api"],
        ),

        # Šipky mezi bloky
        _arrow(t, path="M286 144H370", tip=(378, 144), direction="right", badge=(322, 144), step=1, label=["fotky"], label_at=(322, 126)),
        _arrow(t, path="M808 148H898", tip=(906, 148), direction="right", badge=(868, 148), step=2, label=["přepis,", "RAG"], label_at=(868, 114)),
        _arrow(t, path="M808 214L844 214V386H898", tip=(906, 386), direction="right", badge=(844, 300), step=3, label=["kontrola,", "entity"], label_at=(858, 297), anchor="start"),
        _arrow(t, path="M593 280V316", tip=(593, 324), direction="down", badge=(593, 300), step=4, label=["zápis a index"], label_at=(610, 304), anchor="start"),
        _arrow(t, path="M378 450H294", tip=(286, 450), direction="left", badge=(322, 450), step=5, label=["JSON API,", "export"], label_at=(322, 416)),

        # Spodní řada: Cloud Run (soukromý archiv) a veřejné DEMO=1
        _card(
            t, x=36, y=626, w=552, h=110, icon_name="cloud", title="Soukromý cloud (Cloud Run + Firebase Auth)",
            lines=[
                "nahledy.py (≤ 2000 px) + nasad_data.py → GCS bucket (5 GB Always Free)",
                "AUTH_MODE=firebase + ALLOWED_EMAILS + podepsaná HttpOnly cookie (auth.py)",
                "Dockerfile + docs/NASAZENI.md · 10–20 GB originálů zůstává mimo cloud",
            ],
            icon_color=t["api"],
        ),
        _card(
            t, x=612, y=626, w=552, h=110, icon_name="browser", title="Veřejné portfolio demo (DEMO=1)",
            lines=[
                "scripts/build_demo.py → 7 smyšlených listin + vektorové SVG náhledy",
                "Bez přihlášení, aliasy jen v paměti relace, předpočítaný RAG + rate-limit",
                "Spuštění: DEMO=1 python prohlizec.py --web (nulový únik reálných fotek)",
            ],
        ),
    ]

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="760" viewBox="0 0 1200 760" '
        f'font-family="{FONT}" role="img" aria-label="Schéma architektury Archivní přepis: lokální fotky v inbox/, zpracování přes Gemini a Claude API, uložení do hotovo/ včetně SQLite korpus.db, zobrazení v prohlížeči, soukromý Cloud Run s Firebase Auth a veřejné DEMO=1.">\n'
        f'<rect width="1200" height="760" rx="16" fill="{t["page"]}"/>\n'
        + "\n".join(parts)
        + "\n</svg>\n"
    )


def main(out_dir: Path = DEFAULT_OUT) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, theme in THEMES.items():
        path = out_dir / f"architecture-{name}.svg"
        path.write_text(render_diagram(theme), encoding="utf-8")
        print(f"Written {path}")


if __name__ == "__main__":
    main()
