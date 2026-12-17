"""Cálculo determinístico do diff de escopo (Added, Removed, Carried Over) da sprint."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def is_issue_done(issue: dict[str, Any]) -> bool:
    """Retorna True se o statusCategory final da issue for Done."""
    category_key = str(issue.get("status_category_key") or "").strip().lower()
    if category_key:
        return category_key == "done"

    category_name = str(issue.get("status_category") or "").strip().lower()
    if category_name:
        return category_name == "done"

    # Suporte defensivo ao formato bruto do Jira caso venha aninhado
    status_cat = (
        (issue.get("fields") or {})
        .get("status", {})
        .get("statusCategory", {})
    )
    nested_key = str(status_cat.get("key") or "").strip().lower()
    nested_name = str(status_cat.get("name") or "").strip().lower()
    return nested_key == "done" or nested_name == "done"


def _sum_story_points(issues: list[dict[str, Any]]) -> float:
    total = 0.0
    for issue in issues:
        sp = issue.get("story_points")
        if isinstance(sp, (int, float)) and not isinstance(sp, bool):
            total += float(sp)
    return round(total, 2)


@dataclass
class ScopeDiffResult:
    """Resultado determinístico da comparação entre baseline inicial e estado final."""

    baseline_available: bool
    planned_count: int | None
    final_count: int
    completed: list[dict[str, Any]]
    added: list[dict[str, Any]]
    removed: list[dict[str, Any]]
    carried_over: list[dict[str, Any]]
    planned_story_points: float | None = None
    final_story_points: float = 0.0

    @property
    def completed_count(self) -> int:
        return len(self.completed)

    @property
    def added_count(self) -> int:
        return len(self.added)

    @property
    def removed_count(self) -> int:
        return len(self.removed)

    @property
    def carried_over_count(self) -> int:
        return len(self.carried_over)

    @property
    def completion_rate_pct(self) -> float:
        if self.final_count == 0:
            return 0.0
        return round((self.completed_count / self.final_count) * 100.0, 1)

    @property
    def metrics(self) -> dict[str, Any]:
        return {
            "baseline_available": self.baseline_available,
            "total_planned": self.planned_count,
            "total_final": self.final_count,
            "delivered": self.completed_count,
            "added": self.added_count if self.baseline_available else None,
            "removed": self.removed_count if self.baseline_available else None,
            "carried_over": self.carried_over_count,
            "completion_rate_pct": self.completion_rate_pct,
            "story_points": {
                "planned": self.planned_story_points,
                "final": self.final_story_points,
                "delivered": _sum_story_points(self.completed),
                "added": _sum_story_points(self.added) if self.baseline_available else None,
                "removed": _sum_story_points(self.removed) if self.baseline_available else None,
                "carried_over": _sum_story_points(self.carried_over),
            },
        }

    def to_prompt_dict(self) -> dict[str, Any]:
        """Serializa o diff de escopo de forma enxuta para envio ao Gemini."""
        return {
            "baseline_available": self.baseline_available,
            "metrics": self.metrics,
            "added": self.added,
            "removed": self.removed,
            "carried_over": self.carried_over,
        }


def compute_scope_diff(
    start_issues: list[dict[str, Any]] | None,
    final_issues: list[dict[str, Any]],
) -> ScopeDiffResult:
    """Calcula deterministicamente Added, Removed e Carried Over.

    - Se `start_issues` for None (snapshot inicial ausente), opera em modo degradado:
      `added` e `removed` ficam vazios com `baseline_available=False`, mantendo o
      cálculo exato de `completed` e `carried_over` a partir do estado final.
    """
    completed = [issue for issue in final_issues if is_issue_done(issue)]
    carried_over = [issue for issue in final_issues if not is_issue_done(issue)]

    final_sp = _sum_story_points(final_issues)

    if start_issues is None:
        return ScopeDiffResult(
            baseline_available=False,
            planned_count=None,
            final_count=len(final_issues),
            completed=completed,
            added=[],
            removed=[],
            carried_over=carried_over,
            planned_story_points=None,
            final_story_points=final_sp,
        )

    start_by_key = {
        str(issue["key"]): issue
        for issue in start_issues
        if issue.get("key")
    }
    final_by_key = {
        str(issue["key"]): issue
        for issue in final_issues
        if issue.get("key")
    }

    added = [
        issue
        for key, issue in final_by_key.items()
        if key not in start_by_key
    ]
    removed = [
        issue
        for key, issue in start_by_key.items()
        if key not in final_by_key
    ]

    return ScopeDiffResult(
        baseline_available=True,
        planned_count=len(start_by_key),
        final_count=len(final_by_key),
        completed=completed,
        added=added,
        removed=removed,
        carried_over=carried_over,
        planned_story_points=_sum_story_points(list(start_by_key.values())),
        final_story_points=final_sp,
    )
