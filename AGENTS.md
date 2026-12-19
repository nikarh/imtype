# imtype

- Add dependencies with `cargo add`, never by typing versions.
- Conventional commits (`feat:`, `fix:`, `test:`, `docs:`, `refactor:`, `chore:`), one logical change each.
- Before committing: `mise run check` (fmt, clippy, unit tests, dependency audit) and, for anything that touches typing,
  `mise run e2e` (tests/e2e in a podman or docker container, a few seconds). It must pass several runs in a row.
- No sleeps in the daemon: wait for the compositor (a round trip) or the app (the input method's done event).
- Describe changes in general terms.
