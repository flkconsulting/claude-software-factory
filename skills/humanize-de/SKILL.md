---
name: humanize-de
description: Use when German text (website, LinkedIn post, cover letter, documentation for people) "klingt nach KI", needs to be "entkitscht" or written "menschlicher", or when asked to humanize German marketing, website or LinkedIn text - removes typical AI traces with few targeted edits and leaves the author's text otherwise untouched.
---

# Humanize German text

Remove AI traces from German text with the fewest edits possible. The text stays the author's text; a clean text comes back unchanged.

Not for: English text, evading AI detectors, fact checking (facts are only left unchanged). Legal or contractual text: only patterns G1 and G11.

## Recipe

1. **Fix the register.** Note text type, form of address (Sie/du) and speaker (wir/ich). All three stay as they are.
2. **Search only the patterns below.** Note every hit with its pattern code. No other criterion counts; "could be said better" is not a hit.
3. **Threshold.** 0-2 hits: return the text unchanged, verdict "sauber", hits only as a note.
4. **Otherwise make the smallest edit** that resolves the pattern, per hit. A sentence that carries no pattern stays word for word.
5. **Check.** Facts, numbers, names, UI labels, placeholders, image lines, links and order are unchanged. Number of edits is about the number of hits.
6. **Output exactly as in the contract below.**
7. Change the user's file only if asked; otherwise deliver a proposal.

## Untouchable

- Slogan, claim, brand line, product and feature names.
- Headings (exception: a dash or a colon series in them, G1/G10).
- Lists of steps, functions or platforms stay lists; never turn them into running text.
- At most one pointed sentence per text (hook, antithesis, mirror) stays if it opens the text or sits in a heading. Name it in the questions, do not change it.
- Do not add words, do not shift meaning (for example "mainly" to "only"), do not swap synonyms without a pattern.

## Patterns

| Code | Detection | Resolution |
| --- | --- | --- |
| G1 | Dash used as sentence connector. Count each dash in running text only (not in headings, image or placeholder lines). A hit when the text has more than 3, or a paragraph more than one | Period, comma or colon; at most one dash per paragraph stays |
| G2 | Fake candour as opener: "Ehrlich gesagt:", "Mal ehrlich:", "Um ehrlich zu sein", "Hand aufs Herz" | State the point directly |
| G3 | Announcement without content: a sentence like "Jetzt ist es so weit.", "Hier kommt ...", "Lassen Sie uns ...", or a lead-in ending in a colon that only announces the next sentence ("Die Idee dahinter ist einfach:", "Die Idee bleibt dieselbe:", "Und das Beste:") | Delete the announcement; the next sentence carries |
| G4 | Repeats the heading or the lead-in | Delete the repeat |
| G5 | Piled-up antithesis: "nicht X, sondern Y", "X, keine Y", "nicht nur ... sondern auch"; from the second in the text on | State positively |
| G6 | Fragment series as its own sentence: "Wartungen, Pruefberichte, Meldungen." | Merge into the sentence before ("..., etwa A, B und C.") |
| G7 | Light-verb constructions, nominal style: "einen Ausblick geben", "zur Verfuegung stellen", "eine Pruefung durchfuehren" | The plain verb: "ankuendigen", "bieten", "pruefen" |
| G8 | Stock phrases and ad words: "kommt ins Spiel", "nahtlos", "im Handumdrehen", "spielend leicht", "Mehrwert", "ganzheitlich", "massgeschneidert", "Game-Changer", "auf das naechste Level", "in der heutigen schnelllebigen Zeit" | Say it concretely or delete |
| G9 | Register break: "man" next to "Sie" in the same section (a section is the text under one heading; the text before the first heading is one section) | Use "Sie" |
| G10 | Colon headings in series: two or more built like "X: Y" | Rebuild from the second on |
| G11 | English typography: straight quotes, em dash without spaces, Title Case headings, emojis as bullets | German quotes, en dash with spaces, sentence case, plain bullets |
| G12 | Unsupported superlatives: "revolutionaer", "bahnbrechend", "einzigartig", "entscheidend", "zentral" (evaluative) | Delete or give the evidence |

Before/after pairs for every pattern are in `examples.md` (next to this file). Read it when a resolution is not obvious.

## Output contract

Exactly these parts, in this order:

1. Verdict line: `N Fundstellen, M Aenderungen - sauber | ueberarbeitet`
2. The text (unchanged if "sauber", revised otherwise).
3. Table `Muster | vorher | nachher`, one row per edit; for "sauber" the hits as a note without "nachher".
4. Questions about what was left on purpose (hook, claim, positioning sentence), only if a pattern sits in it.

Verdict line and table headers stay in German, the answer goes to the user in German. Write all German output with real umlauts and sharp s; the ae/oe/ue spelling in this file and in `examples.md` is only a constraint of this repository.

## Rules

- Smallest edit that resolves the pattern; never rewrite a paragraph for one hit.
- Pattern hit inside an untouchable element: do not edit, ask.
- Never merge a list into prose, never drop a closing claim, never reword a heading.
- Edits beyond the hits are a defect, even if the result reads better.

**Why:** Without a recipe, models rewrite 30 spots per text, mostly synonym swaps unrelated to AI traces, strip the claim and shift meanings. A threshold and a hit-per-edit rule keep the author's voice.
