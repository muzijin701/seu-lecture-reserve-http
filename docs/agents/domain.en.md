# Domain Documentation Guide

[简体中文](domain.md) · [Documentation index](../README.en.md) · [Project conventions](../../AGENTS.md)

This repository uses a single-context domain layout. Before exploring code or changing behavior, read [GLOSSARY.en.md](../../GLOSSARY.en.md), [Requirements](../requirements.en.md), [Query strategy](../thread-query-strategy.en.md), and relevant [ADRs](../adr/). Use canonical terms consistently across issues, proposals, tests, and docs.

## Ownership and maintenance

- `GLOSSARY.en.md` defines canonical terms and avoided synonyms without implementation details. Business rules belong in `docs/requirements.en.md`, threading and retry budgets in `docs/thread-query-strategy.en.md`, user configuration and troubleshooting in `docs/user-guide.en.md`, and console deployment/backups in `docs/web.en.md`.
- Update the glossary or add an ADR only when stable concepts or hard-to-reverse trade-offs crystallize. Call out conflicts with existing ADRs explicitly instead of silently overriding them.
- Edit the owning document directly and keep Chinese `.md` and English `.en.md` counterparts in sync for core docs.

## Live evidence

- Check [Validation status](../acceptance/validation-status.en.md) first when investigating live opening issues, and separate observed university responses from app state and hypotheses.
- Offline tests and controlled probes do not prove live peak-opening behavior. New branches, waits, or guards need observable evidence; keep conclusions unverified when evidence is missing.
- Keep raw responses and personal data in private data directories only. Public docs carry redacted conclusions with version and scope limits, without rewriting historical records as current validation.
