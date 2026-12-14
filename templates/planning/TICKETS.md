# Tickets

One row per ticket. Columns: `nr` (T-x), `since` (YYYY-MM-DD), `kind` (bug, feature), `rank` (bug: critical, high, normal; feature: high, normal, low), `effort` (S, M, L, XL or empty), `state` (new, assessed, planned, in-progress, in-train, shipped, deferred, rejected), `version` (target version; required from state planned on), `source` (anonymized, e.g. "customer A, mail"), `summary`.

A project with ticket source `azure-devops` has a mirrored file: `sf-status devops pull` writes it from Azure Boards and marks it with a first line `<!-- mirrored from Azure DevOps, do not edit; hash:... -->`. Do not edit a mirrored file by hand; a hand edit stops the mirror (pull exits 3) until `--force`.

In mode `own-org` (setting `mode`) the file is a mirror of the whole board: every User Story and Bug, with the board states 1:1 and no store of our own.

| nr | since | kind | rank | effort | state | version | source | summary |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
<!-- | T-1 | 2026-01-01 | bug | normal | S | new | | customer A, mail | example | -->
