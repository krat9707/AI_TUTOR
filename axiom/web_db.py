"""Temporary Flask adapter for the standalone database layer."""

from flask import current_app, g

from .database import Database


class FlaskDatabase:
    def init_app(self, app, database: Database):
        app.extensions["axiom_database"] = database

        @app.teardown_appcontext
        def close_request_session(_error):
            session = g.pop("axiom_db_session", None)
            if session is not None:
                session.close()

    @property
    def database(self) -> Database:
        return current_app.extensions["axiom_database"]

    @property
    def engine(self):
        return self.database.engine

    @property
    def session(self):
        if "axiom_db_session" not in g:
            g.axiom_db_session = self.database.session_factory()
        return g.axiom_db_session


db = FlaskDatabase()
