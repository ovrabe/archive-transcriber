"""Inkrementální generátor webových JPEG náhledů pro Google Cloud Storage (limit 5 GB).

Originály z inbox/ zůstávají lokálně (typicky 10–20+ GB); pro webový prohlížeč stačí
zmenšené JPEGy (max 2000 px), aby celý korpus i fotky zůstaly bezpečně pod limitem Always Free.
Spuštění:  python nahledy.py [--inbox inbox] [--vystup web_nahledy]
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

import modely

PROJECT_DIR = Path(__file__).parent
DEFAULT_MAX_EDGE = modely.CLAUDE_MAX_EDGE_PX
DEFAULT_QUALITY = 85
DEFAULT_LIMIT_GB = 4.5
JPEG_SUFFIXES = {".jpg", ".jpeg"}


def preview_filename(source_name: str) -> str:
    """Vrátí cílový název náhledu v cílové složce.

    U JPEGů zachová přesný název souboru (včetně velikosti písmen pro case-sensitive Linux),
    u ostatních formátů (HEIC, PNG, WEBP) připojí příponu .jpg stejně jako prohlizec.py.
    """
    if Path(source_name).suffix.lower() in JPEG_SUFFIXES:
        return source_name
    return f"{source_name}.jpg"


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Zapíše binární data přes dočasný soubor ve stejné složce."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def dir_size_bytes(directory: Path, *, ignore_hidden: bool = False) -> int:
    """Spočítá celkovou velikost všech běžných souborů ve složce (rekurzivně)."""
    if not directory.exists():
        return 0
    total = 0
    for item in directory.rglob("*"):
        if not item.is_file():
            continue
        if ignore_hidden and any(part.startswith(".") for part in item.relative_to(directory).parts):
            continue
        total += item.stat().st_size
    return total


def build_previews(
    inbox_dir: Path,
    output_dir: Path,
    *,
    max_edge: int = DEFAULT_MAX_EDGE,
    quality: int = DEFAULT_QUALITY,
    force: bool = False,
    prune: bool = False,
    limit_gb: float = DEFAULT_LIMIT_GB,
) -> dict:
    """Inkrementálně vytvoří JPEG náhledy podporovaných obrázků z inbox_dir do output_dir."""
    if max_edge < 100:
        raise ValueError(f"Neplatná maximální hrana ({max_edge}): musí být alespoň 100 px.")
    if not 1 <= quality <= 95:
        raise ValueError(f"Neplatná JPEG kvalita ({quality}): povoleno 1–95.")
    if limit_gb <= 0:
        raise ValueError(f"Neplatný limit velikosti ({limit_gb} GB): musí být kladné číslo.")

    inbox_dir = Path(inbox_dir)
    output_dir = Path(output_dir)
    if inbox_dir.resolve() == output_dir.resolve() or (
        inbox_dir.exists() and output_dir.exists() and os.path.samefile(inbox_dir, output_dir)
    ):
        raise ValueError(
            f"Vstupní ({inbox_dir}) a výstupní ({output_dir}) složka nesmí být totožná – přepsaly by se originály."
        )
    output_dir.mkdir(parents=True, exist_ok=True)

    created = 0
    skipped = 0
    ignored = 0
    failed = 0
    removed = 0
    source_bytes = 0
    expected_names: set[str] = set()

    for src in sorted(p for p in inbox_dir.iterdir() if p.is_file() and not p.name.startswith(".")):
        if src.suffix.lower() not in modely.MIME_TYPES:
            ignored += 1
            continue

        dst = output_dir / preview_filename(src.name)
        expected_names.add(dst.name)
        src_stat = src.stat()
        source_bytes += src_stat.st_size

        if (
            not force
            and dst.is_file()
            and dst.stat().st_size > 0
            and dst.stat().st_mtime >= src_stat.st_mtime
        ):
            skipped += 1
            continue

        try:
            data = modely.resize_to_jpeg(src, max_edge=max_edge, quality=quality)
            _atomic_write_bytes(dst, data)
            created += 1
        except Exception as exc:
            failed += 1
            print(f"✗ {src.name}: {type(exc).__name__}: {exc}")

    if prune:
        for item in list(output_dir.iterdir()):
            if item.is_file() and not item.name.startswith(".") and item.name not in expected_names:
                item.unlink()
                removed += 1

    output_files = [p for p in output_dir.iterdir() if p.is_file() and not p.name.startswith(".")]
    total_files = len(output_files)
    total_bytes = sum(p.stat().st_size for p in output_files)
    limit_bytes = int(limit_gb * (1024 ** 3))
    over_limit = total_bytes > limit_bytes

    return {
        "created": created,
        "skipped": skipped,
        "ignored": ignored,
        "failed": failed,
        "removed": removed,
        "total_files": total_files,
        "total_bytes": total_bytes,
        "source_bytes": source_bytes,
        "limit_gb": limit_gb,
        "over_limit": over_limit,
    }


def _format_size(num_bytes: int) -> str:
    mb = num_bytes / (1024 ** 2)
    if mb >= 1024:
        return f"{num_bytes / (1024 ** 3):.2f} GB"
    return f"{mb:.1f} MB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inkrementálně vytvoří webové JPEG náhledy z inbox/.")
    parser.add_argument("--inbox", type=Path, default=PROJECT_DIR / "inbox", help="složka s originály (výchozí inbox/)")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "web_nahledy", help="cílová složka náhledů (výchozí web_nahledy/)")
    parser.add_argument("--max-hrana", type=int, default=DEFAULT_MAX_EDGE, help=f"max. delší hrana v px (výchozí {DEFAULT_MAX_EDGE})")
    parser.add_argument("--kvalita", type=int, default=DEFAULT_QUALITY, help=f"JPEG kvalita 1–95 (výchozí {DEFAULT_QUALITY})")
    parser.add_argument("--znovu", action="store_true", help="přegenerovat i již existující aktuální náhledy")
    parser.add_argument("--uklidit", action="store_true", help="smazat osiřelé náhledy, které už nemají originál v inbox/")
    parser.add_argument("--limit-gb", type=float, default=DEFAULT_LIMIT_GB, help=f"varovný limit v GB (výchozí {DEFAULT_LIMIT_GB})")
    args = parser.parse_args(argv)

    if not args.inbox.is_dir():
        print(f"Složka {args.inbox} neexistuje.")
        return 1

    try:
        stats = build_previews(
            args.inbox,
            args.vystup,
            max_edge=args.max_hrana,
            quality=args.kvalita,
            force=args.znovu,
            prune=args.uklidit,
            limit_gb=args.limit_gb,
        )
    except ValueError as exc:
        print(f"Chyba parametrů: {exc}")
        return 1

    parts = [
        f"{stats['created']} vytvořeno",
        f"{stats['skipped']} přeskočeno",
    ]
    if stats["ignored"]:
        parts.append(f"{stats['ignored']} nepodporováno")
    if stats["removed"]:
        parts.append(f"{stats['removed']} smazáno")
    if stats["failed"]:
        parts.append(f"{stats['failed']} chyb")

    print(
        f"✓ {args.vystup}: {', '.join(parts)} | "
        f"celkem {stats['total_files']} souborů ({_format_size(stats['total_bytes'])} "
        f"z původních {_format_size(stats['source_bytes'])})"
    )
    if stats["over_limit"]:
        print(
            f"⚠ POZOR: Velikost náhledů ({_format_size(stats['total_bytes'])}) "
            f"překročila limit {stats['limit_gb']:.2f} GB pro bezplatný GCS limit (5 GB)!"
        )
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
