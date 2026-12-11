# AGENTS.md

- Only comment when absolutely necessary. Default to no comment.
- Make the smallest diff that fully solves the task. No unrelated changes. Never duplicate code or hack around existing code to keep the diff small.
- Aggressively delete legacy code your change touches or replaces. Never keep old code around for backwards compatibility unless asked.
- Never weaken a type or a test to make something pass.
- Don't add error handling or fallbacks unless asked.
- No new dependencies without asking.
- Don't create docs, READMEs, or summary files nobody asked for.
- Keep commit messages under 200 characters. Never self-attribute (no co-author lines, "Generated with" footers, or agent names).
