"""Dávkové zpracování přes Gemini Batch API (zhruba poloviční cena oproti přímým voláním).

Spuštění:
  python davka.py odeslat --jazyk es --jen-gemini [--usporny]
  python davka.py stav
  python davka.py pokracovat
"""
import argparse
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv
from google.genai import _common, batches, types

import export_md
import modely
import naklady
import prepis
import prohlizec
import rejstrik
import struktura

PROJECT_DIR = Path(__file__).parent
STATE_FILENAME = "_davka.json"

TERMINAL_FAILED_STATES = {
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
}
DONE_STATES = {"JOB_STATE_SUCCEEDED", "JOB_STATE_PARTIALLY_SUCCEEDED"}


def _state_path(output_dir: Path) -> Path:
    return output_dir / STATE_FILENAME


def _load_state(output_dir: Path) -> dict | None:
    path = _state_path(output_dir)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _save_state(output_dir: Path, state: dict) -> None:
    rejstrik.atomic_write_text(_state_path(output_dir), json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _state_name(job) -> str:
    state = getattr(job, "state", "")
    return state.value if hasattr(state, "value") else str(state)


def _serialize_request(client, model: str, contents, config: types.GenerateContentConfig) -> dict:
    """Převede požadavek z google-genai typů na JSONL objekt pro Batch API."""
    api_client = getattr(client, "_api_client", SimpleNamespace(vertexai=False))
    inlined = types.InlinedRequest(model=model, contents=contents, config=config)
    raw = batches._InlinedRequest_to_mldev(api_client, inlined)
    payload = _common.encode_unserializable_types(_common.convert_to_dict(raw))
    payload["request"].pop("model", None)
    return payload["request"]


def _upload_image(client, image_path: Path) -> dict:
    """Nahraje fotku přes Gemini File API; nad limit ji nejdřív bezpečně zmenší na JPEG."""
    raw_bytes = image_path.read_bytes()
    mime_type = modely.MIME_TYPES[image_path.suffix.lower()]
    if len(raw_bytes) > modely.GEMINI_MAX_INLINE_BYTES:
        raw_bytes = modely.resize_to_jpeg(image_path, max_edge=modely.GEMINI_MAX_EDGE_PX)
        mime_type = "image/jpeg"
    uploaded = client.files.upload(
        file=io.BytesIO(raw_bytes),
        config=types.UploadFileConfig(display_name=image_path.name, mime_type=mime_type),
    )
    return {"uri": uploaded.uri, "name": uploaded.name, "mime_type": mime_type}


def _submit_jsonl_batch(client, model: str, items: list[tuple[str, dict]], display_name: str) -> str:
    """Vytvoří JSONL soubor požadavků, nahraje ho přes File API a spustí dávkovou úlohu."""
    jsonl_text = "\n".join(json.dumps({"key": key, "request": req}, ensure_ascii=False) for key, req in items) + "\n"
    batch_file = client.files.upload(
        file=io.BytesIO(jsonl_text.encode("utf-8")),
        config=types.UploadFileConfig(display_name=f"{display_name}.jsonl", mime_type="application/jsonl"),
    )
    job = client.batches.create(model=model, src=batch_file.name, config={"display_name": display_name})
    return job.name


def _phase_models(state: dict) -> tuple[tuple[str, str], tuple[str, str], tuple[str, str]]:
    """Vrátí (model, thinking_level) pro všechny tři fáze dávky."""
    if state["usporny"]:
        return ("gemini-4-hydrogen", "LOW"), ("gemini-4-hydrogen", "LOW"), ("gemini-3.8-flash", "LOW")
    return (
        (modely.gemini_model(), ""),
        (modely.gemini_review_model(), ""),
        (modely.gemini_entity_model(), "LOW"),
    )


def _submit_transcribe_phase(client, inbox_dir: Path, state: dict) -> str:
    (model, thinking), _, _ = _phase_models(state)
    language = prepis.LANGUAGES[state["jazyk"]]
    prompt = modely.load_prompt("prepis.md", jazyk=language, kontext=state["kontext"] or "neuveden")
    config = types.GenerateContentConfig(
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
        thinking_config=modely._thinking_config(thinking),
    )
    requests = []
    for image_name in state["images"]:
        file_info = state["uploaded_files"].get(image_name)
        if not file_info:
            file_info = _upload_image(client, inbox_dir / image_name)
            state["uploaded_files"][image_name] = file_info
        part = types.Part.from_uri(file_uri=file_info["uri"], mime_type=file_info["mime_type"])
        requests.append((image_name, _serialize_request(client, model, [part, prompt], config)))
    state["phase"] = "transcribe"
    state["phase_model"] = model
    state["job_name"] = _submit_jsonl_batch(client, model, requests, "archivni-prepis-1-prepis")
    return state["job_name"]


def _submit_review_phase(client, state: dict) -> str:
    _, (model, thinking), _ = _phase_models(state)
    language = prepis.LANGUAGES[state["jazyk"]]
    config = types.GenerateContentConfig(
        system_instruction=modely.load_prompt("kontrola_preklad.md"),
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
        response_mime_type="application/json",
        response_schema=struktura.PageAnalysis,
        thinking_config=modely._thinking_config(thinking),
    )
    requests = []
    for image_name in state["active_images"]:
        file_info = state["uploaded_files"][image_name]
        transcription = state["transcriptions"][image_name]["text"]
        user_text = (f"Jazyk a písmo: {language}\nKontext: {state['kontext'] or 'neuveden'}\n\n"
                     f"Strojový přepis:\n<prepis>\n{transcription}\n</prepis>")
        part = types.Part.from_uri(file_uri=file_info["uri"], mime_type=file_info["mime_type"])
        requests.append((image_name, _serialize_request(client, model, [part, user_text], config)))
    state["phase"] = "review"
    state["phase_model"] = model
    state["job_name"] = _submit_jsonl_batch(client, model, requests, "archivni-prepis-2-kontrola")
    return state["job_name"]


def _submit_entities_phase(client, state: dict) -> str:
    _, _, (model, thinking) = _phase_models(state)
    config = types.GenerateContentConfig(
        system_instruction=modely.load_prompt("udaje.md"),
        response_mime_type="application/json",
        response_schema=struktura.TextEntities,
        thinking_config=modely._thinking_config(thinking),
    )
    requests = []
    for image_name in state["active_images"]:
        analysis = state["analyses"][image_name]["analysis"]
        user_text = (f"<prepis>\n{analysis['corrected_transcription']}\n</prepis>\n\n"
                     f"<preklad>\n{analysis['translation_cs']}\n</preklad>")
        requests.append((image_name, _serialize_request(client, model, user_text, config)))
    state["phase"] = "entities"
    state["phase_model"] = model
    state["job_name"] = _submit_jsonl_batch(client, model, requests, "archivni-prepis-3-entity")
    return state["job_name"]


def _download_batch_results(client, job) -> dict[str, tuple]:
    """Stáhne výsledky dávky jako slovník {image_name: (response | None, error_msg | None)}."""
    dest = getattr(job, "dest", None)
    parsed_items = {}
    file_name = getattr(dest, "file_name", None)
    if file_name:
        raw = client.files.download(file=file_name)
        text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
        for line in text.splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            key = item.get("key", "")
            if item.get("error"):
                parsed_items[key] = (None, str(item["error"]))
            else:
                parsed_items[key] = (types.GenerateContentResponse.model_validate(item["response"]), None)
        return parsed_items

    for idx, entry in enumerate(getattr(dest, "inlined_responses", None) or []):
        key = str(idx)
        if getattr(entry, "error", None):
            parsed_items[key] = (None, str(entry.error))
        else:
            parsed_items[key] = (entry.response, None)
    return parsed_items


def _usage_from_response(response, model: str) -> dict:
    meta = getattr(response, "usage_metadata", None)
    in_tok = (getattr(meta, "prompt_token_count", 0) or 0) if meta else 0
    out_tok = ((getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)) if meta else 0
    usage = naklady.Usage(model, in_tok, out_tok, batch=True)
    return {"model": usage.model, "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "cost_usd": usage.cost_usd, "batch": True}


def _finalize_outputs(inbox_dir: Path, output_dir: Path, state: dict, entity_results: dict) -> int:
    pages = []
    failures = state.get("failures", 0)
    for image_name in state["active_images"]:
        response, err = entity_results.get(image_name, (None, "chybí odpověď v dávce"))
        if err or response is None:
            failures += 1
            print(f"✗ {image_name} (entity): {err}")
            continue
        try:
            entities = struktura.TextEntities.model_validate_json(response.text)
        except Exception as exc:
            failures += 1
            print(f"✗ {image_name} (entity): {type(exc).__name__}: {exc}")
            continue

        analysis = struktura.PageAnalysis.model_validate(state["analyses"][image_name]["analysis"])
        t_u = state["transcriptions"][image_name]["usage"]
        r_u = state["analyses"][image_name]["usage"]
        e_u = _usage_from_response(response, state["phase_model"])
        usages = [
            naklady.Usage(t_u["model"], t_u["input_tokens"], t_u["output_tokens"], batch=True),
            naklady.Usage(r_u["model"], r_u["input_tokens"], r_u["output_tokens"], batch=True),
            naklady.Usage(e_u["model"], e_u["input_tokens"], e_u["output_tokens"], batch=True),
        ]
        image_path = inbox_dir / image_name
        record = prepis.build_record(
            image_path, state["jazyk"], state["kontext"], state["transcriptions"][image_name]["text"],
            analysis, entities, usages,
            gemini_model=t_u["model"], review_model=r_u["model"], entities_model=e_u["model"],
        )
        stem = image_path.stem
        rejstrik.atomic_write_text(output_dir / f"{stem}.json", json.dumps(record, ensure_ascii=False, indent=2))
        rejstrik.atomic_write_text(output_dir / f"{stem}.md", export_md.render(record))
        naklady.append_to_log(output_dir / "naklady.csv", image_name, usages)
        pages.append(usages)
        cost = naklady.page_cost(usages)
        print(f"✓ {image_name} → {output_dir.name}/{stem}.md"
              + (f" ({cost:.4f} USD, dávka)" if cost is not None else ""))

    if pages:
        rejstrik.write_index(output_dir)
        prohlizec.write_viewer(output_dir, inbox_dir)
        print("\n" + naklady.summary(pages))
    _state_path(output_dir).unlink(missing_ok=True)
    return 1 if failures else 0


def cmd_odeslat(args) -> int:
    if not args.jen_gemini:
        print("Zatím je v dávkovém režimu podporovaný jen --jen-gemini (pro smíšený režim s Claudem použij prepis.py).")
        return 1
    if not os.environ.get("GEMINI_API_KEY"):
        print("Chybí GEMINI_API_KEY v .env. Zkopíruj .env.example jako .env a doplň ho.")
        return 1
    if not args.inbox.is_dir():
        print(f"Složka {args.inbox} neexistuje.")
        return 1
    existing = _load_state(args.vystup)
    if existing and existing.get("phase") != "done" and not args.znovu:
        print(f"V {args.vystup.name}/ už běží rozpracovaná dávka ({existing['phase']}). "
              "Spusť `davka.py pokracovat`, nebo přidej `--znovu`.")
        return 1

    images = prepis.find_images(args.inbox, args.soubor)
    pending = [p for p in images if args.znovu or not (args.vystup / f"{p.stem}.json").exists()]
    if not pending:
        print(f"V {args.inbox.name}/ není nic nového ke zpracování.")
        return 0

    args.vystup.mkdir(parents=True, exist_ok=True)
    gemini_client, _ = modely.create_clients(need_gemini=True, need_claude=False)
    state = {
        "jazyk": args.jazyk,
        "kontext": args.kontext,
        "jen_gemini": args.jen_gemini,
        "usporny": args.usporny,
        "images": [p.name for p in pending],
        "active_images": [p.name for p in pending],
        "uploaded_files": {},
        "transcriptions": {},
        "analyses": {},
        "failures": 0,
    }
    print(f"… Nahrávám {len(pending)} fotek a odesílám dávku (fáze 1/3: přepis)")
    job_name = _submit_transcribe_phase(gemini_client, args.inbox, state)
    _save_state(args.vystup, state)
    print(f"✓ Dávka odeslána: {job_name}\n  Stav zjistíš přes `python davka.py stav`, po dokončení spusť `python davka.py pokracovat`.")
    return 0


def cmd_stav(args) -> int:
    state = _load_state(args.vystup)
    if not state:
        print(f"V {args.vystup.name}/ není žádná aktivní dávka.")
        return 0
    if not os.environ.get("GEMINI_API_KEY"):
        print("Chybí GEMINI_API_KEY v .env.")
        return 1
    gemini_client, _ = modely.create_clients(need_gemini=True, need_claude=False)
    job = gemini_client.batches.get(name=state["job_name"])
    print(f"Fáze: {state['phase']} ({state['phase_model']}) · Stran: {len(state['active_images'])} · Stav: {_state_name(job)}")
    return 0


def cmd_pokracovat(args) -> int:
    state = _load_state(args.vystup)
    if not state:
        print(f"V {args.vystup.name}/ není žádná aktivní dávka.")
        return 0
    if not os.environ.get("GEMINI_API_KEY"):
        print("Chybí GEMINI_API_KEY v .env.")
        return 1

    gemini_client, _ = modely.create_clients(need_gemini=True, need_claude=False)
    job = gemini_client.batches.get(name=state["job_name"])
    job_state = _state_name(job)
    if job_state in TERMINAL_FAILED_STATES:
        print(f"✗ Dávka selhala ({job_state}): {getattr(job, 'error', '')}")
        return 1
    if job_state not in DONE_STATES:
        print(f"… Dávka fáze '{state['phase']}' ještě běží ({job_state}). Zkus to znovu za chvíli.")
        return 0

    results = _download_batch_results(gemini_client, job)
    phase = state["phase"]

    if phase == "transcribe":
        next_images = []
        for image_name in state["active_images"]:
            resp, err = results.get(image_name, (None, "chybí odpověď v dávce"))
            if err or resp is None or not getattr(resp, "text", ""):
                state["failures"] += 1
                print(f"✗ {image_name} (přepis): {err or 'prázdná odpověď'}")
                continue
            state["transcriptions"][image_name] = {
                "text": resp.text.strip(),
                "usage": _usage_from_response(resp, state["phase_model"]),
            }
            next_images.append(image_name)
        state["active_images"] = next_images
        if not next_images:
            _state_path(args.vystup).unlink(missing_ok=True)
            return 1
        job_name = _submit_review_phase(gemini_client, state)
        _save_state(args.vystup, state)
        print(f"✓ Přepisy staženy ({len(next_images)} stran), odeslána fáze 2/3 (kontrola): {job_name}")
        return 0

    if phase == "review":
        next_images = []
        for image_name in state["active_images"]:
            resp, err = results.get(image_name, (None, "chybí odpověď v dávce"))
            if err or resp is None or not getattr(resp, "text", ""):
                state["failures"] += 1
                print(f"✗ {image_name} (kontrola): {err or 'prázdná odpověď'}")
                continue
            try:
                analysis = struktura.PageAnalysis.model_validate_json(resp.text)
            except Exception as exc:
                state["failures"] += 1
                print(f"✗ {image_name} (kontrola): {type(exc).__name__}: {exc}")
                continue
            state["analyses"][image_name] = {
                "analysis": analysis.model_dump(),
                "usage": _usage_from_response(resp, state["phase_model"]),
            }
            next_images.append(image_name)
        state["active_images"] = next_images
        if not next_images:
            _state_path(args.vystup).unlink(missing_ok=True)
            return 1
        job_name = _submit_entities_phase(gemini_client, state)
        _save_state(args.vystup, state)
        print(f"✓ Kontrola stažena ({len(next_images)} stran), odeslána fáze 3/3 (entity): {job_name}")
        return 0

    if phase == "entities":
        return _finalize_outputs(args.inbox, args.vystup, state, results)

    print(f"Neznámá fáze dávky: {phase}")
    return 1


def main(argv: list = None) -> int:
    parser = argparse.ArgumentParser(description="Dávkové zpracování listin přes Gemini Batch API (−50 % ceny).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    send = sub.add_parser("odeslat", help="nahraje fotky a odešle 1. fázi dávky")
    send.add_argument("--jazyk", required=True, choices=prepis.LANGUAGES)
    send.add_argument("--kontext", default="")
    send.add_argument("--soubor", default="")
    send.add_argument("--znovu", action="store_true")
    send.add_argument("--jen-gemini", action="store_true", help="čistě Google dávka (zatím povinné)")
    send.add_argument("--usporny", action="store_true", help="použít gemini-4-hydrogen (LOW)")
    send.add_argument("--inbox", type=Path, default=prepis.INBOX_DIR)
    send.add_argument("--vystup", type=Path, default=prepis.OUTPUT_DIR)

    status = sub.add_parser("stav", help="zjistí stav aktuální dávky")
    status.add_argument("--vystup", type=Path, default=prepis.OUTPUT_DIR)

    cont = sub.add_parser("pokracovat", help="stáhne hotovou fázi a odešle další nebo zapíše výsledky")
    cont.add_argument("--inbox", type=Path, default=prepis.INBOX_DIR)
    cont.add_argument("--vystup", type=Path, default=prepis.OUTPUT_DIR)

    args = parser.parse_args(argv)
    load_dotenv(PROJECT_DIR / ".env")
    if args.cmd == "odeslat":
        return cmd_odeslat(args)
    if args.cmd == "stav":
        return cmd_stav(args)
    return cmd_pokracovat(args)


if __name__ == "__main__":
    sys.exit(main())
