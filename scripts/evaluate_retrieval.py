"""Measure candidate recall and warm ranking latency with synthetic study sources."""

import argparse
import json
import statistics
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import numpy as np
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom.ai.embeddings import DIMENSIONS
from axiom.ai.retrieval import RAGHelper, fuse_rankings
from axiom.database import Database
from scripts.postgres_fixture import temporary_postgres

TOP_K = 3
SHORTLIST = TOP_K * 2
SCOPE = {"tenant": "learner", "revision": 2, "model": "evaluation-v1"}


@dataclass(frozen=True)
class Question:
    text: str
    evidence: tuple[int, ...]
    semantic_rank: tuple[int, ...]


@dataclass(frozen=True)
class Source:
    mode: str
    chunks: tuple[str, ...]
    questions: tuple[Question, ...]


SOURCES = (
    Source("pdf", (
        "[Page 2] Protocol PX-719 uses a saline rinse before calibration.",
        "[Page 4] A convex lens brings parallel light rays together at its focal point.",
        "[Page 6] Double the focal length and the optical power halves.",
        "[Page 7] Calibration corrects for shifts in the sensor's zero reading.",
        "[Page 10] Outgoing beams travel farther apart from a concave lens.",
        "[Page 11] Wipe the surface with dry lens paper after calibration.",
    ), (
        Question("PX-719", (0,), (3, 5, 4)),
        Question("Where do incoming beams meet?", (1,), (1, 4, 3)),
        Question("convex lens focal length optical power", (1, 2), (1, 2, 4)),
    )),
    Source("text", (
        "The queue marks requests as waiting before a consumer receives them. Record the output in a log.",
        "SQLSTATE 40001 means serialization failure. Retry the entire transaction.",
        "A stale result is discarded when its revision differs from the current source.",
        "An index can speed up matching rows without changing their contents.",
        "Read committed can see different committed values on successive statements.",
        "Une transaction atomique applique toutes ses modifications ensemble.",
    ), (
        Question("SQLSTATE 40001", (1,), (4, 0, 3)),
        Question("Reject an obsolete output", (2,), (2, 0, 1)),
        Question("transaction atomique modifications", (5,), (5, 4, 1)),
    )),
    Source("audio", (
        "In today's recording, water evaporates from the lake and rises as vapor.",
        "As the air cools, that vapor condenses into droplets. The droplets form clouds.",
        "The instrument display shows RH-82 when the humidity probe is unplugged.",
        "Water can flow downhill into rivers, where it reaches the lake again.",
        "Infiltration describes liquid entering the soil through openings.",
        "The second recording walks through how to read the gas pressure scale.",
    ), (
        Question("RH-82", (2,), (5, 0, 3)),
        Question("Why does gas become tiny drops?", (1,), (1, 0, 4)),
        Question("lake cloud water evaporates condenses droplets", (0, 1), (0, 1, 3)),
    )),
    Source("youtube", (
        "[00:12] To isolate x, subtract three from both sides of the equation.",
        "[00:47] The beam stays level when its ends carry the same load.",
        "[01:35] Verify the result by substituting the value for x in the original equation.",
        "[02:10] Example YT-605 uses an equation with a negative coefficient.",
        "[02:30] Divide both sides by the coefficient if x is being multiplied.",
        "[03:10] Add fractions using common denominators.",
    ), (
        Question("YT-605", (3,), (4, 2, 0)),
        Question("How can I check my final value?", (2,), (2, 1, 5)),
        Question("isolate x subtract verify original equation", (0, 2), (0, 2, 3)),
    )),
)
QUERIES = np.eye(max(len(source.questions) for source in SOURCES), DIMENSIONS, dtype=np.float32)


def corpus(source, size):
    chunks = list(source.chunks)
    chunks.extend(f"Appendix item {i}: see the supplemental material for this exercise."
                  for i in range(len(chunks), size))
    vectors = np.zeros((size, DIMENSIONS), dtype=np.float32)
    for axis, question in enumerate(source.questions):
        vectors[:, axis] = np.linspace(0.02, 0.12, size)
        for rank, chunk in enumerate(question.semantic_rank):
            vectors[chunk, axis] = 0.48 - 0.05 * rank
    vectors[:, -1] = np.sqrt(1 - (vectors ** 2).sum(axis=1))
    return chunks, vectors


def measure(cases, strategy, repeats):
    recalls, reciprocal_ranks, timings = [], [], []
    for case in cases:
        _, index, _, question, _ = case
        expected = {index.chunks[i] for i in question.evidence}
        result = strategy(*case)[:TOP_K]
        recalls.append(len(expected.intersection(result)) / len(expected))
        reciprocal_ranks.append(next((1 / rank for rank, chunk in enumerate(result, 1) if chunk in expected), 0))
    for _ in range(repeats):
        for case in cases:
            start = perf_counter()
            strategy(*case)
            timings.append((perf_counter() - start) * 1000)
    return {"recall_at_3": round(statistics.mean(recalls), 4), "mrr_at_3": round(statistics.mean(reciprocal_ranks), 4),
            "p50_ms": round(statistics.median(timings), 3),
            "p95_ms": round(statistics.quantiles(timings, n=20, method="inclusive")[18], 3)}


class FixtureIndex(RAGHelper):
    """Exercise the actual query path using embeddings with predetermined rankings."""

    def __init__(self, chunks):
        super().__init__()
        self.chunks = chunks
        self.scores = None

    def _semantic_scores(self, _question):
        return self.scores


SCOPED_SEARCH = text("""
    WITH scoped AS NOT MATERIALIZED (
        SELECT chunk_no, embedding, terms FROM retrieval_fixture
        WHERE tenant = :tenant AND source = :source AND revision = :revision AND model = :model
    ), lexical_query AS (
        SELECT to_tsquery('simple', COALESCE(string_agg(quote_literal(term), ' | '), '')) AS terms
        FROM unnest(tsvector_to_array(to_tsvector('simple', :question))) AS term
    )
    SELECT ARRAY(SELECT chunk_no FROM scoped ORDER BY embedding <=> CAST(:vector AS vector), chunk_no LIMIT :limit),
           ARRAY(SELECT chunk_no FROM scoped, lexical_query WHERE scoped.terms @@ lexical_query.terms
                 ORDER BY ts_rank_cd(scoped.terms, lexical_query.terms) DESC, chunk_no LIMIT :limit)
""")


def postgres_measure(cases, corpora, repeats, extension_dir):
    with temporary_postgres() as (_, url), closing(Database(url)) as database, database.engine.begin() as connection:
        if extension_dir:
            connection.execute(text("SELECT set_config('extension_control_path', :path, true)"),
                               {"path": str(extension_dir.resolve())})
        connection.exec_driver_sql("CREATE EXTENSION vector")
        version = connection.exec_driver_sql("SELECT extversion FROM pg_extension WHERE extname = 'vector'").scalar_one()
        connection.exec_driver_sql(f"""
            CREATE TABLE retrieval_fixture (
                tenant text, source text, revision integer, model text, chunk_no integer,
                content text NOT NULL, embedding vector({DIMENSIONS}) NOT NULL,
                terms tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED,
                PRIMARY KEY (tenant, source, revision, model, chunk_no)
            )
        """)
        insert = text("""
            INSERT INTO retrieval_fixture (tenant, source, revision, model, chunk_no, content, embedding)
            VALUES (:tenant, :source, :revision, :model, :chunk_no, :content, CAST(:vector AS vector))
        """)
        for mode, (chunks, vectors) in corpora.items():
            connection.execute(insert, [
                {**SCOPE, "source": mode, "chunk_no": i, "content": chunk, "vector": json.dumps(vector.tolist())}
                for i, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True))
            ])

        source, index, _, question, axis = cases[0]
        scope = {**SCOPE, "source": source}
        query_vectors = [json.dumps(vector.tolist()) for vector in QUERIES]
        competing_rows = ({"tenant": "other"}, {"source": "other"}, {"revision": 1}, {"model": "other"})
        for i, different_scope in enumerate(competing_rows):
            connection.execute(insert, {**scope, **different_scope, "chunk_no": len(index.chunks) + i,
                                        "content": question.text, "vector": query_vectors[axis]})

        def rank_scoped(mode, question, axis):
            return connection.execute(SCOPED_SEARCH, {
                **SCOPE, "source": mode, "vector": query_vectors[axis], "question": question.text, "limit": SHORTLIST,
            }).one()

        for mode, index, vectors, question, axis in cases:
            semantic, lexical = rank_scoped(mode, question, axis)
            if len(semantic) != SHORTLIST or any(not 0 <= chunk < len(index.chunks) for chunk in semantic + lexical):
                raise RuntimeError("PostgreSQL search escaped the tenant, source, revision, or model scope")
            if semantic != np.argsort(-vectors[:, axis], kind="stable")[:SHORTLIST].tolist():
                raise RuntimeError("PostgreSQL and NumPy exact vector rankings differ")

        def search(mode, index, _vectors, question, axis):
            semantic, lexical = rank_scoped(mode, question, axis)
            return [index.chunks[i] for i in fuse_rankings(semantic, lexical, TOP_K)]

        return {"version": version, **measure(cases, search, repeats)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chunks-per-source", type=int, default=128)
    parser.add_argument("--repeats", type=int, default=8)
    parser.add_argument("--check", action="store_true", help="Require the fixture's recall floor and hybrid improvement")
    parser.add_argument("--pgvector", action="store_true", help="Compare with pgvector in a disposable local cluster")
    parser.add_argument("--extension-dir", type=Path, help="Optional PostgreSQL 18+ extension control search path")
    args = parser.parse_args()
    if args.chunks_per_source < 32 or args.repeats < 1:
        parser.error("Use at least 32 chunks per source and one repetition")
    if args.extension_dir and not args.pgvector:
        parser.error("--extension-dir requires --pgvector")

    corpora = {source.mode: corpus(source, args.chunks_per_source) for source in SOURCES}
    cases = []
    for source in SOURCES:
        chunks, vectors = corpora[source.mode]
        index = FixtureIndex(chunks)
        cases.extend((source.mode, index, vectors, question, axis) for axis, question in enumerate(source.questions))

    def local(_, index, vectors, question, axis, *, semantic=True):
        index.scores = vectors @ QUERIES[axis] if semantic else None
        return index.query(question.text, k=TOP_K)

    def semantic_only(_, index, vectors, _question, axis):
        scores = vectors @ QUERIES[axis]
        return [index.chunks[i] for i in np.argsort(-scores, kind="stable")[:TOP_K]]

    with patch("axiom.ai.retrieval.rerank", return_value=None):
        report = {
            "questions": len(cases), "chunks_per_source": args.chunks_per_source, "provider_calls": 0,
            "bm25": measure(cases, lambda *case: local(*case, semantic=False), args.repeats),
            "semantic": measure(cases, semantic_only, args.repeats),
            "hybrid": measure(cases, local, args.repeats),
        }
    if args.pgvector:
        report["pgvector_hybrid"] = postgres_measure(cases, corpora, args.repeats, args.extension_dir)
    print(json.dumps(report, indent=2))
    hybrid = report["hybrid"]["recall_at_3"]
    baseline = max(report["bm25"]["recall_at_3"], report["semantic"]["recall_at_3"])
    if args.check and (hybrid < 0.90 or hybrid <= baseline):
        print("Hybrid retrieval missed the fixture recall target", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
