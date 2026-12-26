"""Business logic for evaluation datasets, runs, cancellation, and comparison (M6)."""

from __future__ import annotations

import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import (
    EvalCaseResult,
    EvalCombinationResult,
    EvalDataset,
    EvalDatasetCase,
    EvalRun,
    Prompt,
    PromptVersion,
    Team,
)
from app.evaluations.schemas import (
    DatasetCaseRead,
    DatasetCreateRequest,
    DatasetDetailRead,
    DatasetRead,
    DatasetUpdateRequest,
    EvalCaseResultRead,
    EvalCombinationRead,
    EvalCompareResponse,
    EvalRunCreateRequest,
    EvalRunDetailRead,
    EvalRunRead,
)
from app.teams.service import TeamNotFoundError


class DatasetConflictError(Exception):
    """Raised when a dataset name already exists for a team."""


class DatasetNotFoundError(Exception):
    """Raised when a dataset is not found for a team."""


class EvalValidationError(Exception):
    """Raised when an evaluation request references invalid/unauthorized resources."""


class EvalNotFoundError(Exception):
    """Raised when an evaluation run is not found for a team."""


async def _ensure_team(session: AsyncSession, team_id: uuid.UUID) -> None:
    if (await session.execute(select(Team.id).where(Team.id == team_id))).scalar_one_or_none() is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")


def _to_dataset_read(ds: EvalDataset, case_count: int) -> DatasetRead:
    return DatasetRead(
        id=ds.id,
        team_id=ds.team_id,
        name=ds.name,
        description=ds.description,
        category=ds.category,
        tags=list(ds.tags or []),
        version=ds.version,
        case_count=case_count,
        created_at=ds.created_at,
        updated_at=ds.updated_at,
    )


async def create_dataset(
    session: AsyncSession,
    team_id: uuid.UUID,
    payload: DatasetCreateRequest,
) -> DatasetDetailRead:
    await _ensure_team(session, team_id)
    ds = EvalDataset(
        id=uuid.uuid4(),
        team_id=team_id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        category=payload.category.strip() or "general",
        tags=[t.strip() for t in payload.tags if t.strip()],
        version=1,
    )
    cases = [
        EvalDatasetCase(
            id=uuid.uuid4(),
            dataset_id=ds.id,
            case_index=idx,
            input_messages=list(c.input_messages),
            variables=dict(c.variables or {}),
            expected_answer=c.expected_answer,
            expected_properties=c.expected_properties,
            rubric=c.rubric,
            category=c.category,
            tags=[t.strip() for t in c.tags if t.strip()],
        )
        for idx, c in enumerate(payload.cases)
    ]
    session.add(ds)
    session.add_all(cases)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise DatasetConflictError(
            f"Dataset '{payload.name}' already exists for this team."
        ) from exc

    await session.refresh(ds)
    return DatasetDetailRead(
        **_to_dataset_read(ds, len(cases)).model_dump(),
        cases=[DatasetCaseRead.model_validate(c) for c in cases],
    )


async def list_datasets(session: AsyncSession, team_id: uuid.UUID) -> list[DatasetRead]:
    await _ensure_team(session, team_id)
    datasets = (
        await session.execute(
            select(EvalDataset)
            .where(EvalDataset.team_id == team_id)
            .order_by(EvalDataset.updated_at.desc())
        )
    ).scalars().all()
    results: list[DatasetRead] = []
    for ds in datasets:
        count = int(
            (
                await session.execute(
                    select(func.count(EvalDatasetCase.id)).where(
                        EvalDatasetCase.dataset_id == ds.id
                    )
                )
            ).scalar_one()
        )
        results.append(_to_dataset_read(ds, count))
    return results


async def get_dataset_detail(
    session: AsyncSession,
    team_id: uuid.UUID,
    dataset_id: uuid.UUID,
) -> DatasetDetailRead:
    ds = (
        await session.execute(
            select(EvalDataset).where(EvalDataset.id == dataset_id, EvalDataset.team_id == team_id)
        )
    ).scalar_one_or_none()
    if ds is None:
        raise DatasetNotFoundError(f"Dataset '{dataset_id}' not found for this team.")

    cases = (
        await session.execute(
            select(EvalDatasetCase)
            .where(EvalDatasetCase.dataset_id == ds.id)
            .order_by(EvalDatasetCase.case_index.asc())
        )
    ).scalars().all()
    return DatasetDetailRead(
        **_to_dataset_read(ds, len(cases)).model_dump(),
        cases=[DatasetCaseRead.model_validate(c) for c in cases],
    )


async def update_dataset(
    session: AsyncSession,
    team_id: uuid.UUID,
    dataset_id: uuid.UUID,
    payload: DatasetUpdateRequest,
) -> DatasetDetailRead:
    ds = (
        await session.execute(
            select(EvalDataset).where(EvalDataset.id == dataset_id, EvalDataset.team_id == team_id)
        )
    ).scalar_one_or_none()
    if ds is None:
        raise DatasetNotFoundError(f"Dataset '{dataset_id}' not found for this team.")

    if payload.name is not None:
        ds.name = payload.name.strip()
    if payload.description is not None:
        ds.description = payload.description.strip()
    if payload.category is not None:
        ds.category = payload.category.strip()
    if payload.tags is not None:
        ds.tags = [t.strip() for t in payload.tags if t.strip()]
    if payload.cases is not None:
        await session.execute(
            delete(EvalDatasetCase).where(EvalDatasetCase.dataset_id == ds.id)
        )
        new_cases = [
            EvalDatasetCase(
                id=uuid.uuid4(),
                dataset_id=ds.id,
                case_index=idx,
                input_messages=list(c.input_messages),
                variables=dict(c.variables or {}),
                expected_answer=c.expected_answer,
                expected_properties=c.expected_properties,
                rubric=c.rubric,
                category=c.category,
                tags=[t.strip() for t in c.tags if t.strip()],
            )
            for idx, c in enumerate(payload.cases)
        ]
        session.add_all(new_cases)
    ds.version += 1
    await session.commit()
    return await get_dataset_detail(session, team_id, dataset_id)


async def delete_dataset(session: AsyncSession, team_id: uuid.UUID, dataset_id: uuid.UUID) -> None:
    # Detach historical runs explicitly so snapshots remain clean even where FK ON DELETE SET NULL is disabled (e.g. SQLite).
    from sqlalchemy import update

    await session.execute(
        update(EvalRun)
        .where(EvalRun.dataset_id == dataset_id, EvalRun.team_id == team_id)
        .values(dataset_id=None)
    )
    result = await session.execute(
        delete(EvalDataset).where(EvalDataset.id == dataset_id, EvalDataset.team_id == team_id)
    )
    await session.commit()
    if (result.rowcount or 0) == 0:
        raise DatasetNotFoundError(f"Dataset '{dataset_id}' not found for this team.")


def _to_run_read(run: EvalRun) -> EvalRunRead:
    snap = run.dataset_snapshot or {}
    return EvalRunRead(
        id=run.id,
        team_id=run.team_id,
        dataset_id=run.dataset_id,
        dataset_name=str(snap.get("name") or "Deleted dataset"),
        dataset_version=int(snap.get("version") or 1),
        prompt_version_ids=list(run.prompt_version_ids or []),
        models=list(run.models or []),
        status=run.status,
        cancel_requested=bool(run.cancel_requested),
        total_tasks=run.total_tasks,
        completed_tasks=run.completed_tasks,
        failed_tasks=run.failed_tasks,
        error_message=run.error_message,
        created_at=run.created_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
    )


async def create_eval_run(
    session: AsyncSession,
    team_id: uuid.UUID,
    payload: EvalRunCreateRequest,
) -> tuple[EvalRunDetailRead, bool]:
    """Create a queued evaluation run (idempotent on ``idempotency_key``)."""
    await _ensure_team(session, team_id)

    if payload.idempotency_key:
        existing = (
            await session.execute(
                select(EvalRun).where(
                    EvalRun.idempotency_key == payload.idempotency_key,
                    EvalRun.team_id == team_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return await get_eval_run_detail(session, team_id, existing.id), False

    dataset = (
        await session.execute(
            select(EvalDataset).where(
                EvalDataset.id == payload.dataset_id, EvalDataset.team_id == team_id
            )
        )
    ).scalar_one_or_none()
    if dataset is None:
        raise EvalValidationError("Dataset not found for this team.")

    cases = (
        await session.execute(
            select(EvalDatasetCase)
            .where(EvalDatasetCase.dataset_id == dataset.id)
            .order_by(EvalDatasetCase.case_index.asc())
        )
    ).scalars().all()
    if not cases:
        raise EvalValidationError("Dataset has no test cases to evaluate.")

    # Resolve & strictly verify team ownership for every selected prompt version.
    prompt_targets: list[tuple[uuid.UUID | None, str]] = []
    prompt_meta: dict[str, dict] = {}
    if payload.prompt_version_ids:
        for pv_id in payload.prompt_version_ids:
            pv = (
                await session.execute(
                    select(PromptVersion).where(
                        PromptVersion.id == pv_id, PromptVersion.team_id == team_id
                    )
                )
            ).scalar_one_or_none()
            if pv is None:
                raise EvalValidationError(f"Prompt version '{pv_id}' not found for this team.")
            prompt = (
                await session.execute(
                    select(Prompt).where(Prompt.id == pv.prompt_id, Prompt.team_id == team_id)
                )
            ).scalar_one()
            label = f"{prompt.name} v{pv.version_number}"
            prompt_targets.append((pv.id, label))
            prompt_meta[str(pv.id)] = {
                "name": prompt.name,
                "version_number": pv.version_number,
            }
    else:
        prompt_targets.append((None, "no-prompt"))

    dataset_snapshot = {
        "name": dataset.name,
        "version": dataset.version,
        "_prompt_meta": prompt_meta,
        "cases": [
            {
                "case_index": c.case_index,
                "input_messages": c.input_messages,
                "variables": c.variables,
                "expected_answer": c.expected_answer,
                "expected_properties": c.expected_properties,
                "rubric": c.rubric,
                "category": c.category,
                "tags": c.tags,
            }
            for c in cases
        ],
    }

    total_tasks = len(prompt_targets) * len(payload.models) * len(cases)
    run = EvalRun(
        id=uuid.uuid4(),
        team_id=team_id,
        dataset_id=dataset.id,
        dataset_snapshot=dataset_snapshot,
        prompt_version_ids=[str(pv_id) for pv_id, _ in prompt_targets if pv_id is not None],
        models=list(payload.models),
        status="queued",
        idempotency_key=payload.idempotency_key,
        total_tasks=total_tasks,
    )
    combos = [
        EvalCombinationResult(
            id=uuid.uuid4(),
            run_id=run.id,
            prompt_version_id=pv_id,
            prompt_label=label,
            model=model,
        )
        for pv_id, label in prompt_targets
        for model in payload.models
    ]
    session.add(run)
    session.add_all(combos)
    await session.commit()
    return await get_eval_run_detail(session, team_id, run.id), True


async def list_eval_runs(session: AsyncSession, team_id: uuid.UUID) -> list[EvalRunRead]:
    await _ensure_team(session, team_id)
    runs = (
        await session.execute(
            select(EvalRun).where(EvalRun.team_id == team_id).order_by(EvalRun.created_at.desc())
        )
    ).scalars().all()
    return [_to_run_read(r) for r in runs]


async def get_eval_run_detail(
    session: AsyncSession,
    team_id: uuid.UUID,
    run_id: uuid.UUID,
) -> EvalRunDetailRead:
    run = (
        await session.execute(
            select(EvalRun).where(EvalRun.id == run_id, EvalRun.team_id == team_id)
        )
    ).scalar_one_or_none()
    if run is None:
        raise EvalNotFoundError(f"Evaluation run '{run_id}' not found for this team.")
    combos = (
        await session.execute(
            select(EvalCombinationResult)
            .where(EvalCombinationResult.run_id == run.id)
            .order_by(EvalCombinationResult.prompt_label.asc(), EvalCombinationResult.model.asc())
        )
    ).scalars().all()
    return EvalRunDetailRead(
        **_to_run_read(run).model_dump(),
        combinations=[EvalCombinationRead.model_validate(c) for c in combos],
    )


async def list_eval_case_results(
    session: AsyncSession,
    team_id: uuid.UUID,
    run_id: uuid.UUID,
) -> list[EvalCaseResultRead]:
    run_exists = (
        await session.execute(
            select(EvalRun.id).where(EvalRun.id == run_id, EvalRun.team_id == team_id)
        )
    ).scalar_one_or_none()
    if run_exists is None:
        raise EvalNotFoundError(f"Evaluation run '{run_id}' not found for this team.")

    rows = (
        await session.execute(
            select(EvalCaseResult)
            .where(EvalCaseResult.run_id == run_id)
            .order_by(EvalCaseResult.combination_id.asc(), EvalCaseResult.case_index.asc())
        )
    ).scalars().all()
    return [EvalCaseResultRead.model_validate(r) for r in rows]


async def cancel_eval_run(
    session: AsyncSession,
    team_id: uuid.UUID,
    run_id: uuid.UUID,
) -> EvalRunDetailRead:
    run = (
        await session.execute(
            select(EvalRun).where(EvalRun.id == run_id, EvalRun.team_id == team_id)
        )
    ).scalar_one_or_none()
    if run is None:
        raise EvalNotFoundError(f"Evaluation run '{run_id}' not found for this team.")
    if run.status in ("queued", "running"):
        run.cancel_requested = True
        if run.status == "queued":
            run.status = "cancelled"
        await session.commit()
    return await get_eval_run_detail(session, team_id, run_id)


async def compare_eval_run(
    session: AsyncSession,
    team_id: uuid.UUID,
    run_id: uuid.UUID,
) -> EvalCompareResponse:
    """Return side-by-side comparison and trade-offs (never auto-promotes)."""
    detail = await get_eval_run_detail(session, team_id, run_id)
    notes: list[str] = []
    combos = detail.combinations
    with_acc = [c for c in combos if c.accuracy_score is not None]
    if with_acc:
        best_acc = max(with_acc, key=lambda c: c.accuracy_score or 0.0)
        notes.append(
            f"Highest score: {best_acc.prompt_label} / {best_acc.model} "
            f"({(best_acc.accuracy_score or 0) * 100:.1f}%, {best_acc.scoring_method})."
        )
    with_lat = [c for c in combos if c.avg_latency_ms is not None]
    if with_lat:
        fastest = min(with_lat, key=lambda c: c.avg_latency_ms or float("inf"))
        notes.append(
            f"Lowest avg latency: {fastest.prompt_label} / {fastest.model} "
            f"({fastest.avg_latency_ms:.1f} ms)."
        )
    with_cost = [c for c in combos if c.estimated_cost_inr is not None]
    if with_cost:
        cheapest = min(with_cost, key=lambda c: c.estimated_cost_inr or 0)
        notes.append(
            f"Lowest estimated cost: {cheapest.prompt_label} / {cheapest.model} "
            f"(₹{cheapest.estimated_cost_inr:.6f}, status={cheapest.pricing_status})."
        )
    else:
        notes.append("Cost comparison unavailable: model pricing is unconfigured.")
    notes.append("Trade-off review is manual; promotion is never automatic.")
    return EvalCompareResponse(
        run_id=detail.id,
        dataset_name=detail.dataset_name,
        dataset_version=detail.dataset_version,
        combinations=combos,
        tradeoff_summary=notes,
    )
