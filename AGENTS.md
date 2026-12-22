# Job_Runner pull requests

Follow [the parallel work guide](docs/PARALLEL_WORK.md#current-workflow).
Use `make worktree NAME=<short-name> BRANCH=<branch-name>` for new work.
Keep related changes in one PR with one owner for shared files. Avoid routine
rebases when main advances. Run `make gate-0` before pushing and use
auto-merge only for reviewed changes authorized for merge.
