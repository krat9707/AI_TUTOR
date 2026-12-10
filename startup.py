"""Legacy dependency check. Dependency installation must happen at build time."""

from importlib.util import find_spec


def ensure_packages() -> None:
    if find_spec("ddgs") is None:
        raise RuntimeError("Dependencies missing. Run poetry install before starting Axiom.")


if __name__ == "__main__":
    ensure_packages()
