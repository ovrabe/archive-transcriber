"""Testy dávkového režimu davka.py (Gemini Batch API, 50% sleva) – bez skutečných API."""
import json
from types import SimpleNamespace

import pytest

import davka
import naklady
from conftest import make_image, sample_analysis, sample_entities


class FakeBatchClient:
    """Falešný Gemini klient simulující File API a 3 po sobě jdoucí dávkové úlohy."""

    def __init__(self, responses_by_phase: dict, fail_job: bool = False):
        self.uploaded_images = []
        self.uploaded_jsonl = []
        self.created_jobs = []
        self.job_states = {}
        self.result_files = {}
        self.responses_by_phase = responses_by_phase
        self.fail_job = fail_job
        self._counter = 0

        self.files = SimpleNamespace(upload=self._upload, download=self._download)
        self.batches = SimpleNamespace(create=self._create, get=self._get)

    def _upload(self, *, file, config):
        self._counter += 1
        data = file.read()
        if config.mime_type == "application/jsonl":
            lines = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
            self.uploaded_jsonl.append(lines)
            name = f"files/jsonl-{self._counter}"
        else:
            self.uploaded_images.append((config.display_name, config.mime_type, len(data)))
            name = f"files/img-{self._counter}"
        return SimpleNamespace(name=name, uri=f"https://example.test/{name}")

    def _create(self, *, model, src, config=None):
        idx = len(self.created_jobs) + 1
        job_name = f"batches/job-{idx}"
        self.created_jobs.append((job_name, model, src))
        phase = ("transcribe", "review", "entities")[idx - 1]
        res_file = f"files/res-{idx}"
        self.result_files[res_file] = self.responses_by_phase[phase]
        self.job_states[job_name] = "JOB_STATE_FAILED" if self.fail_job else "JOB_STATE_SUCCEEDED"
        return SimpleNamespace(name=job_name, state=self.job_states[job_name])

    def _get(self, *, name):
        state = self.job_states[name]
        idx = int(name.split("-")[-1])
        res_file = f"files/res-{idx}"
        return SimpleNamespace(
            name=name,
            state=state,
            error="simulovaná chyba" if state == "JOB_STATE_FAILED" else None,
            dest=SimpleNamespace(file_name=res_file, inlined_responses=None),
        )

    def _download(self, *, file):
        lines = self.result_files[file]
        return ("\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n").encode("utf-8")


def _gemini_resp(text: str, in_tok: int = 1000, out_tok: int = 500, think_tok: int = 100):
    return {
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}],
        "usageMetadata": {
            "promptTokenCount": in_tok,
            "candidatesTokenCount": out_tok,
            "thoughtsTokenCount": think_tok,
        },
    }


def test_batch_discount_halves_cost_and_updates_summary():
    # Opus: 5000 × 4 + 3000 × 20 = 0.08 běžně → 0.04 v dávce
    u = naklady.Usage("claude-opus-5-5", 5000, 3000, batch=True)
    assert u.cost_usd == pytest.approx(0.04)
    text = naklady.summary([[u]])
    assert "dávková cena −50 %" in text


def test_odeslat_checks_required_keys_per_mode(monkeypatch, folders, capsys):
    inbox, output = folders
    monkeypatch.setattr(davka, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert davka.main(["odeslat", "--jazyk", "de", "--inbox", str(inbox), "--vystup", str(output)]) == 1
    out = capsys.readouterr().out
    assert "GEMINI_API_KEY" in out and "ANTHROPIC_API_KEY" in out

    assert davka.main(["odeslat", "--jazyk", "es", "--jen-gemini", "--inbox", str(inbox), "--vystup", str(output)]) == 1
    out = capsys.readouterr().out
    assert "GEMINI_API_KEY" in out and "ANTHROPIC_API_KEY" not in out

    assert davka.main(["odeslat", "--jazyk", "es", "--jen-claude", "--inbox", str(inbox), "--vystup", str(output)]) == 1
    out = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY" in out and "GEMINI_API_KEY" not in out


def test_full_three_phase_batch_lifecycle(monkeypatch, folders):
    inbox, output = folders
    make_image(inbox / "a.jpg")
    make_image(inbox / "b_vadna.jpg")

    fake = FakeBatchClient({
        "transcribe": [
            {"key": "a.jpg", "response": _gemini_resp("SUROVÝ PŘEPIS", 1000, 400, 100)},
            {"key": "b_vadna.jpg", "error": {"code": 500, "message": "chybka"}},
        ],
        "review": [
            {"key": "a.jpg", "response": _gemini_resp(sample_analysis().model_dump_json(), 2000, 800, 200)},
        ],
        "entities": [
            {"key": "a.jpg", "response": _gemini_resp(sample_entities().model_dump_json(), 600, 200, 100)},
        ],
    })
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(davka.modely, "create_clients", lambda **kw: (fake, None))

    # 1) Odeslat
    assert davka.main(["odeslat", "--jazyk", "es", "--jen-gemini", "--usporny",
                       "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert len(fake.uploaded_images) == 2
    assert fake.created_jobs[0][1] == "gemini-4-hydrogen"
    assert (output / "_davka.json").exists()

    # Druhé odeslání bez --znovu nesmí přepsat rozjetou dávku
    assert davka.main(["odeslat", "--jazyk", "es", "--jen-gemini",
                       "--inbox", str(inbox), "--vystup", str(output)]) == 1

    # 2) Stav (simulace běžící úlohy, pak dokončení)
    fake.job_states["batches/job-1"] = "JOB_STATE_RUNNING"
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert len(fake.created_jobs) == 1

    fake.job_states["batches/job-1"] = "JOB_STATE_SUCCEEDED"
    # Fáze 1 -> Fáze 2 (fotky se nesmí nahrávat znovu!)
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert len(fake.uploaded_images) == 2, "obrázky z Fáze 1 se musí znovu použít bez nahrávání"
    assert fake.created_jobs[1][1] == "gemini-4-hydrogen"
    review_req = fake.uploaded_jsonl[1][0]["request"]
    assert review_req["generationConfig"]["responseMimeType"] == "application/json"

    # Fáze 2 -> Fáze 3
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert fake.created_jobs[2][1] == "gemini-3.8-flash"

    # Fáze 3 -> finální výstupy (a.jpg projde, b_vadna.jpg se promítne do návratového kódu 1)
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 1
    assert not (output / "_davka.json").exists()
    assert (output / "a.json").exists()
    assert (output / "a.md").exists()
    assert (output / "index.csv").exists()
    assert (output / "prohlizec.html").exists()
    assert (output / "naklady.csv").exists()

    rec = json.loads((output / "a.json").read_text(encoding="utf-8"))
    # Hydrogen: 0.5 * (1000 * 1.50 + 500 * 7.50) / 1e6 = 0.002625
    assert rec["usage"][0]["cost_usd"] == pytest.approx(0.002625)


def test_failed_batch_returns_error(monkeypatch, folders, capsys):
    inbox, output = folders
    make_image(inbox / "a.jpg")
    fake = FakeBatchClient({"transcribe": []}, fail_job=True)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(davka.modely, "create_clients", lambda **kw: (fake, None))

    assert davka.main(["odeslat", "--jazyk", "es", "--jen-gemini", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 1
    assert "selhala" in capsys.readouterr().out


class FakeAnthropicBatchClient:
    """Falešný Anthropic klient simulující Message Batches API."""

    def __init__(self, responses_by_batch: list[list[dict]]):
        self.created_batches = []
        self.statuses = {}
        self.responses_by_batch = responses_by_batch
        self.beta = SimpleNamespace(messages=SimpleNamespace(batches=SimpleNamespace(
            create=self._create, retrieve=self._retrieve, results=self._results,
        )))

    def _create(self, *, requests):
        idx = len(self.created_batches)
        bid = f"msgbatch_{idx + 1}"
        self.created_batches.append(list(requests))
        self.statuses[bid] = "ended"
        return SimpleNamespace(id=bid, processing_status="in_progress")

    def _retrieve(self, bid):
        return SimpleNamespace(id=bid, processing_status=self.statuses[bid])

    def _results(self, bid):
        idx = int(bid.split("_")[-1]) - 1
        entries = []
        for item in self.responses_by_batch[idx]:
            msg = SimpleNamespace(
                model=item["model"],
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text=item["text"])],
                usage=SimpleNamespace(input_tokens=item["in_tok"], output_tokens=item["out_tok"]),
            )
            entries.append(SimpleNamespace(
                custom_id=item["custom_id"],
                result=SimpleNamespace(type="succeeded", message=msg),
            ))
        return entries


def test_mixed_gemini_and_anthropic_batch_with_spaces_in_filename(monkeypatch, folders):
    inbox, output = folders
    make_image(inbox / "Kopie souboru listina.jpg")

    fake_gemini = FakeBatchClient({
        "transcribe": [{"key": "Kopie souboru listina.jpg", "response": _gemini_resp("SUROVÝ Kurent", 1000, 400, 100)}],
    })
    fake_claude = FakeAnthropicBatchClient([
        [{"custom_id": "p-0", "model": "claude-opus-5-5",
          "text": sample_analysis().model_dump_json(), "in_tok": 5000, "out_tok": 3000}],
        [{"custom_id": "p-0", "model": "claude-haiku-5-5",
          "text": sample_entities().model_dump_json(), "in_tok": 1000, "out_tok": 500}],
    ])

    monkeypatch.setattr(davka, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_MODEL", raising=False)
    monkeypatch.delenv("ENTITY_MODEL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(davka.modely, "create_clients", lambda **kw: (fake_gemini, fake_claude))

    # Fáze 1: Gemini přepis
    assert davka.main(["odeslat", "--jazyk", "de", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    # Fáze 1 -> Fáze 2: Claude Opus Batch
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert fake_claude.created_batches[0][0]["custom_id"] == "p-0"
    assert fake_claude.created_batches[0][0]["params"]["model"] == "claude-opus-5-5"
    # Fáze 2 -> Fáze 3: Claude Haiku Batch
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert fake_claude.created_batches[1][0]["params"]["model"] == "claude-haiku-5-5"
    # Finalizace
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    rec = json.loads((output / "Kopie souboru listina.json").read_text(encoding="utf-8"))
    assert [u["model"] for u in rec["usage"]] == ["gemini-4-carbon", "claude-opus-5-5", "claude-haiku-5-5"]
    # Opus: 50 % z (5000×4 + 3000×20)/1e6 = 0.04
    assert rec["usage"][1]["cost_usd"] == pytest.approx(0.04)


def test_jen_claude_batch_skips_gemini(monkeypatch, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    output.mkdir()
    (output / "listina.md").write_text(
        "- **Modely:** gemini-4-hydrogen (přepis), claude-opus-5-5 (kontrola)\n\n## Surový přepis (Gemini)\n\nText\n",
        encoding="utf-8",
    )

    fake_claude = FakeAnthropicBatchClient([
        [{"custom_id": "p-0", "model": "claude-sonnet-5-5",
          "text": sample_analysis().model_dump_json(), "in_tok": 4000, "out_tok": 2000}],
        [{"custom_id": "p-0", "model": "claude-haiku-5-5",
          "text": sample_entities().model_dump_json(), "in_tok": 800, "out_tok": 300}],
    ])
    monkeypatch.setattr(davka, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(davka.modely, "create_clients", lambda **kw: (None, fake_claude))

    assert davka.main(["odeslat", "--jazyk", "de", "--jen-claude", "--usporny",
                       "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    rec = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert rec["gemini_model"] == "gemini-4-hydrogen"
    assert [u["model"] for u in rec["usage"]] == ["claude-sonnet-5-5", "claude-haiku-5-5"]


def test_chunk_anthropic_requests_splits_over_limit():
    reqs = [{"custom_id": f"p-{i}", "params": {"data": "x" * 100}} for i in range(5)]
    chunks = davka._chunk_anthropic_requests(reqs, max_bytes=300)
    assert len(chunks) >= 2
    assert sum(len(c) for c in chunks) == 5


def test_entities_failure_preserves_state_and_retries_only_failed(monkeypatch, folders, capsys):
    inbox, output = folders
    make_image(inbox / "a.jpg")
    make_image(inbox / "b.jpg")

    fake_gemini = FakeBatchClient({
        "transcribe": [
            {"key": "a.jpg", "response": _gemini_resp("PŘEPIS A", 1000, 400, 100)},
            {"key": "b.jpg", "response": _gemini_resp("PŘEPIS B", 1000, 400, 100)},
        ],
    })

    class RetryAnthropicClient(FakeAnthropicBatchClient):
        def _results(self, bid):
            idx = int(bid.split("_")[-1]) - 1
            if idx == 1:
                # 1. pokus o entity: a.jpg projde, b.jpg spadne na max_tokens
                return [
                    SimpleNamespace(
                        custom_id="p-0",
                        result=SimpleNamespace(
                            type="succeeded",
                            message=SimpleNamespace(
                                model="claude-haiku-5-5",
                                stop_reason="end_turn",
                                content=[SimpleNamespace(type="text", text=sample_entities().model_dump_json())],
                                usage=SimpleNamespace(input_tokens=800, output_tokens=300),
                            ),
                        ),
                    ),
                    SimpleNamespace(
                        custom_id="p-1",
                        result=SimpleNamespace(
                            type="succeeded",
                            message=SimpleNamespace(
                                model="claude-haiku-5-5",
                                stop_reason="max_tokens",
                                content=[],
                                usage=SimpleNamespace(input_tokens=800, output_tokens=8000),
                            ),
                        ),
                    ),
                ]
            return super()._results(bid)

    fake_claude = RetryAnthropicClient([
        [
            {"custom_id": "p-0", "model": "claude-opus-5-5",
             "text": sample_analysis().model_dump_json(), "in_tok": 4000, "out_tok": 2000},
            {"custom_id": "p-1", "model": "claude-opus-5-5",
             "text": sample_analysis().model_dump_json(), "in_tok": 4000, "out_tok": 2000},
        ],
        [],  # index 1 obslouží RetryAnthropicClient._results
        [
            {"custom_id": "p-0", "model": "claude-haiku-5-5",
             "text": sample_entities().model_dump_json(), "in_tok": 800, "out_tok": 300},
        ],
    ])

    monkeypatch.setattr(davka, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(davka.modely, "create_clients", lambda **kw: (fake_gemini, fake_claude))

    assert davka.main(["odeslat", "--jazyk", "de", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert fake_claude.created_batches[1][0]["params"]["max_tokens"] >= 16000

    # Částečné selhání ve fázi 3: a.json se zapíše, b.jpg zůstane v _davka.json k opakování
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 1
    assert (output / "a.json").exists()
    assert not (output / "b.json").exists()
    saved = json.loads((output / "_davka.json").read_text(encoding="utf-8"))
    assert saved["phase"] == "entities_retry"
    assert saved["active_images"] == ["b.jpg"]

    assert davka.main(["stav", "--vystup", str(output)]) == 0
    assert "entities_retry" in capsys.readouterr().out

    # Opakování odešle už jen b.jpg a po stažení uklidí _davka.json
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert len(fake_claude.created_batches[2]) == 1
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert (output / "b.json").exists()
    assert not (output / "_davka.json").exists()


def test_partial_anthropic_chunk_failure_saves_accepted_ids_without_resending(monkeypatch, folders, capsys):
    inbox, output = folders
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        make_image(inbox / name)
    output.mkdir()
    for name in ("a", "b", "c"):
        (output / f"{name}.md").write_text(
            "- **Modely:** gemini-4-hydrogen (přepis)\n\n## Surový přepis (Gemini)\n\nText\n",
            encoding="utf-8",
        )

    # Každý požadavek půjde do samostatného bloku (3 bloky pro review, 3 bloky pro entities).
    monkeypatch.setattr(davka, "_chunk_anthropic_requests", lambda reqs, max_bytes=0: [[r] for r in reqs])

    class FlakyChunkAnthropicClient:
        def __init__(self):
            self.created_batches = []
            self.statuses = {}
            self.fail_on_attempt = {2, 6}  # 2. volání (2. blok review) a 6. volání (2. blok entities) selžou
            self._attempts = 0
            self.beta = SimpleNamespace(messages=SimpleNamespace(batches=SimpleNamespace(
                create=self._create, retrieve=self._retrieve, results=self._results,
            )))

        def _create(self, *, requests):
            self._attempts += 1
            if self._attempts in self.fail_on_attempt:
                raise RuntimeError("dočasný výpadek při odesílání bloku")
            bid = f"msgbatch_{len(self.created_batches) + 1}"
            self.created_batches.append((bid, list(requests)))
            self.statuses[bid] = "ended"
            return SimpleNamespace(id=bid, processing_status="in_progress")

        def _retrieve(self, bid):
            return SimpleNamespace(id=bid, processing_status=self.statuses[bid])

        def _results(self, bid):
            _, reqs = next(item for item in self.created_batches if item[0] == bid)
            entries = []
            for req in reqs:
                model = req["params"]["model"]
                payload = (
                    sample_analysis().model_dump_json()
                    if "opus" in model or "sonnet" in model
                    else sample_entities().model_dump_json()
                )
                msg = SimpleNamespace(
                    model=model,
                    stop_reason="end_turn",
                    content=[SimpleNamespace(type="text", text=payload)],
                    usage=SimpleNamespace(input_tokens=1000, output_tokens=400),
                )
                entries.append(SimpleNamespace(
                    custom_id=req["custom_id"],
                    result=SimpleNamespace(type="succeeded", message=msg),
                ))
            return entries

    fake_claude = FlakyChunkAnthropicClient()
    monkeypatch.setattr(davka, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(davka.modely, "create_clients", lambda **kw: (None, fake_claude))

    # 1) Odeslání review selže na 2. bloku, ale 1. přijatý blok (msgbatch_1 pro a.jpg) je už uložen v _davka.json
    with pytest.raises(RuntimeError, match="dočasný výpadek"):
        davka.main(["odeslat", "--jazyk", "es", "--jen-claude", "--inbox", str(inbox), "--vystup", str(output)])

    saved_review = json.loads((output / "_davka.json").read_text(encoding="utf-8"))
    assert saved_review["phase"] == "review"
    assert saved_review["job_ids"] == ["msgbatch_1"]
    assert saved_review["custom_id_map"] == {"p-0": "a.jpg"}
    assert saved_review["pending_submission"] is True

    assert davka.main(["stav", "--vystup", str(output)]) == 0
    assert "neúplné odeslání" in capsys.readouterr().out

    # Pokračování odešle jen zbylé bloky (b.jpg, c.jpg) bez duplikace msgbatch_1
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert [bid for bid, _ in fake_claude.created_batches] == ["msgbatch_1", "msgbatch_2", "msgbatch_3"]
    assert [reqs[0]["custom_id"] for _, reqs in fake_claude.created_batches] == ["p-0", "p-1", "p-2"]
    saved_review_done = json.loads((output / "_davka.json").read_text(encoding="utf-8"))
    assert "pending_submission" not in saved_review_done
    assert saved_review_done["job_ids"] == ["msgbatch_1", "msgbatch_2", "msgbatch_3"]

    # 2) Přechod review -> entities selže na 2. bloku entities; 1. blok (msgbatch_4) je uložen
    with pytest.raises(RuntimeError, match="dočasný výpadek"):
        davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)])

    saved_ent = json.loads((output / "_davka.json").read_text(encoding="utf-8"))
    assert saved_ent["phase"] == "entities"
    assert saved_ent["job_ids"] == ["msgbatch_4"]
    assert saved_ent["custom_id_map"] == {"p-0": "a.jpg"}
    assert saved_ent["pending_submission"] is True

    # Pokračování odešle jen zbylé 2 bloky entit a další pokracovat dokončí všechny 3 záznamy
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert len(fake_claude.created_batches) == 6
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    for stem in ("a", "b", "c"):
        assert (output / f"{stem}.json").exists()
    assert not (output / "_davka.json").exists()
