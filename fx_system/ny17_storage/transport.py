"""Partitioned NY17 transport for the existing collection stages."""
import argparse
from collections import Counter
import json
import os
import tempfile
from time import monotonic
from pathlib import Path

from .git_generation import GitGeneration, GitReader
from .partition_store import PartitionStore
from .partition_budget import OBJECT_RESERVE

REF = "ny17-validation-collection"


def assert_directory(directory):
    p = Path(directory)
    if not p.is_absolute() or p.is_symlink():
        raise ValueError("absolute non-symlink archive directory required")
    if not p.exists():
        p.mkdir(mode=0o700, parents=True)
    if p.stat().st_mode & 0o077:
        raise ValueError("archive directory must be private")
    return p


def atomically_write(path, data):
    if path.is_symlink():
        raise ValueError("symlink archive file forbidden")
    fd, name = tempfile.mkstemp(prefix=".ny17-transport-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        os.chmod(path, 0o600)
        dfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        Path(name).unlink(missing_ok=True)


def install(store, transport, head):
    reader = GitReader(transport, head)
    partitions = reader.receipt["partitions"]
    if reader.receipt.get("schema") != 1 or len(reader.receipt["roots"]) > 3:
        raise ValueError("invalid generation manifest")
    observed = Counter()
    with store.publish(None):
        for number, usage in partitions:
            if type(number) is not int or number < 0 or not 0 <= usage <= store.limit:
                raise ValueError("invalid partition accounting")
            store.db.execute("INSERT OR REPLACE INTO partitions VALUES(?,?)", (number, usage))
        for key, path in reader.locations.items():
            partition = int(path.split("/")[1])
            if len(key) != 64 or any(char not in "0123456789abcdef" for char in key):
                raise ValueError("invalid object identity")
            directory = store.root / str(partition)
            directory.mkdir(exist_ok=True)
            payload = transport.git("show", head + ":" + path)
            observed[partition] += len(payload) + OBJECT_RESERVE
            (directory / key).write_bytes(payload)
            store.read(directory / key, key)
            store.db.execute("INSERT INTO objects VALUES(?,?)", (key, partition))
        if dict(observed) != {number: used for number, used in partitions if used}:
            raise ValueError("partition accounting does not match stored objects")
        for generation, key in reversed(reader.receipt["roots"]):
            store.advance(generation, key)


def restore(directory, store, transport):
    started = monotonic()
    head = transport.fetch()
    if head is None:
        raise ValueError("published NY17 archive is required")
    install(store, transport, head)
    atomically_write(directory / ".partitioned-base", head.encode())
    return {**receipt(store, "restored", head),
            "restore_elapsed_ms": round((monotonic()-started)*1000)}


def receipt(store, status, head):
    generation, root = store.roots()[0]
    if store.get(root).get("schema") != 2:
        raise ValueError("unsupported candidate format; expected pair-scoped roots")
    partitions = store.db.execute("SELECT id,used FROM partitions ORDER BY id").fetchall()
    active, used = max((number, size) for number, size in partitions if size or number == 0)
    count = store.db.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
    reserve = count * OBJECT_RESERVE
    return {"object_count": count, "reserved_bytes": reserve,
            "compressed_bytes": sum(size for _, size in partitions)-reserve,
            "partition_count": len(partitions), "status": status, "generation": generation, "generation_root_sha256": root,
            "restored_ref" if status == "restored" else "persisted_ref": head,
            "retained_bytes": used, "capacity_warning": used >= store.prepare,
            "active_partition": active, "partition_limit_bytes": store.limit,
            "remaining_partition_bytes": store.limit - used,
            "total_partition_bytes": sum(size for _, size in partitions),
            "prepared_next_partition": (active + 1, 0) in partitions}


def publish(directory, store, transport):
    expected = (directory / ".partitioned-base").read_text().strip() or None
    receipt(store, "persisted", expected)
    head = transport.publish(store, expected)
    return receipt(store, "unchanged" if expected == head else "persisted", head)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("restore", "publish"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--continuous", action="store_true", required=True)
    args = parser.parse_args()
    directory = assert_directory(args.directory)
    store = PartitionStore(directory / ".partition-store")
    transport = GitGeneration(Path.cwd(), branch=REF)
    operation = restore if args.operation == "restore" else publish
    print(json.dumps(operation(directory, store, transport), sort_keys=True))


if __name__ == "__main__":
    main()
