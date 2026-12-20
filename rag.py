"""Vektorový a grafový RAG nad korpusovou databází hotovo/korpus.db.

Obsahuje:
- inkrementální výpočet embeddingů přes Gemini Embedding API (cache podle content_hash v tabulce chunks),
- hybridní vyhledávání (FTS5 + kosinová podobnost přes numpy + související uzly z grafu v korpus.db),
- generování ověřitelných odpovědí s citacemi na konkrétní listiny a řádky (ask_archive).

Spuštění z příkazové řádky:
  python rag.py [--vystup hotovo] [--jen-index] [--dotaz "Kdo psal z Vídně?"]
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from google.genai import errors, types

import korpus
import modely

PROJECT_DIR = Path(__file__).parent
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
DEFAULT_EMBED_BATCH_SIZE = 32


def embedding_model() -> str:
    """Název modelu pro Gemini Embedding API."""
    return os.environ.get("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)


def rag_model() -> str:
    """Název LLM modelu pro odpovědi v záložce Zeptej se archivu."""
    return os.environ.get("RAG_MODEL") or modely.gemini_entity_model()


def _has_gemini_key() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))


def _get_gemini_client(client=None):
    if client is not None:
        return client
    gemini_client, _ = modely.create_clients(need_gemini=True, need_claude=False)
    return gemini_client


def embed_texts(
    texts: list[str],
    *,
    model: str | None = None,
    task_type: str = "RETRIEVAL_DOCUMENT",
    client=None,
    batch_size: int = DEFAULT_EMBED_BATCH_SIZE,
) -> list[list[float]]:
    """Spočítá embeddingy pro seznam textů přes Gemini Embedding API."""
    if not texts:
        return []
    model_name = model or embedding_model()
    gemini_client = _get_gemini_client(client)
    vectors: list[list[float]] = []

    for start in range(0, len(texts), max(1, batch_size)):
        batch = texts[start:start + max(1, batch_size)]
        try:
            response = gemini_client.models.embed_content(
                model=model_name,
                contents=batch,
                config=types.EmbedContentConfig(task_type=task_type),
            )
        except errors.ClientError as err:
            if err.code == 429:
                raise modely.QuotaExhausted(modely._quota_message(err)) from err
            raise
        embeddings = getattr(response, "embeddings", None) or []
        if len(embeddings) != len(batch):
            raise RuntimeError(
                f"Gemini Embedding API vrátilo {len(embeddings)} vektorů místo očekávaných {len(batch)}."
            )
        for item in embeddings:
            values = list(getattr(item, "values", None) or [])
            if not values:
                raise RuntimeError("Gemini Embedding API vrátilo prázdný vektor.")
            vectors.append([float(v) for v in values])
    return vectors


def _vector_to_blob(vec: list[float] | np.ndarray) -> tuple[bytes, int]:
    arr = np.asarray(vec, dtype=np.float32).ravel()
    return arr.tobytes(), int(arr.shape[0])


def _blob_to_vector(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


def sync_embeddings(
    db_path: Path,
    *,
    model: str | None = None,
    client=None,
    embed_fn=None,
    batch_size: int = DEFAULT_EMBED_BATCH_SIZE,
) -> dict:
    """Inkrementálně dopočítá embeddingy jen pro nové nebo změněné bloky v korpus.db."""
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Databáze {db_path} neexistuje – nejdřív spusťte korpus.py.")
    model_name = model or embedding_model()

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        missing_rows = conn.execute(
            """
            SELECT id, text, content_hash
            FROM chunks
            WHERE embedding IS NULL OR embedding_dim <= 0 OR embedding_model != ?
            ORDER BY id ASC
            """,
            (model_name,),
        ).fetchall()

        if not missing_rows:
            return {"total": total, "computed": 0, "cached": total, "model": model_name}

        # Seskupení podle content_hash, aby se totožné bloky nepočítaly víckrát.
        by_hash: dict[str, list[int]] = defaultdict(list)
        text_by_hash: dict[str, str] = {}
        for row in missing_rows:
            chash = str(row["content_hash"])
            by_hash[chash].append(int(row["id"]))
            if chash not in text_by_hash:
                text_by_hash[chash] = str(row["text"])

        unique_hashes = list(by_hash.keys())
        unique_texts = [text_by_hash[h] for h in unique_hashes]

        if embed_fn is not None:
            vectors = embed_fn(unique_texts, task_type="RETRIEVAL_DOCUMENT")
        else:
            vectors = embed_texts(
                unique_texts,
                model=model_name,
                task_type="RETRIEVAL_DOCUMENT",
                client=client,
                batch_size=batch_size,
            )

        if len(vectors) != len(unique_hashes):
            raise RuntimeError(
                f"Počet spočítaných embeddingů ({len(vectors)}) neodpovídá počtu bloků ({len(unique_hashes)})."
            )

        updates = []
        for chash, vec in zip(unique_hashes, vectors):
            blob, dim = _vector_to_blob(vec)
            for row_id in by_hash[chash]:
                updates.append((blob, model_name, dim, row_id))

        conn.executemany(
            "UPDATE chunks SET embedding = ?, embedding_model = ?, embedding_dim = ? WHERE id = ?",
            updates,
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "total": total,
        "computed": len(missing_rows),
        "cached": total - len(missing_rows),
        "model": model_name,
    }


def _cosine_similarities(matrix: np.ndarray, query_vec: np.ndarray) -> np.ndarray:
    """Kosinová podobnost mezi maticí (N, D) a vektorem (D,) přes numpy."""
    if matrix.size == 0 or query_vec.size == 0:
        return np.zeros((matrix.shape[0],), dtype=np.float32)
    q_norm = float(np.linalg.norm(query_vec))
    if q_norm <= 1e-12:
        return np.zeros((matrix.shape[0],), dtype=np.float32)
    m_norms = np.linalg.norm(matrix, axis=1)
    safe_norms = np.where(m_norms > 1e-12, m_norms, 1.0)
    dots = matrix @ query_vec
    sims = dots / (safe_norms * q_norm)
    return np.where(m_norms > 1e-12, sims, 0.0)


def _graph_expansion(
    conn: sqlite3.Connection,
    query: str,
    seed_doc_ids: set[int],
    allowed_doc_ids: set[int],
) -> tuple[dict[int, float], dict[int, list[str]]]:
    """Najde související listiny přes sousední uzly v grafu (entities + edges)."""
    if not allowed_doc_ids:
        return {}, {}

    tokens = [t for t in re.findall(r"[0-9a-z]+", korpus.fold_text(query)) if len(t) >= 3]
    seed_nodes: set[tuple[str, str]] = set()

    if seed_doc_ids:
        placeholders = ",".join("?" for _ in seed_doc_ids)
        for row in conn.execute(
            f"SELECT entity_type, normalized_folded FROM entities WHERE document_id IN ({placeholders})",
            list(seed_doc_ids),
        ):
            seed_nodes.add((row["entity_type"], row["normalized_folded"]))

    if tokens:
        doc_placeholders = ",".join("?" for _ in allowed_doc_ids)
        for row in conn.execute(
            f"SELECT entity_type, normalized_folded, as_written FROM entities WHERE document_id IN ({doc_placeholders})",
            list(allowed_doc_ids),
        ):
            norm_f = row["normalized_folded"]
            raw_f = korpus.fold_text(row["as_written"])
            if any(tok in norm_f or tok in raw_f for tok in tokens):
                seed_nodes.add((row["entity_type"], norm_f))

    if not seed_nodes:
        return {}, {}

    neighbor_nodes: dict[tuple[str, str], tuple[float, str]] = {}
    edge_rows = conn.execute(
        "SELECT source_type, source_folded, source_name, target_type, target_folded, target_name, relation FROM edges"
    ).fetchall()
    for er in edge_rows:
        src = (er["source_type"], er["source_folded"])
        dst = (er["target_type"], er["target_folded"])
        weight = 1.0 if er["relation"] != "ko_vyskyt" else 0.5
        if src in seed_nodes and dst[0] in korpus.ENTITY_TYPES:
            prev = neighbor_nodes.get(dst)
            if prev is None or weight > prev[0]:
                neighbor_nodes[dst] = (weight, er["target_name"])
        if dst in seed_nodes and src[0] in korpus.ENTITY_TYPES:
            prev = neighbor_nodes.get(src)
            if prev is None or weight > prev[0]:
                neighbor_nodes[src] = (weight, er["source_name"])

    if not neighbor_nodes:
        return {}, {}

    raw_scores: dict[int, float] = defaultdict(float)
    reasons: dict[int, list[str]] = defaultdict(list)
    seen_reason: set[tuple[int, str]] = set()

    doc_placeholders = ",".join("?" for _ in allowed_doc_ids)
    for row in conn.execute(
        f"SELECT document_id, entity_type, normalized_folded, normalized FROM entities WHERE document_id IN ({doc_placeholders})",
        list(allowed_doc_ids),
    ):
        key = (row["entity_type"], row["normalized_folded"])
        if key not in neighbor_nodes:
            continue
        doc_id = int(row["document_id"])
        w, label = neighbor_nodes[key]
        raw_scores[doc_id] += w
        if (doc_id, label) not in seen_reason:
            seen_reason.add((doc_id, label))
            reasons[doc_id].append(label)

    if not raw_scores:
        return {}, {}
    max_score = max(raw_scores.values()) or 1.0
    norm_scores = {doc_id: min(1.0, val / max_score) for doc_id, val in raw_scores.items()}
    return norm_scores, {doc_id: vals[:4] for doc_id, vals in reasons.items()}


def _chunk_token_overlap(text_folded: str, tokens: list[str]) -> float:
    if not tokens or not text_folded:
        return 0.0
    hits = sum(1 for tok in tokens if tok in text_folded)
    return hits / len(tokens)


def hybrid_search(
    db_path: Path,
    query: str,
    *,
    lang: str = "",
    doc_type: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    top_k: int = 8,
    embed_fn=None,
    client=None,
    model: str | None = None,
) -> dict:
    """Hybridní vyhledávání: FTS5 + kosinová podobnost (numpy) + sousední uzly v grafu."""
    db_path = Path(db_path)
    clean_q = korpus.clean_text(query)
    if not clean_q:
        raise ValueError("Dotaz nesmí být prázdný.")
    top_k = max(1, min(int(top_k), 30))

    where_sql, params = korpus._doc_filter_sql(
        lang=lang, doc_type=doc_type, year_from=year_from, year_to=year_to, use_bundle_year=True
    )
    conn = korpus._connect_readonly(db_path)
    try:
        doc_rows = conn.execute(
            f"SELECT d.*, b.title AS bundle_title, b.source AS bundle_source, b.page_count AS page_count "
            f"FROM documents d JOIN bundles b ON b.id = d.bundle_id WHERE {where_sql}",
            params,
        ).fetchall()
        doc_by_id = {int(d["id"]): d for d in doc_rows}
        doc_by_image = {str(d["image"]): d for d in doc_rows}
        if not doc_by_id:
            return {"query": clean_q, "used_embeddings": False, "results": []}

        placeholders = ",".join("?" for _ in doc_by_id)
        chunk_rows = conn.execute(
            f"SELECT * FROM chunks WHERE document_id IN ({placeholders}) ORDER BY document_id ASC, chunk_index ASC",
            list(doc_by_id.keys()),
        ).fetchall()
        if not chunk_rows:
            return {"query": clean_q, "used_embeddings": False, "results": []}

        # 1. FTS5 skóre na úrovni listin
        fts_res = korpus.search_corpus(
            db_path,
            query=clean_q,
            lang=lang,
            doc_type=doc_type,
            year_from=year_from,
            year_to=year_to,
            limit=100,
        )
        fts_doc_scores: dict[int, float] = {}
        for idx, item in enumerate(fts_res.get("results") or []):
            d_row = doc_by_image.get(item["image"])
            if d_row is not None:
                fts_doc_scores[int(d_row["id"])] = 1.0 / (1.0 + 0.25 * idx)

        # 2. Vektorová podobnost přes numpy (pokud jsou v DB embeddingy a je čím embedovat dotaz)
        vec_scores: dict[int, float] = {}
        used_embeddings = False
        query_model = model or embedding_model()
        embedded_rows = [
            r for r in chunk_rows
            if r["embedding"] is not None
            and int(r["embedding_dim"] or 0) > 0
            and str(r["embedding_model"] or "") == query_model
        ]
        if embedded_rows and (embed_fn is not None or client is not None or _has_gemini_key()):
            try:
                if embed_fn is not None:
                    q_vecs = embed_fn([clean_q], task_type="RETRIEVAL_QUERY")
                else:
                    q_vecs = embed_texts(
                        [clean_q],
                        model=query_model,
                        task_type="RETRIEVAL_QUERY",
                        client=client,
                    )
                if q_vecs:
                    q_arr = np.asarray(q_vecs[0], dtype=np.float32).ravel()
                    q_dim = int(q_arr.shape[0])
                    matching_rows = [
                        r for r in embedded_rows
                        if int(r["embedding_dim"]) == q_dim
                        and str(r["embedding_model"] or "") == query_model
                    ]
                    if matching_rows:
                        matrix = np.vstack([_blob_to_vector(bytes(r["embedding"])) for r in matching_rows])
                        sims = _cosine_similarities(matrix, q_arr)
                        for r, sim in zip(matching_rows, sims):
                            vec_scores[int(r["id"])] = max(0.0, float(sim))
                        used_embeddings = True
            except Exception:
                # Pokud embedding dotazu selže (např. bez sítě), plynule pokračujeme s FTS5 + grafem.
                if embed_fn is not None:
                    raise

        # 3. Rozšíření přes související uzly v grafu
        seed_doc_ids = set(list(fts_doc_scores.keys())[:5])
        if vec_scores:
            top_vec_chunks = sorted(vec_scores.items(), key=lambda kv: -kv[1])[:5]
            chunk_doc_map = {int(r["id"]): int(r["document_id"]) for r in chunk_rows}
            for cid, _ in top_vec_chunks:
                if cid in chunk_doc_map:
                    seed_doc_ids.add(chunk_doc_map[cid])

        graph_doc_scores, graph_reasons = _graph_expansion(
            conn, clean_q, seed_doc_ids, set(doc_by_id.keys())
        )
        # Jemné posílení sourozeneckých stran ze stejného vícestránkového svazku
        bundle_docs: dict[str, list[int]] = defaultdict(list)
        for did, drow in doc_by_id.items():
            if int(drow["page_count"] or 1) > 1:
                bundle_docs[str(drow["bundle_id"])].append(did)
        for seed_id in seed_doc_ids:
            seed_doc = doc_by_id.get(seed_id)
            if seed_doc is None or int(seed_doc["page_count"] or 1) <= 1:
                continue
            for sib_id in bundle_docs.get(str(seed_doc["bundle_id"]), ()):
                if sib_id == seed_id:
                    continue
                if graph_doc_scores.get(sib_id, 0.0) < 0.35:
                    graph_doc_scores[sib_id] = 0.35
                reasons = graph_reasons.setdefault(sib_id, [])
                if "stejný svazek" not in reasons:
                    reasons.append("stejný svazek")
    finally:
        conn.close()

    tokens = [t for t in re.findall(r"[0-9a-z]+", korpus.fold_text(clean_q)) if len(t) >= 2]
    scored_items = []
    for r in chunk_rows:
        cid = int(r["id"])
        doc_id = int(r["document_id"])
        doc = doc_by_id[doc_id]

        doc_fts = fts_doc_scores.get(doc_id, 0.0)
        tok_overlap = _chunk_token_overlap(str(r["text_folded"] or ""), tokens)
        fts_score = 0.65 * doc_fts + 0.35 * tok_overlap if (doc_fts > 0 or tok_overlap > 0) else 0.0
        vec_score = vec_scores.get(cid, 0.0)
        graph_score = graph_doc_scores.get(doc_id, 0.0)

        if used_embeddings:
            hybrid = 0.50 * vec_score + 0.35 * fts_score + 0.15 * graph_score
        else:
            hybrid = 0.75 * fts_score + 0.25 * graph_score

        if hybrid <= 0.0 and not tokens:
            continue

        scored_items.append(
            {
                "chunk_id": cid,
                "document_id": doc_id,
                "image": str(r["image"]),
                "chunk_index": int(r["chunk_index"]),
                "chunk_kind": str(r["chunk_kind"]),
                "text": str(r["text"]),
                "line_start": r["line_start"],
                "line_end": r["line_end"],
                "doc_date_raw": str(doc["doc_date_raw"]),
                "doc_date_iso": str(doc["doc_date_iso"]),
                "document_type": str(doc["document_type"]),
                "language": str(doc["language"]),
                "place_of_issue": str(doc["place_of_issue_canonical"]),
                "summary_cs": str(doc["summary_cs"]),
                "score": round(float(hybrid), 4),
                "vector_score": round(float(vec_score), 4),
                "fts_score": round(float(fts_score), 4),
                "graph_score": round(float(graph_score), 4),
                "graph_links": graph_reasons.get(doc_id, []),
                "bundle_id": str(doc["bundle_id"]),
                "bundle_title": str(doc["bundle_title"]),
                "page_order": int(doc["page_order"]),
                "page_count": int(doc["page_count"]),
            }
        )

    scored_items.sort(key=lambda x: (-x["score"], -x["vector_score"], -x["fts_score"], x["image"], x["chunk_index"]))

    # Diverzifikace: max 3 pasáže ze stejné listiny, pokud máme dost jiných kandidátů.
    selected = []
    deferred = []
    per_doc_count: dict[str, int] = defaultdict(int)
    for item in scored_items:
        if item["score"] <= 0.0:
            continue
        if per_doc_count[item["image"]] < 3:
            per_doc_count[item["image"]] += 1
            selected.append(item)
            if len(selected) >= top_k:
                break
        else:
            deferred.append(item)

    if len(selected) < top_k:
        for item in deferred:
            selected.append(item)
            if len(selected) >= top_k:
                break

    return {
        "query": clean_q,
        "used_embeddings": used_embeddings,
        "results": selected,
    }


def _format_passages_for_prompt(passages: list[dict]) -> str:
    blocks = []
    for idx, p in enumerate(passages, start=1):
        l_start = p.get("line_start") or 1
        l_end = p.get("line_end") or l_start
        line_str = f"ř.{l_start}" if l_start == l_end else f"ř.{l_start}-{l_end}"
        kind_cz = {"summary": "regest", "translation": "překlad", "transcription": "přepis"}.get(
            p.get("chunk_kind", ""), p.get("chunk_kind", "")
        )
        bundle_note = ""
        if int(p.get("page_count") or 1) > 1:
            bundle_note = f", strana {p.get('page_order', 1)}/{p['page_count']} svazku \"{p.get('bundle_title', '')}\""
        blocks.append(
            f"[P{idx}] (listina: {p['image']}{bundle_note}, {line_str}, část: {kind_cz}, "
            f"datum: {p.get('doc_date_iso') or p.get('doc_date_raw') or 'bez data'}, "
            f"místo: {p.get('place_of_issue') or 'neuvedeno'})\n{p['text']}"
        )
    return "\n\n---\n\n".join(blocks)


def _extract_citations(answer: str, passages: list[dict]) -> list[dict]:
    """Vytáhne unikátní citace zmíněné v odpovědi (nebo z použitých pasáží)."""
    passage_by_image: dict[str, list[dict]] = defaultdict(list)
    for p in passages:
        passage_by_image[p["image"]].append(p)

    found: list[dict] = []
    seen: set[tuple[str, int, int]] = set()
    pattern = re.compile(r"\[([^\[\]:\n]+?):ř\.(\d+)(?:-(\d+))?\]")
    for m in pattern.finditer(answer or ""):
        image = m.group(1).strip()
        l_start = int(m.group(2))
        l_end = int(m.group(3)) if m.group(3) else l_start
        if image not in passage_by_image:
            continue
        key = (image, l_start, l_end)
        if key in seen:
            continue
        seen.add(key)
        ref_p = passage_by_image[image][0]
        found.append(
            {
                "image": image,
                "line_start": l_start,
                "line_end": l_end,
                "chunk_kind": ref_p["chunk_kind"],
                "doc_date_iso": ref_p["doc_date_iso"],
                "document_type": ref_p["document_type"],
                "score": ref_p["score"],
            }
        )
    return found


def ask_archive(
    db_path: Path,
    question: str,
    *,
    lang: str = "",
    doc_type: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    top_k: int = 8,
    ensure_embeddings: bool = True,
    client=None,
    embed_fn=None,
    ask_fn=None,
    embedding_model_name: str | None = None,
    llm_model_name: str | None = None,
    db_lock=None,
) -> dict:
    """Položí dotaz nad korpusem: hybridní vyhledávání + odpověď LLM výhradně z nalezených pasáží."""
    clean_q = korpus.clean_text(question)
    if not clean_q:
        raise ValueError("Otázka nesmí být prázdná.")

    emb_model = embedding_model_name or embedding_model()
    llm_model = llm_model_name or rag_model()

    lock_ctx = db_lock if db_lock is not None else nullcontext()
    with lock_ctx:
        if ensure_embeddings and (embed_fn is not None or client is not None or _has_gemini_key()):
            try:
                sync_embeddings(db_path, model=emb_model, client=client, embed_fn=embed_fn)
            except Exception:
                if embed_fn is not None:
                    raise

        search_out = hybrid_search(
            db_path,
            clean_q,
            lang=lang,
            doc_type=doc_type,
            year_from=year_from,
            year_to=year_to,
            top_k=top_k,
            embed_fn=embed_fn,
            client=client,
            model=emb_model,
        )
    passages = search_out["results"]

    if not passages:
        return {
            "question": clean_q,
            "answer": "V korpusu nebyly nalezeny žádné pasáže odpovídající tomuto dotazu.",
            "citations": [],
            "passages": [],
            "model": llm_model,
            "used_embeddings": search_out["used_embeddings"],
        }

    raw_template = (modely.PROMPTS_DIR / "rag_odpoved.md").read_text(encoding="utf-8")
    marker = "DODANÉ PASÁŽE Z KORPUSU:"
    formatted_passages = _format_passages_for_prompt(passages)
    if marker in raw_template:
        sys_part, user_part = raw_template.split(marker, 1)
        system_instruction = sys_part.strip()
        user_prompt = modely.substitute_prompt(
            marker + user_part,
            passages=formatted_passages,
            question=clean_q,
        ).strip()
    else:
        system_instruction = ""
        user_prompt = modely.substitute_prompt(
            raw_template,
            passages=formatted_passages,
            question=clean_q,
        ).strip()

    if ask_fn is not None:
        full_prompt = f"{system_instruction}\n\n{user_prompt}" if system_instruction else user_prompt
        answer_text = str(ask_fn(full_prompt) or "").strip()
    else:
        gemini_client = _get_gemini_client(client)
        try:
            cfg = types.GenerateContentConfig(system_instruction=system_instruction) if system_instruction else None
            response = gemini_client.models.generate_content(
                model=llm_model,
                contents=user_prompt,
                config=cfg,
            )
        except errors.ClientError as err:
            if err.code == 429:
                raise modely.QuotaExhausted(modely._quota_message(err)) from err
            raise
        answer_text = str(getattr(response, "text", None) or "").strip()

    citations = _extract_citations(answer_text, passages)
    return {
        "question": clean_q,
        "answer": answer_text,
        "citations": citations,
        "passages": passages,
        "model": llm_model,
        "used_embeddings": search_out["used_embeddings"],
    }


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Inkrementální embeddingy a RAG dotazování nad korpus.db.")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "hotovo", help="složka s výsledky a korpus.db")
    parser.add_argument("--db", type=Path, default=None, help="cesta ke SQLite databázi (výchozí <vystup>/korpus.db)")
    parser.add_argument("--jen-index", action="store_true", help="jen dopočítá chybějící embeddingy")
    parser.add_argument("--dotaz", type=str, default="", help="položí otázku nad archivním korpusem")
    parser.add_argument("--top-k", type=int, default=8, help="počet pasáží pro RAG (výchozí 8)")
    args = parser.parse_args(argv)

    db_path = args.db or (args.vystup / korpus.DB_FILENAME)
    if not db_path.exists():
        if not args.vystup.is_dir():
            print(f"Složka {args.vystup} ani databáze {db_path} neexistuje.")
            return 1
        korpus.build_corpus(args.vystup, db_path=db_path)

    if args.jen_index or not args.dotaz:
        stats = sync_embeddings(db_path)
        print(
            f"✓ Embeddingy ({stats['model']}): {stats['computed']} nově spočítáno, "
            f"{stats['cached']} z cache, celkem {stats['total']} bloků."
        )
        if not args.dotaz:
            return 0

    result = ask_archive(db_path, args.dotaz, top_k=args.top_k)
    print(f"\nOtázka: {result['question']}\n")
    print(result["answer"])
    if result["passages"]:
        print("\nPoužité pasáže:")
        for p in result["passages"]:
            ls = p.get("line_start") or 1
            le = p.get("line_end") or ls
            print(f"  - [{p['image']}:ř.{ls}-{le}] ({p['chunk_kind']}, skóre {p['score']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
