# Dispatch a release from a future tool

A future command can validate a package, stage the complete payload, archives and approvals through a commit or PR, then dispatch after the staging commit reaches `main`. Use a fine-grained token limited to `samlfitz2/tally-boxes` with **Actions: write** for dispatch and **Contents: write** for staging commits. When the tool opens a PR itself, opening that PR also requires the corresponding pull request permission. Keep the token in the invoking environment's secret store.

Send `POST /repos/samlfitz2/tally-boxes/actions/workflows/sign-and-publish.yml/dispatches` with `{"ref":"main","inputs":{"approval_reference":"<recorded-reference>"}}`, or use:

```sh
gh workflow run sign-and-publish.yml --repo samlfitz2/tally-boxes --ref main \
  -f approval_reference="<recorded-reference>"
gh run list --repo samlfitz2/tally-boxes --workflow sign-and-publish.yml --branch main --event workflow_dispatch
gh run watch <run-id> --repo samlfitz2/tally-boxes --exit-status
```

For REST polling, list workflow runs filtered by branch and event, identify the run by the staged commit SHA and dispatch time, then poll its status and conclusion by run ID. Confirm the live Pages catalog after the separate rebuild described in the README. The required reviewer on the `release` environment remains the human sign-off. A dispatch trigger or staging token cannot replace that approval. [GitHub Actions REST workflow endpoints](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)
