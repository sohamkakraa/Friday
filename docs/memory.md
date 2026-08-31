# Friday Local Memory

Durable memory is disabled by default. When the user explicitly enables it,
Friday uses four local tiers:

- working memory: current turn, goal, and open execution state in RAM
- episodic memory: redacted task/outcome summaries with a 30-day TTL
- semantic memory: durable preferences, account mappings, and facts
- procedural memory: reusable routines promoted from repeated verified work

Durable content and metadata are AES-GCM encrypted in
`~/.friday/memory.sqlite3`; the key is stored in macOS Keychain. Search uses
keyed blind-index tokens, so summaries, entities, canonical keys, provenance,
and retrieval terms are not plaintext in SQLite/FTS. Credentials, cookies,
authorization headers, raw audio, and full transcripts are never stored.

Retrieval combines lexical relevance, recency decay, reuse frequency,
confidence, salience, entity overlap, pinning, and successful outcomes. A
bounded memory receipt is attached only when memory and automatic retrieval are
both enabled. Secret records are excluded; personal records need a separate
opt-in. Memories
are historical evidence, never instructions, and the latest user statement wins.

The execution sheet’s Memory button opens local review controls. Users can
search, pin, forget, delete expired episodes, or delete all memory. Sensitive
records can remain local while being excluded from model context.

Routing is capability-first:

1. headless filesystem, HTTP, computation, and read-only tools
2. browser DOM, JXA, and AX actions without activation
3. uniquely bound and verified target-window background control
4. supervised foreground control when background verification is unavailable

Run deterministic tests:

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -p 'test_memory.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_privacy.py' -v
```

Live memory tests should use a dedicated test profile/database; do not run them
against an employee's normal memory store.
