from fastapi import Depends
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.security import require_api_key


def db_session(db: Session = Depends(get_db)) -> Session:
    return db


# Route modules use both dependencies so API-key protection can be enabled with one setting.
protected = [Depends(require_api_key)]
