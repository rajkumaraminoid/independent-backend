import os
import pathlib
import tempfile

from alembic import command
from alembic.config import Config

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ.pop("DATABASE_URL", None)
os.environ.pop("AUDIO_DISK_ROOT", None)
os.environ.pop("RECOVER_INTERRUPTED_PROCESSING", None)
os.environ["STORAGE_BACKEND"] = "local"
os.environ["SECRET_KEY"] = "t" * 40

_BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
_alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
_alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
command.upgrade(_alembic_cfg, "head")
