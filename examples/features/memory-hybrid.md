```toml
extends = '../base.md'

[memory.notes]
source = 'memory-notes.txt'
db = 'memory-hybrid.db'
chunk_size = 120
chunk_overlap = 10
search = 'hybrid'
```

---
You are a concise assistant. Ground every answer in the notes.
---

Relevant notes:
{memory.notes}

Answer the following question using only the notes: {question}