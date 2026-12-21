from datetime import UTC, datetime

from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from .models import ShareLimits, UsageStats


def increment_counter(session: Session, counter: type[UsageStats] | type[ShareLimits], action_id: str, **values: str) -> None:
    statement = insert(counter).values(action_id=action_id, count=1, last_used_at=datetime.now(UTC), **values)
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[counter.action_id],
            set_={"count": counter.count + 1, "last_used_at": statement.excluded.last_used_at},
        )
    )
