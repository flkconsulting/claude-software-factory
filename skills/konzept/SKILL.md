---
name: konzept
description: Use when starting a new concept, called as /software-factory:konzept <topic> - brainstorming with questions one at a time, a concept with clickable drafts, a fresh reviewer, and only then the human's approval.
---

# Konzept

New concept: $ARGUMENTS

If no topic is given, ask for it in one sentence first.

1. Start with superpowers:brainstorming; ask the questions one at a time until the why is clear.
2. Write the concept with clickable drafts. If the concept has a user interface, follow the section "User interfaces" below.
3. Have it read by a fresh reviewer (a helper agent; model per the model-choice rule).
4. Only then ask the human for approval.

## User interfaces

- The skill `frontend-design` leads the design. It comes before house style guides and other design skills (for example `apfel`, `apple-design`): those supply facts such as building blocks, data and accessibility, but they do not narrow the variants.
- Build at least three clearly different variants as clickable drafts on real (made-up) data. One of them may stay close to the house style; the others take more freedom.
- Before showing the variants, check each draft against these six questions and fix every "no". They guide clarity, not style: they must not make the variants alike. If a "no" is deliberate, name it with the reason.
  1. Grouping: do fields and actions that belong together sit visibly together?
  2. Emphasis: does each view have exactly one highlighted main action?
  3. Effort: does the system do what it can (calculate, look up, carry over) instead of asking the user?
  4. Disclosure: is what is rarely needed tucked away, but easy to find?
  5. No manual: can a first-time user start right away, with help at the spot where it is needed?
  6. Defaults: are fields prefilled with the most common value where a wrong guess does no harm, and left empty where it would?
- Name per variant where it leaves the house style. The human picks one, several or none; what is picked becomes the new house rule.
- After the pick, add a line `Approved draft: <path>#<variant>` per screen to the concept, pointing to a draft file in the repository. Strands build against it and are accepted against it (draft and built side by side).

The model of the session is the human's choice (for example `/model <name>` before calling this skill); this skill does not switch it.
