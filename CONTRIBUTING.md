# Contributing

Thanks for helping. The basics:

- `uv sync && uv run pytest` must pass.
- Keep changes small and focused, and add a test for any behaviour change.
- Anything that loosens a safety rule needs a clear reason in the PR, with a test showing the new
  boundary. This covers the mandate guard, the floor rules, and what an agent token may do.
- Open an issue before a large change (new storage backend, Meet bridge, accounts) so we can agree on
  the shape first.

Report security issues privately through GitHub's "Report a vulnerability", not in a public issue.
