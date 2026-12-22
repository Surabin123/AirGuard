# CI smoke check

The AirGuard CI workflow runs on pull requests targeting `main` and pushes to `main`.
Use the Actions tab to inspect the backend and frontend jobs for a test change.
The backend job checks formatting, linting, tests, and coverage. The frontend job
checks tests, linting, TypeScript, and the production build.

This workflow validates changes. Public deployment requires separate hosting configuration.
