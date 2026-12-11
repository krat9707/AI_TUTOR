"""Resolve Vite build output for server-rendered pages."""

import json
from functools import lru_cache

from .config import ROOT

FRONTEND_DIR = ROOT / "static" / "frontend"


class FrontendUnavailable(Exception):
    """The requested entry is missing from the frontend build."""


@lru_cache
def frontend_entry(source):
    try:
        manifest = json.loads((FRONTEND_DIR / ".vite" / "manifest.json").read_text(encoding="utf-8"))
        entry = manifest[source]
        scripts = dict.fromkeys([source])
        styles = {}

        def include(chunk):
            for dependency in chunk.get("imports", []):
                if dependency not in scripts:
                    scripts[dependency] = None
                    include(manifest[dependency])
            styles.update(dict.fromkeys(chunk.get("css", [])))

        include(entry)
        script = entry["file"]
        imports = tuple(manifest[key]["file"] for key in scripts if key != source)
        if not all((FRONTEND_DIR / path).is_file() for path in (script, *imports, *styles)):
            raise FrontendUnavailable(source)
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        raise FrontendUnavailable(source) from error

    return {
        "script": f"frontend/{script}",
        "imports": tuple(f"frontend/{path}" for path in imports),
        "styles": tuple(f"frontend/{path}" for path in styles),
    }
