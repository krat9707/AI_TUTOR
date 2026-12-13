"""Summarize provider events and signal persistent provider or ingestion problems."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from math import ceil, isfinite
from time import time

from .ai.provider_events import OUTCOMES, TOKEN_FIELDS
from .config import open_database, settings
from .services.ingestion_admission import IngestionAdmission
from .services.jobs import queue_status

_PROVIDERS = ("cloudflare", "voyage", "groq", "openrouter", "openai", "supadata", "llamaparse", "paddleocr",
              "bm25", "local_ranking")
_OPERATIONS = ("generation", "embedding", "reranking", "transcription", "transcript", "transcript_poll", "ocr", "inference")


def read_events(lines, *, now, window_seconds):
    for line in lines:
        if not line.lstrip().startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        stamp = event.get("timestamp")
        if (type(stamp) in (int, float) and now - window_seconds <= stamp <= now
                and event.get("provider") in _PROVIDERS and event.get("operation") in _OPERATIONS):
            yield event


def provider_report(lines, *, now, window_seconds, min_calls, failure_fraction):
    groups = defaultdict(list)
    decisions = Counter()
    for event in read_events(lines, now=now, window_seconds=window_seconds):
        group = (event["provider"], event["operation"])
        if event.get("event") == "axiom.provider_call" and event.get("outcome") in OUTCOMES:
            groups[group].append(event)
        elif event.get("event") == "axiom.provider_fallback":
            decisions[group] += 1

    provider_calls, alerts = [], []
    midpoint = now - window_seconds / 2
    for (provider, operation), calls in sorted(groups.items()):
        outcomes = Counter(call["outcome"] for call in calls)
        durations = sorted(value for call in calls if type(value := call.get("latency_ms")) in (int, float)
                           and 0 <= value < float("inf"))
        token_counts = Counter()
        token_samples = Counter()
        halves = [Counter(), Counter()]
        for call in calls:
            halves[call["timestamp"] >= midpoint][call["outcome"]] += 1
            usage = call.get("usage")
            if isinstance(usage, dict):
                for field in TOKEN_FIELDS:
                    value = usage.get(field)
                    if type(value) is int and value >= 0:
                        token_counts[field] += value
                        token_samples[field] += 1
        provider_calls.append({
            "provider": provider, "operation": operation, "calls": len(calls),
            "outcomes": {outcome: outcomes[outcome] for outcome in OUTCOMES},
            "p95_ms": durations[ceil(len(durations) * 0.95) - 1] if durations else None,
            "reported_tokens": dict(token_counts), "token_reports": dict(token_samples),
        })
        if all((count := sum(half.values())) >= min_calls and (count - half["ok"]) / count >= failure_fraction
               for half in halves):
            alerts.append({"code": "provider_failures", "provider": provider, "operation": operation})
    return {
        "window_seconds": window_seconds, "providers": provider_calls,
        "fallbacks": [{"provider": name, "operation": operation, "count": count}
                      for (name, operation), count in sorted(decisions.items())],
        "alerts": alerts,
    }


def queue_alerts(snapshot, max_queue_age, capacity=None):
    alerts = []
    if (snapshot["oldest_ready_seconds"] or 0) >= max_queue_age:
        alerts.append({"code": "ingestion_queue_age", "oldest_ready_seconds": snapshot["oldest_ready_seconds"]})
    if snapshot["expired_leases"]:
        alerts.append({"code": "expired_ingestion_leases", "count": snapshot["expired_leases"]})
    if capacity:
        jobs = snapshot["queued_ready"] + snapshot["queued_delayed"] + snapshot["running"]
        active_bytes = snapshot["active_input_bytes"]
        if jobs * 10 >= capacity.max_jobs * 9 or active_bytes * 10 >= capacity.max_bytes * 9:
            alerts.append({"code": "ingestion_queue_capacity", "active_jobs": jobs, "active_input_bytes": active_bytes})
    return alerts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", nargs="+", help="Provider log files or - for standard input")
    parser.add_argument("--queue", action="store_true", help="Include a read-only snapshot from the configured database")
    parser.add_argument("--check", action="store_true", help="Exit nonzero when an alert is present")
    parser.add_argument("--window-seconds", type=int, default=900)
    parser.add_argument("--min-calls", type=int, default=5, help="Minimum calls per half-window for a provider alert")
    parser.add_argument("--failure-fraction", type=float, default=0.25)
    parser.add_argument("--max-queue-age", type=int, default=300, help="Seconds before an old ready upload raises an alert")
    args = parser.parse_args()
    if not (args.logs or args.queue):
        parser.error("Provide --logs, --queue, or both")
    if (min(args.min_calls, args.window_seconds, args.max_queue_age) <= 0
            or not isfinite(args.failure_fraction) or not 0 < args.failure_fraction <= 1):
        parser.error("Thresholds must be positive and failure fraction must be at most 1")
    with ExitStack() as resources:
        streams = [sys.stdin if path == "-" else resources.enter_context(open(path, encoding="utf-8"))
                   for path in (args.logs or [])]
        report = provider_report((line for stream in streams for line in stream), now=time(),
                                 window_seconds=args.window_seconds, min_calls=args.min_calls,
                                 failure_fraction=args.failure_fraction) if args.logs else {"alerts": []}
        if args.queue:
            config = settings()
            database = resources.enter_context(closing(open_database(config, prepare_uploads=False)))
            capacity = IngestionAdmission.from_config(config)
            snapshot = queue_status(database)
            report["ingestion_queue"] = {**snapshot, "max_active_jobs": capacity.max_jobs,
                                         "max_active_input_bytes": capacity.max_bytes}
            report["alerts"].extend(queue_alerts(snapshot, args.max_queue_age, capacity))
    print(json.dumps(report, indent=2))
    return int(args.check and bool(report["alerts"]))


if __name__ == "__main__":
    raise SystemExit(main())
