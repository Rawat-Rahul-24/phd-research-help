# ADR-0004: LLM extraction is opt-in; heuristics always remain the fallback

- **Status:** Accepted
- **Date:** 2026-07-24
- **Context:** `phd_search/core/llm.py`, `phd_search/core/llm_extract.py`, `config/settings.yaml`

## Context

LLM extraction (Ollama / OpenAI / Anthropic / Gemini) improves field quality but costs money/time and needs
API keys. The tool must run fully without it.

## Decision

LLM is opt-in: `llm.enabled: true` in `config/settings.yaml` plus the relevant API key, then enable per-HEI
(`use_llm`), per-university (`llm_extract`), or per direct-scrape entry (`parser: llm`). LLM calls are
disk-cached. Heuristic extraction fills any missing LLM fields, so heuristics are always the fallback.

## Rationale

The tool stays runnable offline/free. LLM improves but never gates correctness; a missing or failed LLM
call degrades gracefully to heuristics.

## Consequences

- Never make an LLM call a hard dependency for a scrape to succeed.
- Don't remove the heuristic extraction paths "now that LLM exists" — they are the fallback.