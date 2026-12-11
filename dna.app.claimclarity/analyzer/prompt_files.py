from __future__ import annotations

import re
from pathlib import Path

PROMPTS_DIRECTORY = Path(__file__).resolve().parent / "prompts"
_PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")


def load_prompt(prompt_path_inside_prompts_directory: str) -> str:
    return (PROMPTS_DIRECTORY / prompt_path_inside_prompts_directory).read_text().strip()


def fill_prompt(prompt_path_inside_prompts_directory: str, **values_by_placeholder_name: str) -> str:
    text = load_prompt(prompt_path_inside_prompts_directory)
    fields = set(_PLACEHOLDER.findall(text))
    if fields != set(values_by_placeholder_name):
        raise ValueError(f"{prompt_path_inside_prompts_directory}: fields {sorted(fields)} but values for "
                         f"{sorted(values_by_placeholder_name)}")
    return _PLACEHOLDER.sub(lambda match: str(values_by_placeholder_name[match.group(1)]), text)
