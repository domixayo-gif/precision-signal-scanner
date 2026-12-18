"""Version-aware publication of the scanner signal journal to daily shared shards."""
def publish_shards(journal, day_stores):
    """Merge each remote shard before publishing; never overwrite a shard changed since it was read."""
    reads = []
    try:
        # Persist locally first so a temporary GitHub outage cannot discard new in-memory signals.
        journal.save()
        for day, store in day_stores:
            if store is None:
                continue
            loader = getattr(store, "load_with_version", None)
            if callable(loader):
                remote, version = loader()
                versioned = True
            else:
                remote, version, versioned = store.load(), None, False
            journal.merge_remote(remote)
            reads.append((day, store, version, versioned))
        # Keep the union of local and remote rows durable before attempting remote writes.
        journal.save()
        for day, store, version, versioned in reads:
            snapshot = journal.snapshot(day)
            if not snapshot["rows"] and not snapshot.get("pending") and not snapshot.get("decisions"):
                continue
            if versioned:
                store.save(snapshot, expected_sha=version)
            else:
                store.save(snapshot)
    except Exception:
        lock = getattr(journal, "_lock", None)
        if lock is None:
            journal._mark_dirty()
        else:
            with lock:
                journal._mark_dirty()
        raise
    return True
