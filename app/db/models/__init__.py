"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from app.db.models.api_key import ApiKey

__all__ = ["ApiKey"]
