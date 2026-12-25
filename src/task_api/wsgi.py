"""What Gunicorn loads. For development: flask --app task_api.wsgi run --port 8000"""

from .app import create_app
from .config import Settings
from .logs import configure_logging

settings = Settings()
configure_logging(settings.log_level)
app = create_app(settings)
