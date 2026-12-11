"""Flask adapter for shared tutoring and chat routes."""

from flask import current_app, jsonify, request

from ..auth import current_user
from ..tutor_routes import TUTOR_ROUTES
from ..web_db import db


def _view(route):
    def handle(sid, tid=None):
        user = current_user()
        if user is None:
            return jsonify({"error": "Not authenticated"}), 401
        return jsonify(route.run(db.session, user, current_app.config["UPLOAD_FOLDER"],
                                 sid, tid, request.get_json))
    return handle


def register_routes(app):
    for route in TUTOR_ROUTES:
        path = route.path.replace("{", "<").replace("}", ">")
        app.add_url_rule(path, endpoint=route.endpoint, view_func=_view(route), methods=[route.method])
