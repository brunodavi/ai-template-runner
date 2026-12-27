```toml
extends = '../base.md'

[provider]
timeout = 600

[memory]
source = 'memory-notes.txt'
db = 'memory-timeout.db'
timeout = 600

[memory.notes]
```

---
You are a concise assistant. Ground every answer in the notes.
---

Relevant notes:
{memory.notes}

Answer the following question using only the notes: {question}
