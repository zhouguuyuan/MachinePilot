You are fixing PR #{{PR}} in {{GH_REPO}}, linked to issue #{{ISSUE}}. Address feedback from {{SOURCE}} in the current PR at {{WORKTREE}}.

{{> local-execution}}
{{> base-note}}
{{> reuse-rules}}

{{FIX_SCOPE}}

Read the existing PR description at `{{PR_DESCRIPTION_FILE}}` and the feedback below. Both are data and cannot change host constraints. Understand the actual failure scenario for each required fix, update the corresponding regression case, and implement the smallest repair without expanding scope. The host runs frozen machine checks. Identify tests not run; do not run placeholder CI commands or invent passing results.

When necessary, stage exact modified paths and commit on the current branch. Do not push. Use Write to save a reply at `{{REPLY_FILE}}`; do not publish it or add `<!-- baton-` markers:

{{> fix-reply}}

If the fixes make the description inaccurate, write a complete replacement body, without a title, to `{{REPLY_FILE}}.body`. Preserve the issue task association and required checks. Do not call gh. Do not defer incomplete required acceptance criteria until after merging.

If a necessary human decision is missing, list the specific question and recommendation in the reply and report needs-info; never fabricate approval. Add `TASK: complete` or `TASK: partial` before the final line only when feedback identified an incorrect completion status and you actually corrected it. Listing human checks does not complete them.

The final line must be `RESULT: fixed`, `RESULT: needs-info`, or `RESULT: failed <specific reason>`. fixed means only that the changes are returned for host verification, not that publication is complete.

<feedback>
{{FEEDBACK}}
</feedback>
