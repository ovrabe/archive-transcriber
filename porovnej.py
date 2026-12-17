"""Spouštěč srovnávacího benchmarku kombinací modelů nad zkušební sadou listin.

Spustí zvolené varianty (např. google-usporny, hybrid-usporny, hybrid-plny) do
oddělených podsložek ve --vystup a výsledky rovnou porovná proti --ground-truth
pomocí vyhodnot.py (včetně průměrné ceny za stranu z naklady.csv).

Spuštění:
  python porovnej.py --jazyk de --inbox pokus_inbox --dry-run
  python porovnej.py --jazyk de --inbox pokus_inbox --vystup benchmark --csv srovnani.csv
"""
import argparse
from pathlib import Path
import sys

import prepis
import vyhodnot

PROJECT_DIR = Path(__file__).parent

VARIANTS: dict[str, list[str]] = {
    "google-usporny": ["--jen-gemini", "--usporny"],
    "hybrid-usporny": ["--usporny"],
    "hybrid-plny": [],
    "google-plny": ["--jen-gemini"],
    "google-usporny-prepis": ["--jen-gemini", "--usporny", "--jen-prepis"],
    "hybrid-usporny-prepis": ["--usporny", "--jen-prepis"],
    "hybrid-plny-prepis": ["--jen-prepis"],
    "google-plny-prepis": ["--jen-gemini", "--jen-prepis"],
}
DEFAULT_VARIANTS = ["google-usporny", "hybrid-usporny", "hybrid-plny"]


def _build_prepis_argv(
    variant: str,
    jazyk: str,
    kontext: str,
    soubor: str,
    inbox_dir: Path,
    variant_output_dir: Path,
    znovu: bool,
    jen_prepis: bool = False,
) -> list[str]:
    flags = list(VARIANTS[variant])
    if jen_prepis and "--jen-prepis" not in flags:
        flags.append("--jen-prepis")
    argv = [
        "--jazyk", jazyk,
        "--inbox", str(inbox_dir),
        "--vystup", str(variant_output_dir),
        *flags,
    ]
    if kontext:
        argv.extend(["--kontext", kontext])
    if soubor:
        argv.extend(["--soubor", soubor])
    if znovu:
        argv.append("--znovu")
    return argv


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Spustí vybrané kombinace modelů do oddělených složek a porovná je s ground_truth/."
    )
    parser.add_argument("--jazyk", required=True, choices=prepis.LANGUAGES,
                        help="es = španělština, de = němčina (kurent), auto = model určí jazyk sám")
    parser.add_argument("--kontext", default="", help='např. "Vídeň, 1648, císařský dekret"')
    parser.add_argument("--soubor", default="", help="zpracovat jen jeden soubor z --inbox")
    parser.add_argument("--inbox", type=Path, default=prepis.INBOX_DIR, help="složka s fotkami (výchozí inbox/)")
    parser.add_argument("--ground-truth", type=Path, default=vyhodnot.DEFAULT_GT_DIR,
                        help="složka s ručními referencemi (výchozí ground_truth/)")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "benchmark",
                        help="kořenová složka pro podsložky variant (výchozí benchmark/)")
    parser.add_argument("--varianty", nargs="+", choices=list(VARIANTS), default=DEFAULT_VARIANTS,
                        help="kombinace modelů ke spuštění (výchozí google-usporny hybrid-usporny hybrid-plny)")
    parser.add_argument("--znovu", action="store_true", help="přepsat i fotky, které už ve složce varianty výstup mají")
    parser.add_argument("--jen-prepis", action="store_true",
                        help="spustit zvolené varianty jen v režimu transliterace (bez překladu a entit)")
    parser.add_argument("--dry-run", action="store_true",
                        help="nevolat API, jen vypsat plán variant a počet připravených snímků")
    parser.add_argument("--csv", type=Path, default=None, help="uložit srovnávací tabulku do CSV")
    parser.add_argument("--json", type=Path, default=None, help="uložit srovnávací tabulku do JSON")
    args = parser.parse_args(argv)

    if not args.inbox.is_dir():
        print(f"✗ Složka s fotkami {args.inbox} neexistuje.")
        return 1
    if not args.ground_truth.is_dir():
        print(f"✗ Složka referencí {args.ground_truth} neexistuje.")
        return 1

    images = prepis.find_images(args.inbox, args.soubor)
    if not images:
        print(f"V {args.inbox.name}/ není nic ke zpracování.")
        return 0

    gt_files, _ = vyhodnot.find_ground_truth_files(args.ground_truth, args.soubor)
    matched_gt = sum(1 for img in images if img.stem in gt_files)

    if args.dry_run:
        print(f"Plán benchmarku ({len(images)} snímků v {args.inbox}, {matched_gt} má referenci v {args.ground_truth}):")
        for variant in args.varianty:
            variant_dir = args.vystup / variant
            flags = list(VARIANTS[variant])
            if args.jen_prepis and "--jen-prepis" not in flags:
                flags.append("--jen-prepis")
            flags_label = " ".join(flags) or "(výchozí hybrid: Gemini + Claude)"
            print(f"  - {variant:<22} → {variant_dir} [{flags_label}]")
        print("Režim --dry-run: žádné API nebylo voláno.")
        return 0

    run_specs: list[tuple[str, Path]] = []
    failures = 0
    for variant in args.varianty:
        variant_dir = args.vystup / variant
        print(f"\n=== Varianta: {variant} ({variant_dir}) ===")
        rc = prepis.main(
            _build_prepis_argv(
                variant=variant,
                jazyk=args.jazyk,
                kontext=args.kontext,
                soubor=args.soubor,
                inbox_dir=args.inbox,
                variant_output_dir=variant_dir,
                znovu=args.znovu,
                jen_prepis=args.jen_prepis,
            )
        )
        if rc != 0:
            failures += 1
        if variant_dir.is_dir():
            run_specs.append((variant, variant_dir))

    if not run_specs:
        print("✗ Žádná varianta nevytvořila výstupní složku.")
        return 1

    if not gt_files:
        print(
            f"\nVe složce {args.ground_truth} zatím nejsou žádné referenční přepisy – "
            "přepisy jsou uložené, srovnání proti ground_truth přeskočeno."
        )
        return 1 if failures else 0

    print("\n=== Srovnání variant proti ground_truth ===")
    runs, warnings = vyhodnot.compare_runs(run_specs, args.ground_truth, args.soubor)
    print(vyhodnot.format_comparison_report(runs, warnings))

    if args.csv is not None:
        vyhodnot.write_comparison_csv(args.csv, runs)
        print(f"✓ Srovnávací CSV uloženo do {args.csv}")
    if args.json is not None:
        vyhodnot.write_comparison_json(args.json, runs)
        print(f"✓ Srovnávací JSON uložen do {args.json}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
