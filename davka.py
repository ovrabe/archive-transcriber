"""Dávkové zpracování přes Gemini Batch API a Anthropic Message Batches (−50 % ceny).

Spuštění:
  python davka.py odeslat --jazyk de [--usporny]               # Gemini přepis + Claude kontrola/entity
  python davka.py odeslat --jazyk es --jen-gemini [--usporny]  # čistě Google
  python davka.py odeslat --jazyk es --jen-claude [--znovu]     # jen Claude nad uloženým přepisem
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

import anthropic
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

TERMINAL_FAILED_STATES = {"JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"}
DONE_STATES = {"JOB_STATE_SUCCEEDED", "JOB_STATE_PARTIALLY_SUCCEEDED"}
# Anthropic Message Batches mají limit 256 MB na dávku; držíme bezpečnou rezervu.
ANTHROPIC_MAX_BATCH_BYTES = 150 * 1024 * 1024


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
    """Převede požadavek z google-genai typů na JSONL objekt pro Gemini Batch API."""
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


def _gemini_models(state: dict) -> tuple[tuple[str, str], tuple[str, str], tuple[str, str]]:
    """Vrátí (model, thinking_level) pro všechny tři fáze Gemini."""
    if state["usporny"]:
        return ("gemini-4-hydrogen", "LOW"), ("gemini-4-hydrogen", "LOW"), ("gemini-3.8-flash", "LOW")
    return (
        (modely.gemini_model(), ""),
        (modely.gemini_review_model(), ""),
        (modely.gemini_entity_model(), "LOW"),
    )


def _claude_review_model(state: dict) -> str:
    return "claude-sonnet-5-5" if state["usporny"] else modely.claude_model()


def _submit_gemini_transcribe(client, inbox_dir: Path, state: dict) -> str:
    (model, thinking), _, _ = _gemini_models(state)
    language = prepis.LANGUAGES[state["jazyk"]]
    prompt = modely.load_prompt("prepis.md", jazyk=language, kontext=state["kontext"] or "neuveden")
    config = types.GenerateContentConfig(
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
        thinking_config=modely._thinking_config(thinking),
    )
    requests = []
    for image_name in state["active_images"]:
        file_info = state["uploaded_files"].get(image_name)
        if not file_info:
            file_info = _upload_image(client, inbox_dir / image_name)
            state["uploaded_files"][image_name] = file_info
        part = types.Part.from_uri(file_uri=file_info["uri"], mime_type=file_info["mime_type"])
        requests.append((image_name, _serialize_request(client, model, [part, prompt], config)))
    job_name = _submit_jsonl_batch(client, model, requests, "archivni-prepis-1-prepis")
    state.update({"phase": "transcribe", "provider": "gemini", "phase_model": model, "job_ids": [job_name]})
    return job_name


def _submit_gemini_review(client, state: dict) -> str:
    _, (model, thinking), _ = _gemini_models(state)
    language = prepis.LANGUAGES[state["jazyk"]]
    prompt_name, schema = modely.review_spec(bool(state.get("jen_prepis")))
    config = types.GenerateContentConfig(
        system_instruction=modely.load_prompt(prompt_name),
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
        response_mime_type="application/json",
        response_schema=schema,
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
    job_name = _submit_jsonl_batch(client, model, requests, "archivni-prepis-2-kontrola")
    state.update({"phase": "review", "provider": "gemini", "phase_model": model, "job_ids": [job_name]})
    return job_name


def _submit_gemini_entities(client, state: dict) -> str:
    _, _, (model, thinking) = _gemini_models(state)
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
    job_name = _submit_jsonl_batch(client, model, requests, "archivni-prepis-3-entity")
    state.update({"phase": "entities", "provider": "gemini", "phase_model": model, "job_ids": [job_name]})
    return job_name


def _chunk_anthropic_requests(requests: list[dict], max_bytes: int = ANTHROPIC_MAX_BATCH_BYTES) -> list[list[dict]]:
    """Rozdělí požadavky do dávek pod limit velikosti Anthropic Batch API."""
    chunks, current, current_bytes = [], [], 0
    for req in requests:
        size = len(json.dumps(req, ensure_ascii=False).encode("utf-8"))
        if current and current_bytes + size > max_bytes:
            chunks.append(current)
            current, current_bytes = [], 0
        current.append(req)
        current_bytes += size
    if current:
        chunks.append(current)
    return chunks


def _submit_anthropic_chunks(
    claude_client,
    *,
    phase: str,
    model: str,
    build_request_fn,
    state: dict,
    output_dir: Path | None = None,
) -> list[str]:
    """Odešle požadavky po blocích přes Anthropic Batch API a průběžně ukládá přijatá ID do stavu."""
    resuming = (
        state.get("phase") == phase
        and state.get("provider") == "anthropic"
        and bool(state.get("pending_submission"))
    )
    if resuming:
        job_ids = list(state.get("job_ids") or [])
        custom_id_map = dict(state.get("custom_id_map") or {})
        submitted_images = set(custom_id_map.values())
    else:
        job_ids = []
        custom_id_map = {}
        submitted_images = set()

    pending_requests: list[tuple[str, str, dict]] = []
    used_cids = set(custom_id_map.keys())
    for idx, image_name in enumerate(state["active_images"]):
        if image_name in submitted_images:
            continue
        cid = f"p-{idx}"
        while cid in used_cids:
            idx += 1
            cid = f"p-{idx}"
        used_cids.add(cid)
        pending_requests.append((cid, image_name, build_request_fn(cid, image_name)))

    req_to_meta = {id(req): (cid, img) for cid, img, req in pending_requests}
    chunks = _chunk_anthropic_requests([req for _, _, req in pending_requests])

    for chunk in chunks:
        batch = claude_client.beta.messages.batches.create(requests=chunk)
        job_ids.append(batch.id)
        for req in chunk:
            cid, img = req_to_meta[id(req)]
            custom_id_map[cid] = img
        state.update({
            "phase": phase,
            "provider": "anthropic",
            "phase_model": model,
            "job_ids": list(job_ids),
            "custom_id_map": dict(custom_id_map),
            "pending_submission": True,
        })
        if output_dir is not None:
            _save_state(output_dir, state)

    state.update({
        "phase": phase,
        "provider": "anthropic",
        "phase_model": model,
        "job_ids": list(job_ids),
        "custom_id_map": dict(custom_id_map),
    })
    state.pop("pending_submission", None)
    if output_dir is not None:
        _save_state(output_dir, state)
    return job_ids


def _submit_anthropic_review(
    claude_client,
    inbox_dir: Path,
    state: dict,
    output_dir: Path | None = None,
) -> list[str]:
    model = _claude_review_model(state)
    language = prepis.LANGUAGES[state["jazyk"]]
    prompt_name, schema_cls = modely.review_spec(bool(state.get("jen_prepis")))
    system = modely.load_prompt(prompt_name)
    schema = anthropic.transform_schema(schema_cls)

    def _build_req(cid: str, image_name: str) -> dict:
        transcription = state["transcriptions"][image_name]["text"]
        return {
            "custom_id": cid,
            "params": {
                "model": model,
                "max_tokens": 16000,
                "system": system,
                "output_config": {"effort": "high", "format": {"type": "json_schema", "schema": schema}},
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": modely.image_for_claude(inbox_dir / image_name)}},
                        {"type": "text", "text": f"Jazyk a písmo: {language}\nKontext: {state['kontext'] or 'neuveden'}\n\n"
                                                 f"Strojový přepis od Gemini:\n<prepis>\n{transcription}\n</prepis>"},
                    ],
                }],
            },
        }

    return _submit_anthropic_chunks(
        claude_client,
        phase="review",
        model=model,
        build_request_fn=_build_req,
        state=state,
        output_dir=output_dir,
    )


def _submit_anthropic_entities(
    claude_client,
    state: dict,
    output_dir: Path | None = None,
) -> list[str]:
    model = modely.entity_model()
    system = modely.load_prompt("udaje.md")
    schema = anthropic.transform_schema(struktura.TextEntities)

    def _build_req(cid: str, image_name: str) -> dict:
        analysis = state["analyses"][image_name]["analysis"]
        return {
            "custom_id": cid,
            "params": {
                "model": model,
                "max_tokens": 16000,
                "system": system,
                "output_config": {"format": {"type": "json_schema", "schema": schema}},
                "messages": [{"role": "user", "content": (
                    f"<prepis>\n{analysis['corrected_transcription']}\n</prepis>\n\n"
                    f"<preklad>\n{analysis['translation_cs']}\n</preklad>"
                )}],
            },
        }

    return _submit_anthropic_chunks(
        claude_client,
        phase="entities",
        model=model,
        build_request_fn=_build_req,
        state=state,
        output_dir=output_dir,
    )


def _download_gemini_results(client, job) -> dict[str, tuple]:
    """Stáhne výsledky Gemini dávky jako {image_name: (text, usage_dict | None, error_msg | None)}."""
    dest = getattr(job, "dest", None)
    parsed = {}
    file_name = getattr(dest, "file_name", None)
    if file_name:
        raw = client.files.download(file=file_name)
        text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
        items = (json.loads(line) for line in text.splitlines() if line.strip())
    else:
        items = ({"key": str(i), "error": getattr(e, "error", None), "response": getattr(e, "response", None)}
                 for i, e in enumerate(getattr(dest, "inlined_responses", None) or []))

    for item in items:
        key = item.get("key", "")
        if item.get("error"):
            parsed[key] = ("", None, str(item["error"]))
            continue
        resp = item["response"]
        if isinstance(resp, dict):
            resp = types.GenerateContentResponse.model_validate(resp)
        meta = getattr(resp, "usage_metadata", None)
        in_tok = (getattr(meta, "prompt_token_count", 0) or 0) if meta else 0
        out_tok = ((getattr(meta, "candidates_token_count", 0) or 0)
                   + (getattr(meta, "thoughts_token_count", 0) or 0)) if meta else 0
        parsed[key] = (resp.text or "", {"input_tokens": in_tok, "output_tokens": out_tok}, None)
    return parsed


def _download_anthropic_results(claude_client, state: dict) -> dict[str, tuple]:
    """Stáhne výsledky Anthropic dávek jako {image_name: (text, usage_dict | None, error_msg | None)}."""
    id_map = state.get("custom_id_map", {})
    parsed = {}
    for job_id in state["job_ids"]:
        for entry in claude_client.beta.messages.batches.results(job_id):
            image_name = id_map.get(entry.custom_id, entry.custom_id)
            res = entry.result
            if getattr(res, "type", "") != "succeeded":
                err = getattr(res, "error", None) or getattr(res, "type", "chyba")
                parsed[image_name] = ("", None, str(err))
                continue
            msg = res.message
            if getattr(msg, "stop_reason", "") in ("refusal", "max_tokens"):
                parsed[image_name] = ("", None, f"zastaveno ({msg.stop_reason})")
                continue
            text = "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "text") == "text")
            usage = {"model": msg.model, "input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens}
            parsed[image_name] = (text, usage, None)
    return parsed


def _make_usage(model: str, raw_usage: dict) -> dict:
    actual_model = raw_usage.get("model") or model
    usage = naklady.Usage(actual_model, raw_usage["input_tokens"], raw_usage["output_tokens"], batch=True)
    return {"model": usage.model, "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "cost_usd": usage.cost_usd, "batch": True}


def _finalize_outputs(inbox_dir: Path, output_dir: Path, state: dict, entity_results: dict | None = None) -> int:
    pages = []
    failures = state.get("failures", 0)
    failed_images: list[str] = []
    translit_only = bool(state.get("jen_prepis"))
    for image_name in state["active_images"]:
        if translit_only:
            entities = struktura.empty_entities()
            e_u = None
        else:
            text, raw_usage, err = (entity_results or {}).get(image_name, ("", None, "chybí odpověď v dávce"))
            if err or not text:
                failures += 1
                failed_images.append(image_name)
                print(f"✗ {image_name} (entity): {err or 'prázdná odpověď'}")
                continue
            try:
                entities = struktura.TextEntities.model_validate_json(text)
            except Exception as exc:
                failures += 1
                failed_images.append(image_name)
                print(f"✗ {image_name} (entity): {type(exc).__name__}: {exc}")
                continue
            e_u = _make_usage(state["phase_model"], raw_usage)

        analysis = struktura.PageAnalysis.model_validate(state["analyses"][image_name]["analysis"])
        t_info = state["transcriptions"][image_name]
        r_u = state["analyses"][image_name]["usage"]
        usages = [naklady.Usage(r_u["model"], r_u["input_tokens"], r_u["output_tokens"], batch=True)]
        if e_u is not None:
            usages.append(naklady.Usage(e_u["model"], e_u["input_tokens"], e_u["output_tokens"], batch=True))
        if not state.get("jen_claude"):
            t_u = t_info["usage"]
            usages.insert(0, naklady.Usage(t_u["model"], t_u["input_tokens"], t_u["output_tokens"], batch=True))
            gemini_model = t_u["model"]
        else:
            gemini_model = t_info.get("model", "neznámý")

        image_path = inbox_dir / image_name
        record = prepis.build_record(
            image_path, state["jazyk"], state["kontext"], t_info["text"],
            analysis, entities, usages,
            gemini_model=gemini_model, review_model=r_u["model"],
            entities_model=e_u["model"] if e_u is not None else "—",
            prompt_ver=modely.prompt_version(translit_only=translit_only),
        )
        stem = image_path.stem
        rejstrik.atomic_write_text(output_dir / f"{stem}.json", json.dumps(record, ensure_ascii=False, indent=2))
        rejstrik.atomic_write_text(output_dir / f"{stem}.md", export_md.render(record))
        naklady.append_to_log(output_dir / "naklady.csv", image_name, usages)
        pages.append(usages)
        cost = naklady.page_cost(usages)
        print(f"✓ {image_name} → {output_dir.name}/{stem}.md"
              + (f" ({cost:.4f} USD, dávka)" if cost is not None else ""))

    if failed_images:
        state["active_images"] = failed_images
        state["phase"] = "entities_retry"
        state["failures"] = 0
        _save_state(output_dir, state)
        print(
            f"⚠ {len(failed_images)} stran selhalo ve fázi entit; stav uložen do {STATE_FILENAME}. "
            "Oprav příčinu a spusť `python davka.py pokracovat`."
        )
    else:
        _state_path(output_dir).unlink(missing_ok=True)
    if pages:
        rejstrik.write_index(output_dir)
        prohlizec.write_viewer(output_dir, inbox_dir)
        print("\n" + naklady.summary(pages))
    return 1 if failures else 0


def cmd_odeslat(args) -> int:
    required_keys = []
    if not args.jen_claude:
        required_keys.append("GEMINI_API_KEY")
    if not args.jen_gemini:
        required_keys.append("ANTHROPIC_API_KEY")
    missing = [k for k in required_keys if not os.environ.get(k)]
    if missing:
        print(f"Chybí klíče v .env: {', '.join(missing)}. Zkopíruj .env.example jako .env a doplň je.")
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
    gemini_client, claude_client = modely.create_clients(
        need_gemini=not args.jen_claude,
        need_claude=not args.jen_gemini,
    )
    state = {
        "jazyk": args.jazyk,
        "kontext": args.kontext,
        "jen_gemini": args.jen_gemini,
        "jen_claude": args.jen_claude,
        "usporny": args.usporny,
        "jen_prepis": args.jen_prepis,
        "active_images": [],
        "uploaded_files": {},
        "transcriptions": {},
        "analyses": {},
        "failures": 0,
    }

    if args.jen_claude:
        for path in pending:
            text, stored_model = prepis.stored_transcription(args.vystup, path.stem)
            if text is None:
                print(f"– {path.name}: nemá uložený přepis od Gemini, přeskakuji")
                continue
            state["transcriptions"][path.name] = {"text": text, "model": stored_model}
            state["active_images"].append(path.name)
        if not state["active_images"]:
            print("Žádná fotka nemá uložený přepis od Gemini.")
            return 0
        print(f"… Odesílám Claude dávku ({len(state['active_images'])} stran, "
              f"{'kontrola transliterace' if state['jen_prepis'] else 'kontrola a překlad'})")
        job_ids = _submit_anthropic_review(claude_client, args.inbox, state, args.vystup)
    else:
        state["active_images"] = [p.name for p in pending]
        total_phases = 2 if state["jen_prepis"] else 3
        print(f"… Nahrávám {len(pending)} fotek a odesílám Gemini dávku (fáze 1/{total_phases}: přepis)")
        job_ids = [_submit_gemini_transcribe(gemini_client, args.inbox, state)]

    _save_state(args.vystup, state)
    print(f"✓ Dávka odeslána: {', '.join(job_ids)}\n  Stav zjistíš přes `python davka.py stav`, po dokončení spusť `python davka.py pokracovat`.")
    return 0


def _poll_status(state: dict, gemini_client, claude_client) -> tuple[str, list]:
    if state["provider"] == "gemini":
        job = gemini_client.batches.get(name=state["job_ids"][0])
        return _state_name(job), [job]
    jobs = [claude_client.beta.messages.batches.retrieve(bid) for bid in state["job_ids"]]
    statuses = [j.processing_status for j in jobs]
    if all(s == "ended" for s in statuses):
        return "ended", jobs
    return statuses[0], jobs


def cmd_stav(args) -> int:
    state = _load_state(args.vystup)
    if not state:
        print(f"V {args.vystup.name}/ není žádná aktivní dávka.")
        return 0
    if state.get("pending_submission"):
        sent = len(state.get("custom_id_map", {}))
        print(
            f"Fáze: {state['phase']} ({state['provider']}: {state['phase_model']}) · "
            f"Odesláno stran: {sent}/{len(state['active_images'])} · Stav: neúplné odeslání (čeká na `pokracovat`)"
        )
        return 0
    if state.get("phase") == "entities_retry":
        print(
            f"Fáze: {state['phase']} ({state['provider']}: {state['phase_model']}) · "
            f"Stran k opakování: {len(state['active_images'])} · Stav: čeká na `pokracovat`"
        )
        return 0
    gemini_client, claude_client = modely.create_clients(
        need_gemini=state["provider"] == "gemini",
        need_claude=state["provider"] == "anthropic",
    )
    status_label, _ = _poll_status(state, gemini_client, claude_client)
    print(f"Fáze: {state['phase']} ({state['provider']}: {state['phase_model']}) · "
          f"Stran: {len(state['active_images'])} · Stav: {status_label}")
    return 0


def cmd_pokracovat(args) -> int:
    state = _load_state(args.vystup)
    if not state:
        print(f"V {args.vystup.name}/ není žádná aktivní dávka.")
        return 0

    provider = state["provider"]
    gemini_client, claude_client = modely.create_clients(
        need_gemini=not state.get("jen_claude"),
        need_claude=not state.get("jen_gemini"),
    )
    if state.get("pending_submission"):
        if state["phase"] == "review":
            job_ids = _submit_anthropic_review(claude_client, args.inbox, state, args.vystup)
        elif state["phase"] == "entities":
            job_ids = _submit_anthropic_entities(claude_client, state, args.vystup)
        else:
            print(f"Neznámá neúplně odeslaná fáze dávky: {state.get('phase')}")
            return 1
        print(
            f"✓ Doplněno odeslání fáze '{state['phase']}' ({len(state['active_images'])} stran): "
            f"{', '.join(job_ids)}"
        )
        return 0
    if state.get("phase") == "entities_retry":
        if state["jen_gemini"]:
            job_ids = [_submit_gemini_entities(gemini_client, state)]
        else:
            job_ids = _submit_anthropic_entities(claude_client, state, args.vystup)
        _save_state(args.vystup, state)
        print(
            f"✓ Znovu odeslána fáze 3/3 (entity) pro {len(state['active_images'])} stran: "
            f"{', '.join(job_ids)}"
        )
        return 0
    status_label, jobs = _poll_status(state, gemini_client, claude_client)
    if provider == "gemini":
        if status_label in TERMINAL_FAILED_STATES:
            print(f"✗ Dávka selhala ({status_label}): {getattr(jobs[0], 'error', '')}")
            return 1
        if status_label not in DONE_STATES:
            print(f"… Dávka fáze '{state['phase']}' ještě běží ({status_label}). Zkus to znovu za chvíli.")
            return 0
        results = _download_gemini_results(gemini_client, jobs[0])
    else:
        if status_label != "ended":
            print(f"… Dávka fáze '{state['phase']}' ještě běží ({status_label}). Zkus to znovu za chvíli.")
            return 0
        results = _download_anthropic_results(claude_client, state)

    phase = state["phase"]

    if phase == "transcribe":
        next_images = []
        for image_name in state["active_images"]:
            text, raw_usage, err = results.get(image_name, ("", None, "chybí odpověď v dávce"))
            if err or not text.strip():
                state["failures"] += 1
                print(f"✗ {image_name} (přepis): {err or 'prázdná odpověď'}")
                continue
            state["transcriptions"][image_name] = {
                "text": text.strip(),
                "usage": _make_usage(state["phase_model"], raw_usage),
            }
            next_images.append(image_name)
        state["active_images"] = next_images
        if not next_images:
            _state_path(args.vystup).unlink(missing_ok=True)
            return 1
        if state["jen_gemini"]:
            job_ids = [_submit_gemini_review(gemini_client, state)]
        else:
            job_ids = _submit_anthropic_review(claude_client, args.inbox, state, args.vystup)
        _save_state(args.vystup, state)
        total_phases = 2 if state.get("jen_prepis") else 3
        print(f"✓ Přepisy staženy ({len(next_images)} stran), odeslána fáze 2/{total_phases} (kontrola): {', '.join(job_ids)}")
        return 0

    if phase == "review":
        translit_only = bool(state.get("jen_prepis"))
        _, schema_cls = modely.review_spec(translit_only)
        next_images = []
        for image_name in state["active_images"]:
            text, raw_usage, err = results.get(image_name, ("", None, "chybí odpověď v dávce"))
            if err or not text.strip():
                state["failures"] += 1
                print(f"✗ {image_name} (kontrola): {err or 'prázdná odpověď'}")
                continue
            try:
                parsed = schema_cls.model_validate_json(text)
                analysis = parsed.to_page_analysis() if isinstance(parsed, struktura.TransliterationAnalysis) else parsed
            except Exception as exc:
                state["failures"] += 1
                print(f"✗ {image_name} (kontrola): {type(exc).__name__}: {exc}")
                continue
            state["analyses"][image_name] = {
                "analysis": analysis.model_dump(),
                "usage": _make_usage(state["phase_model"], raw_usage),
            }
            next_images.append(image_name)
        state["active_images"] = next_images
        if not next_images:
            _state_path(args.vystup).unlink(missing_ok=True)
            return 1
        if translit_only:
            return _finalize_outputs(args.inbox, args.vystup, state)
        if state["jen_gemini"]:
            job_ids = [_submit_gemini_entities(gemini_client, state)]
        else:
            job_ids = _submit_anthropic_entities(claude_client, state, args.vystup)
        _save_state(args.vystup, state)
        print(f"✓ Kontrola stažena ({len(next_images)} stran), odeslána fáze 3/3 (entity): {', '.join(job_ids)}")
        return 0

    if phase == "entities":
        return _finalize_outputs(args.inbox, args.vystup, state, results)

    print(f"Neznámá fáze dávky: {phase}")
    return 1


def main(argv: list = None) -> int:
    parser = argparse.ArgumentParser(description="Dávkové zpracování listin přes Gemini a Claude Batch API (−50 % ceny).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    send = sub.add_parser("odeslat", help="odešle 1. fázi dávky")
    send.add_argument("--jazyk", required=True, choices=prepis.LANGUAGES)
    send.add_argument("--kontext", default="")
    send.add_argument("--soubor", default="")
    send.add_argument("--znovu", action="store_true")
    mode = send.add_mutually_exclusive_group()
    mode.add_argument("--jen-gemini", action="store_true", help="celá dávka čistě přes Gemini Batch API")
    mode.add_argument("--jen-claude", action="store_true", help="Claude kontrola + entity nad uloženým přepisem")
    send.add_argument("--usporny", action="store_true", help="Hydrogen (LOW) + Sonnet (nebo čistě Google)")
    send.add_argument("--jen-prepis", action="store_true", help="jen transliterace a rozpis zkratek bez entit")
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
