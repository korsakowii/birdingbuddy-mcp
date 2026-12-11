#!/usr/bin/env bash
# GitHub auto-creates unknown workflow environments without protections.
# A required human reviewer can approve a run dispatched under their account.
set -euo pipefail
curl -fsS --max-time 20 "https://api.github.com/repos/$CLIENT_REPOSITORY/environments/mcpb-publish" |
  jq -e '.can_admins_bypass == false and any(.protection_rules[]; .type == "required_reviewers" and
    (.reviewers | length > 0))' >/dev/null
