"""Run python -m app.check_audio [recording_id] on the service host."""
import argparse
import os

from sqlalchemy import select

from .db import Session
from .models import Recording
from .storage import LocalStorage, StorageError, get_storage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rid", nargs="?")
    args = parser.parse_args()
    storage = get_storage()
    if not isinstance(storage, LocalStorage):
        parser.error("Only local disk storage is implemented")
    print(f"Audio directory: {storage.base_dir}")
    print(f"Explicit disk root: {os.getenv('AUDIO_DISK_ROOT') or 'unset'}")
    query = select(Recording.id, Recording.status, Recording.audio)
    if args.rid:
        query = query.where(Recording.id == args.rid)
    with Session() as session:
        for rid, status, key in session.execute(query):
            try:
                path = storage._resolve(key)
                with path.open("rb") as stream:
                    state = "readable" if stream.read(1) else "empty"
            except FileNotFoundError:
                state = "missing"
            except (OSError, StorageError) as exc:
                state = str(exc)
            print(f"{rid} {status} key={key!r} {state}")


if __name__ == "__main__":
    main()
