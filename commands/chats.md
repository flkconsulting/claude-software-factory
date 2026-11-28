---
description: Open the overview of all running Claude chats in the browser
---

# /software-factory:chats

Run exactly this command with the Bash tool:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/hooks/chat_state.py" --html
```

Then name the printed path in one sentence. On macOS the page opens in the browser by itself; elsewhere the user opens the path. If the chat overview is switched off (`chats.enabled` is false), say so and name the key `chats.enabled` in the software-factory config. If the command fails, show its error message.
