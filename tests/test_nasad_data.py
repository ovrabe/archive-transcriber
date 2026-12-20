"""Offline testy pro synchronizaci dat do GCS, slučování aliasů a Docker konfiguraci."""
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

import korpus
import nasad_data
from conftest import make_image, sample_analysis, sample_entities


PROJECT_DIR = Path(__file__).parent.parent


def _write_record(output_dir: Path, image: str, person_written: str = "Jacques de Zeelandre", person_norm: str = "Zeelandre, Jacques de") -> None:
    entities = sample_entities(
        persons=[
            {
                "name_as_written": person_written,
                "name_normalized": person_norm,
                "role": "pisatel",
                "title_or_function": "",
                "quote": person_written,
                "uncertain": False,
            }
        ]
    ).model_dump()
    record = {
        "image": image,
        "processed": "2026-12-16",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "abc",
        "language_hint": "auto",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [],
        "analysis": sample_analysis().model_dump(),
        "entities": entities,
    }
    (output_dir / f"{Path(image).stem}.json").write_text(
        json.dumps(record, ensure_ascii=False), encoding="utf-8"
    )


class FakeGcsBackend:
    """Falešný GCS backend v paměti / tmp_path pro end-to-end testy bez sítě."""

    def __init__(self, remote_aliases: dict | None = None, fail_download: Exception | None = None):
        self.remote_aliases = remote_aliases
        self.fail_download = fail_download
        self.calls: list[tuple] = []

    def download_alias_file(self, base_uri: str, dest: Path) -> bool:
        self.calls.append(("download_alias", base_uri))
        if self.fail_download is not None:
            raise self.fail_download
        if self.remote_aliases is None:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(self.remote_aliases, ensure_ascii=False), encoding="utf-8")
        return True

    def rsync_dir(
        self,
        local_dir: Path,
        remote_uri: str,
        *,
        exclude_regex: str = "",
        delete_unmatched: bool = False,
    ) -> None:
        self.calls.append(("rsync", str(local_dir), remote_uri, exclude_regex, delete_unmatched))


def test_merge_aliases_disjoint_and_empty_remote():
    local = {
        "person": {"Zeelandre, Jacques": "Zeelandre, Jacques de"},
        "place": {"Vtrecq": "Utrecht"},
        "organization": {},
    }
    remote = {
        "person": {"Don Alonso": "Alonso de Mendoza"},
        "place": {},
        "organization": {"Rada": "Státní rada"},
    }
    merged, report = nasad_data.merge_aliases(local, remote)
    assert merged["person"] == {
        "Don Alonso": "Alonso de Mendoza",
        "Zeelandre, Jacques": "Zeelandre, Jacques de",
    }
    assert merged["place"] == {"Vtrecq": "Utrecht"}
    assert merged["organization"] == {"Rada": "Státní rada"}
    assert report["kept_local"] == 2
    assert report["added_from_remote"] == 2
    assert report["conflicts"] == []
    assert report["changed_local"] is True

    # Prázdný vzdálený slovník zachová lokální beze změny.
    merged_only_local, report_local = nasad_data.merge_aliases(local, {})
    assert merged_only_local["person"] == local["person"]
    assert merged_only_local["place"] == local["place"]
    assert report_local["changed_local"] is False


def test_merge_aliases_remote_wins_on_case_diacritics_conflict():
    local = {
        "person": {"Zeelandre, Jacques": "Lokální Cíl", "Stejný": "Shoda"},
        "place": {"Praha": "Praha"},  # sebereference musí být ignorována
        "organization": {},
    }
    remote = {
        "person": {"zeelandre, jacqués": "Vzdálený UI Cíl", "stejny": "shodá"},
        "place": {},
        "organization": {},
    }
    merged, report = nasad_data.merge_aliases(local, remote)
    assert merged["person"]["zeelandre, jacqués"] == "Vzdálený UI Cíl"
    assert "Zeelandre, Jacques" not in merged["person"]
    assert merged["person"]["stejny"] == "shodá"
    assert merged["place"] == {}
    assert len(report["conflicts"]) == 1
    assert report["conflicts"][0]["remote_target"] == "Vzdálený UI Cíl"
    assert report["unchanged"] == 1


def test_merge_aliases_flattens_transitive_chains_and_breaks_cycles():
    local = {
        "person": {"A": "B", "X": "Y"},
        "place": {},
        "organization": {},
    }
    remote = {
        "person": {"B": "C", "Y": "X"},
        "place": {},
        "organization": {},
    }
    merged, report = nasad_data.merge_aliases(local, remote)
    # Lokální A -> B + vzdálené B -> C se zploští na A -> C a B -> C.
    assert merged["person"]["A"] == "C"
    assert merged["person"]["B"] == "C"
    # Lokální X -> Y tvoří cyklus se vzdáleným Y -> X, proto se zahodí a zůstane jen Y -> X.
    assert merged["person"]["Y"] == "X"
    assert "X" not in merged["person"]
    assert any(c["source"] == "X" and "cyklus" in c["reason"] for c in report["conflicts"])


def test_normalize_gcs_uri_and_backend():
    assert nasad_data.normalize_gcs_uri("muj-bucket") == "gs://muj-bucket"
    assert nasad_data.normalize_gcs_uri("gs://muj-bucket/archiv/") == "gs://muj-bucket/archiv"
    with pytest.raises(ValueError):
        nasad_data.normalize_gcs_uri("   ")
    with pytest.raises(ValueError):
        nasad_data.normalize_gcs_uri("gs://")

    # Chybějící gcloud CLI -> GcsError
    backend_no_cli = nasad_data.GcloudStorageBackend(which=lambda _: None)
    with pytest.raises(nasad_data.GcsError, match="gcloud"):
        backend_no_cli.download_alias_file("gs://b", Path("/tmp/a.json"))

    # První nasazení: bucket existuje, ale aliasy.json vrací 404 / matched no objects -> False
    def runner_first_deploy(cmd, **kwargs):
        if "describe" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="b\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ERROR: The following URLs matched no objects")

    backend_first = nasad_data.GcloudStorageBackend(runner=runner_first_deploy, which=lambda _: "/usr/bin/gcloud")
    assert backend_first.download_alias_file("gs://b", Path("/tmp/x/aliasy.json")) is False

    # Chyba sítě / oprávnění při stahování musí vyhodit GcsError
    def runner_network_error(cmd, **kwargs):
        if "describe" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="b\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="PERMISSION_DENIED: Access denied")

    backend_err = nasad_data.GcloudStorageBackend(runner=runner_network_error, which=lambda _: "/usr/bin/gcloud")
    with pytest.raises(nasad_data.GcsError, match="PERMISSION_DENIED"):
        backend_err.download_alias_file("gs://b", Path("/tmp/x/aliasy.json"))


def test_deploy_data_full_flow_with_fake_gcs_and_corpus_rebuild(tmp_path):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()

    make_image(inbox / "listina1.jpg", size=(2600, 1800))
    _write_record(output, "listina1.jpg", person_written="Jacques de Zeelandre", person_norm="Zeelandre, Jacques")
    (output / "aliasy.json").write_text(
        json.dumps({"person": {"Zeelandre, Jacques": "Lokální jméno"}, "place": {"Vtrecq": "Utrecht"}}),
        encoding="utf-8",
    )

    backend = FakeGcsBackend(
        remote_aliases={
            "person": {"Zeelandre, Jacques": "Zeelandre, Jacques de (UI)"},
            "place": {},
            "organization": {},
        }
    )

    report = nasad_data.deploy_data(
        bucket="archiv-bucket",
        inbox_dir=inbox,
        previews_dir=previews,
        output_dir=output,
        backend=backend,
        embed_fn=lambda texts, task_type="RETRIEVAL_DOCUMENT": [[1.0, 0.0, 0.0] for _ in texts],
    )

    assert report["uploaded"] is True
    assert report["previews"]["created"] == 1
    assert (previews / "listina1.jpg").is_file()

    # Lokální aliasy.json musí obsahovat sjednocený výsledek s prioritou vzdáleného UI.
    saved_aliases = korpus.load_aliases(output)
    assert saved_aliases["person"] == {"Zeelandre, Jacques": "Zeelandre, Jacques de (UI)"}
    assert saved_aliases["place"] == {"Vtrecq": "Utrecht"}

    # korpus.db musí být přestavěná se sloučeným jménem a naplněnými embeddingy.
    db_path = output / korpus.DB_FILENAME
    assert db_path.is_file()
    conn = sqlite3.connect(db_path)
    try:
        names = [r[0] for r in conn.execute("SELECT normalized FROM entities WHERE entity_type='person'").fetchall()]
        assert names == ["Zeelandre, Jacques de (UI)"]
        emb_count = conn.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL AND embedding_dim = 3").fetchone()[0]
        assert emb_count > 0
    finally:
        conn.close()

    # Pořadí nahrání: stažení aliasů -> rsync web_nahledy -> rsync hotovo.
    assert [c[0] for c in backend.calls] == ["download_alias", "rsync", "rsync"]
    assert backend.calls[1][2] == "gs://archiv-bucket/web_nahledy"
    assert backend.calls[2][2] == "gs://archiv-bucket/hotovo"


def test_deploy_data_aborts_on_download_failure_without_modifying_local_files(tmp_path):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()
    _write_record(output, "listina1.jpg")
    original_aliases = '{"person": {"A": "B"}, "place": {}, "organization": {}}\n'
    (output / "aliasy.json").write_text(original_aliases, encoding="utf-8")

    backend = FakeGcsBackend(fail_download=nasad_data.GcsError("Síť nedostupná"))
    with pytest.raises(nasad_data.GcsError, match="Síť nedostupná"):
        nasad_data.deploy_data(
            bucket="gs://archiv-bucket",
            inbox_dir=inbox,
            previews_dir=previews,
            output_dir=output,
            backend=backend,
            skip_previews=True,
            skip_embeddings=True,
        )

    assert (output / "aliasy.json").read_text(encoding="utf-8") == original_aliases
    assert not (output / korpus.DB_FILENAME).exists()
    assert len(backend.calls) == 1  # žádný rsync se nespustil


def test_deploy_data_dry_run_and_skip_previews_and_cli_errors(tmp_path, monkeypatch, capsys):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()
    _write_record(output, "listina1.jpg")
    (output / "aliasy.json").write_text(
        json.dumps({"person": {"A": "B"}, "place": {}, "organization": {}}), encoding="utf-8"
    )

    backend = FakeGcsBackend(remote_aliases={"person": {"C": "D"}, "place": {}, "organization": {}})
    monkeypatch.setattr(nasad_data, "GcloudStorageBackend", lambda: backend)

    rc = nasad_data.main([
        "--bucket", "archiv-bucket",
        "--inbox", str(inbox),
        "--nahledy", str(previews),
        "--vystup", str(output),
        "--dry-run",
    ])
    assert rc == 0
    assert "DRY-RUN" in capsys.readouterr().out
    # dry-run nesmí změnit lokální aliasy.json, vytvořit korpus.db ani nahrávat.
    assert korpus.load_aliases(output)["person"] == {"A": "B"}
    assert not (output / korpus.DB_FILENAME).exists()
    assert [c[0] for c in backend.calls] == ["download_alias"]

    # První nasazení s --bez-nahledu a --bez-embeddingu
    backend2 = FakeGcsBackend(remote_aliases=None)
    monkeypatch.setattr(nasad_data, "GcloudStorageBackend", lambda: backend2)
    rc2 = nasad_data.main([
        "--bucket", "archiv-bucket",
        "--inbox", str(inbox),
        "--nahledy", str(previews),
        "--vystup", str(output),
        "--bez-nahledu",
        "--bez-embeddingu",
    ])
    assert rc2 == 0
    assert [c[0] for c in backend2.calls] == ["download_alias", "rsync"]
    assert backend2.calls[1][2] == "gs://archiv-bucket/hotovo"

    # Chybějící --bucket vrátí 1
    monkeypatch.delenv("GCS_BUCKET", raising=False)
    assert nasad_data.main(["--vystup", str(output)]) == 1


def test_docker_files_protect_private_data_and_keep_prompts():
    dockerfile = (PROJECT_DIR / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (PROJECT_DIR / ".dockerignore").read_text(encoding="utf-8")

    assert "FROM python:3.12-slim" in dockerfile
    assert "requirements.txt" in dockerfile
    assert "prohlizec.py" in dockerfile
    assert "--web" in dockerfile
    assert "--host 0.0.0.0" in dockerfile
    assert "--neotvirej" in dockerfile
    assert "PORT" in dockerfile

    lines = {line.strip() for line in dockerignore.splitlines() if line.strip() and not line.strip().startswith("#")}
    for required in ("/inbox/", "/hotovo/", "/web_nahledy/", "/ground_truth/", ".env", ".git/", ".venv/"):
        assert required in lines
    assert "*.md" not in lines, ".dockerignore nesmí vyloučit prompts/*.md"
    assert "prompts/" not in lines


def test_rsync_excludes_metadata_and_conditional_generation_protects_concurrent_web_edits(tmp_path):
    import re

    # 1) Závěrečný rsync hotovo/ v generačním režimu nesmí zahrnout aliasy.json ani svazky.json,
    #    zatímco fallback bez generačních metod je v rsyncu ponechá.
    pattern = re.compile(nasad_data.GCS_RSYNC_HOTOVO_GENERATION_EXCLUDE)
    assert pattern.search("aliasy.json")
    assert pattern.search("hotovo/aliasy.json")
    assert pattern.search("svazky.json")
    assert pattern.search("hotovo/svazky.json")
    assert not pattern.search("listina1.json")
    assert not pattern.search("korpus.db")

    fallback_pattern = re.compile(nasad_data.GCS_RSYNC_HOTOVO_EXCLUDE)
    assert not fallback_pattern.search("aliasy.json")
    assert not fallback_pattern.search("svazky.json")

    # 2) GcloudStorageBackend posílá --if-generation-match a při HTTP 412 vyhodí GcsPreconditionError.
    recorded_cmds = []

    def runner_conflict(cmd, **kwargs):
        recorded_cmds.append(cmd)
        if "buckets" in cmd and "describe" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="b\n", stderr="")
        if "objects" in cmd and "describe" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="1700000001\n", stderr="")
        if "cp" in cmd and any(arg.startswith("--if-generation-match=") for arg in cmd):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTPError 412: At least one of the pre-conditions you specified did not hold.")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    cli_backend = nasad_data.GcloudStorageBackend(runner=runner_conflict, which=lambda _: "/usr/bin/gcloud")
    tmp_dest = tmp_path / "dl_aliasy.json"
    found, gen = cli_backend.download_hotovo_json_with_generation("gs://b", "aliasy.json", tmp_dest)
    assert found is True and gen == "1700000001"
    assert any("gs://b/hotovo/aliasy.json#1700000001" in cmd for cmd in recorded_cmds)

    tmp_dest.write_text("{}", encoding="utf-8")
    with pytest.raises(nasad_data.GcsPreconditionError):
        cli_backend.upload_hotovo_if_generation_match("gs://b", "aliasy.json", tmp_dest, "1700000001")

    # 3) End-to-end simulace souběžné úpravy z webu během nasazení: úprava z webu se nesmí přepsat.
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()
    make_image(inbox / "p1.jpg")
    make_image(inbox / "p2.jpg")
    _write_record(output, "p1.jpg", person_written="Jacques de Zeelandre", person_norm="Zeelandre, Jacques")
    _write_record(output, "p2.jpg", person_written="Don Alonso", person_norm="Don Alonso")
    (output / "aliasy.json").write_text(
        json.dumps({"person": {"Zeelandre, Jacques": "Zeelandre, Jacques de"}, "place": {}, "organization": {}}),
        encoding="utf-8",
    )

    class VersionedFakeGcs:
        def __init__(self):
            self.objects: dict[str, tuple[str, dict]] = {
                "aliasy.json": ("10", {"person": {}, "place": {}, "organization": {}}),
            }
            self.web_edit_injected = False
            self.rsync_calls = []

        def download_hotovo_json_with_generation(self, base_uri: str, filename: str, dest: Path) -> tuple[bool, str]:
            if filename not in self.objects:
                return False, "0"
            gen_str, payload = self.objects[filename]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return True, gen_str

        def upload_hotovo_if_generation_match(self, base_uri: str, filename: str, local_path: Path, expected_generation: str) -> None:
            cur_gen = self.objects[filename][0] if filename in self.objects else "0"
            if cur_gen != expected_generation:
                raise nasad_data.GcsPreconditionError(f"Konflikt generace u {filename}: {cur_gen} != {expected_generation}")
            new_gen = str(int(cur_gen) + 1)
            self.objects[filename] = (new_gen, json.loads(local_path.read_text(encoding="utf-8")))

        def rsync_dir(self, local_dir: Path, remote_uri: str, *, exclude_regex: str = "", delete_unmatched: bool = False) -> None:
            self.rsync_calls.append((remote_uri, exclude_regex))
            # Během nahrávání web_nahledy uživatel na webu uloží nový alias a nový svazek!
            if remote_uri.endswith("/web_nahledy") and not self.web_edit_injected:
                self.web_edit_injected = True
                self.objects["aliasy.json"] = (
                    "11",
                    {"person": {"Don Alonso": "Alonso de Mendoza (z webu)"}, "place": {}, "organization": {}},
                )
                self.objects["svazky.json"] = (
                    "1",
                    {"version": 1, "groups": [{"id": "web-sv", "title": "Webový svazek", "pages": ["p1.jpg", "p2.jpg"], "note": ""}], "unlinked": []},
                )

    versioned_gcs = VersionedFakeGcs()
    rep = nasad_data.deploy_data(
        bucket="gs://archiv-bucket",
        inbox_dir=inbox,
        previews_dir=previews,
        output_dir=output,
        backend=versioned_gcs,
        skip_embeddings=True,
    )
    assert rep["uploaded"] is True
    # Vzdálené aliasy.json i svazky.json musí obsahovat souběžné úpravy z webu i lokální alias!
    assert versioned_gcs.objects["aliasy.json"][1]["person"] == {
        "Don Alonso": "Alonso de Mendoza (z webu)",
        "Zeelandre, Jacques": "Zeelandre, Jacques de",
    }
    assert versioned_gcs.objects["svazky.json"][1]["groups"][0]["title"] == "Webový svazek"
    # A přestavěná korpus.db musí mít jak nový alias z webu, tak nový svazek z webu.
    conn = sqlite3.connect(output / korpus.DB_FILENAME)
    try:
        persons = {r[0] for r in conn.execute("SELECT normalized FROM entities WHERE entity_type='person'").fetchall()}
        assert "Alonso de Mendoza (z webu)" in persons
        assert "Zeelandre, Jacques de" in persons
        b_titles = {r[0] for r in conn.execute("SELECT title FROM bundles").fetchall()}
        assert "Webový svazek" in b_titles
    finally:
        conn.close()
