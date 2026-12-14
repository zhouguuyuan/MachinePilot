Start the reply with `## Must fix`. Preserve the original review numbering. For each item, write `N. adopted — actual change` or `N. rejected — reason`; write none if there are no items. Follow with `## Nits`, preserving the original path:line and writing `- path:line adopted — change` or `- path:line rejected — reason` for each item, or none.

Next, add `## Design findings`. Write none if the feedback has no Open design findings; otherwise preserve each original ID as `D<r>.<n>. adopted — change` or `D<r>.<n>. rejected — reason`. Respond to other in-scope requests and state what was actually tested or not tested.

Finish with `## {{CHECKS_HEADING}}`, listing required checks that still need actual verification for the entire repaired PR, or none. Retain applicable earlier checks. Do not omit this section or treat listing a check as completing it. Use the actual baseline reference specified in the host base note; do not assume it is named origin/main.
