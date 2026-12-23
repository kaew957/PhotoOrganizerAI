import json
import os
import tempfile
from pathlib import Path
from smart_search_helper import (
    UNMATCHED_FILE,
    online_translate_fallback,
    learn_alias,
)


def _atomic_write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            json.dump(data, tf, ensure_ascii=False, indent=2)
            tf.flush()
            os.fsync(tf.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

def main():
    if not UNMATCHED_FILE.exists():
        return
    try:
        queries = json.loads(UNMATCHED_FILE.read_text(encoding="utf-8"))
        if not isinstance(queries, list) or not queries:
            return
    except Exception:
        return

    remaining = []
    for q in queries:
        tr = online_translate_fallback(q, timeout=6.0)
        if tr:
            learn_alias(q, tr)
        else:
            remaining.append(q)

    try:
        _atomic_write_json(UNMATCHED_FILE, remaining)
    except Exception:
        pass

if __name__ == "__main__":
    main()
