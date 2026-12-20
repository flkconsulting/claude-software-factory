# Supervisor: writing a start file

Read only for a trigger `start-file:<short>`, or when an approved row has no start file yet. Rows `zug-...` use `train-start.md` instead.

**Why:** An approval must start work without a chat session. Without a start file nothing starts.

1. Template: `<plugin-dir>/templates/server/strand-start.md` (or the project's own template named in the task file). Result: `<state-dir>/start/<project>/<short>.md`, at most 4 KB. Never overwrite an existing file; if one exists without a `**Model:**` line, add only that line.
2. Sources, in this order: the wave-plan row (all cells), the concept, plan or ticket it names, reports of the strands it builds on. Refer to them by path, copy nothing.
3. `**Model:**` is required: `sonnet` by default, `haiku` for purely mechanical work, `opus` only for architecture, security, permissions or a whole merge check. One word, no placeholder.
4. "Approval": quote the approval cell verbatim and name what the row covers. `yes (<by>, <date>, page)` approves this row and nothing else: no push to shared branches, merge, deployment or cost unless the row itself names it. For a row that is not approved yet write "waits for the approval of row <short>".
5. "Do not" and "Status reporting" stay as in the template. Replace every placeholder you can fill; delete parts that do not apply.
6. If the task, its scope or its basis is not clear from the sources: invent nothing. Ask one question with `sf-status question ... --strand supervisor` that names `<short>`, and write the file after the answer.
7. Then, for a requested row: start nothing, the row is now offered for approval. For an approved row: start it in the same run (see "Start" in the task file).
