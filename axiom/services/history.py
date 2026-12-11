"""Read the metadata for a learner's History cards in one query."""

from sqlalchemy import func, select

from ..models import Interaction, StudySession

HISTORY_TYPES = frozenset({"youtube", "pdf", "topic", "audio", "text", "chat"})


def page_data(db, user, *, limit=None):
    study = StudySession
    message_count = (
        select(func.count())
        .select_from(Interaction)
        .where(Interaction.session_id == study.id)
        .scalar_subquery()
    )
    preview = (func.substr(study.raw_text, 1, 80).label("excerpt"), study.youtube_id) if limit else ()
    rows = db.execute(
        select(study.sid, study.content_type, study.video_title, study.topic, study.category,
               study.knowledge_lvl, study.created_at, message_count.label("message_count"), *preview)
        .where(study.user_id == user.id)
        .order_by(study.created_at.desc().nulls_last(), study.id.desc()).limit(limit)
    )
    return {
        "user": {"name": user.full_name or user.username, "email": user.email or "Student"},
        "spaces": [{
            **({"excerpt": row.excerpt or "", "videoId": row.youtube_id or ""} if limit else {}),
            "id": row.sid,
            "type": row.content_type if row.content_type in HISTORY_TYPES else "topic",
            "title": row.video_title or row.topic or "Untitled Space",
            "category": row.category or "",
            "level": row.knowledge_lvl or "",
            "date": row.created_at.strftime("%b %d, %Y") if row.created_at else "Unknown date",
            "messageCount": row.message_count,
        } for row in rows],
    }
