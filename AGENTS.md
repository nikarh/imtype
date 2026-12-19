# imtype

- Add dependencies with `cargo add`, never by typing versions.
- Conventional commits (`feat:`, `fix:`, `test:`, `docs:`, `refactor:`, `chore:`), one logical change each.
- Before committing: `mise run check` (fmt, clippy, unit tests) and, for anything that touches typing,
  `mise run lab` (tests/lab/run.sh in a headless sway). It must pass several runs in a row.
- No sleeps in the daemon: wait for the compositor (a round trip) or the app (the input method's done event).
- Describe changes in general terms.
