
## Release gate for 0123456789abcdef0123456789abcdef01234567

Refused: this commit may not be published.

- ok CI: success (run 11, https://github.com/octo/troubadour/actions/runs/11)
- **blocked** Security: no run reported for 0123456789ab (never started, or reported against another commit) - nothing reported it within 6 seconds of the release job asking (raise --missing-run-minutes / RELEASE_GATE_MISSING_RUN_MINUTES; see docs/generation-caps.md)
