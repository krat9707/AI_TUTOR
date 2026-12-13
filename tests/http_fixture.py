"""Helpers for isolated HTTP fixtures using the ASGI runtime."""

from fastapi.testclient import TestClient

from axiom import create_app
from axiom.services.auth_sessions import issue


def client_for(test, app, **kwargs):
    return test.enterContext(TestClient(app, follow_redirects=False, **kwargs))


def session_cookie(app, user_id, csrf=None):
    state = {}
    with app.state.database.transaction() as db:
        issue(db, state, user_id)
    if csrf:
        state["csrf_token"] = csrf
    return app.state.cookies.serializer.dumps(state)


class CSRFClient(TestClient):
    def request(self, method, url, *, headers=None, **kwargs):
        headers = dict(headers or {})
        if method.upper() not in {"GET", "HEAD", "OPTIONS"} and "X-CSRF-Token" not in headers:
            cookies = self.app.state.cookies
            state = cookies.open(self.cookies.get(cookies.name))
            if not state.get("csrf_token"):
                self.get("/history" if state.get("user_id") else "/login")
                state = cookies.open(self.cookies.get(cookies.name))
            headers["X-CSRF-Token"] = state["csrf_token"]
        return super().request(method, url, headers=headers, **kwargs)


def make_app(test, config):
    app = create_app(config)
    test.addCleanup(app.state.database.close)
    return app
