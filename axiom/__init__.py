"""Application factory. Importing Axiom's domain package does not initialize a web server."""


def create_app(config=None):
    from .asgi import create_asgi_app

    return create_asgi_app(config)
