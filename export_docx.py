"""Export zpracovaných listin z hotovo/*.json do Wordu (.docx) – bez volání API.

Spuštění:
  python export_docx.py
  python export_docx.py --soubor IMG_20210701_095248502.json
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

from docx import Document
from docx.shared import Pt, RGBColor

import export_md
import korpus
import rejstrik

PROJECT_DIR = Path(__file__).parent


def _add_table(doc: Document, headers: list[str], rows: list[list]) -> None:
    if not rows:
        doc.add_paragraph("žádné")
        return
    tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
    tbl.style = "Table Grid"
    for col_idx, header in enumerate(headers):
        cell = tbl.rows[0].cells[col_idx]
        cell.text = header
        for run in cell.paragraphs[0].runs:
            run.bold = True
    for row_idx, row in enumerate(rows, start=1):
        for col_idx, value in enumerate(row):
            tbl.rows[row_idx].cells[col_idx].text = "—" if value in (None, "") else str(value)


def _add_numbered_lines(doc: Document, text: str) -> None:
    lines = (text or "").splitlines()
    if not lines:
        doc.add_paragraph("—")
        return
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(6)
    for idx, line in enumerate(lines, start=1):
        num = p.add_run(f"{idx:>2}  ")
        num.font.name = "Courier New"
        num.font.size = Pt(9)
        num.font.color.rgb = RGBColor(0x7A, 0x70, 0x66)
        body = p.add_run(line + ("\n" if idx < len(lines) else ""))
        body.font.name = "Georgia"
        body.font.size = Pt(10.5)


def _add_transcription(doc: Document, heading: str, text: str) -> None:
    doc.add_heading(heading, level=2)
    _add_numbered_lines(doc, text)


def _add_page_separator(doc: Document, label: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(2)
    run = p.add_run(label)
    run.italic = True
    run.font.size = Pt(9.5)
    run.font.color.rgb = RGBColor(0x7A, 0x70, 0x66)


def _render_single_record(doc: Document, record: dict) -> None:
    analysis = record["analysis"]
    entities = record["entities"]
    archival = analysis["visible_archival_data"]
    quality = analysis["photo_quality"]

    doc.add_heading(f"{analysis['document_type']} – {record['image']}", level=1)
    meta_lines = [
        f"Datum: {export_md._date(entities['document_date'])}",
        f"Místo vydání: {export_md._place(entities['place_of_issue'])}",
        f"Jazyk a písmo: {analysis['language']}, {analysis['script']}",
        f"Archivní údaje: razítko {archival.get('archive_stamp') or '—'}, "
        f"signatura {archival.get('call_number') or '—'}, folio {archival.get('folio') or '—'}",
        f"Kvalita fotky: {quality['readability']}"
        + (f" ({', '.join(quality['issues'])})" if quality["issues"] else ""),
    ]
    meta_p = doc.add_paragraph("\n".join(meta_lines))
    for run in meta_p.runs:
        run.font.size = Pt(9.5)
        run.font.color.rgb = RGBColor(0x55, 0x4E, 0x46)

    if analysis.get("summary_cs"):
        doc.add_heading("Regest", level=2)
        doc.add_paragraph(analysis["summary_cs"])

    _add_transcription(doc, "Opravený doslovný přepis", analysis["corrected_transcription"])
    _add_transcription(doc, "Rozepsaná verze", analysis["expanded_transcription"])

    if analysis.get("translation_cs"):
        doc.add_heading("Překlad do češtiny", level=2)
        doc.add_paragraph(analysis["translation_cs"])

    if analysis["disputed_readings"]:
        doc.add_heading("Sporná místa", level=2)
        _add_table(
            doc,
            ["Řádek", "Gemini", "Claude", "Důvod"],
            [[d["line"], d["gemini_reading"], d["claude_reading"], d["reason"]]
             for d in analysis["disputed_readings"]],
        )

    if entities["persons"]:
        doc.add_heading("Osoby", level=2)
        _add_table(
            doc,
            ["V listině", "Rejstříková podoba", "Role", "Citace"],
            [[p["name_as_written"] + export_md._uncertain(p), p["name_normalized"], p["role"], p["quote"]]
             for p in entities["persons"]],
        )

    if entities["places"]:
        doc.add_heading("Místa", level=2)
        _add_table(
            doc,
            ["V listině", "Dnes", "Role", "Citace"],
            [[p["name_as_written"] + export_md._uncertain(p), p.get("name_modern"), p["role"], p["quote"]]
             for p in entities["places"]],
        )


def _render_multipage_bundle(doc: Document, bundle: dict, page_records: list[dict]) -> None:
    count = len(page_records)
    pages_word = "strany" if 2 <= count <= 4 else "stran"
    doc.add_heading(f"{bundle['title']} ({count} {pages_word})", level=1)

    date_str = "neuvedeno"
    for r in page_records:
        dd = r["entities"]["document_date"]
        if dd.get("as_written") or dd.get("normalized"):
            date_str = export_md._date(dd) if dd.get("as_written") else (dd.get("normalized") or "neuvedeno")
            break

    place_str = "neuvedeno"
    for r in page_records:
        pl = r["entities"]["place_of_issue"]
        if pl.get("name_as_written") or pl.get("name_modern"):
            place_str = export_md._place(pl) if pl.get("name_as_written") else (pl.get("name_modern") or "neuvedeno")
            break

    scripts = []
    for r in page_records:
        sc = (r["analysis"].get("script") or "").strip()
        if sc and sc not in scripts:
            scripts.append(sc)
    page_refs = []
    for idx, r in enumerate(page_records, start=1):
        folio = (r["analysis"].get("visible_archival_data") or {}).get("folio") or ""
        page_refs.append(f"s. {idx}: {r['image']}" + (f" ({folio})" if folio else ""))

    meta_lines = [
        f"Datum: {date_str}",
        f"Místo vydání: {place_str}",
        f"Jazyk a písmo: {bundle.get('language') or '—'}, {', '.join(scripts) or '—'}",
        f"Strany svazku: {'; '.join(page_refs)}",
    ]
    if bundle.get("note"):
        meta_lines.append(f"Poznámka: {bundle['note']}")
    meta_p = doc.add_paragraph("\n".join(meta_lines))
    for run in meta_p.runs:
        run.font.size = Pt(9.5)
        run.font.color.rgb = RGBColor(0x55, 0x4E, 0x46)

    summaries = [
        (idx, r["image"], (r["analysis"].get("summary_cs") or "").strip())
        for idx, r in enumerate(page_records, start=1)
        if (r["analysis"].get("summary_cs") or "").strip()
    ]
    if summaries:
        doc.add_heading("Regest", level=2)
        if len(summaries) == 1:
            doc.add_paragraph(summaries[0][2])
        else:
            for idx, img, text in summaries:
                doc.add_paragraph(f"Strana {idx} ({img}): {text}")

    for heading, field in (
        ("Opravený doslovný přepis", "corrected_transcription"),
        ("Rozepsaná verze", "expanded_transcription"),
    ):
        doc.add_heading(heading, level=2)
        for idx, r in enumerate(page_records, start=1):
            folio = (r["analysis"].get("visible_archival_data") or {}).get("folio") or ""
            _add_page_separator(
                doc,
                f"— Strana {idx} ({r['image']}" + (f", {folio}" if folio else "") + ") —",
            )
            _add_numbered_lines(doc, r["analysis"].get(field, ""))

    translations = [
        (idx, r["image"], (r["analysis"].get("translation_cs") or "").strip())
        for idx, r in enumerate(page_records, start=1)
        if (r["analysis"].get("translation_cs") or "").strip()
    ]
    if translations:
        doc.add_heading("Překlad do češtiny", level=2)
        for idx, img, text in translations:
            _add_page_separator(doc, f"— Strana {idx} ({img}) —")
            doc.add_paragraph(text)

    disputed_rows = []
    person_rows = []
    place_rows = []
    for idx, r in enumerate(page_records, start=1):
        sl = f"s. {idx}"
        for d in r["analysis"]["disputed_readings"]:
            disputed_rows.append([sl, d["line"], d["gemini_reading"], d["claude_reading"], d["reason"]])
        for p in r["entities"]["persons"]:
            person_rows.append([sl, p["name_as_written"] + export_md._uncertain(p), p["name_normalized"], p["role"], p["quote"]])
        for p in r["entities"]["places"]:
            place_rows.append([sl, p["name_as_written"] + export_md._uncertain(p), p.get("name_modern"), p["role"], p["quote"]])

    if disputed_rows:
        doc.add_heading("Sporná místa", level=2)
        _add_table(doc, ["Strana", "Řádek", "Gemini", "Claude", "Důvod"], disputed_rows)

    if person_rows:
        doc.add_heading("Osoby", level=2)
        _add_table(doc, ["Strana", "V listině", "Rejstříková podoba", "Role", "Citace"], person_rows)

    if place_rows:
        doc.add_heading("Místa", level=2)
        _add_table(doc, ["Strana", "V listině", "Dnes", "Role", "Citace"], place_rows)


def render_docx(
    records: list[dict],
    *,
    bundles_config: dict | None = None,
    group_by_bundle: bool = True,
) -> Document:
    """Sestaví Word dokument ze zadaných JSON záznamů (chronologicky, volitelně po svazcích)."""
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Georgia"
    normal.font.size = Pt(10.5)

    if not group_by_bundle:
        ordered = sorted(records, key=lambda r: (r["entities"]["document_date"].get("normalized") or "9999", r["image"]))
        for index, record in enumerate(ordered):
            if index > 0:
                doc.add_page_break()
            _render_single_record(doc, record)
        return doc

    bundles_list, _ = korpus.resolve_bundles(records, bundles_config)
    rec_by_img = {r["image"]: r for r in records}
    for index, bundle in enumerate(bundles_list):
        if index > 0:
            doc.add_page_break()
        page_recs = [rec_by_img[img] for img in bundle["pages"] if img in rec_by_img]
        if len(page_recs) <= 1:
            if page_recs:
                _render_single_record(doc, page_recs[0])
        else:
            _render_multipage_bundle(doc, bundle, page_recs)
    return doc


def write_docx(
    records: list[dict],
    out_path: Path,
    *,
    bundles_config: dict | None = None,
    group_by_bundle: bool = True,
) -> Path:
    """Zapíše .docx atomicky přes dočasný soubor."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = render_docx(records, bundles_config=bundles_config, group_by_bundle=group_by_bundle)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".tmp", dir=out_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(tmp_path)
        tmp_path.replace(out_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


def main(argv: list = None) -> int:
    parser = argparse.ArgumentParser(description="Exportuje záznamy z hotovo/*.json do Wordu (.docx).")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "hotovo", help="složka s výsledky .json")
    parser.add_argument("--soubor", default="", help="exportovat jen jeden .json záznam")
    parser.add_argument("--svazek", default="", help="exportovat jen jeden svazek podle ID")
    parser.add_argument("--po-stranach", action="store_true", help="exportovat po jednotlivých stranách bez seskupování do svazků")
    parser.add_argument("--vystupni-soubor", type=Path, default=None, help="cesta k výstupnímu .docx")
    args = parser.parse_args(argv)

    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1

    records = rejstrik.load_records(args.vystup)
    bundles_config = korpus.load_bundles(args.vystup)
    group_by_bundle = not args.po_stranach

    if args.soubor:
        stem = Path(args.soubor).stem
        records = [r for r in records if Path(r["image"]).stem == stem]
        if not records:
            print(f"Záznam pro {args.soubor} v {args.vystup} není.")
            return 1
        group_by_bundle = False
    elif args.svazek:
        bundles_list, _ = korpus.resolve_bundles(records, bundles_config)
        target_bundle = next((b for b in bundles_list if b["id"] == args.svazek), None)
        if target_bundle is None:
            print(f"Svazek {args.svazek} v {args.vystup} není.")
            return 1
        page_set = set(target_bundle["pages"])
        records = [r for r in records if r["image"] in page_set]

    out_path = args.vystupni_soubor or (args.vystup / "archivni_listiny.docx")
    write_docx(records, out_path, bundles_config=bundles_config, group_by_bundle=group_by_bundle)
    print(f"✓ {out_path} ({len(records)} stran)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
