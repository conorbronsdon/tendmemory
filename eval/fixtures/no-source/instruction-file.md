# Project notes for agents

These notes are the plain instruction-file arm of the no-source eval fixture.
They hold the same facts as the fixture's store, as of 2026-10-25, with no
memory tool and no maintenance step. A plain file has no review dates, so
nothing here ever stops being loaded.

- The staging database drops connections on Monday mornings, as observed on
  2026-10-12 and 2026-10-19.
- Before a release build, clear the CI dependency cache by hand, because the
  cache key ignores the lockfile (as of 2026-10-25).
- The owner prefers changelog entries written in the past tense.
