"""Geração dos relatórios executivos em inglês via Google Gemini (google-genai)."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import PROJECT_ROOT, Settings
from src.scope_diff import ScopeDiffResult

logger = logging.getLogger(__name__)

PROMPTS_DIR = PROJECT_ROOT / "prompts"
EN_MONTHS = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


class ReportGenerationError(RuntimeError):
    """Erro durante a geração do relatório pelo Gemini."""


def format_single_date_en(raw_date: str | None) -> str:
    """Converte uma data ISO do Jira para DD/Mmm/YYYY em inglês (ex.: 25/May/2026)."""
    if not raw_date or not str(raw_date).strip():
        return "TBD"

    text = str(raw_date).strip()
    # Normaliza sufixo Z para compatibilidade com Python 3.9/3.10/3.11+
    normalized = text.replace("Z", "+00:00")

    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue

    if parsed is None:
        return text

    return f"{parsed.day:02d}/{EN_MONTHS[parsed.month]}/{parsed.year}"


def format_sprint_dates(start_date: str | None, end_date: str | None) -> str:
    """Formata o intervalo de datas no padrão DD/Mmm/YYYY - DD/Mmm/YYYY."""
    return f"{format_single_date_en(start_date)} - {format_single_date_en(end_date)}"


def load_prompt_template(filename: str) -> str:
    """Lê o arquivo de system_instruction na pasta prompts/."""
    path: Path = PROMPTS_DIR / filename
    if not path.exists():
        raise ReportGenerationError(f"Template de prompt não encontrado: {path}")
    return path.read_text(encoding="utf-8").strip()


RELEVANT_CHANGELOG_FIELDS = {
    "status",
    "sprint",
    "assignee",
    "priority",
    "story points",
    "fix version",
    "link",
    "flagged",
    "epic link",
    "parent",
    "resolution",
}


def compact_issue_for_prompt(
    issue: dict[str, Any],
    max_comments: int = 3,
    max_changelog: int = 6,
) -> dict[str, Any]:
    """Prepara a issue com todos os campos relevantes para o Gemini sem excesso de ruído."""
    compact: dict[str, Any] = {
        "key": issue.get("key"),
        "summary": issue.get("summary"),
        "issuetype": issue.get("issuetype"),
        "status": issue.get("status"),
        "status_category": issue.get("status_category"),
    }

    optional_fields = {
        "priority": issue.get("priority"),
        "assignee": issue.get("assignee"),
        "reporter": issue.get("reporter"),
        "parent": issue.get("parent"),
        "labels": issue.get("labels") or None,
        "components": issue.get("components") or None,
        "fix_versions": issue.get("fix_versions") or None,
        "story_points": issue.get("story_points"),
        "sprints": [
            s.get("name") if isinstance(s, dict) else str(s)
            for s in (issue.get("sprints") or [])
        ] or None,
        "issuelinks": issue.get("issuelinks") or None,
        "created": issue.get("created"),
        "updated": issue.get("updated"),
        "resolutiondate": issue.get("resolutiondate"),
        "description": (issue.get("description") or "").strip()[:800] or None,
    }
    for k, v in optional_fields.items():
        if v is not None and v != "":
            compact[k] = v

    comments = issue.get("recent_comments") or issue.get("comments") or []
    if comments:
        compact["comments"] = [
            {
                "author": c.get("author"),
                "created": c.get("created"),
                "body": (c.get("body") or "")[:500],
            }
            for c in comments[-max_comments:]
        ]

    raw_changelog = issue.get("changelog") or []
    filtered_changelog: list[dict[str, Any]] = []
    for entry in raw_changelog:
        items = [
            it
            for it in (entry.get("items") or [])
            if str(it.get("field") or "").strip().lower() in RELEVANT_CHANGELOG_FIELDS
        ]
        if items:
            filtered_changelog.append(
                {
                    "author": entry.get("author"),
                    "created": entry.get("created"),
                    "items": items,
                }
            )
    if filtered_changelog:
        compact["changelog"] = filtered_changelog[-max_changelog:]

    return compact


class ReportGenerator:
    """Orquestra chamadas ao Gemini para gerar Planning e Review Reports."""

    def __init__(self, settings: Settings) -> None:
        if not settings.is_gemini_configured:
            raise ReportGenerationError(
                "GEMINI_API_KEY não configurada nas variáveis de ambiente."
            )
        from google import genai

        self.settings = settings
        self.client = genai.Client(api_key=settings.gemini_api_key)

    def _call_gemini(self, system_instruction: str, user_payload: str) -> str:
        from google.genai import types

        try:
            response = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=user_payload,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=self.settings.gemini_temperature,
                ),
            )
        except Exception as exc:
            raise ReportGenerationError(
                f"Falha ao chamar a API do Gemini ({self.settings.gemini_model}): {exc}"
            ) from exc

        text = getattr(response, "text", None)
        if not text or not text.strip():
            raise ReportGenerationError("A API do Gemini retornou uma resposta vazia.")
        return text.strip()

    def generate_planning_report(
        self,
        sprint_metadata: dict[str, Any],
        issues: list[dict[str, Any]],
    ) -> str:
        """Gera o Sprint Planning Report em inglês a partir do payload inicial."""
        system_instruction = load_prompt_template("planning_report.md")
        formatted_dates = format_sprint_dates(
            sprint_metadata.get("start_date"),
            sprint_metadata.get("end_date"),
        )

        prompt_issues = [compact_issue_for_prompt(i, max_comments=2, max_changelog=4) for i in issues]
        total_story_points = round(
            sum(
                float(i["story_points"])
                for i in issues
                if isinstance(i.get("story_points"), (int, float))
                and not isinstance(i.get("story_points"), bool)
            ),
            2,
        )

        prompt_data = {
            "sprint_metadata": {
                "sprint_id": sprint_metadata.get("sprint_id"),
                "sprint_name": sprint_metadata.get("sprint_name"),
                "dates_formatted": formatted_dates,
                "start_date_raw": sprint_metadata.get("start_date"),
                "end_date_raw": sprint_metadata.get("end_date"),
                "goal": sprint_metadata.get("goal") or "",
                "project_key": sprint_metadata.get("project_key")
                or self.settings.jira_project_key,
            },
            "total_issues": len(issues),
            "total_story_points": total_story_points,
            "issues": prompt_issues,
        }

        user_prompt = (
            "Generate the Sprint Planning Report in strict English following the exact "
            "template in your system instructions. Use the pre-formatted Dates string "
            f"'{formatted_dates}' and cite ONLY Jira keys present in the JSON below.\n"
            "CRITICAL RULES: (1) Write strictly in future/planned tense (e.g., 'will deliver', "
            "'aims to build'), never past tense. (2) Replace all bracketed placeholders `[...]` "
            "with real prose — keep square brackets ONLY around `### [Domain Name]` headings.\n"
            "Leverage all rich Jira fields provided: use `issuelinks` (blocks/blocked by/dependencies), "
            "`priority`, `story_points`, `sprints` history (multi-sprint carry-overs), `comments`, "
            "and `changelog` to identify concrete Major Risks and Recommendations; use `parent`, "
            "`components`, `labels`, and `fix_versions` to group deliverables accurately.\n\n"
            f"```json\n{json.dumps(prompt_data, ensure_ascii=False, separators=(',', ':'))}\n```"
        )

        logger.info(
            "Gerando Sprint Planning Report para '%s' com %d issues usando %s.",
            sprint_metadata.get("sprint_name"),
            len(issues),
            self.settings.gemini_model,
        )
        return self._call_gemini(system_instruction, user_prompt)

    def generate_review_report(
        self,
        sprint_metadata: dict[str, Any],
        final_issues: list[dict[str, Any]],
        scope_diff: ScopeDiffResult,
        enriched_scope_diff: dict[str, Any] | None = None,
    ) -> str:
        """Gera o Sprint Review Report em inglês confrontando planejado vs. entregue."""
        system_instruction = load_prompt_template("review_report.md")
        formatted_dates = format_sprint_dates(
            sprint_metadata.get("start_date"),
            sprint_metadata.get("end_date"),
        )

        raw_diff = enriched_scope_diff or scope_diff.to_prompt_dict()
        raw_metrics = raw_diff.get("metrics") or {}
        sp_metrics = raw_metrics.get("story_points") or {}
        explicit_metrics = {
            "baseline_available": raw_metrics.get("baseline_available"),
            "total_planned_issues": raw_metrics.get("total_planned"),
            "total_final_issues": raw_metrics.get("total_final"),
            "delivered_issues": raw_metrics.get("delivered"),
            "added_issues": raw_metrics.get("added"),
            "removed_or_cancelled_issues": raw_metrics.get("removed"),
            "carried_over_issues": raw_metrics.get("carried_over"),
            "completion_rate_pct": raw_metrics.get("completion_rate_pct"),
            "planned_story_points": sp_metrics.get("planned"),
            "final_story_points": sp_metrics.get("final"),
            "delivered_story_points": sp_metrics.get("delivered"),
            "added_story_points": sp_metrics.get("added"),
            "removed_or_cancelled_story_points": sp_metrics.get("removed"),
            "carried_over_story_points": sp_metrics.get("carried_over"),
        }
        diff_payload = {
            "baseline_available": raw_diff.get("baseline_available"),
            "metrics": explicit_metrics,
            "added": [
                compact_issue_for_prompt(i, max_comments=5, max_changelog=10)
                for i in (raw_diff.get("added") or [])
            ],
            "removed": [
                compact_issue_for_prompt(i, max_comments=5, max_changelog=10)
                for i in (raw_diff.get("removed") or [])
            ],
            "carried_over": [
                compact_issue_for_prompt(i, max_comments=5, max_changelog=10)
                for i in (raw_diff.get("carried_over") or [])
            ],
        }
        prompt_final_issues = [
            compact_issue_for_prompt(i, max_comments=2, max_changelog=4)
            for i in final_issues
        ]

        degraded_note = ""
        if not scope_diff.baseline_available:
            degraded_note = (
                "IMPORTANT: The initial sprint snapshot was not available (degraded mode). "
                "Explicitly state under Added and Removed that baseline comparison was not "
                "available for this sprint, and focus Scope Changes on Carried Over items."
            )

        prompt_data = {
            "sprint_metadata": {
                "sprint_id": sprint_metadata.get("sprint_id"),
                "sprint_name": sprint_metadata.get("sprint_name"),
                "dates_formatted": formatted_dates,
                "start_date_raw": sprint_metadata.get("start_date"),
                "end_date_raw": sprint_metadata.get("end_date"),
                "goal": sprint_metadata.get("goal") or "",
                "project_key": sprint_metadata.get("project_key")
                or self.settings.jira_project_key,
            },
            "scope_diff": diff_payload,
            "final_issues": prompt_final_issues,
        }

        user_prompt = (
            "Generate the Sprint Review Report in strict English following the exact "
            "Markdown template in your system instructions. Use the pre-formatted Dates "
            f"string '{formatted_dates}'.\n"
            "CRITICAL RULES: (1) Under `Goal Met`, cite `delivered_issues`/`total_final_issues` "
            "and `delivered_story_points`/`final_story_points` separately — never confuse issues "
            "with story points. (2) Under `Key Achievements`, include 3 to 4 categories covering "
            "Software Engineering, Data Science/Engineering, UX/UI Design, and QA whenever present. "
            "(3) Replace every placeholder like `[Focus 1]` or `[Focus 2]` with real technical titles.\n"
            "Rely on the deterministic `scope_diff` object for Added, Removed, and Carried Over "
            "items, and use `comments`, `changelog` transitions (status, Sprint, assignee, Flagged), "
            "`issuelinks` (blocks/blocked by), `story_points`, `sprints` history, `fix_versions`, "
            "and `resolutiondate` to accurately explain achievements, blockers, and scope-change "
            "reasons. Cite ONLY Jira keys present in the JSON below.\n"
            f"{degraded_note}\n\n"
            f"```json\n{json.dumps(prompt_data, ensure_ascii=False, separators=(',', ':'))}\n```"
        )

        logger.info(
            "Gerando Sprint Review Report para '%s' (%d issues finais) usando %s.",
            sprint_metadata.get("sprint_name"),
            len(final_issues),
            self.settings.gemini_model,
        )
        return self._call_gemini(system_instruction, user_prompt)
