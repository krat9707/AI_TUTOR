"""Flask compatibility adapter for document and audio routes."""

from flask import current_app, jsonify, request, send_file

from ..auth import current_user, login_required, owned_session
from ..services import documents, jobs, media_sources
from ..services.errors import ServiceError
from ..web_db import db


@login_required
def api_upload_doc(sid):
    study = owned_session(sid)
    if "file" not in request.files:
        return jsonify(error="No file provided"), 400
    f = request.files["file"]
    result = documents.upload_document(
        db.database, db.session, study, f.filename, f.stream, current_app.config["UPLOAD_FOLDER"],
        respond_async=current_app.config["AXIOM_ENV"] == "production" or "respond-async" in request.headers.get("Prefer", "").lower(),
    )
    return jsonify(result.payload), result.status, result.headers


@login_required
def api_ingestion_status(sid, job_id):
    return jsonify(jobs.read_status(db.session, current_user().id, sid, job_id))


@login_required
def api_upload_audio(sid):
    study = owned_session(sid)
    uploaded = request.files.get("audio")
    if uploaded is None:
        raise ServiceError("No audio file provided")
    return jsonify(media_sources.upload_audio(db.session, current_user(), study, current_app.config["UPLOAD_FOLDER"],
                                              uploaded.filename, uploaded.stream, request.form.get("title")))


def _serve(sid, filename, kind):
    media = media_sources.source_file(owned_session(sid), current_app.config["UPLOAD_FOLDER"], kind, filename)
    return send_file(media.path, mimetype=media.content_type)


@login_required
def serve_audio(sid, filename):
    return _serve(sid, filename, "audio")


@login_required
def serve_pdf(sid, filename):
    return _serve(sid, filename, "pdf")


@login_required
def api_ocr_figures(sid):
    return jsonify(media_sources.figures(owned_session(sid), current_app.config["UPLOAD_FOLDER"]))


@login_required
def api_get_annotations(sid):
    return jsonify(documents.read_annotations(owned_session(sid)))


@login_required
def api_save_annotations(sid):
    study = owned_session(sid)
    return jsonify(documents.save_annotations(db.session, study, request.get_json() or {}))


def register_routes(app):
    app.add_url_rule("/api/session/<sid>/upload_doc", view_func=api_upload_doc, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/ingestion/<job_id>", view_func=api_ingestion_status, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/upload_audio", view_func=api_upload_audio, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/audio/<filename>", view_func=serve_audio)
    app.add_url_rule("/api/session/<sid>/pdf/<filename>", view_func=serve_pdf)
    app.add_url_rule("/api/session/<sid>/ocr_figures", view_func=api_ocr_figures, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/annotations", view_func=api_get_annotations, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/annotations", view_func=api_save_annotations, methods=["POST"])
