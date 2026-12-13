"""
Axiom — Study Agents
"""

from pathlib import Path
from typing import Any, List

import yaml

from . import cloudflare
from .provider_events import provider_call
from .providers import DEFAULT_MODEL_NAME, get_api_key, get_base_url


def _detect_framework() -> str:
    try:
        import agno  # noqa: F401
        return "agno"
    except ImportError:
        pass
    try:
        import phi  # noqa: F401
        return "phi"
    except ImportError:
        pass
    raise ImportError(
        "\n\n❌  No AI agent framework found!\n"
        "    Run: pip install agno\n"
    )


FRAMEWORK = _detect_framework()
print(f"✅  Agent framework: {FRAMEWORK}")


class StudyAgents:
    def __init__(
        self,
        topic: str,
        knowledge_level: str,
        learning_goal: str,
        model_name: str = DEFAULT_MODEL_NAME,
        provider: str = "groq",
    ) -> None:
        self.topic = topic
        self.knowledge_level = knowledge_level
        self.learning_goal = learning_goal
        self.model_name = model_name
        self.provider = provider
        self.config = self._load_config()

    def _load_config(self) -> dict:
        with Path(__file__).with_name("prompts.yaml").open(encoding="utf-8") as f:
            return yaml.safe_load(f)

    def _persona(self, key: str, **values: str) -> str:
        return self.config["personas"][key]["system_prompt"].format(**values)

    def _get_model(self, temperature: float = 0.7) -> Any:
        if self.provider == "groq":
            if FRAMEWORK == "agno":
                from agno.models.groq import Groq
            else:
                from phi.model.groq import Groq
            return Groq(id=self.model_name, temperature=temperature)

        if FRAMEWORK == "agno":
            from agno.models.openai import OpenAIChat
        else:
            from phi.model.openai import OpenAIChat

        base_url = get_base_url(self.provider)
        api_key = get_api_key(self.provider)
        if base_url and api_key:
            return OpenAIChat(id=self.model_name, api_key=api_key,
                              base_url=base_url, temperature=temperature)
        if self.provider == "cloudflare":
            raise ValueError("Configure the Cloudflare account ID and Workers AI API token.")
        return OpenAIChat(id=self.model_name, temperature=temperature)

    def _get_search_tools(self) -> List[Any]:
        if FRAMEWORK != "agno":
            return []
        try:
            from agno.tools.websearch import WebSearchTools

            return [WebSearchTools(backend="auto")]
        except ImportError:
            print("⚠️  Web search is unavailable. Install ddgs to enable it.")
            return []

    def _direct_chat(self, system_prompt: str, user_prompt: str, temperature: float = 0.7) -> str:
        """Bypass agno entirely — call API directly with role:system, not role:developer."""
        from openai import OpenAI, RateLimitError
        api_key  = get_api_key(self.provider)
        base_url = get_base_url(self.provider)
        if self.provider == "cloudflare":
            if not (base_url and api_key):
                raise ValueError("Configure the Cloudflare account ID and Workers AI API token.")
            cloudflare.check_daily_quota()
        client   = OpenAI(api_key=api_key, base_url=base_url)
        try:
            with provider_call(self.provider, "generation", model=self.model_name) as measurement:
                resp = client.chat.completions.create(
                    model=self.model_name,
                    temperature=temperature,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user",   "content": user_prompt},
                    ],
                )
                measurement.usage(getattr(resp, "usage", None))
                return resp.choices[0].message.content or ""
        except RateLimitError as error:
            if self.provider == "cloudflare":
                cloudflare.observe_quota(error.response)
            raise

    def _make_agent(self, system_prompt: str, temperature: float = 0.7, use_search: bool = False) -> tuple[Any, str]:
        model = self._get_model(temperature)
        tools = self._get_search_tools() if use_search else []

        if FRAMEWORK == "agno":
            from agno.agent import Agent  # type: ignore[import]
            kwargs: dict = dict(model=model, instructions=system_prompt, markdown=True)
            if tools:
                kwargs["tools"] = tools
        else:
            from phi.agent import Agent  # type: ignore[import]
            kwargs = dict(model=model, system_prompt=system_prompt)
            if tools:
                kwargs["tools"] = tools
                kwargs["show_tool_calls"] = False
        return Agent(**kwargs), system_prompt

    # ── Agent factories ──────────────────────────────────────────────────────

    def tutor_agent(self) -> tuple[Any, str]:
        prompt = self._persona(
            "tutor_agent", topic=self.topic, knowledge_level=self.knowledge_level,
        )
        return self._make_agent(prompt, temperature=0.7)

    def rag_tutor_agent(self) -> tuple[Any, str]:
        prompt = self._persona("rag_tutor", knowledge_level=self.knowledge_level)
        return self._make_agent(prompt, temperature=0.4)

    def summarizer_agent(self) -> tuple[Any, str]:
        prompt = self._persona(
            "summarizer", topic=self.topic, knowledge_level=self.knowledge_level,
            learning_goal=self.learning_goal or "general understanding",
        )
        return self._make_agent(prompt, temperature=0.5)

    def notes_agent(self) -> tuple[Any, str]:
        prompt = self._persona(
            "notes_agent", topic=self.topic, knowledge_level=self.knowledge_level,
        )
        return self._make_agent(prompt, temperature=0.5)

    def quiz_generator_agent(self) -> tuple[Any, str]:
        prompt = self._persona(
            "quiz_generator", topic=self.topic, knowledge_level=self.knowledge_level,
        )
        return self._make_agent(prompt, temperature=0.6)

    def roadmap_creator_agent(self) -> tuple[Any, str]:
        prompt = self._persona("roadmap_creator")
        return self._make_agent(prompt, temperature=0.6)

    def student_analyzer_agent(self) -> tuple[Any, str]:
        prompt = self._persona("student_analyzer")
        return self._make_agent(prompt, temperature=0.3)

    def resource_finder_agent(self) -> tuple[Any, str]:
        prompt = self._persona("resource_finder")
        return self._make_agent(prompt, temperature=0.6, use_search=True)
