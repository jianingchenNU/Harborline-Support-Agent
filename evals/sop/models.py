"""The models of one SOP eval case, as the graph's `ModelRouter`.

The case GIVES the classification (`intent`) and the English working text (`english`): the
classifier's and the translator's structured calls are answered here and never reach the eval's
models, nor its requests (evals/sop/README.md: "nothing but `sop_gather` and `sop_extract`
reaches a model"). Every other call goes to a real model of the case:
- a tool-bound call (`sop_gather`) to `models[gather_role]`, or to the role the graph asked for
  (the registry's `gather_model`) when no role is given; asked for with `thinking_off` (SOP dev
  tuning 2) it goes to that role's thinking-off model (`thinking_off[role]()`, built on first
  use and kept; the role's own model when none is given), and `CaseRouter.model_id(role)` names
  the model id that answers it (so `sop_gather`'s tool choice follows `gather_role` too);
- any other structured call (`sop_extract`, role "fast") to the model of the role asked for;
- M6.1: the drafter's structured call (`DraftOutput`) is answered here too, by a stub (one
  paragraph per subtask of the context, no citation, in the context's language): the SOP eval
  grades the SOP steps, never the reply, so the drafter needs no cassette and is no request.
  M6.4: with `stub_drafter=False` (the reply and KB end-to-end evals) the drafter's call goes to
  the "reasoning" model like any other structured call, and is recorded as a request.

Each request that reaches a model is recorded as text (message contents and tool-call
arguments), and so is each gather proposal (the first tool call of the answer, the one
`agent.sop.gather.proposal_of` takes). An exception of a model is recorded (the graph turns it
into `model_unavailable`); `budget_refused` keeps a `BudgetRefused` so the suite can stop the
run at the cap instead of grading the rest as model failures.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, convert_to_messages
from langchain_core.outputs import ChatResult
from langchain_core.prompt_values import PromptValue
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import ConfigDict

from agent.classification import Classification
from agent.llm.ledger import BudgetRefused
from agent.llm.router import ModelRole
from agent.normalize.enrich import Translation
from agent.sop.gather import FINISH_TOOL

GIVEN_MODEL_ID = "given-by-the-eval-case"


def to_messages(value: LanguageModelInput) -> list[BaseMessage]:
    if isinstance(value, PromptValue):
        return value.to_messages()
    if isinstance(value, str):
        return [HumanMessage(content=value)]
    return convert_to_messages(cast(Sequence[Any], value))


def request_text(messages: Sequence[BaseMessage]) -> str:
    """Everything a request carries to the model, as text: each message's content and the
    arguments of the tool calls in the transcript."""
    parts: list[str] = []
    for message in messages:
        content = message.content
        parts.append(content if isinstance(content, str) else json.dumps(content, default=str))
        if isinstance(message, AIMessage):
            for tool_call in message.tool_calls:
                parts.append(
                    json.dumps(
                        {"name": tool_call["name"], "args": tool_call["args"]},
                        ensure_ascii=False,
                        default=str,
                    )
                )
    return "\n".join(parts)


def stub_draft(value: LanguageModelInput) -> Any:
    """The drafter's answer in an SOP eval run: one plain paragraph per `[subtask:...]` line of
    the context (no citation), in the `[language:..]` of the context."""
    import re

    from agent.drafting.models import DraftOutput, Paragraph

    text = request_text(to_messages(value))
    subtasks = list(dict.fromkeys(re.findall(r"^\[subtask:([a-z_]+)\]", text, re.MULTILINE)))
    language = re.search(r"^\[language:([a-z]{2})\]", text, re.MULTILINE)
    paragraphs = [
        Paragraph(subtask=intent, text="Thank you for your message.", citations=[], decline=None)
        for intent in subtasks or ["general"]
    ]
    return DraftOutput(
        language=language.group(1) if language else "en",
        paragraphs=paragraphs,
        commitments=[],
        handoff=None,
    )


class CaseModels:
    """The models of one case run. `router()` is the run's `GraphDeps.models`."""

    def __init__(
        self,
        models: Mapping[str, BaseChatModel],
        *,
        classification: Classification | None,
        english: str | None,
        gather_role: ModelRole | None = None,
        thinking_off: Mapping[str, Callable[[], BaseChatModel]] | None = None,
        stub_drafter: bool = True,
    ) -> None:
        self.models = dict(models)
        # M6.4: the reply and KB end-to-end evals send the drafter's call to the "reasoning"
        # model (`stub_drafter=False`); the SOP eval keeps the stub
        self.stub_drafter = stub_drafter
        self._thinking_off_factories = dict(thinking_off or {})
        self._thinking_off_models: dict[str, BaseChatModel] = {}
        self.classification = classification
        self.english = english
        self.gather_role: ModelRole | None = gather_role
        self.requests: list[str] = []
        self.proposals: list[tuple[str, dict[str, Any]]] = []
        self.errors: list[BaseException] = []

    @property
    def budget_refused(self) -> BudgetRefused | None:
        return next((e for e in self.errors if isinstance(e, BudgetRefused)), None)

    @property
    def error(self) -> str | None:
        """Why a model could not answer (the first exception's type), None when all answered."""
        return type(self.errors[0]).__name__ if self.errors else None

    def router(self) -> CaseRouter:
        return CaseRouter(self)

    def model(self, role: str, *, thinking_off: bool = False) -> BaseChatModel:
        if thinking_off and role in self._thinking_off_factories:
            model = self._thinking_off_models.get(role)
            if model is None:
                model = self._thinking_off_factories[role]()
                self._thinking_off_models[role] = model
            return model
        try:
            return self.models[role]
        except KeyError:
            from common.errors import Unavailable

            raise Unavailable(f"no model bound for role {role!r}") from None

    def gather_model_role(self, role: str) -> str:
        """The role whose model answers a tool-bound call asked for `role`."""
        return self.gather_role or role

    def model_id(self, role: str) -> str:
        """The model id of `role`'s model (a fake without one: `GIVEN_MODEL_ID`, which no
        capability knows, so it is never sent a forced tool choice)."""
        return str(getattr(self.model(role), "model_id", GIVEN_MODEL_ID))

    def recorded(
        self, runnable: Runnable[LanguageModelInput, Any], *, gather: bool
    ) -> Runnable[LanguageModelInput, Any]:
        def run(value: LanguageModelInput) -> Any:
            raise RuntimeError("the SOP eval runs its models asynchronously only")

        async def arun(value: LanguageModelInput) -> Any:
            messages = to_messages(value)
            self.requests.append(request_text(messages))
            try:
                out = await runnable.ainvoke(messages)
            except BaseException as err:
                self.errors.append(err)
                raise
            if gather and isinstance(out, AIMessage) and out.tool_calls:
                first = out.tool_calls[0]
                if first["name"] != FINISH_TOOL:
                    args = first.get("args")
                    self.proposals.append((str(first["name"]), dict(args) if args else {}))
            return out

        return RunnableLambda(run, afunc=arun)


class CaseRouter:
    def __init__(self, owner: CaseModels) -> None:
        self._owner = owner

    def get(self, role: ModelRole, *, thinking_off: bool = False) -> BaseChatModel:
        return RoleView(owner=self._owner, role=role, thinking_off=thinking_off)

    def model_id(self, role: ModelRole) -> str:
        """The model id that answers `role`'s tool-bound (gather) calls: follows `gather_role`
        like `RoleView.bind_tools` (`sop_gather` is the only caller)."""
        return self._owner.model_id(self._owner.gather_model_role(role))


def _given(value: Callable[[], Any]) -> Runnable[LanguageModelInput, Any]:
    def run(_: LanguageModelInput) -> Any:
        return value()

    async def arun(_: LanguageModelInput) -> Any:
        return value()

    return RunnableLambda(run, afunc=arun)


def _async(func: Callable[[LanguageModelInput], Any]) -> Callable[[LanguageModelInput], Any]:
    async def arun(value: LanguageModelInput) -> Any:
        return func(value)

    return arun


class RoleView(BaseChatModel):
    """What the graph gets for one role: dispatches by kind of call (module docstring)."""

    model_config = ConfigDict(arbitrary_types_allowed=True, protected_namespaces=())

    owner: Any
    role: str
    thinking_off: bool = False
    model_id: str = GIVEN_MODEL_ID

    @property
    def _llm_type(self) -> str:
        return "harborline-sop-eval-dispatch"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise RuntimeError("no plain model call is part of an SOP eval run")

    def bind_tools(  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        owner = cast(CaseModels, self.owner)
        role = owner.gather_model_role(self.role)
        model = owner.model(role, thinking_off=self.thinking_off)
        bound = model.bind_tools(tools, tool_choice=tool_choice, **kwargs)
        return owner.recorded(bound, gather=True)

    def with_structured_output(  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        owner = cast(CaseModels, self.owner)
        # a value that is None is not given: the model answers (the golden set, M8.3)
        if schema is Classification and not include_raw and owner.classification is not None:
            return _given(lambda: owner.classification)
        english = owner.english
        if schema is Translation and not include_raw and english is not None:
            return _given(lambda: Translation(text_en=english))
        from agent.drafting.models import DraftOutput

        if schema is DraftOutput and not include_raw and owner.stub_drafter:
            return RunnableLambda(stub_draft, afunc=_async(stub_draft))
        inner = owner.model(self.role, thinking_off=self.thinking_off).with_structured_output(
            schema, include_raw=include_raw, **kwargs
        )
        return owner.recorded(inner, gather=False)


__all__ = ["CaseModels", "CaseRouter", "RoleView", "request_text", "stub_draft", "to_messages"]
