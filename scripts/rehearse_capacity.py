"""Rehearse a synthetic mixed workload on ASGI, PostgreSQL, and the real ingestion worker."""

import argparse
import asyncio
import json
import os
import socket
import statistics
import sys
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock
from time import perf_counter, sleep
from unittest.mock import patch

import httpx
from sqlalchemy import event, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom import create_app
from axiom.ai.assistant import StudyAssistantHandler
from axiom.database import Database
from axiom.models import Interaction, StudySession, User
from axiom.services import jobs
from axiom.services.auth_sessions import issue as issue_auth_session
from axiom.worker import process_once
from scripts.postgres_fixture import temporary_postgres


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


@dataclass(frozen=True)
class Learner:
    topic: str
    source: str
    headers: dict[str, str]


class Occupancy:
    def __init__(self):
        self._lock = Lock()
        self.current = 0
        self.peak = 0

    def enter(self, *_):
        with self._lock:
            self.current += 1
            self.peak = max(self.peak, self.current)

    def exit(self, *_):
        with self._lock:
            self.current -= 1

    def watch(self, engine):
        event.listen(engine, "checkout", self.enter)
        event.listen(engine, "checkin", self.exit)


def seed(app, count):
    with app.state.database.transaction() as db:
        users = [User(username=f"learner-{i}", email=f"learner-{i}@example.test", password="fixture-only")
                 for i in range(count)]
        topics = [StudySession(user=user, content_type="topic", topic="Synthetic tutor space") for user in users]
        sources = [StudySession(user=user, content_type="text", topic="Synthetic upload") for user in users]
        db.add_all(topics + sources)
        db.flush()
        learners = []
        for user, topic, source in zip(users, topics, sources, strict=True):
            token = "capacity-fixture"
            state = {}
            issue_auth_session(db, state, user.id)
            state["csrf_token"] = token
            cookie = app.state.cookies.serializer.dumps(state)
            learners.append(Learner(topic.sid, source.sid, {"Cookie": f"session={cookie}", "X-CSRF-Token": token}))
        return learners


async def wait_until(predicate):
    async with asyncio.timeout(10):
        while not predicate():
            await asyncio.sleep(0.005)


def distribution(samples):
    return {"count": len(samples), "p50_ms": round(1000 * statistics.median(samples), 2),
            "p95_ms": round(1000 * statistics.quantiles(samples, n=20, method="inclusive")[18], 2)}


async def rehearse(app, workers, uploads, options):
    database = app.state.database
    learners = seed(app, options.learners)
    web_pool = Occupancy()
    worker_pool = Occupancy()
    provider = Occupancy()
    release = Event()
    capacity = app.state.tutor_capacity
    upload_retries = 0
    latencies = {name: [] for name in ("tutor_accepted", "tutor_rejected", "study_read", "notes_save",
                                     "upload_submit", "upload_complete")}

    def answer(_handler, question, _context):
        provider.enter()
        try:
            require(release.wait(30), "Synthetic provider was never released")
            sleep(options.provider_ms / 1000)
            return f"Fixture answer for {question}"
        finally:
            provider.exit()

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://axiom.example.test", headers={"Prefer": "respond-async"},
    ) as client:
        async def http(category, method, path, learner, **kwargs):
            start = perf_counter()
            response = await client.request(method, path, headers=learner.headers, **kwargs)
            if category:
                latencies[category].append(perf_counter() - start)
            return response

        # Deliberately hold every web connection, then verify HTTP recovery before measuring the workload.
        with ExitStack() as held:
            for _ in range(options.db_pool):
                held.enter_context(database.engine.connect())
            pressure = await http(None, "GET", f"/api/session/{learners[0].topic}/data", learners[0])
            require(pressure.status_code == 503 and pressure.json().get("error_code") == "database_busy"
                    and pressure.headers.get("Retry-After") == "1", "Web pool exhaustion did not produce a retry response")
        require((await http(None, "GET", "/health/ready", learners[0])).status_code == 200,
                "The web database did not recover after returning its connections")

        web_pool.watch(database.engine)
        for worker in workers:
            worker_pool.watch(worker.engine)

        async def tutor(learner, expected):
            response = await http(f"tutor_{expected}", "POST", f"/api/session/{learner.topic}/tutor", learner,
                                  json={"question": f"Explain this fixture for {learner.topic}"})
            if expected == "accepted":
                require(response.status_code == 200 and learner.topic in response.json().get("result", ""),
                        "An admitted tutor request failed")
            else:
                require(response.status_code == 503 and response.json().get("error_code") == "tutor_busy"
                        and response.headers.get("Retry-After") == "1", "An excess tutor request entered the queue")

        async def read_and_save(learner):
            path = f"/api/session/{learner.topic}"
            saved = await http("notes_save", "POST", f"{path}/save_notes", learner, json={"notes": "Learner note"})
            read = await http("study_read", "GET", f"{path}/data", learner)
            require(saved.status_code == 200 and read.status_code == 200 and read.json().get("notes") == "Learner note",
                    "Ordinary study requests failed while the tutor was saturated")

        async def submit(learner):
            nonlocal upload_retries
            start = perf_counter()
            async with asyncio.timeout(25):
                while True:
                    response = await http(None, "POST", f"/api/session/{learner.source}/upload_doc", learner,
                                          files={"file": ("fixture.txt", b"Synthetic content for the capacity rehearsal.")})
                    if response.status_code == 202:
                        latencies["upload_submit"].append(perf_counter() - start)
                        return learner, response.json()["job_id"], start
                    require(response.status_code == 503 and response.json().get("error_code") == "upload_busy"
                            and response.headers.get("Retry-After") == "1", "An upload could not enter the durable queue")
                    upload_retries += 1
                    await asyncio.sleep(1)

        async def await_ingestion(learner, job_id, start):
            async with asyncio.timeout(20):
                while True:
                    response = await http(None, "GET", f"/api/session/{learner.source}/ingestion/{job_id}", learner)
                    require(response.status_code == 200, "Upload status was unavailable")
                    status = response.json()
                    if status["status"] == "succeeded":
                        require(status["attempts"] == 1, "An uncontrolled worker retry occurred")
                        latencies["upload_complete"].append(perf_counter() - start)
                        return
                    require(status["status"] in {"queued", "running"}, "An upload ended unexpectedly")
                    await asyncio.sleep(0.025)

        stop_workers = asyncio.Event()
        worker_jobs = [0] * len(workers)

        async def consume(index, worker):
            while not stop_workers.is_set():
                found = await asyncio.to_thread(process_once, worker, str(uploads))
                if found:
                    worker_jobs[index] += 1
                else:
                    await asyncio.sleep(0.015)

        start = perf_counter()
        admitted = options.active + options.waiting
        with patch.object(StudyAssistantHandler, "get_tutoring", answer):
            async with asyncio.TaskGroup() as tasks:
                try:
                    for learner in learners[:options.active]:
                        tasks.create_task(tutor(learner, "accepted"))
                    await wait_until(lambda: provider.current == options.active)
                    require(web_pool.current == 0, "A provider held a web database connection while waiting")

                    for learner in learners[options.active:admitted]:
                        tasks.create_task(tutor(learner, "accepted"))
                    await wait_until(lambda: capacity.waiting == options.waiting)
                    await asyncio.gather(*(tutor(learner, "rejected") for learner in learners[admitted:]))

                    async with asyncio.TaskGroup() as foreground:
                        uploads_pending = [foreground.create_task(submit(learner)) for learner in learners]
                        for learner in learners:
                            foreground.create_task(read_and_save(learner))
                    job_inputs = [pending.result() for pending in uploads_pending]
                    depth = await asyncio.to_thread(jobs.queue_status, database)
                    require(depth["queued_ready"] == options.learners, "The durable queue depth differed from uploads")

                    drain_started = perf_counter()
                    for index, worker in enumerate(workers):
                        tasks.create_task(consume(index, worker))
                    release.set()
                    await asyncio.gather(*(await_ingestion(*details) for details in job_inputs))
                    drain_elapsed = perf_counter() - drain_started
                finally:
                    release.set()
                    stop_workers.set()

        require(capacity.active == capacity.waiting == provider.current == 0, "Generation capacity leaked after completion")
        with patch.object(StudyAssistantHandler, "get_tutoring", answer):
            await tutor(learners[-1], "accepted")
        require(provider.peak == options.active, "The provider concurrency differed from the configured cap")
        with database.session() as db:
            interactions = db.scalars(select(Interaction.question)).all()
        require(len(interactions) == len(set(interactions)) == admitted + 1,
                "Persisted tutor replies were missing or duplicated after retry")
        depth_after = await asyncio.to_thread(jobs.queue_status, database)
        require(depth_after["queued_ready"] == depth_after["running"] == depth_after["queued_delayed"] == 0,
                "The ingestion queue did not drain")
        require(sum(worker_jobs) == options.learners, "Workers processed an unexpected number of uploads")
        require(web_pool.current == worker_pool.current == 0, "The database connection pools did not drain")

    return {
        "learners": options.learners, "ingestion_workers": len(workers), "synthetic_provider_ms": options.provider_ms,
        "seconds_to_drain_and_retry": round(perf_counter() - start, 3),
        "uploads_per_second_while_draining": round(options.learners / drain_elapsed, 1),
        "peak_provider_calls": provider.peak, "tutor_waiters_at_burst": options.waiting,
        "queued_uploads_at_burst": depth["queued_ready"], "upload_admission_retries": upload_retries,
        "peak_web_connections": web_pool.peak,
        "peak_worker_connections": worker_pool.peak, "web_connection_limit": options.db_pool,
        "completed_uploads_by_worker": worker_jobs,
        "latency": {name: distribution(samples) for name, samples in latencies.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--learners", type=int, default=24)
    parser.add_argument("--active", type=int, default=4)
    parser.add_argument("--waiting", type=int, default=8)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--db-pool", type=int, default=4)
    parser.add_argument("--provider-ms", type=int, default=60)
    options = parser.parse_args()
    if not (1 <= options.active and 1 <= options.waiting and options.active + options.waiting + 2 <= options.learners <= 128
            and 1 <= options.workers <= 8 and 1 <= options.db_pool <= 16 and 1 <= options.provider_ms <= 1000):
        parser.error("Use positive capacities and reserve at least two learners for overload, with at most 128 learners")

    env = {"PATH": os.environ["PATH"], "LC_ALL": "C", "PYTHON_DOTENV_DISABLED": "1", "GROQ_API_KEY": "fixture-only"}
    with (patch.dict(os.environ, env, clear=True), temporary_postgres() as (root, url), ExitStack() as cleanup,
          patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected network connection")),
          patch.object(socket.socket, "connect_ex", side_effect=AssertionError("Unexpected network connection")),
          patch("axiom.ai.retrieval.embedding_models", return_value={})):
        uploads = root / "uploads"
        app = create_app({"TESTING": True, "DATABASE_URL": str(url), "SECRET_KEY": "capacity-fixture",
                          "UPLOAD_FOLDER": str(uploads), "AVATAR_FOLDER": str(root / "avatars"),
                          "DB_POOL_SIZE": options.db_pool, "DB_MAX_OVERFLOW": 0, "DB_POOL_TIMEOUT": 3,
                          "AXIOM_TUTOR_CONCURRENCY": options.active, "AXIOM_TUTOR_QUEUE_SIZE": options.waiting,
                          "AXIOM_TUTOR_QUEUE_WAIT_SECONDS": 10})
        workers = [cleanup.enter_context(closing(Database(url, pool_size=2, max_overflow=0)))
                   for _ in range(options.workers)]
        print(json.dumps(asyncio.run(rehearse(app, workers, uploads, options)), indent=2))


if __name__ == "__main__":
    main()
