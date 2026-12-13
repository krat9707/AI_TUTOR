"""Check a deployed Axiom HTTPS origin without an account or provider credentials."""

import argparse
import re
import ssl
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

import httpx


class CheckFailed(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def origin_url(value, scheme):
    url = httpx.URL(value)
    if (url.scheme != scheme or not url.host or url.userinfo or url.raw_path != b"/"
            or url.fragment):
        raise ValueError(f"Use an {scheme.upper()} origin with no path, credentials, or query")
    return url


class LoginAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        source = attributes.get("src")
        if tag == "script" and attributes.get("type") == "module" and source:
            if re.fullmatch(r"/static/frontend/assets/[\w.-]+\.js", source):
                self.entries.append(source)


def check_ingress(client, origin, *, http_origin=None, google=False):
    if http_origin:
        response = client.get(http_origin.join("/login"))
        destination = response.url.join(response.headers.get("Location", ""))
        require(response.status_code in {301, 302, 307, 308} and destination == origin.join("/login"),
                "HTTP /login should redirect to HTTPS /login on the staging origin")

    for path, status in (("/health/live", "ok"), ("/health/ready", "ready")):
        response = client.get(origin.join(path))
        require(response.status_code == 200, f"{path} returned HTTP {response.status_code}")
        require(response.json() == {"status": status}, f"Unexpected response from {path}")

    login = client.get(origin.join("/login"))
    require(login.status_code == 200, f"/login returned HTTP {login.status_code}")
    policy = {}
    for directive in login.headers.get("Content-Security-Policy", "").split(";"):
        tokens = directive.strip().split()
        if tokens:
            policy.setdefault(tokens[0], set(tokens[1:]))
    require(policy.get("script-src") == {"'self'", "'wasm-unsafe-eval'"}
            and policy.get("script-src-elem", {"'self'"}) <= {"'self'", "'none'"}
            and policy.get("script-src-attr") == {"'none'"}
            and policy.get("frame-ancestors") == {"'none'"}
            and policy.get("object-src") == {"'none'"},
            "/login should restrict scripts to Axiom and prevent embedding and plugins")
    hsts = re.search(r"(?:^|;)\s*max-age=(\d+)(?:;|$)", login.headers.get("Strict-Transport-Security", ""), re.I)
    require(hsts and int(hsts[1]) > 0, "/login should send a positive HSTS max-age")
    cache = {directive.strip().lower() for directive in login.headers.get("Cache-Control", "").split(",")}
    require({"private", "no-store"}.issubset(cache), "/login should be private and prohibit caching")
    cookies = SimpleCookie()
    for header in login.headers.get_list("Set-Cookie"):
        cookies.load(header)
    session = cookies.get("session")
    require(session and session["secure"] and session["httponly"] and session["samesite"].lower() == "lax",
            "/login should set a Secure, HttpOnly, SameSite=Lax session cookie")

    assets = LoginAssets()
    assets.feed(login.text)
    require(bool(assets.entries), "/login should reference the built frontend JavaScript")
    for entry in assets.entries:
        response = client.get(origin.join(entry))
        require(response.status_code == 200 and "javascript" in response.headers.get("Content-Type", "").lower(),
                "The login JavaScript must be served with a JavaScript content type")

    dashboard = client.get(origin.join("/dashboard"))
    require(dashboard.status_code == 302 and dashboard.url.join(dashboard.headers.get("Location", "")) == login.url,
            "An anonymous dashboard request should redirect to sign-in")

    if google:
        response = client.get(origin.join("/auth/google"))
        destination = urlsplit(response.headers.get("Location", ""))
        require(response.status_code == 302 and (destination.scheme, destination.netloc, destination.path) ==
                ("https", "accounts.google.com", "/o/oauth2/v2/auth"), "Unexpected Google authorization redirect")
        params = parse_qs(destination.query)
        require(params.get("redirect_uri") == [str(origin.join("/auth/google/callback"))],
                "Google authorization should use this staging origin's HTTPS callback")
        require(params.get("response_type") == ["code"] and params.get("code_challenge_method") == ["S256"]
                and params.get("state") and params.get("code_challenge"), "Google authorization should use state and PKCE")
        cancelled = client.get(origin.join("/auth/google/callback"), params={"error": "access_denied"})
        require(cancelled.status_code == 302 and cancelled.url.join(cancelled.headers.get("Location", "")) == login.url,
                "A cancelled Google authorization should return to sign-in")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="Staging HTTPS origin")
    parser.add_argument("--http-redirect-from", help="HTTP origin that should redirect to staging HTTPS")
    parser.add_argument("--google", action="store_true", help="Check the Google sign-in redirect and cancellation")
    parser.add_argument("--ca-file", help="CA bundle for a private staging certificate")
    args = parser.parse_args()
    try:
        origin = origin_url(args.origin, "https")
        http_origin = origin_url(args.http_redirect_from, "http") if args.http_redirect_from else None
        if http_origin and http_origin.host != origin.host:
            raise ValueError("The HTTP and HTTPS origins must use the same hostname")
        context = ssl.create_default_context(cafile=args.ca_file)
        with httpx.Client(verify=context, trust_env=False, timeout=10) as client:
            check_ingress(client, origin, http_origin=http_origin, google=args.google)
    except httpx.RequestError as error:
        parser.exit(1, f"Staging check failed: {type(error).__name__} reaching the staging origin\n")
    except (CheckFailed, ValueError, OSError, httpx.InvalidURL) as error:
        parser.exit(1, f"Staging check failed: {error}\n")
    print("Staging ingress passed over verified HTTPS" + (", including Google redirect and cancellation." if args.google else "."))


if __name__ == "__main__":
    main()
