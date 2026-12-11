# Prompts

Every prompt the model sees is a markdown file here. Python (`analyzer/prompt_files.py`) only loads and assembles them.
A file may hold `{{placeholder}}` fields; `fill_prompt` raises when the file's fields and the supplied values differ.

| Folder | Holds |
|---|---|
| `agent/` | The strands agent. `system_prompt.md` is the layout; the rule blocks it names (`role.md`, `tool_rules.md`, `safety_rules.md`, `procedure.md`, `clarify.md`, `reply.md`, `follow_up.md`, `table.md`, `why.md`, `result_limits.md`, `chart.md`) and `cli.md` (the command list) fill it. Also here: `finish_now.md`, `answer_style_*.md` (regenerate), and `tool_result_*.md` (notes the agent reads in tool results). |
| `gates/` | The side-model prompts: `acknowledgment.md`, `clarify_gate.md`, `prior_result_gate.md`. `clarify_message.md` assembles the scope/measurement check's user message. |
| `shared/` | `business_definitions.md`, used by the agent and the clarify gate. `tenant_context.md` supplies verified customer identity in every model's system instructions; `tenant_refusal.md`, `tenant_unclear.md` and `tenant_check_failed.md` supply server-written scope responses. |
