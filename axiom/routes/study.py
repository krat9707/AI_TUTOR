"""Tutoring, quizzes and generated study materials."""

import traceback
import json
import re

from flask import jsonify, request

from ..auth import login_required, owned_session
from ..handlers import session_handler
from ..models import Interaction, db


@login_required
def api_analyze(sid):
    s = owned_session(sid)
    h = session_handler(s)
    try:
        result = h.analyze_student()
        s.analysis = result
        db.session.commit()
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@login_required
def api_roadmap(sid):
    s = owned_session(sid)
    h = session_handler(s)
    try:
        steps = h.generate_roadmap_structured()
        s.roadmap = json.dumps(steps)
        db.session.commit()
        return jsonify({"ok": True, "roadmap": steps})
    except Exception as e:
        print(f"[ROADMAP] Error: {e}", flush=True)
        return jsonify({"error": str(e)}), 500


@login_required
def api_resources(sid):
    s = owned_session(sid)
    h = session_handler(s)
    try:
        result = h.find_resources()
        s.resources = result
        db.session.commit()
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        fallback = f"## Resources for {s.topic}\n\nResource search encountered an error. Please retry.\n\nError: {str(e)}"
        s.resources = fallback
        db.session.commit()
        return jsonify({"ok": True, "result": fallback})


@login_required
def api_quiz(sid):
    s    = owned_session(sid)
    h    = session_handler(s)
    data = request.get_json()
    try:
        result = h.generate_quiz(
            difficulty_level=data.get("difficulty", "intermediate"),
            focus_areas="Generate all questions in English only",
            num_questions=int(data.get("num_questions", 5)),
        )
        inter = Interaction(session_id=s.id, kind="quiz",
                            question=f"Quiz — {data.get('num_questions', 5)}q",
                            answer=result)
        db.session.add(inter)
        db.session.commit()
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        print(f"[QUIZ] Error: {e}\n{traceback.format_exc()}", flush=True)
        return jsonify({"error": str(e)}), 500


@login_required
def api_tutor(sid):
    s        = owned_session(sid)
    h        = session_handler(s)
    data     = request.get_json()
    question = data.get("question", "")
    context  = data.get("context", "")
    if not question:
        return jsonify({"error": "Question required"}), 400
    try:
        result = h.get_tutoring(question, context)
        inter  = Interaction(session_id=s.id, kind="chat",
                             question=question, answer=result)
        db.session.add(inter)
        db.session.commit()
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@login_required
def api_key_concepts(sid):
    """Extract key concepts from the session's content using AI."""

    s = owned_session(sid)

    data = request.get_json(silent=True) or {}
    force = bool(data.get("force", False))

    # Return cached concepts unless forcing
    if not force and s.key_concepts_json:
        try:
            cached = json.loads(s.key_concepts_json)
            if cached:
                return jsonify({"ok": True, "concepts": cached, "cached": True})
        except Exception:
            pass

    # Get content — use transcript for youtube, raw_text for others
    h = session_handler(s)
    content = ""
    content_type = s.content_type or "content"

    if s.transcript_json:
        try:
            chunks = json.loads(s.transcript_json)
            content = " ".join(c.get("text", "") for c in chunks if isinstance(c, dict))
        except Exception:
            pass

    if not content and s.raw_text:
        content = s.raw_text

    if not content:
        content = h.full_context(k=15) if h.rag_helper else ""

    if not content:
        return jsonify({"ok": False, "error": "No content available to extract concepts from."}), 400

    # Truncate to fit token budget (~20k chars)
    if len(content) > 20000:
        # Sample evenly
        words = content.split()
        step = max(1, len(words) // 3000)
        content = " ".join(words[::step])[:20000]

    try:
        prompt = h.format_prompt(
            "key_concepts_extraction",
            content_type={"youtube": "video", "pdf": "document", "text": "text", "audio": "audio"}.get(content_type, "content"),
            content=content,
        )
        result = h.run_tutor_prompt(prompt)

        # Parse the JSON array
        m = re.search(r'\[.*\]', result, re.DOTALL)
        if not m:
            return jsonify({"ok": False, "error": "AI did not return valid concepts."}), 422

        concepts = json.loads(m.group(0))
        # Ensure all items are strings
        clean = [str(c).strip() for c in concepts if c and str(c).strip()]

        if not clean:
            return jsonify({"ok": False, "error": "AI returned empty concepts."}), 422

        # Cache to DB
        s.key_concepts_json = json.dumps(clean)
        db.session.commit()

        print(f"[Key-Concepts] Generated {len(clean)} concepts for {sid}", flush=True)
        return jsonify({"ok": True, "concepts": clean, "cached": False})

    except Exception as e:
        print(f"[Key-Concepts] Error: {e}\n{traceback.format_exc()}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


@login_required
def api_explain_concept(sid):
    """Explain a single key concept using AI, grounded in session content."""

    s = owned_session(sid)
    h = session_handler(s)

    data = request.get_json() or {}
    concept = (data.get("concept") or "").strip()
    if not concept:
        return jsonify({"ok": False, "error": "No concept specified."}), 400

    # Get relevant context — use RAG query for focused retrieval
    content = ""
    if h.rag_helper:
        docs = h.rag_helper.query(concept, k=6)
        if docs:
            content = "\n\n---\n\n".join(docs)

    if not content and s.raw_text:
        content = s.raw_text[:8000]

    if not content and s.transcript_json:
        try:
            chunks = json.loads(s.transcript_json)
            content = " ".join(c.get("text", "") for c in chunks if isinstance(c, dict))[:8000]
        except Exception:
            pass

    if not content:
        content = f"General knowledge about {concept} in the context of {s.topic}."

    try:
        prompt = h.format_prompt(
            "concept_explanation",
            concept=concept,
            topic=s.topic or "the subject",
            knowledge_level=s.knowledge_lvl or "intermediate",
            content=content,
        )
        result = h.run_tutor_prompt(prompt)

        return jsonify({"ok": True, "concept": concept, "explanation": result})

    except Exception as e:
        print(f"[Explain-Concept] Error: {e}\n{traceback.format_exc()}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


@login_required
def api_exam(sid):
    """Generate a timed exam for this study session."""
    s    = owned_session(sid)
    h    = session_handler(s)
    data = request.get_json() or {}
    nq   = int(data.get("num_questions", 20))
    diff = data.get("difficulty", "mixed")
    tlim = int(data.get("time_limit", 30))
    try:
        result = h.generate_quiz(
            difficulty_level=diff,
            focus_areas=f"comprehensive exam on the topic: {s.topic}. All questions in English.",
            num_questions=nq,
        )
        return jsonify({"ok": True, "result": result, "time_limit": tlim})
    except Exception as e:
        print(f"[EXAM] Error: {e}\n{traceback.format_exc()}", flush=True)
        return jsonify({"error": str(e)}), 500


@login_required
def api_summarize(sid):
    """Auto-generate a summary from uploaded content."""
    s = owned_session(sid)
    h = session_handler(s)

    try:
        result = h.summarize_content()
        s.summary = result
        inter = Interaction(session_id=s.id, kind="summary",
                            question="Auto-summary", answer=result)
        db.session.add(inter)
        db.session.commit()
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        print(f"[SUMMARIZE] Error: {e}", flush=True)
        return jsonify({"error": str(e)}), 500


@login_required
def api_notes(sid):
    """Generate structured study notes from uploaded content."""
    s = owned_session(sid)
    h = session_handler(s)

    try:
        result = h.generate_notes()
        s.notes = result
        inter = Interaction(session_id=s.id, kind="notes",
                            question="Study notes", answer=result)
        db.session.add(inter)
        db.session.commit()
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        print(f"[NOTES] Error: {e}", flush=True)
        return jsonify({"error": str(e)}), 500


@login_required
def api_rag_query(sid):
    s        = owned_session(sid)
    h        = session_handler(s)
    data     = request.get_json()
    question = data.get("question", "")
    if not question:
        return jsonify({"error": "Question required"}), 400
    try:
        result = h.query_documents(question)
        inter  = Interaction(session_id=s.id, kind="rag",
                             question=question, answer=result)
        db.session.add(inter)
        db.session.commit()
        return jsonify({"ok": True, "result": result,
                        "chunks": h.get_document_count()})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@login_required
def api_text_chapters(sid):
    """Generate AI chapters/sections from pasted text using the session handler."""
    s = owned_session(sid)
    if not s.raw_text:
        return jsonify({"ok": False, "error": "No text content"}), 400
    h = session_handler(s)
    try:
        # Get RAG context or fall back to raw_text directly
        ctx = h.full_context(k=15) if h.rag_helper else s.raw_text[:8000]
        prompt = (
            "Split the following text into logical chapters or sections. "
            "Return ONLY a valid JSON array — no explanation, no markdown, no backticks:\n"
            '[{"title":"Chapter title","summary":"2-3 sentence summary","start_snippet":"first 8 words of this section..."}]'
            f"\n\nTEXT:\n{ctx}"
        )
        result = h.run_tutor_prompt(prompt)
        m = re.search(r'\[.*?\]', result, re.DOTALL)
        chapters = json.loads(m.group(0)) if m else []
        return jsonify({"ok": True, "chapters": chapters})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "error": str(e)}), 500


@login_required
def api_text_explain(sid):
    """Explain a selected passage from the text."""
    s    = owned_session(sid)
    h    = session_handler(s)
    data = request.get_json() or {}
    selection = data.get("text", "").strip()[:2000]
    if not selection:
        return jsonify({"ok": False, "error": "No text selected"}), 400
    try:
        result = h.get_tutoring(student_question=selection, context="Explain this passage clearly and concisely, as if teaching a student.")
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


def register_routes(app):
    app.add_url_rule("/api/session/<sid>/analyze", view_func=api_analyze, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/roadmap", view_func=api_roadmap, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/resources", view_func=api_resources, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/quiz", view_func=api_quiz, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/tutor", view_func=api_tutor, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/key_concepts", view_func=api_key_concepts, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/explain_concept", view_func=api_explain_concept, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/exam", view_func=api_exam, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/summarize", view_func=api_summarize, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/notes", view_func=api_notes, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/rag_query", view_func=api_rag_query, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/text_chapters", view_func=api_text_chapters, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/text_explain", view_func=api_text_explain, methods=["POST"])
