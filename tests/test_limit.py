"""Vyčerpaný limit Gemini (429): dávka se má zastavit s jednou srozumitelnou hláškou – bez API."""
from types import SimpleNamespace

import pytest
from google.genai import errors

import modely
from conftest import make_image
from test_offline import photo_calls, run


def test_batch_stops_at_exhausted_quota(fake_api, folders, capsys):
    inbox, output = folders
    for name in ("a_dobra.jpg", "b_limit.jpg", "c_dalsi.jpg", "d_dalsi.jpg"):
        make_image(inbox / name)
    assert run(folders) == 1
    assert photo_calls(fake_api) == ["a_dobra.jpg", "b_limit.jpg"], "po vyčerpání limitu nic dalšího nevolat"
    assert (output / "a_dobra.json").exists(), "co se stihlo, zůstane uložené"
    out = capsys.readouterr().out
    assert out.count("Vyčerpaný limit") == 1
    assert "zbývá projít 3 fotek" in out


def failing_client(code, response_json):
    def generate_content(**kwargs):
        raise errors.ClientError(code, response_json)
    return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))


def quota_json(details):
    return {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota", "details": details}}


def test_quota_message_shows_wait_time(tmp_path):
    photo = make_image(tmp_path / "listina.jpg")
    client = failing_client(429, quota_json([{"@type": "type.googleapis.com/google.rpc.Help"},
                                             {"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                              "retryDelay": "56265s"}]))
    with pytest.raises(modely.QuotaExhausted, match="za 15 h 37 min.*placenou úroveň"):
        modely.transcribe_with_gemini(client, photo, "es", "")


def test_quota_message_without_wait_time(tmp_path):
    photo = make_image(tmp_path / "listina.jpg")
    with pytest.raises(modely.QuotaExhausted, match="později"):
        modely.transcribe_with_gemini(failing_client(429, quota_json([])), photo, "es", "")


def test_quota_message_for_free_tier_zero_limit(tmp_path):
    photo = make_image(tmp_path / "listina.jpg")
    err = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                     "message": "Quota exceeded, limit: 0, model: gemini-4-carbon", "details": []}}
    with pytest.raises(modely.QuotaExhausted, match="bezplatné úrovni.*limit 0"):
        modely.transcribe_with_gemini(failing_client(429, err), photo, "es", "")


def test_other_client_errors_are_not_quota(tmp_path):
    """Jiná chyba (např. vadný požadavek) se týká jen jedné fotky – dávka pokračuje."""
    photo = make_image(tmp_path / "listina.jpg")
    with pytest.raises(errors.ClientError):
        modely.transcribe_with_gemini(failing_client(400, {"error": {"code": 400, "message": "bad"}}), photo, "es", "")
