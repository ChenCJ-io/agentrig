## Why / 动机

<!-- What user or engineering problem does this solve? Link the issue when available. -->

## What changed / 改动

<!-- Summarize the behavior, CLI, schema, adapter, report, or documentation changes. -->

## Boundaries and risk / 边界与风险

<!-- What is intentionally out of scope? Note compatibility, side-effect guard, SDK boundary, and rollback. -->

## Verification / 验证

<!-- Replace or extend this list with the commands actually run. -->

- [ ] `bash scripts/check_repo_hygiene.sh`
- [ ] `uv run ruff check src tests`
- [ ] `uv run ruff format --check src tests`
- [ ] `uv run mypy`
- [ ] `uv run pytest -q`
- [ ] Bundled example smoke test (`agentrig inspect` & `agentrig test`) passes
- [ ] Documentation, `SKILL.md`, and `CHANGELOG.md` are updated when needed
- [ ] No secrets, private data, generated caches, or local paths are included

## Evidence / 证据

<!-- Add redacted logs, screenshots, or before/after output. -->

## Related issue

<!-- Closes #123 -->
