import os
import pathlib
import tempfile

from alembic import command
from alembic.config import Config

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["SECRET_KEY"] = "t" * 40

_BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
_alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
_alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
command.upgrade(_alembic_cfg, "head")
