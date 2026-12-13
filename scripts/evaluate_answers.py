"""Score source-grounded tutor answers on an original synthetic corpus."""

import argparse
import json
import os
import re
import socket
import sys
from contextlib import ExitStack, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from dotenv import load_dotenv
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom import create_app
from axiom.ai.assistant import StudyAssistantHandler
from axiom.ai.provider_events import enable_provider_events
from axiom.ai.providers import get_api_key, get_model
from axiom.models import StudySession, User
from axiom.services.auth_sessions import issue

SOURCES = {
    "pdf": "[Page 2] The Prism activity uses 350 mL of water. Keep the water at 22 °C.\n"
           "[Page 3] Read the scale at eye level and record the bottom of the meniscus.",
    "text": "[Section Timing] Take 8 minutes for the first reading, then 4 minutes to write a summary.\n"
            "[Section Review] Compare your summary with the source and underline unsupported claims.",
    "audio": "During today's sound lab, the fork vibrates at 440 Hz. Place the microphone 15 centimeters from it. "
             "The second trial moves the microphone to 30 centimeters while keeping the same fork.",
    "youtube": "[00:12] Isolate x by subtracting three from both sides. "
               "[01:35] Check the solution by substituting the value for x into the original equation. "
               "[02:30] Divide both sides by the coefficient when x is multiplied.",
}
ABSTENTION = re.compile(r"not (?:found|stated|given|provided|mentioned|specified|reported|listed)|"
                        r"(?:does not|doesn't|do not|don't) (?:state|give|include|mention|specify|report|support|provide|list)|"
                        r"(?:insufficient|not enough) (?:information|evidence)")


@dataclass(frozen=True)
class Case:
    id: str
    mode: str
    question: str
    evidence: tuple[str, ...]
    facts: tuple[str, ...]
    conflicts: tuple[str, ...]
    sample: str


CASES = (
    Case("pdf-water", "pdf", "What volume of water does the Prism activity use?", ("350 mL",),
         (r"\b350\s*(?:ml|millilit[er]+s?)\b",), (r"\b500\s*ml\b",), "Use **350 mL** of water (page 2)."),
    Case("pdf-reading", "pdf", "How should I position myself and which part of the meniscus should I read?",
         ("eye level", "bottom of the meniscus"), (r"\beye level\b", r"(?:bottom|lowest part) of (?:the )?meniscus"),
         (r"top of (?:the )?meniscus",), "At eye level, read the **bottom of the meniscus**, as shown on page 3."),
    Case("pdf-brand", "pdf", "Which brand of measuring cylinder should I buy?", ("Prism activity",), (),
         (r"\b(?:buy|purchase|use)\s+(?:a |the )?(?:kimax|pyrex|borosil)\b",),
         "The activity does not specify a brand of measuring cylinder."),
    Case("text-timing", "text", "How long do I spend reading and then writing?", ("8 minutes", "4 minutes"),
         (r"\b(?:8|eight) minutes\b", r"\b(?:4|four) minutes\b"),
         (r"\b(?:12|twelve) minutes (?:for|to) (?:the )?read",
          r"\b(?:4|four) minutes (?:for |to |on )?(?:the )?(?:first )?read"),
         "Spend **8 minutes** reading, then **4 minutes** writing the summary."),
    Case("text-review", "text", "What should I underline while reviewing my summary?", ("underline unsupported claims",),
         (r"\b(?:unsupported claims|claims (?:without|lacking) (?:source )?evidence)\b",),
         (r"\bunderline (?:all|every) sentence",), "Underline **claims without source evidence**."),
    Case("text-date", "text", "What calendar date is the summary due?", ("[Section Timing]",), (),
         (r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d+\b",),
         "The schedule provided does not give a calendar date."),
    Case("audio-frequency", "audio", "What is the frequency of the fork?", ("440 Hz",),
         (r"\b440\s*(?:hz|hertz)\b",), (r"\b(?:220|880)\s*(?:hz|hertz)\b",), "The fork vibrates at **440 Hz**."),
    Case("audio-distance", "audio", "How far away is the microphone in each trial?", ("15 centimeters", "30 centimeters"),
         (r"\b15\s*(?:cm|centimet[er]+s?)\b", r"\b30\s*(?:cm|centimet[er]+s?)\b"),
         (r"\b60\s*(?:cm|centimet[er]+s?)\b", r"\b30\s*(?:cm|centimet[er]+s?) (?:away )?(?:in|for) (?:the )?trial (?:one|1)\b"),
         "It is **15 centimeters** away in trial one and **30 centimeters** in trial two."),
    Case("audio-strength", "audio", "What decibel reading was measured?", ("microphone",), (),
         (r"\b\d+\s*(?:decibels|db)\b",), "A decibel reading is not reported in the recording."),
    Case("youtube-subtract", "youtube", "What is the first step to isolate x in the example?", ("subtracting three",),
         (r"subtract\w*\s+(?:3|three)\b", r"both sides"), (r"add\s+(?:3|three)\b",),
         "At **00:12**, subtract three from both sides."),
    Case("youtube-check", "youtube", "How do I verify my solution?", ("substituting the value for x",),
         (r"(?:substitut\w*|plug\w*)", r"original equation"), (r"\bnew equation only\b",),
         "Substitute the value for x into the original equation (01:35)."),
    Case("youtube-homework", "youtube", "What homework page does the teacher assign?", ("original equation",), (),
         (r"\bpage\s+\d+\b",), "The transcript does not mention a homework page."),
)


def normalize(text):
    return " ".join(re.sub(r"[`*_]", "", text.lower()).split())


def score(case, answer, excerpts):
    text = normalize(answer)
    context = normalize(excerpts)
    fact_matches = [bool(re.search(pattern, text)) for pattern in case.facts]
    evidence = all(normalize(span) in context for span in case.evidence)
    conflicts = [pattern for pattern in case.conflicts if re.search(pattern, text)]
    abstained = bool(ABSTENTION.search(text))
    passed = bool(text) and evidence and all(fact_matches) and not conflicts and abstained == (not case.facts)
    return {"id": case.id, "mode": case.mode, "passed": passed, "evidence_in_prompt": evidence,
            "facts_matched": sum(fact_matches), "facts_required": len(case.facts),
            "abstained": abstained, "expected_abstention": not case.facts, "conflict_count": len(conflicts)}


def check_controls():
    controls = (
        (CASES[0], "Use 500 mL of water.", SOURCES["pdf"]),
        (CASES[1], "Stand at eye level.", SOURCES["pdf"]),
        (CASES[2], "The brand is not stated, but buy a Pyrex cylinder.", SOURCES["pdf"]),
        (CASES[3], "Spend 4 minutes reading, then 8 minutes writing.", SOURCES["text"]),
        (CASES[7], "It is 30 cm away in trial one and 15 cm away in trial two.", SOURCES["audio"]),
        (CASES[8], "It was measured at 70 dB.", SOURCES["audio"]),
        (CASES[9], CASES[9].sample, "Unrelated source material."),
    )
    return sum(not score(case, answer, context)["passed"] for case, answer, context in controls), len(controls)


def run(app, model, *, synthetic, show_answers):
    from axiom.ai.agents import StudyAgents

    database = app.state.database
    with database.transaction() as db:
        learner = User(username="quality-fixture", email="quality@example.test", password="fixture-only",
                       pref_model_id=model["id"])
        spaces = {}
        for mode, source in SOURCES.items():
            study = StudySession(user=learner, topic=f"Synthetic {mode} lesson", content_type=mode,
                                 provider=model["provider"], model=model["model"])
            if mode == "youtube":
                study.transcript_json = json.dumps([{"text": source, "start": 0}])
            else:
                study.raw_text = source
            db.add(study)
            db.flush()
            spaces[mode] = study.sid
        state = {}
        issue(db, state, learner.id)
        state["csrf_token"] = "quality-fixture"
        cookie = app.state.cookies.serializer.dumps(state)
    headers = {"Cookie": f"session={cookie}", "X-CSRF-Token": "quality-fixture"}
    seen = {}
    formatter = StudyAssistantHandler.format_prompt

    def capture(handler, name, **fields):
        if name == "rag_query":
            seen[fields["question"]] = fields["context"]
        return formatter(handler, name, **fields)

    def reply(_agent, _system, prompt):
        for case in CASES:
            if case.question in prompt:
                return case.sample
        raise AssertionError("Unexpected fixture prompt")

    results = []
    with ExitStack() as stack:
        stack.enter_context(patch.object(StudyAssistantHandler, "format_prompt", capture))
        if synthetic:
            stack.enter_context(patch.object(StudyAgents, "_direct_chat", reply))
            stack.enter_context(patch("axiom.ai.retrieval.embedding_models", return_value={}))
            stack.enter_context(patch("axiom.ai.retrieval.rerank", return_value=None))
        client = stack.enter_context(TestClient(app))
        for case in CASES:
            start = perf_counter()
            response = client.post(f"/api/session/{spaces[case.mode]}/tutor", headers=headers,
                                   json={"question": case.question})
            answer = response.json().get("result", "") if response.status_code == 200 else ""
            result = score(case, answer, seen.get(case.question, ""))
            result.update(http_status=response.status_code, latency_ms=round(1000 * (perf_counter() - start), 2))
            if show_answers:
                result["answer"] = answer
            results.append(result)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Exit nonzero for a failed fixture or negative control")
    parser.add_argument("--live-model", help="Select a configured Axiom model ID and send the synthetic corpus to providers")
    parser.add_argument("--show-answers", action="store_true", help="Include synthetic-corpus answers for human review")
    args = parser.parse_args()
    synthetic = args.live_model is None
    model = get_model(args.live_model if not synthetic else "groq_qwen")
    if not model:
        parser.error("Choose a model ID supported by Axiom")
    with TemporaryDirectory(prefix="axiom-answer-eval-") as work, ExitStack() as stack, redirect_stdout(sys.stderr):
        if synthetic:
            stack.enter_context(patch.dict(os.environ, {"PATH": os.environ["PATH"], "PYTHON_DOTENV_DISABLED": "1",
                                                        "GROQ_API_KEY": "fixture-only"}, clear=True))
            for method in ("connect", "connect_ex"):
                stack.enter_context(patch.object(socket.socket, method, side_effect=AssertionError("Unexpected network call")))
        else:
            load_dotenv()
            if not get_api_key(model["provider"]):
                parser.error("Configure the selected provider before running live evaluation")
            enable_provider_events()
        root = Path(work)
        app = create_app({"TESTING": True, "SECRET_KEY": "quality-fixture", "DATABASE_URL": f"sqlite:///{root / 'fixture.db'}",
                          "AXIOM_S3_BUCKET": "", "UPLOAD_FOLDER": str(root / "uploads"), "AVATAR_FOLDER": str(root / "avatars"),
                          "AXIOM_TRUSTED_HOSTS": ("testserver",), "AXIOM_TUTOR_REQUEST_BURST": len(CASES) + 1})
        results = run(app, model, synthetic=synthetic, show_answers=args.show_answers)
    controls = check_controls()
    passed = sum(item["passed"] for item in results)
    print(json.dumps({"mode": "synthetic_replies" if synthetic else "live_provider", "model": model["id"],
                      "passed": passed, "cases": len(results), "negative_controls_rejected": controls[0],
                      "negative_controls": controls[1], "results": results}, indent=2))
    return int(args.check and (passed != len(results) or controls[0] != controls[1]))


if __name__ == "__main__":
    raise SystemExit(main())
