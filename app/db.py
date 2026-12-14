import os, pathlib
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DATA = pathlib.Path(os.environ.get("DATA_DIR", "data")); (DATA / "audio").mkdir(parents=True, exist_ok=True)
URL = os.environ.get("DATABASE_URL") or f"sqlite:///{(DATA / 'meetnote.db').as_posix()}"
engine = create_engine(URL, connect_args={"check_same_thread": False} if URL.startswith("sqlite") else {})
Session = sessionmaker(engine, expire_on_commit=False)

class Base(DeclarativeBase): pass
