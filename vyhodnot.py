"""Vyhodnocení kvality přepisů z hotovo/ proti referenčním přepisům v ground_truth/.

Porovnává opravený přepis (corrected_transcription) i surový přepis od Gemini
(gemini_transcription) se skutečným ručním přepisem: počítá CER, WER a přesnost
řádek po řádku jak v diplomatické podobě, tak po normalizaci mezer, interpunkce,
velkých písmen a značek [?] pro čistou transliteraci.

Spuštění:
  python vyhodnot.py
  python vyhodnot.py --vystup pokus_hotovo --ground-truth ground_truth --rozpis oba
  python vyhodnot.py --bez-formatovacich --csv vyhodnoceni.csv
"""
import argparse
import csv
from dataclasses import asdict, dataclass
import difflib
import io
import json
from pathlib import Path
import re
import sys
import unicodedata

import naklady
import rejstrik

PROJECT_DIR = Path(__file__).parent
DEFAULT_OUTPUT_DIR = PROJECT_DIR / "hotovo"
DEFAULT_GT_DIR = PROJECT_DIR / "ground_truth"

_RE_UNCERTAINTY = re.compile(r"\[\?\]")
_RE_HEADING_CORRECTED = re.compile(r"^##\s+Opravený doslovný přepis\s*$", re.MULTILINE)
_RE_HEADING_RAW = re.compile(r"^##\s+Surový přepis \(Gemini\)\s*$", re.MULTILINE)
_RE_NEXT_HEADING = re.compile(r"^##\s+", re.MULTILINE)
_RE_FENCE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)


@dataclass
class LineDiff:
    """Výsledek porovnání jednoho zarovnaného řádku."""
    ref_line_no: int | None
    hyp_line_no: int | None
    ref_text: str
    hyp_text: str
    status: str  # "ok", "norm_ok", "diff", "missing", "extra"
    cer: float
    norm_cer: float


@dataclass
class TextMetrics:
    """Souhrnné metriky pro jeden přepis (opravený nebo surový) vůči referenci."""
    char_edits: int
    ref_chars: int
    cer: float
    word_edits: int
    ref_words: int
    wer: float
    norm_char_edits: int
    norm_ref_chars: int
    norm_cer: float
    norm_word_edits: int
    norm_ref_words: int
    norm_wer: float
    ref_lines: int
    hyp_lines: int
    aligned_lines: int
    exact_lines: int
    norm_exact_lines: int
    missing_lines: int
    extra_lines: int
    line_accuracy: float
    norm_line_accuracy: float
    line_diffs: list[LineDiff]


@dataclass
class DocumentEvaluation:
    """Vyhodnocení jedné listiny ze složky --vystup vůči referenci."""
    stem: str
    image: str
    gt_path: Path
    output_path: Path
    gemini_model: str
    claude_model: str
    prompt_version: str
    language_hint: str
    corrected: TextMetrics
    raw: TextMetrics | None


def normalize_diplomatic(text: str) -> str:
    """Sjednotí NFC, konce řádků a ořízne koncové mezery při zachování obsahu řádků."""
    unified = unicodedata.normalize("NFC", text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in unified.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def normalize_line(line: str) -> str:
    """Normalizuje řádek pro čistou transliteraci: bez [?], interpunkce a okrajových mezer."""
    text = unicodedata.normalize("NFC", line or "")
    text = _RE_UNCERTAINTY.sub("", text)
    # Záměrně .lower() místo .casefold(), aby zůstalo zachováno rozlišení ß v kurentu.
    text = text.lower()
    text = "".join(ch for ch in text if not unicodedata.category(ch).startswith("P"))
    return " ".join(text.split())


def normalize_transliteration(text: str) -> str:
    """Normalizuje celý dokument do jednoho řetězce čisté transliterace bez vlivu zalomení."""
    lines = [normalize_line(line) for line in normalize_diplomatic(text).splitlines()]
    return " ".join(part for part in lines if part)


def edit_distance(ref, hyp) -> int:
    """Přesná Levenshteinova vzdálenost Myersovým bitově paralelním algoritmem."""
    if ref == hyp:
        return 0
    start = 0
    limit = min(len(ref), len(hyp))
    while start < limit and ref[start] == hyp[start]:
        start += 1
    end_ref = len(ref)
    end_hyp = len(hyp)
    while end_ref > start and end_hyp > start and ref[end_ref - 1] == hyp[end_hyp - 1]:
        end_ref -= 1
        end_hyp -= 1

    ref_sub = ref[start:end_ref]
    hyp_sub = hyp[start:end_hyp]
    m = len(ref_sub)
    n = len(hyp_sub)
    if m == 0:
        return n
    if n == 0:
        return m

    peq: dict = {}
    for idx, item in enumerate(ref_sub):
        peq[item] = peq.get(item, 0) | (1 << idx)

    mask = (1 << m) - 1
    pv = mask
    mv = 0
    score = m
    high_bit = 1 << (m - 1)

    for item in hyp_sub:
        eq = peq.get(item, 0)
        xv = eq | mv
        xh = ((((eq & pv) + pv) ^ pv) | eq) & mask
        ph = mv | (~(xh | pv) & mask)
        mh = pv & xh
        if ph & high_bit:
            score += 1
        elif mh & high_bit:
            score -= 1
        ph = ((ph << 1) | 1) & mask
        mh = (mh << 1) & mask
        pv = mh | (~(xv | ph) & mask)
        mv = ph & xv

    return score


def _error_rate(edits: int, ref_len: int, hyp_len: int) -> float:
    if ref_len > 0:
        return edits / ref_len
    return 0.0 if hyp_len == 0 else 1.0


def _numbered_nonempty_lines(diplomatic_text: str) -> list[tuple[int, str]]:
    if not diplomatic_text:
        return []
    return [(idx, line) for idx, line in enumerate(diplomatic_text.split("\n"), start=1) if line.strip()]


def _make_paired_diff(ref_no: int, ref_text: str, hyp_no: int, hyp_text: str) -> LineDiff:
    if ref_text == hyp_text:
        return LineDiff(ref_no, hyp_no, ref_text, hyp_text, "ok", 0.0, 0.0)
    ref_norm = normalize_line(ref_text)
    hyp_norm = normalize_line(hyp_text)
    cer = _error_rate(edit_distance(ref_text, hyp_text), len(ref_text), len(hyp_text))
    if ref_norm == hyp_norm:
        return LineDiff(ref_no, hyp_no, ref_text, hyp_text, "norm_ok", cer, 0.0)
    norm_cer = _error_rate(edit_distance(ref_norm, hyp_norm), len(ref_norm), len(hyp_norm))
    return LineDiff(ref_no, hyp_no, ref_text, hyp_text, "diff", cer, norm_cer)


def _make_missing_diff(ref_no: int, ref_text: str) -> LineDiff:
    norm_cer = 1.0 if normalize_line(ref_text) else 0.0
    return LineDiff(ref_no, None, ref_text, "", "missing", 1.0, norm_cer)


def _make_extra_diff(hyp_no: int, hyp_text: str) -> LineDiff:
    norm_cer = 1.0 if normalize_line(hyp_text) else 0.0
    return LineDiff(None, hyp_no, "", hyp_text, "extra", 1.0, norm_cer)


def _align_replace_block(
    ref_chunk: list[tuple[int, str, str]],
    hyp_chunk: list[tuple[int, str, str]],
) -> list[LineDiff]:
    """Lokální DP zarovnání bloku změněných řádků, aby chybějící řádek neposunul další."""
    r_len = len(ref_chunk)
    h_len = len(hyp_chunk)
    if r_len * h_len > 2500:
        paired = min(r_len, h_len)
        diffs = [
            _make_paired_diff(ref_chunk[i][0], ref_chunk[i][1], hyp_chunk[i][0], hyp_chunk[i][1])
            for i in range(paired)
        ]
        for i in range(paired, r_len):
            diffs.append(_make_missing_diff(ref_chunk[i][0], ref_chunk[i][1]))
        for j in range(paired, h_len):
            diffs.append(_make_extra_diff(hyp_chunk[j][0], hyp_chunk[j][1]))
        return diffs

    gap_penalty = -0.35
    dp = [[0.0] * (h_len + 1) for _ in range(r_len + 1)]
    back = [[""] * (h_len + 1) for _ in range(r_len + 1)]

    for i in range(1, r_len + 1):
        dp[i][0] = i * gap_penalty
        back[i][0] = "up"
    for j in range(1, h_len + 1):
        dp[0][j] = j * gap_penalty
        back[0][j] = "left"

    for i in range(1, r_len + 1):
        r_norm = ref_chunk[i - 1][2]
        for j in range(1, h_len + 1):
            h_norm = hyp_chunk[j - 1][2]
            if r_norm == h_norm:
                sim = 1.0
            else:
                sim = difflib.SequenceMatcher(None, r_norm, h_norm, autojunk=False).ratio()
            # Párování je výhodnější než dvě mezery (2 * -0.35 = -0.70), pokud je shoda alespoň minimální.
            pair_score = dp[i - 1][j - 1] + (sim * 1.4 - 0.7)
            up_score = dp[i - 1][j] + gap_penalty
            left_score = dp[i][j - 1] + gap_penalty
            if pair_score >= up_score and pair_score >= left_score:
                dp[i][j] = pair_score
                back[i][j] = "diag"
            elif up_score >= left_score:
                dp[i][j] = up_score
                back[i][j] = "up"
            else:
                dp[i][j] = left_score
                back[i][j] = "left"

    diffs: list[LineDiff] = []
    i, j = r_len, h_len
    while i > 0 or j > 0:
        move = back[i][j]
        if move == "diag":
            diffs.append(_make_paired_diff(ref_chunk[i - 1][0], ref_chunk[i - 1][1],
                                           hyp_chunk[j - 1][0], hyp_chunk[j - 1][1]))
            i -= 1
            j -= 1
        elif move == "up":
            diffs.append(_make_missing_diff(ref_chunk[i - 1][0], ref_chunk[i - 1][1]))
            i -= 1
        else:
            diffs.append(_make_extra_diff(hyp_chunk[j - 1][0], hyp_chunk[j - 1][1]))
            j -= 1
    diffs.reverse()
    return diffs


def align_lines(ref_diplomatic: str, hyp_diplomatic: str) -> list[LineDiff]:
    """Zarovná neprázdné řádky reference a přepisu a vyhodnotí odchylky po řádcích."""
    ref_items = [(no, text, normalize_line(text)) for no, text in _numbered_nonempty_lines(ref_diplomatic)]
    hyp_items = [(no, text, normalize_line(text)) for no, text in _numbered_nonempty_lines(hyp_diplomatic)]
    ref_norms = [item[2] for item in ref_items]
    hyp_norms = [item[2] for item in hyp_items]

    matcher = difflib.SequenceMatcher(None, ref_norms, hyp_norms, autojunk=False)
    line_diffs: list[LineDiff] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                r_no, r_text, _ = ref_items[i1 + offset]
                h_no, h_text, _ = hyp_items[j1 + offset]
                line_diffs.append(_make_paired_diff(r_no, r_text, h_no, h_text))
        elif tag == "delete":
            for idx in range(i1, i2):
                line_diffs.append(_make_missing_diff(ref_items[idx][0], ref_items[idx][1]))
        elif tag == "insert":
            for idx in range(j1, j2):
                line_diffs.append(_make_extra_diff(hyp_items[idx][0], hyp_items[idx][1]))
        elif tag == "replace":
            line_diffs.extend(_align_replace_block(ref_items[i1:i2], hyp_items[j1:j2]))
    return line_diffs


def evaluate_text(reference: str, hypothesis: str) -> TextMetrics:
    """Spočítá CER, WER, normalizované metriky a přesnost řádek po řádku."""
    ref_dip = normalize_diplomatic(reference)
    hyp_dip = normalize_diplomatic(hypothesis)

    char_edits = edit_distance(ref_dip, hyp_dip)
    cer = _error_rate(char_edits, len(ref_dip), len(hyp_dip))

    ref_words = ref_dip.split()
    hyp_words = hyp_dip.split()
    word_edits = edit_distance(ref_words, hyp_words)
    wer = _error_rate(word_edits, len(ref_words), len(hyp_words))

    ref_norm = normalize_transliteration(reference)
    hyp_norm = normalize_transliteration(hypothesis)
    norm_char_edits = edit_distance(ref_norm, hyp_norm)
    norm_cer = _error_rate(norm_char_edits, len(ref_norm), len(hyp_norm))

    ref_norm_words = ref_norm.split()
    hyp_norm_words = hyp_norm.split()
    norm_word_edits = edit_distance(ref_norm_words, hyp_norm_words)
    norm_wer = _error_rate(norm_word_edits, len(ref_norm_words), len(hyp_norm_words))

    line_diffs = align_lines(ref_dip, hyp_dip)
    ref_lines = sum(1 for item in line_diffs if item.ref_line_no is not None)
    hyp_lines = sum(1 for item in line_diffs if item.hyp_line_no is not None)
    aligned_lines = len(line_diffs)
    exact_lines = sum(1 for item in line_diffs if item.status == "ok")
    norm_exact_lines = sum(1 for item in line_diffs if item.status in ("ok", "norm_ok"))
    missing_lines = sum(1 for item in line_diffs if item.status == "missing")
    extra_lines = sum(1 for item in line_diffs if item.status == "extra")

    line_accuracy = exact_lines / aligned_lines if aligned_lines else 1.0
    norm_line_accuracy = norm_exact_lines / aligned_lines if aligned_lines else 1.0

    return TextMetrics(
        char_edits=char_edits,
        ref_chars=len(ref_dip),
        cer=cer,
        word_edits=word_edits,
        ref_words=len(ref_words),
        wer=wer,
        norm_char_edits=norm_char_edits,
        norm_ref_chars=len(ref_norm),
        norm_cer=norm_cer,
        norm_word_edits=norm_word_edits,
        norm_ref_words=len(ref_norm_words),
        norm_wer=norm_wer,
        ref_lines=ref_lines,
        hyp_lines=hyp_lines,
        aligned_lines=aligned_lines,
        exact_lines=exact_lines,
        norm_exact_lines=norm_exact_lines,
        missing_lines=missing_lines,
        extra_lines=extra_lines,
        line_accuracy=line_accuracy,
        norm_line_accuracy=norm_line_accuracy,
        line_diffs=line_diffs,
    )


def _extract_markdown_section(markdown_text: str, heading_pattern: re.Pattern) -> str | None:
    match = heading_pattern.search(markdown_text)
    if not match:
        return None
    rest = markdown_text[match.end():].lstrip("\r\n")
    next_match = _RE_NEXT_HEADING.search(rest)
    section = rest[:next_match.start()] if next_match else rest
    fence_match = _RE_FENCE.search(section)
    if fence_match:
        return fence_match.group(1).strip("\r\n")
    return section.strip()


def load_ground_truth_text(path: Path) -> str:
    """Načte referenční přepis z .txt nebo .md (včetně formátu export_md.py)."""
    content = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() != ".md":
        return content

    section = _extract_markdown_section(content, _RE_HEADING_CORRECTED)
    if section is not None:
        return section

    stripped = content.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        fence_match = _RE_FENCE.fullmatch(stripped)
        if fence_match:
            return fence_match.group(1).strip("\r\n")
    return content


def find_ground_truth_files(gt_dir: Path, only_file: str = "") -> tuple[dict[str, Path], list[str]]:
    """Najde referenční .txt / .md soubory v gt_dir; při kolizi .txt a .md preferuje .txt."""
    by_stem: dict[str, Path] = {}
    warnings: list[str] = []
    target_stem = Path(only_file).stem if only_file else ""

    for path in sorted(gt_dir.iterdir()):
        if not path.is_file() or path.name.startswith((".", "_")):
            continue
        suffix = path.suffix.lower()
        if suffix not in (".txt", ".md"):
            continue
        stem = path.stem
        if target_stem and stem != target_stem:
            continue
        existing = by_stem.get(stem)
        if existing is None:
            by_stem[stem] = path
        elif suffix == ".txt" and existing.suffix.lower() == ".md":
            by_stem[stem] = path
            warnings.append(f"Upozornění: pro '{stem}' existuje .txt i .md, používám {path.name}.")
        elif suffix == ".md" and existing.suffix.lower() == ".txt":
            warnings.append(f"Upozornění: pro '{stem}' existuje .txt i .md, používám {existing.name}.")
    return by_stem, warnings


def load_output_record(output_dir: Path, stem: str) -> dict | None:
    """Načte opravený i surový přepis ze složky výstupů (.json, případně fallback na .md)."""
    json_path = output_dir / f"{stem}.json"
    if json_path.exists() and not json_path.name.startswith("_"):
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = None
        if isinstance(data, dict):
            analysis = data.get("analysis")
            if isinstance(analysis, dict) and isinstance(analysis.get("corrected_transcription"), str):
                raw_text = data.get("gemini_transcription") if "gemini_transcription" in data else None
                if raw_text is not None and not isinstance(raw_text, str):
                    raw_text = str(raw_text)
                return {
                    "path": json_path,
                    "image": str(data.get("image") or stem),
                    "corrected_transcription": analysis["corrected_transcription"],
                    "gemini_transcription": raw_text,
                    "gemini_model": str(data.get("gemini_model") or ""),
                    "claude_model": str(data.get("claude_model") or ""),
                    "prompt_version": str(data.get("prompt_version") or ""),
                    "language_hint": str(data.get("language_hint") or ""),
                }

    md_path = output_dir / f"{stem}.md"
    if md_path.exists() and not md_path.name.startswith("_"):
        text = md_path.read_text(encoding="utf-8-sig")
        corrected = _extract_markdown_section(text, _RE_HEADING_CORRECTED)
        if corrected is None:
            return None
        raw_section = _extract_markdown_section(text, _RE_HEADING_RAW)
        if raw_section is not None:
            raw_lines = [line for line in raw_section.splitlines() if not line.startswith(">")]
            raw_section = "\n".join(raw_lines).strip()
        return {
            "path": md_path,
            "image": stem,
            "corrected_transcription": corrected,
            "gemini_transcription": raw_section,
            "gemini_model": "",
            "claude_model": "",
            "prompt_version": "",
            "language_hint": "",
        }
    return None


def _count_extra_outputs(output_dir: Path, evaluated_stems: set[str]) -> int:
    seen_stems: set[str] = set()
    for path in output_dir.iterdir():
        if not path.is_file() or path.name.startswith((".", "_")):
            continue
        if path.suffix.lower() == ".json":
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if isinstance(data, dict) and isinstance(data.get("analysis"), dict):
                seen_stems.add(path.stem)
        elif path.suffix.lower() == ".md":
            text = path.read_text(encoding="utf-8-sig")
            if _RE_HEADING_CORRECTED.search(text):
                seen_stems.add(path.stem)
    return len(seen_stems - evaluated_stems)


def aggregate_metrics(metrics_list: list[TextMetrics]) -> dict:
    """Spočítá vážené (mikro) průměry metrik napříč celým korpusem."""
    char_edits = sum(m.char_edits for m in metrics_list)
    ref_chars = sum(m.ref_chars for m in metrics_list)
    word_edits = sum(m.word_edits for m in metrics_list)
    ref_words = sum(m.ref_words for m in metrics_list)
    norm_char_edits = sum(m.norm_char_edits for m in metrics_list)
    norm_ref_chars = sum(m.norm_ref_chars for m in metrics_list)
    norm_word_edits = sum(m.norm_word_edits for m in metrics_list)
    norm_ref_words = sum(m.norm_ref_words for m in metrics_list)
    exact_lines = sum(m.exact_lines for m in metrics_list)
    norm_exact_lines = sum(m.norm_exact_lines for m in metrics_list)
    aligned_lines = sum(m.aligned_lines for m in metrics_list)
    missing_lines = sum(m.missing_lines for m in metrics_list)
    extra_lines = sum(m.extra_lines for m in metrics_list)

    return {
        "documents": len(metrics_list),
        "char_edits": char_edits,
        "ref_chars": ref_chars,
        "cer": (char_edits / ref_chars) if ref_chars else (0.0 if char_edits == 0 else 1.0),
        "word_edits": word_edits,
        "ref_words": ref_words,
        "wer": (word_edits / ref_words) if ref_words else (0.0 if word_edits == 0 else 1.0),
        "norm_char_edits": norm_char_edits,
        "norm_ref_chars": norm_ref_chars,
        "norm_cer": (norm_char_edits / norm_ref_chars) if norm_ref_chars else (0.0 if norm_char_edits == 0 else 1.0),
        "norm_word_edits": norm_word_edits,
        "norm_ref_words": norm_ref_words,
        "norm_wer": (norm_word_edits / norm_ref_words) if norm_ref_words else (0.0 if norm_word_edits == 0 else 1.0),
        "exact_lines": exact_lines,
        "norm_exact_lines": norm_exact_lines,
        "aligned_lines": aligned_lines,
        "missing_lines": missing_lines,
        "extra_lines": extra_lines,
        "line_accuracy": (exact_lines / aligned_lines) if aligned_lines else 1.0,
        "norm_line_accuracy": (norm_exact_lines / aligned_lines) if aligned_lines else 1.0,
    }


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.2f} %"


def _delta_pct(corrected: float, raw: float | None) -> str:
    if raw is None:
        return "—"
    diff = (corrected - raw) * 100
    return f"{diff:+.2f} p.b."


def _models_label(ev: DocumentEvaluation) -> str:
    if ev.gemini_model and ev.claude_model:
        return f"{ev.gemini_model} → {ev.claude_model}"
    return ev.claude_model or ev.gemini_model or "—"


def _format_diff_block(title: str, metrics: TextMetrics, hide_formatting_only: bool, max_diffs: int) -> list[str]:
    lines = [f"  [{title}]"]
    selected = [
        d for d in metrics.line_diffs
        if d.status != "ok" and not (hide_formatting_only and d.status == "norm_ok")
    ]
    if not selected:
        lines.append("    ✓ bez odchylek")
        return lines

    shown = selected[:max_diffs] if max_diffs > 0 else selected
    for diff in shown:
        if diff.status == "missing":
            lines.append(f"    ř. {diff.ref_line_no} [chybí řádek]:")
            lines.append(f"      REF: {diff.ref_text}")
        elif diff.status == "extra":
            lines.append(f"    ř. +{diff.hyp_line_no} [řádek navíc]:")
            lines.append(f"      HYP: {diff.hyp_text}")
        elif diff.status == "norm_ok":
            lines.append(f"    ř. {diff.ref_line_no} [jen formátování | CER {diff.cer * 100:.1f} % | norm 0.0 %]:")
            lines.append(f"      REF: {diff.ref_text}")
            lines.append(f"      HYP: {diff.hyp_text}")
        else:
            lines.append(
                f"    ř. {diff.ref_line_no} [odchylka | CER {diff.cer * 100:.1f} % | norm {diff.norm_cer * 100:.1f} %]:"
            )
            lines.append(f"      REF: {diff.ref_text}")
            lines.append(f"      HYP: {diff.hyp_text}")

    remaining = len(selected) - len(shown)
    if remaining > 0:
        lines.append(f"    … a dalších {remaining} odchylek (zvyš --max-odchylek nebo použij --max-odchylek 0).")
    return lines


def format_report(
    evaluations: list[DocumentEvaluation],
    missing_outputs: list[str],
    extra_outputs_count: int,
    warnings: list[str],
    show_diffs: str = "opraveny",
    hide_formatting_only: bool = False,
    max_diffs: int = 0,
) -> str:
    """Sestaví přehledný textový report pro terminál."""
    out: list[str] = []
    for warning in warnings:
        out.append(warning)
    if warnings:
        out.append("")

    if not evaluations:
        out.append("Žádný referenční přepis nemá odpovídající výstup ke srovnání.")
        if missing_outputs:
            out.append(f"Reference bez výstupu ({len(missing_outputs)}): {', '.join(missing_outputs)}")
        return "\n".join(out)

    header = (
        f"{'Soubor':<24} | {'Modely':<28} | {'CER':>8} | {'WER':>8} | {'Řádky':>8} | "
        f"{'CER n.':>8} | {'WER n.':>8} | {'Řádky n.':>8} | {'CER sur.':>8} | {'WER sur.':>8} | {'Δ CER':>10}"
    )
    out.append(header)
    out.append("-" * len(header))

    for ev in evaluations:
        c = ev.corrected
        r = ev.raw
        out.append(
            f"{ev.image:<24} | {_models_label(ev):<28} | "
            f"{_pct(c.cer):>8} | {_pct(c.wer):>8} | {_pct(c.line_accuracy):>8} | "
            f"{_pct(c.norm_cer):>8} | {_pct(c.norm_wer):>8} | {_pct(c.norm_line_accuracy):>8} | "
            f"{_pct(r.cer if r else None):>8} | {_pct(r.wer if r else None):>8} | "
            f"{_delta_pct(c.cer, r.cer if r else None):>10}"
        )

    corr_agg = aggregate_metrics([ev.corrected for ev in evaluations])
    raw_list = [ev.raw for ev in evaluations if ev.raw is not None]
    raw_agg = aggregate_metrics(raw_list) if raw_list else None

    out.append("")
    out.append(f"Souhrn korpusu ({corr_agg['documents']} listin, {corr_agg['ref_chars']} znaků, "
               f"{corr_agg['ref_words']} slov, {corr_agg['aligned_lines']} zarovnaných řádků):")
    out.append(
        f"  Opravený přepis: CER {_pct(corr_agg['cer'])} | WER {_pct(corr_agg['wer'])} | "
        f"řádky {_pct(corr_agg['line_accuracy'])} "
        f"|| norm. CER {_pct(corr_agg['norm_cer'])} | norm. WER {_pct(corr_agg['norm_wer'])} | "
        f"norm. řádky {_pct(corr_agg['norm_line_accuracy'])}"
    )
    if raw_agg is not None:
        out.append(
            f"  Surový přepis:   CER {_pct(raw_agg['cer'])} | WER {_pct(raw_agg['wer'])} | "
            f"řádky {_pct(raw_agg['line_accuracy'])} "
            f"|| norm. CER {_pct(raw_agg['norm_cer'])} | norm. WER {_pct(raw_agg['norm_wer'])} | "
            f"norm. řádky {_pct(raw_agg['norm_line_accuracy'])}"
        )
        out.append(
            f"  Posun druhým krokem (opravený − surový): "
            f"CER {_delta_pct(corr_agg['cer'], raw_agg['cer'])} | "
            f"WER {_delta_pct(corr_agg['wer'], raw_agg['wer'])} | "
            f"norm. CER {_delta_pct(corr_agg['norm_cer'], raw_agg['norm_cer'])}"
        )

    out.append("Normalizace: bez [?], malá písmena, bez interpunkce, sjednocené mezery.")

    if missing_outputs:
        out.append(f"Reference bez výstupu ({len(missing_outputs)}): {', '.join(missing_outputs)}")
    if extra_outputs_count:
        out.append(f"Výstupy bez reference v ground_truth: {extra_outputs_count}")

    if show_diffs != "zadny":
        out.append("")
        out.append("Rozpis odchylek:")
        for ev in evaluations:
            out.append(f"- {ev.image} (reference: {ev.gt_path.name})")
            if show_diffs in ("opraveny", "oba"):
                out.extend(_format_diff_block("Opravený přepis", ev.corrected, hide_formatting_only, max_diffs))
            if show_diffs in ("surovy", "oba"):
                if ev.raw is None:
                    out.append("  [Surový přepis (Gemini)]")
                    out.append("    — surový přepis není ve výstupu uložen")
                else:
                    out.extend(_format_diff_block("Surový přepis (Gemini)", ev.raw, hide_formatting_only, max_diffs))

    return "\n".join(out)


CSV_HEADER = [
    "soubor",
    "gemini_model",
    "claude_model",
    "verze_promptu",
    "jazyk",
    "opr_cer",
    "opr_wer",
    "opr_radky",
    "opr_norm_cer",
    "opr_norm_wer",
    "opr_norm_radky",
    "sur_cer",
    "sur_wer",
    "sur_radky",
    "sur_norm_cer",
    "sur_norm_wer",
    "sur_norm_radky",
    "delta_cer",
    "delta_wer",
    "ref_znaky",
    "ref_slova",
    "ref_radky",
    "chybejici_radky",
    "radky_navic",
]


def _fmt_float(value: float | None) -> str:
    return "" if value is None else f"{value:.6f}"


def write_csv(path: Path, evaluations: list[DocumentEvaluation]) -> None:
    """Zapíše výsledky po listinách do CSV (UTF-8 s BOM pro Excel)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_HEADER)
    for ev in evaluations:
        c = ev.corrected
        r = ev.raw
        text_cells = [
            naklady.safe_csv_cell(cell)
            for cell in (
                ev.image,
                ev.gemini_model,
                ev.claude_model,
                ev.prompt_version,
                ev.language_hint,
            )
        ]
        numeric_cells = [
            _fmt_float(c.cer),
            _fmt_float(c.wer),
            _fmt_float(c.line_accuracy),
            _fmt_float(c.norm_cer),
            _fmt_float(c.norm_wer),
            _fmt_float(c.norm_line_accuracy),
            _fmt_float(r.cer if r else None),
            _fmt_float(r.wer if r else None),
            _fmt_float(r.line_accuracy if r else None),
            _fmt_float(r.norm_cer if r else None),
            _fmt_float(r.norm_wer if r else None),
            _fmt_float(r.norm_line_accuracy if r else None),
            _fmt_float(c.cer - r.cer) if r is not None else "",
            _fmt_float(c.wer - r.wer) if r is not None else "",
            c.ref_chars,
            c.ref_words,
            c.ref_lines,
            c.missing_lines,
            c.extra_lines,
        ]
        writer.writerow([*text_cells, *numeric_cells])
    rejstrik.atomic_write_text(path, buf.getvalue(), encoding="utf-8-sig")


def write_json(path: Path, evaluations: list[DocumentEvaluation]) -> None:
    """Zapíše detailní výsledky vyhodnocení včetně odchylek po řádcích do JSON."""
    corr_summary = aggregate_metrics([ev.corrected for ev in evaluations]) if evaluations else {}
    raw_list = [ev.raw for ev in evaluations if ev.raw is not None]
    raw_summary = aggregate_metrics(raw_list) if raw_list else None

    payload = {
        "summary": {
            "corrected": corr_summary,
            "raw": raw_summary,
        },
        "documents": [
            {
                "stem": ev.stem,
                "image": ev.image,
                "gt_path": str(ev.gt_path),
                "output_path": str(ev.output_path),
                "gemini_model": ev.gemini_model,
                "claude_model": ev.claude_model,
                "prompt_version": ev.prompt_version,
                "language_hint": ev.language_hint,
                "corrected": asdict(ev.corrected),
                "raw": asdict(ev.raw) if ev.raw is not None else None,
            }
            for ev in evaluations
        ],
    }
    rejstrik.atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_cost_summary(output_dir: Path, evaluated_images: set[str] | None = None) -> tuple[float | None, float | None, int]:
    """Načte celkovou a průměrnou cenu za stranu z <output_dir>/naklady.csv."""
    log_path = output_dir / "naklady.csv"
    if not log_path.is_file():
        return None, None, 0

    by_image: dict[str, list[float | None]] = {}
    with log_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            image = (row.get("soubor") or "").lstrip("'")
            if not image:
                continue
            raw_cost = (row.get("cena_usd") or "").strip()
            try:
                cost = float(raw_cost) if raw_cost != "" else None
            except ValueError:
                cost = None
            by_image.setdefault(image, []).append(cost)

    if not by_image:
        return None, None, 0

    if evaluated_images:
        selected = {img: costs for img, costs in by_image.items() if img in evaluated_images}
        if not selected:
            selected = by_image
    else:
        selected = by_image

    page_costs: list[float] = []
    for costs in selected.values():
        if costs and all(c is not None for c in costs):
            page_costs.append(sum(c for c in costs if c is not None))

    if not page_costs:
        return None, None, 0
    total = sum(page_costs)
    return total, total / len(page_costs), len(page_costs)


def evaluate_folder(
    output_dir: Path,
    gt_dir: Path,
    only_file: str = "",
) -> tuple[list[DocumentEvaluation], list[str], int, list[str]]:
    """Vyhodnotí jednu výstupní složku proti ground_truth složce."""
    gt_files, warnings = find_ground_truth_files(gt_dir, only_file)
    evaluations: list[DocumentEvaluation] = []
    missing_outputs: list[str] = []

    for stem, gt_path in gt_files.items():
        record = load_output_record(output_dir, stem)
        if record is None:
            missing_outputs.append(stem)
            continue
        gt_text = load_ground_truth_text(gt_path)
        corrected_metrics = evaluate_text(gt_text, record["corrected_transcription"])
        raw_metrics = (
            evaluate_text(gt_text, record["gemini_transcription"])
            if record["gemini_transcription"] is not None
            else None
        )
        evaluations.append(
            DocumentEvaluation(
                stem=stem,
                image=record["image"],
                gt_path=gt_path,
                output_path=record["path"],
                gemini_model=record["gemini_model"],
                claude_model=record["claude_model"],
                prompt_version=record["prompt_version"],
                language_hint=record["language_hint"],
                corrected=corrected_metrics,
                raw=raw_metrics,
            )
        )

    extra_outputs_count = 0 if only_file else _count_extra_outputs(output_dir, {ev.stem for ev in evaluations})
    return evaluations, missing_outputs, extra_outputs_count, warnings


def _parse_compare_spec(spec: str) -> tuple[str, Path]:
    if "=" in spec:
        label, path_str = spec.split("=", 1)
        path = Path(path_str)
        return (label.strip() or path.name or path_str), path
    path = Path(spec)
    return (path.name or spec), path


def compare_runs(
    run_specs: list[tuple[str, Path]],
    gt_dir: Path,
    only_file: str = "",
) -> tuple[list[dict], list[str]]:
    """Porovná více výstupních složek proti stejnému ground_truth."""
    runs: list[dict] = []
    all_warnings: list[str] = []
    seen_warnings: set[str] = set()

    for label, output_dir in run_specs:
        evaluations, missing_outputs, extra_outputs_count, warnings = evaluate_folder(output_dir, gt_dir, only_file)
        for warning in warnings:
            if warning not in seen_warnings:
                seen_warnings.add(warning)
                all_warnings.append(warning)

        corr_agg = aggregate_metrics([ev.corrected for ev in evaluations]) if evaluations else None
        raw_list = [ev.raw for ev in evaluations if ev.raw is not None]
        raw_agg = aggregate_metrics(raw_list) if raw_list else None
        total_cost, avg_cost, cost_pages = load_cost_summary(
            output_dir, {ev.image for ev in evaluations} if evaluations else None
        )
        runs.append({
            "label": label,
            "output_dir": output_dir,
            "evaluations": evaluations,
            "missing_outputs": missing_outputs,
            "extra_outputs_count": extra_outputs_count,
            "corrected": corr_agg,
            "raw": raw_agg,
            "total_cost_usd": total_cost,
            "avg_cost_usd": avg_cost,
            "cost_pages": cost_pages,
        })

    non_empty_sets = [{ev.stem for ev in run["evaluations"]} for run in runs if run["evaluations"]]
    common_stems = set.intersection(*non_empty_sets) if non_empty_sets else set()
    for run in runs:
        common_evals = [ev.corrected for ev in run["evaluations"] if ev.stem in common_stems]
        run["common_corrected"] = aggregate_metrics(common_evals) if common_evals else None
        run["common_stems"] = sorted(common_stems)
    return runs, all_warnings


def _fmt_usd(value: float | None) -> str:
    return "—" if value is None else f"{value:.4f} USD"


def format_comparison_report(runs: list[dict], warnings: list[str] | None = None) -> str:
    """Sestaví srovnávací tabulku více variant modelů (kvalita i cena za stranu)."""
    out: list[str] = []
    if warnings:
        out.extend(warnings)
        out.append("")

    header = (
        f"{'Varianta':<22} | {'Listin':>6} | {'CER':>8} | {'WER':>8} | {'Řádky':>8} | "
        f"{'CER n.':>8} | {'WER n.':>8} | {'Řádky n.':>8} | {'Δ CER':>10} | {'Cena/str.':>11}"
    )
    out.append(header)
    out.append("-" * len(header))

    valid_runs = []
    for run in runs:
        c = run["corrected"]
        r = run["raw"]
        if c is None:
            out.append(
                f"{run['label']:<22} | {0:>6} | {'—':>8} | {'—':>8} | {'—':>8} | "
                f"{'—':>8} | {'—':>8} | {'—':>8} | {'—':>10} | {_fmt_usd(run['avg_cost_usd']):>11}"
            )
            continue
        valid_runs.append(run)
        out.append(
            f"{run['label']:<22} | {c['documents']:>6} | "
            f"{_pct(c['cer']):>8} | {_pct(c['wer']):>8} | {_pct(c['line_accuracy']):>8} | "
            f"{_pct(c['norm_cer']):>8} | {_pct(c['norm_wer']):>8} | {_pct(c['norm_line_accuracy']):>8} | "
            f"{_delta_pct(c['cer'], r['cer'] if r else None):>10} | "
            f"{_fmt_usd(run['avg_cost_usd']):>11}"
        )

    missing_lines = [
        f"Chybějící výstupy – {run['label']} ({len(run['missing_outputs'])}): {', '.join(run['missing_outputs'])}"
        for run in runs
        if run.get("missing_outputs")
    ]

    out.append("")
    if missing_lines:
        out.extend(missing_lines)
        out.append("")

    if valid_runs:
        has_evals = all("evaluations" in run for run in valid_runs)
        if has_evals:
            stem_sets = [{ev.stem for ev in run["evaluations"]} for run in valid_runs]
            uniform_coverage = len({frozenset(s) for s in stem_sets}) <= 1
            common_stems = set.intersection(*stem_sets) if stem_sets else set()
        else:
            cov_keys = [
                (run["corrected"]["documents"], tuple(sorted(run.get("missing_outputs") or ())))
                for run in valid_runs
            ]
            uniform_coverage = len(set(cov_keys)) <= 1
            common_stems = set()

        if uniform_coverage:
            best_norm = min(valid_runs, key=lambda item: (item["corrected"]["norm_cer"], item["corrected"]["cer"]))
            best_dip = min(valid_runs, key=lambda item: (item["corrected"]["cer"], item["corrected"]["norm_cer"]))
            out.append(
                f"Nejnižší norm. CER: {best_norm['label']} ({_pct(best_norm['corrected']['norm_cer'])}, "
                f"cena/str. {_fmt_usd(best_norm['avg_cost_usd'])})"
            )
            if best_dip["label"] != best_norm["label"]:
                out.append(
                    f"Nejnižší diplomatické CER: {best_dip['label']} ({_pct(best_dip['corrected']['cer'])}, "
                    f"cena/str. {_fmt_usd(best_dip['avg_cost_usd'])})"
                )
        elif has_evals and common_stems:
            ranked = []
            for run in valid_runs:
                agg = run.get("common_corrected")
                if agg is None or agg.get("documents") != len(common_stems):
                    agg = aggregate_metrics([ev.corrected for ev in run["evaluations"] if ev.stem in common_stems])
                ranked.append((run, agg))
            best_norm_run, best_norm_agg = min(ranked, key=lambda pair: (pair[1]["norm_cer"], pair[1]["cer"]))
            best_dip_run, best_dip_agg = min(ranked, key=lambda pair: (pair[1]["cer"], pair[1]["norm_cer"]))
            out.append(
                f"Poznámka: Varianty mají rozdílné pokrytí – pořadí je spočítáno jen nad společnými listinami ({len(common_stems)})."
            )
            out.append(
                f"Nejnižší norm. CER (společné listiny): {best_norm_run['label']} ({_pct(best_norm_agg['norm_cer'])}, "
                f"cena/str. {_fmt_usd(best_norm_run['avg_cost_usd'])})"
            )
            if best_dip_run["label"] != best_norm_run["label"]:
                out.append(
                    f"Nejnižší diplomatické CER (společné listiny): {best_dip_run['label']} ({_pct(best_dip_agg['cer'])}, "
                    f"cena/str. {_fmt_usd(best_dip_run['avg_cost_usd'])})"
                )
        else:
            out.append("Pořadí variant nelze určit: varianty nemají společnou množinu vyhodnocených listin.")
    else:
        out.append("Žádná varianta nemá vyhodnotitelné výstupy proti zadanému ground_truth.")
    out.append("Normalizace: bez [?], malá písmena, bez interpunkce, sjednocené mezery.")
    return "\n".join(out)


COMPARE_CSV_HEADER = [
    "varianta",
    "slozka",
    "listin",
    "opr_cer",
    "opr_wer",
    "opr_radky",
    "opr_norm_cer",
    "opr_norm_wer",
    "opr_norm_radky",
    "sur_cer",
    "sur_wer",
    "delta_cer",
    "cena_celkem_usd",
    "cena_prumer_strana_usd",
]


def write_comparison_csv(path: Path, runs: list[dict]) -> None:
    """Zapíše srovnávací tabulku variant do CSV (UTF-8 s BOM pro Excel)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(COMPARE_CSV_HEADER)
    for run in runs:
        c = run["corrected"]
        r = run["raw"]
        text_cells = [
            naklady.safe_csv_cell(run["label"]),
            naklady.safe_csv_cell(str(run["output_dir"])),
        ]
        numeric_cells = [
            c["documents"] if c else 0,
            _fmt_float(c["cer"] if c else None),
            _fmt_float(c["wer"] if c else None),
            _fmt_float(c["line_accuracy"] if c else None),
            _fmt_float(c["norm_cer"] if c else None),
            _fmt_float(c["norm_wer"] if c else None),
            _fmt_float(c["norm_line_accuracy"] if c else None),
            _fmt_float(r["cer"] if r else None),
            _fmt_float(r["wer"] if r else None),
            _fmt_float(c["cer"] - r["cer"]) if (c is not None and r is not None) else "",
            _fmt_float(run["total_cost_usd"]),
            _fmt_float(run["avg_cost_usd"]),
        ]
        writer.writerow([*text_cells, *numeric_cells])
    rejstrik.atomic_write_text(path, buf.getvalue(), encoding="utf-8-sig")


def write_comparison_json(path: Path, runs: list[dict]) -> None:
    """Zapíše srovnání více variant do JSON."""
    payload = {
        "runs": [
            {
                "label": run["label"],
                "output_dir": str(run["output_dir"]),
                "documents": run["corrected"]["documents"] if run["corrected"] else 0,
                "corrected": run["corrected"],
                "raw": run["raw"],
                "total_cost_usd": run["total_cost_usd"],
                "avg_cost_usd": run["avg_cost_usd"],
                "cost_pages": run["cost_pages"],
                "missing_outputs": run["missing_outputs"],
                "extra_outputs_count": run["extra_outputs_count"],
            }
            for run in runs
        ]
    }
    rejstrik.atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Porovná přepisy z hotovo/ s referencemi v ground_truth/.")
    parser.add_argument("--vystup", type=Path, default=DEFAULT_OUTPUT_DIR,
                        help="složka s výsledky .json / .md (výchozí hotovo/)")
    parser.add_argument("--ground-truth", type=Path, default=DEFAULT_GT_DIR,
                        help="složka s ručními referenčními přepisy (výchozí ground_truth/)")
    parser.add_argument("--porovnej", nargs="+", default=None, metavar="VARIANTA",
                        help="porovná více složek najednou (cesta nebo nazev=cesta)")
    parser.add_argument("--soubor", default="", help="vyhodnotit jen jeden soubor (název nebo základ bez přípony)")
    parser.add_argument("--rozpis", choices=["opraveny", "surovy", "oba", "zadny"], default="opraveny",
                        help="který rozpis odchylek po řádcích vypsat (výchozí opraveny)")
    parser.add_argument("--bez-formatovacich", action="store_true",
                        help="skrýt řádky, které se liší jen formátováním (norm_cer == 0)")
    parser.add_argument("--max-odchylek", type=int, default=0,
                        help="max. počet zobrazených odchylek na přepis (0 = bez omezení)")
    parser.add_argument("--csv", type=Path, default=None, help="uložit tabulku metrik do CSV")
    parser.add_argument("--json", type=Path, default=None, help="uložit podrobné metriky a rozpis do JSON")
    args = parser.parse_args(argv)

    if args.max_odchylek < 0:
        print("✗ --max-odchylek nesmí být záporné.")
        return 1
    if not args.ground_truth.is_dir():
        print(f"✗ Složka referencí {args.ground_truth} neexistuje.")
        return 1
    if args.porovnej:
        run_specs = [_parse_compare_spec(spec) for spec in args.porovnej]
        for label, folder in run_specs:
            if not folder.is_dir():
                print(f"✗ Složka výstupů '{label}' ({folder}) neexistuje.")
                return 1
    elif not args.vystup.is_dir():
        print(f"✗ Složka výstupů {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1

    gt_files, _ = find_ground_truth_files(args.ground_truth, args.soubor)
    if args.soubor and not gt_files:
        print(f"✗ V {args.ground_truth} chybí referenční soubor (.txt nebo .md) pro '{args.soubor}'.")
        return 1
    if not gt_files:
        print(
            f"Ve složce {args.ground_truth} zatím nejsou žádné referenční přepisy (.txt nebo .md).\n"
            "Přidej ruční přepis pojmenovaný stejně jako fotka v inbox/ (např. IMG_1234.txt)."
        )
        return 0

    if args.porovnej:
        runs, warnings = compare_runs(run_specs, args.ground_truth, args.soubor)
        print(format_comparison_report(runs, warnings))
        if args.csv is not None:
            write_comparison_csv(args.csv, runs)
            print(f"✓ Srovnávací CSV uloženo do {args.csv}")
        if args.json is not None:
            write_comparison_json(args.json, runs)
            print(f"✓ Srovnávací JSON uložen do {args.json}")
        return 0

    evaluations, missing_outputs, extra_outputs_count, warnings = evaluate_folder(
        args.vystup, args.ground_truth, args.soubor
    )
    if args.soubor and not evaluations:
        print(f"✗ Ve složce {args.vystup} chybí výstup (.json nebo .md) pro '{args.soubor}'.")
        return 1

    report = format_report(
        evaluations=evaluations,
        missing_outputs=missing_outputs,
        extra_outputs_count=extra_outputs_count,
        warnings=warnings,
        show_diffs=args.rozpis,
        hide_formatting_only=args.bez_formatovacich,
        max_diffs=args.max_odchylek,
    )
    print(report)

    if args.csv is not None and evaluations:
        write_csv(args.csv, evaluations)
        print(f"✓ CSV uloženo do {args.csv}")
    if args.json is not None and evaluations:
        write_json(args.json, evaluations)
        print(f"✓ JSON uloženo do {args.json}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
