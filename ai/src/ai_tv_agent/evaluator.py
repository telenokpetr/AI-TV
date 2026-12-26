from __future__ import annotations

import json
from typing import Any, Callable

from pydantic import ValidationError

from .config import ChannelProfile, EvaluationConfig
from .filters import qualified_candidates
from .models import EvaluationBatch, EvaluationItem
from .ollama import OllamaClient, OllamaError
from .prompts import build_system_prompt, compact_candidate, prompt_hash
from .store import Store


class EvaluationProtocolError(ValueError):
    """The model answered, but not with a valid evaluation for this batch."""


def _validation_summary(error: ValidationError) -> str:
    details = []
    for item in error.errors(include_url=False, include_input=False)[:4]:
        location = ".".join(str(part) for part in item["loc"])
        details.append(f"{location}: {item['msg']}")
    return "Ошибка схемы JSON: " + "; ".join(details)


class Evaluator:
    def __init__(
        self,
        store: Store,
        ollama: OllamaClient,
        *,
        model: str,
        config: EvaluationConfig,
    ):
        self.store = store
        self.ollama = ollama
        self.model = model
        self.config = config

    def _options(self) -> dict[str, Any]:
        return {
            "temperature": self.config.temperature,
            "seed": self.config.seed,
            "num_ctx": self.config.num_ctx,
            "num_predict": self.config.num_predict,
        }

    def _attempt(
        self, batch: list[dict[str, Any]], system_prompt: str
    ) -> tuple[list[EvaluationItem], str]:
        local_map = {
            f"c{number:03d}": candidate
            for number, candidate in enumerate(batch, 1)
        }
        compact = [
            compact_candidate(candidate, local_id)
            for local_id, candidate in local_map.items()
        ]
        user_content = json.dumps(
            {"candidates": compact},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        content = self.ollama.chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            model=self.model,
            options=self._options(),
            keep_alive=self.config.keep_alive,
        )
        try:
            data = json.loads(content)
        except json.JSONDecodeError as error:
            raise EvaluationProtocolError(
                f"Ответ модели не является JSON: {error.msg} (позиция {error.pos})"
            ) from error
        try:
            parsed = EvaluationBatch.model_validate(data)
        except ValidationError as error:
            raise EvaluationProtocolError(_validation_summary(error)) from error

        expected = set(local_map)
        actual = {item.candidate_id for item in parsed.evaluations}
        if actual != expected:
            missing = sorted(expected - actual)
            extra = sorted(actual - expected)
            details = []
            if missing:
                details.append("нет оценок: " + ", ".join(missing))
            if extra:
                details.append("лишние ID: " + ", ".join(extra))
            raise EvaluationProtocolError("; ".join(details))

        mapped = [
            item.model_copy(update={"candidate_id": local_map[item.candidate_id]["candidate_id"]})
            for item in parsed.evaluations
        ]
        return mapped, content

    def _call_with_retries(
        self, batch: list[dict[str, Any]], system_prompt: str
    ) -> tuple[list[EvaluationItem], str]:
        last_error: OllamaError | EvaluationProtocolError | None = None
        for _attempt_number in range(self.config.max_retries + 1):
            try:
                return self._attempt(batch, system_prompt)
            except (OllamaError, EvaluationProtocolError) as error:
                last_error = error
        assert last_error is not None
        raise last_error

    def _evaluate_batch_with_recovery(
        self, batch: list[dict[str, Any]], system_prompt: str
    ) -> tuple[list[tuple[EvaluationItem, str]], list[tuple[dict[str, Any], str]]]:
        """Evaluate a batch; retry protocol errors once and then split.

        Transport/Ollama failures abort the run: they are not evidence that
        an individual candidate is bad, and retrying dozens of single calls
        against a dead server would only hide the outage.
        """
        try:
            items, raw = self._call_with_retries(batch, system_prompt)
            return [(item, raw) for item in items], []
        except OllamaError:
            raise
        except EvaluationProtocolError as batch_error:
            if len(batch) == 1:
                return [], [(batch[0], str(batch_error))]

        successes: list[tuple[EvaluationItem, str]] = []
        errors: list[tuple[dict[str, Any], str]] = []
        for candidate in batch:
            try:
                items, raw = self._call_with_retries([candidate], system_prompt)
            except OllamaError:
                raise
            except EvaluationProtocolError as error:
                errors.append((candidate, str(error)))
            else:
                successes.extend((item, raw) for item in items)
        return successes, errors

    def evaluate_channel(
        self,
        channel: str,
        profile: ChannelProfile,
        run_id: int,
        *,
        force: bool = False,
        limit: int | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> dict[str, int]:
        system_prompt = build_system_prompt(channel, profile)
        current_hash = prompt_hash(channel, profile)
        all_candidates = self.store.list_candidates(channel)
        enrichments = self.store.enrichments(channel)
        candidates, rejected = qualified_candidates(
            self.store, channel, profile, enrichments
        )
        for candidate in candidates:
            candidate["enrichment"] = enrichments.get(candidate["candidate_id"])
        already = (
            set()
            if force
            else self.store.successful_candidate_ids(
                channel, self.model, current_hash
            )
        )
        available = [
            candidate
            for candidate in candidates
            if candidate["candidate_id"] not in already
        ]
        pending = available[:limit] if limit is not None else available
        counts = {
            "candidates": len(all_candidates),
            "qualified": len(candidates),
            "rejected_by_filters": len(rejected),
            "already_evaluated": len(candidates) - len(available),
            "selected": len(pending),
            "evaluated": 0,
            "failed": 0,
            "not_processed": len(available) - len(pending),
        }
        if not pending:
            if progress:
                progress(f"[{channel}] новых кандидатов для оценки нет")
            return counts

        batch_size = self.config.batch_size
        for start in range(0, len(pending), batch_size):
            batch = pending[start : start + batch_size]
            successes, errors = self._evaluate_batch_with_recovery(
                batch, system_prompt
            )
            for item, raw in successes:
                self.store.add_success(
                    run_id=run_id,
                    channel=channel,
                    candidate_id=item.candidate_id,
                    model=self.model,
                    prompt_hash=current_hash,
                    item=item,
                    raw_json=raw,
                )
                counts["evaluated"] += 1
            for candidate, error_text in errors:
                self.store.add_error(
                    run_id=run_id,
                    channel=channel,
                    candidate_id=candidate["candidate_id"],
                    model=self.model,
                    prompt_hash=current_hash,
                    error=error_text,
                )
                counts["failed"] += 1
            if progress:
                done = min(start + len(batch), len(pending))
                progress(
                    f"[{channel}] {done}/{len(pending)}: "
                    f"оценено {counts['evaluated']}, ошибок {counts['failed']}"
                )
        return counts
