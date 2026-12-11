"""Document annotation persistence."""

import json

from .errors import ServiceError


def read_annotations(study):
    try:
        annotations = json.loads(study.annotations_json or "[]")
    except (ValueError, TypeError):
        annotations = []
    return {"ok": True, "annotations": annotations if isinstance(annotations, list) else []}


def save_annotations(db, study, data):
    if not isinstance(data, dict) or not isinstance(data.get("annotations", []), list):
        raise ServiceError("Invalid annotations")
    study.annotations_json = json.dumps(data.get("annotations", []))
    db.commit()
    return {"ok": True}
