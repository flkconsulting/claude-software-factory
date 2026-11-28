---
description: Open the overview of all running Claude chats in the browser
---

# /software-factory:chats

Run exactly this command with the Bash tool:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/hooks/chat_state.py" --html
```

Then name the printed path in one sentence. The page opens in the default browser; if that fails, the user opens the printed path. If the page shows no chats although chats are running, add a hint: the chat overview is off by default; the key `chats.enabled` in `~/.claude/software-factory.json` switches it on and it takes effect in new sessions. If the command fails, show its error message.
