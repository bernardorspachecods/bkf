from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

import numpy as np

import search

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MIN_CHARS = 15
CLIP_CHARS = 1000
BATCH = 64
PLACEHOLDER = re.compile(r"\[(?:Pasted text|Image) #\d+[^\]]*\]")


def embed_texts(texts):
    from fastembed import TextEmbedding

    model = TextEmbedding(model_name=MODEL, cache_dir=str(search._cache_directory() / "models"))
    return [np.asarray(v, dtype=np.float32) for v in model.embed(texts, batch_size=BATCH)]


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def without_placeholders(text):
    return " ".join(PLACEHOLDER.sub(" ", text).split())


def comparable(text):
    text = without_placeholders(text)
    return text[:CLIP_CHARS] if len(text) >= MIN_CHARS and not text.startswith("/") else None


def _prompts(con):
    rows = con.execute(
        "SELECT session_id, ts, project, text FROM typed_prompts WHERE sent_by IS NULL ORDER BY ts, session_id, text"
    ).fetchall()
    return [(session_id, ts, project, shown) for session_id, ts, project, text in rows
            if (shown := comparable(text)) is not None]


def _vectors(con, texts, embed):
    by_hash = {_digest(t): t for t in texts}
    cached = dict(con.execute(
        "SELECT text_sha256, vector FROM prompt_vectors WHERE model = ?", [MODEL]
    ).fetchall())
    missing = sorted(h for h in by_hash if h not in cached)
    if missing:
        vectors = embed([by_hash[h] for h in missing])
        if len(vectors) != len(missing):
            raise ValueError(f"embed returned {len(vectors)} vectors for {len(missing)} texts")
        rows = [(h, MODEL, [float(x) for x in v]) for h, v in zip(missing, vectors)]
        con.executemany("INSERT INTO prompt_vectors VALUES (?, ?, ?)", rows)
        cached.update((h, r[2]) for h, r in zip(missing, rows))
    unit = {}
    for h in by_hash:
        v = np.asarray(cached[h], dtype=np.float64)
        unit[h] = v / (np.linalg.norm(v) or 1.0)
    return unit, len(missing), len(by_hash) - len(missing)


def _assign(matrix, threshold):
    sums = np.zeros_like(matrix)
    centroids = np.zeros_like(matrix)
    count = 0
    labels = []
    for vec in matrix:
        best, score = -1, -1.0
        if count:
            sims = centroids[:count] @ vec
            best = int(np.argmax(sims))
            score = float(sims[best])
        if best < 0 or score < threshold:
            best, count = count, count + 1
        sums[best] += vec
        centroids[best] = sums[best] / (np.linalg.norm(sums[best]) or 1.0)
        labels.append(best)
    return labels, centroids[:count]


def cluster(con, threshold=0.80, min_sessions=3, embed=None):
    embed = embed or embed_texts
    prompts = _prompts(con)
    unit, new, cached = _vectors(con, [p[3] for p in prompts], embed)
    matrix = np.array([unit[_digest(p[3])] for p in prompts]).reshape(len(prompts), -1)
    labels, centroids = _assign(matrix, threshold) if prompts else ([], None)
    groups = {}
    for i, label in enumerate(labels):
        groups.setdefault(label, []).append(i)
    kept = {
        label: rows for label, rows in groups.items()
        if len({prompts[i][0] for i in rows}) >= min_sessions
    }
    con.execute("BEGIN TRANSACTION")
    try:
        run_id = con.execute("SELECT coalesce(max(run_id), 0) + 1 FROM cluster_runs").fetchone()[0]
        con.execute(
            "INSERT INTO cluster_runs VALUES (?, ?, ?, ?, ?, ?)",
            [run_id, datetime.now(timezone.utc).isoformat(), MODEL, threshold, min_sessions,
             len(prompts)],
        )
        for cluster_id, label in enumerate(sorted(kept), start=1):
            rows = kept[label]
            stamps = [prompts[i][1] for i in rows]
            con.execute(
                "INSERT INTO clusters VALUES (?, ?, ?, ?, ?, ?, ?)",
                [run_id, cluster_id, len(rows), len({prompts[i][0] for i in rows}),
                 len({prompts[i][2] for i in rows}), min(stamps), max(stamps)],
            )
            con.executemany(
                "INSERT INTO cluster_members VALUES (?, ?, ?, ?, ?)",
                [(run_id, cluster_id, prompts[i][0], prompts[i][1],
                  float(matrix[i] @ centroids[label])) for i in rows],
            )
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    print(f"prompts embedded {new} new, {cached} cached; clusters kept {len(kept)}; run {run_id}")
    return run_id
