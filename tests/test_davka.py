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


def test_odeslat_requires_jen_gemini_and_key(monkeypatch, folders, capsys):
    inbox, output = folders
    assert davka.main(["odeslat", "--jazyk", "es", "--inbox", str(inbox), "--vystup", str(output)]) == 1
    assert "--jen-gemini" in capsys.readouterr().out

    monkeypatch.setattr(davka, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert davka.main(["odeslat", "--jazyk", "es", "--jen-gemini", "--inbox", str(inbox), "--vystup", str(output)]) == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().out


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
