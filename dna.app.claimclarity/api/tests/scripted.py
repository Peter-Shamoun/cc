from __future__ import annotations

import asyncio
import json
import shlex
from dataclasses import dataclass, field

from strands.models import Model

from analyzer.strands_agent import COMMAND_TOOL_NAME
from api.strands_analyzer import AnalyzerSettings, StrandsAnalyzer


@dataclass
class ScriptedTurn:
    tool_calls: list[tuple[str, dict]] = field(default_factory=list)
    text: str = ""


class ScriptedModel(Model):
    def __init__(self, turns: list[ScriptedTurn], seconds_per_turn: float = 0.0):
        self.turns = list(turns)
        self.seconds_per_turn = seconds_per_turn
        self.config: dict = {}

    def update_config(self, **model_config) -> None:
        self.config.update(model_config)

    def get_config(self) -> dict:
        return self.config

    def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError("a scripted model replays tool calls; it has no structured output")

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        if not self.turns:
            raise AssertionError("the scripted model ran out of turns")
        turn = self.turns.pop(0)
        if self.seconds_per_turn:
            await asyncio.sleep(self.seconds_per_turn)
        yield {"messageStart": {"role": "assistant"}}
        if turn.text:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": turn.text}}}
            yield {"contentBlockStop": {}}
        for index, (name, arguments) in enumerate(turn.tool_calls):
            yield {"contentBlockStart": {"start": {"toolUse": {"name": name, "toolUseId": f"scripted-{index}"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(arguments)}}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use" if turn.tool_calls else "end_turn"}}
        yield {"metadata": {"usage": {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0},
                            "metrics": {"latencyMs": 0}}}


def command(*words: str) -> str:
    return shlex.join(words)


def scripted_turns(*turns) -> list[ScriptedTurn]:
    return [turn if isinstance(turn, ScriptedTurn) else ScriptedTurn(text=turn) for turn in turns]


def claimclarity(*words: str) -> ScriptedTurn:
    return ScriptedTurn(tool_calls=[(COMMAND_TOOL_NAME, {"command": command(*words)})])


def scripted_analyzer(*turns, seconds_per_turn: float = 0.0) -> StrandsAnalyzer:
    return StrandsAnalyzer(AnalyzerSettings(model_kind="scripted"),
                           lambda scenario=None: ScriptedModel(scripted_turns(*turns), seconds_per_turn=seconds_per_turn),
                           "scripted")
