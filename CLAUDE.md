# CLAUDE.md - Intake Agent

First agent of a multi-agent supply chain system. Each agent carries an
explicit autonomy level. Generic build, synthetic data only, no
client-specific logic ever.

## Hard rules
- Run `python eval_harness.py --graph` after every change. A task is not
  done unless SHIP GATE: PASS. Never lower the floors to pass.
- Files in eval/ are FROZEN. Never edit, regenerate, or "fix" them. The
  manifest hash check failing means you broke this rule.
- Classification and validation logic stays in plain testable functions
  (classifier.py, extractor.py). LangGraph orchestrates; it does not think.
  No business logic inside prompts or graph nodes.
- Validation flags, never fixes. Abstention beats a defended guess.
- Nothing reaches submitted state without the human gate. The review
  interrupt is a permanent feature, not scaffolding.
- The boundary lane keeps human review indefinitely by design (decision
  ceiling). Do not build automation that bypasses it.
- No em-dashes in any document or docstring. Arial in any generated doc.

## Architecture
- graph.py: LangGraph orchestration, typed state = schema contract,
  checkpointer = action ledger (SQLite dev, Postgres prod, same interface)
- pipeline.py: legacy runner, kept for eval comparison
- classifier.py / extractor.py: all decision logic, plain functions
- eval_build.py / eval_harness.py: frozen eval set and ship gate
- review_app.py: Streamlit human review (to be wired to graph threads)
- demo_graph.py: containment demonstrations (stop, ledger, escalation)

## Workflow
- Small commits after each green eval gate
- venv/, __pycache__/, data/staged*/, data/*.db stay untracked
- Pin dependency versions; LangGraph moves fast

## Current priorities
1. Wire review_app.py to resume graph threads instead of reading CSVs
2. Adversarial eval cases: values rounded across tier boundaries, unit-less
   headers, conflicting duplicate SKUs (extend eval set with version bump,
   new manifest, documented)
3. Postgres checkpointer behind a config flag
