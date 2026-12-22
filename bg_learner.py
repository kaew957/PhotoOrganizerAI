import json
from pathlib import Path
from smart_search_helper import (
    UNMATCHED_FILE,
    online_translate_fallback,
    learn_alias,
)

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
        UNMATCHED_FILE.write_text(
            json.dumps(remaining, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass

if __name__ == "__main__":
    main()
