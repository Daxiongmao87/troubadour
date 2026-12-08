
## Release gate for 9d1207be387b86b1d1f8a35448d9906b617a4d61

Published: CI, Security succeeded on this commit.

- ok CI: run 47579258136 concluded failure, every failing job accepted by the known-failures file
- ok Security: run 47579258204 concluded failure, every failing job accepted by the known-failures file
- CI: job "CI ok" accepted as a known failure - CI ok is red while the suites above fail (https://github.com/Daxiongmao87/troubadour/issues/77, listed in the known-failures file)
- CI: job "tests (browser)" accepted as a known failure - test_proactive_ui fails on main (https://github.com/Daxiongmao87/troubadour/issues/77, listed in the known-failures file)
- CI: job "tests (no browser)" accepted as a known failure - main fails these suites today (https://github.com/Daxiongmao87/troubadour/issues/77, listed in the known-failures file)
- Security: job "static analysis" accepted as a known failure - Bandit B108 and B608 on main (https://github.com/Daxiongmao87/troubadour/issues/77, listed in the known-failures file)
