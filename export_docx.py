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


def _add_transcription(doc: Document, heading: str, text: str) -> None:
    doc.add_heading(heading, level=2)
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


def render_docx(records: list[dict]) -> Document:
    """Sestaví Word dokument ze zadaných JSON záznamů (chronologicky)."""
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Georgia"
    normal.font.size = Pt(10.5)

    ordered = sorted(records, key=lambda r: (r["entities"]["document_date"].get("normalized") or "9999", r["image"]))
    for index, record in enumerate(ordered):
        if index > 0:
            doc.add_page_break()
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
    return doc


def write_docx(records: list[dict], out_path: Path) -> Path:
    """Zapíše .docx atomicky přes dočasný soubor."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = render_docx(records)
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
    parser.add_argument("--vystupni-soubor", type=Path, default=None, help="cesta k výstupnímu .docx")
    args = parser.parse_args(argv)

    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1

    records = rejstrik.load_records(args.vystup)
    if args.soubor:
        stem = Path(args.soubor).stem
        records = [r for r in records if Path(r["image"]).stem == stem]
        if not records:
            print(f"Záznam pro {args.soubor} v {args.vystup} není.")
            return 1

    out_path = args.vystupni_soubor or (args.vystup / "archivni_listiny.docx")
    write_docx(records, out_path)
    print(f"✓ {out_path} ({len(records)} stran)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
