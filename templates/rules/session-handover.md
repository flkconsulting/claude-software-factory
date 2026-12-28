# Session handover on a long history

Applies in all projects. Every step re-reads the whole history so far, so very long sessions become disproportionately expensive.

The plugin's context-load hook reports once per session per threshold (a "context load ... threshold N" note appears in the context):

- **First threshold (default 150,000 tokens):** as soon as the current topic is finished, write a handover and explicitly suggest to the user, at the end of the reply, to close the session and begin a new one.
- **Second threshold (default 300,000 tokens):** immediately - answer the prompt, then write the handover and suggest the switch at the end of this reply.
- **While helper agents run:** the first note waits until they are done; the second one names them (see "Helper agents first").
- **Without a note:** at a natural break (a larger topic is done and the next has nothing to do with it), suggest the switch as well.

The suggestion is its own, clearly visible line, e.g. "**Good time for a new session** - history about N tokens, handover is in ...". Do not repeat it if the user wants to continue.

**Handover is the rule, `/compact` the exception:** write a handover and suggest a new session. Suggest `/compact` instead only when you are in the middle of one task that cannot be cut cleanly (e.g. a running debugging session), with a note on what to keep (e.g. `/compact keep commit hashes, the user's approvals verbatim and open points`). Reason: a measurement on 09.12.2026 brought `/compact` from about 102,000 to 82,000 tokens in about 30 seconds, while a new session after a handover started at 63,000 (the base load); the `/compact` summary also lives only in this session and is written automatically, so details can drop out unnoticed, whereas a handover is durable, readable by others and checked.

**Handover beforehand:** state, open points, reminders/scheduled tasks (which live only in the session), and where the new session picks up - in the project's handover file (if present), otherwise in the project's memory note. The suggestion names the location.

**Helper agents first:** helper agents belong to their session and break off when it is closed, and their results are missing from the handover. While one is running, write no handover, suggest no switch and give no start sentence, not even with "do not close yet"; one line is enough: "The switch comes once <task> is done." Start no new ones shortly before. The handover follows when all have finished and their results are checked in.

**Start sentence for the new session:** every suggestion ends with a ready-made sentence to paste into the new session, as its own code block. The sentence names where the state is (file and section), what to begin with, and what the new session does not see by itself (e.g. files only in the old session's working folder, open PRs). First verify that everything named really is in the file; transfer content from the session's working folder there beforehand.

**Sessions without a human** (terminal-multiplexer strands, orchestration): at the second threshold, after the next completed step secure the state, note "restart recommended (context about N tokens)" in the report/status board; the requester restarts it with the same start file.

**Why:** Sessions with hundreds of thousands of tokens of history cost more per step than any model choice, because each step re-reads everything; a clean handover into a fresh session keeps cost down without losing state.
