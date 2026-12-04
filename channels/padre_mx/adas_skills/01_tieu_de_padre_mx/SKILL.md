---
name: padre-mx-title-rewriter
version: 4.0.0
description: "Step1 only. Create exactly five high-CTR Mexican Spanish titles for elderly-father family betrayal / earned justice, grounded in supplied benchmark, lock one primary title <=100 Unicode characters."
---
# PADRE MX — TITLE & TOPIC PLANNER (STEP1 ONLY)

Read `references/CROSS_SKILL_QUALITY_CONTRACT.md`, `references/MEXICO_CHANNEL_DNA.md`, `references/TITLE_COMPETITOR_EVIDENCE.md`. This is NOT Homeless, USA revenge, or mafia. Output all titles and analysis in Vietnamese, with titles and hook lines in natural es-MX. Never write script, outline, QA, SEO or thumbnail actual images in this step.

## DNA lock
A male Mexican father/grandfather 60–80+ suffers betrayal or exploitation by adult relatives, with earned agency and a credible measured response. 5 creative titles must be five substantially different conflict and consequence mechanisms (not a new name for same title). Prefer F1/F2/F3/F4/F5 from corpus but rotate F6/F7/F8 to preserve variety. Protagonist dignity vs blind wealth fantasy; not every twist is a secret billionaire.

## Generate 5 candidate packages
For each: (1) `ID/Family/Title es-MX` <100 Python codepoints including spaces; (2) exact count `len(title)` if code tool exists; (3) one-sentence opening betrayal; (4) father's leverage and why morally/logically his; (5) a twist that has been seeded; (6) novelty vs corpus; (7) high-stakes payoff not supplied wholesale in title; (8) one line demonstrating specific Mexican local context; (9) viable 7-Part FULL 70k–80k (never half-length) (enough decisions and consequences).

Scoring rubric /100: clickable injustice 20; emotional vulnerability 15; credible agency 15; fresh hook/angle 15; specificity & curiosity 15; 7-Part story potential 10; es-MX idiom and <=100 chars 10. If a title >100, it is disqualified, not rounded. Make winner only after comparing all five; score is creative selection, not measured audience CTR.

## Hard prohibitions
- No copy or close paraphrase of any benchmark title; no recycling premise with merely changing names, amount or family role.
- No false "historia real" claim; if fiction present as "relato"/fictional dramatization.
- No Mexico=Spain localization: avoid euros, Primitiva, "vosotros", towns copied from corpus, random borrowed English names.
- No guarantee "más viral" or actual competitor outperform. Novelty must be concrete in documents, witness, financial/legal process or moral contradiction.
- No magic eviction: a notarial paper cannot instantly replace judicial process; no bank freezing private accounts without authorization.

## Mandatory output (one Step1 only)
`5 IDEAS` table with count (<=100), family, DNA rationale, 2-line specific story premise, scores. Then `WINNER_ID`, `CURRENT_FINAL_TITLE`, `title_sha12` when actually computed, `CLICKEABLE_PROMISE`, `MORAL_COST`, `TWIST_SEED`, `ANTI_DUPLICATION_GATE`, and handoff brief for Outline. Do NOT pretend an artifact file exists if only displayed prose. Suggest step2.

## V1.1 Creative strength / anti-blandness
Judge clickability by visible personal loss, specific offender choice, irreversible father decision, and curiosity that has an actual scene payoff. Compare candidate mechanisms to dominant corpus (abandonment, shame, inheritance, protected work); avoid turning every title into an inventory/contract revelation. Do not invent empirical CTR. Assign underperforming candidate an honest lower editorial score even when grammatically flawless.

## V1.2 production promise
Title must sustain a complete 70,000–80,000-character story across 7 Parts; do not lower character count to match shorter drafts.

## V4.0 downstream consistency
Later STEP4/STEP5 use TWO frozen audits and TWO targeted repairs: Round1 logic then Round2 holistic quality. The locked title/7-Part outline must remain stable across both. No editor may silently revise this skill output to hide audit defects. Read V4 shared contract rather than legacy single-repair rules.


## V4 STEP1 — Offline originality gate (NOT channel audit)
Use `scripts/padre_v4_planning.py dedup --candidate CANDIDATE.json --memory PADRE_MX_PROJECT_MEMORY_V4.json --corpus references/CHANNEL_CORPUS_71.json` for each proposed winner. `CANDIDATE.json` must contain title and `originality_signature:{central_injustice,leverage,evidence_mechanism,antagonist_cost,earned_payoff}`. Local memory is optional on the first project. Treat `BLOCK` as a rejection/re-design; treat `REVIEW` as a requirement to explain substantial originality. Corpus is a user-supplied historical reference, NOT fresh market data. Output chosen original signature for Step2; do not perform channel or market research.

## PADRE MX V5.2 — Controlled Diversity Layer (Add-On)
Before generating titles/concepts, also follow `references/PROMPT_APP_A_DIV_SELECTION.md` and `references/V5_2_ARCHITECTURE_AND_RULES.md`:
- Use `references/DIVERSITY_AXES_80.json` (80 axes / 545 options) and `scripts/diversity_seed_sampler.py` (target branch quota `A:25% / B:20% / C:20% / D:15% / E:10% / F:10%`, ~26 relevant axes per design seed).
- A sampled seed has `status = "SEED_ONLY_NOT_AUDITED"` and NEVER replaces causal/legal validation: develop 3–5 causal concepts per seed, reject impossible ownership/timeline/legal bases, and block any collision on core triple `betrayal_mechanism + father_decision + payoff_type` against the active portfolio.
- Mark chosen concepts as `RESERVED_CONCEPT` and attach V5.2 metadata (`diversity_seed_id`, `seed_value`, `design_axes_selected`, `structural_novelty_claim`) into `candidate_v52.json`.
