"""HTTP routes for background evaluation runs, case results, and comparisons (M6)."""

from __future__ import annotations

import asyncio
import functools
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.evaluations.runner import default_http_gateway_caller, execute_eval_run
from app.evaluations.schemas import (
    EvalCaseResultRead,
    EvalCompareResponse,
    EvalRunCreateRequest,
    EvalRunDetailRead,
    EvalRunRead,
)
from app.evaluations.service import (
    EvalNotFoundError,
    EvalValidationError,
    cancel_eval_run,
    compare_eval_run,
    create_eval_run,
    get_eval_run_detail,
    list_eval_case_results,
    list_eval_runs,
)
from app.teams.service import TeamNotFoundError

router = APIRouter(prefix="/api/teams/{team_id}/evaluations", tags=["Evaluations"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.post("", response_model=EvalRunDetailRead, status_code=status.HTTP_202_ACCEPTED)
async def create_eval_run_endpoint(
    team_id: uuid.UUID,
    payload: EvalRunCreateRequest,
    request: Request,
    x_tomato_eval_api_key: str | None = Header(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> EvalRunDetailRead:
    """Queue an asynchronous evaluation run executed strictly through the Gateway."""
    settings = request.app.state.settings
    eval_api_key = (x_tomato_eval_api_key or "").strip() or settings.eval_gateway_api_key
    if not eval_api_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Supply a team API key via X-Tomato-Eval-Api-Key header or configure EVAL_GATEWAY_API_KEY.",
        )

    try:
        detail, is_new = await create_eval_run(session, team_id, payload)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except EvalValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if is_new:
        caller = getattr(request.app.state, "eval_gateway_caller", None) or functools.partial(
            default_http_gateway_caller,
            settings.gateway_url,
            settings.eval_request_timeout_seconds,
        )
        task = asyncio.create_task(
            execute_eval_run(
                request.app.state.db.session_factory,
                detail.id,
                api_key=eval_api_key,
                gateway_caller=caller,
            )
        )
        tasks = getattr(request.app.state, "eval_tasks", set())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        request.app.state.eval_tasks = tasks

    return detail


@router.get("", response_model=list[EvalRunRead])
async def list_eval_runs_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> list[EvalRunRead]:
    try:
        return await list_eval_runs(session, team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{run_id}", response_model=EvalRunDetailRead)
async def get_eval_run_endpoint(
    team_id: uuid.UUID,
    run_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> EvalRunDetailRead:
    try:
        return await get_eval_run_detail(session, team_id, run_id)
    except EvalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{run_id}/cases", response_model=list[EvalCaseResultRead])
async def list_eval_cases_endpoint(
    team_id: uuid.UUID,
    run_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> list[EvalCaseResultRead]:
    try:
        return await list_eval_case_results(session, team_id, run_id)
    except EvalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{run_id}/cancel", response_model=EvalRunDetailRead)
async def cancel_eval_run_endpoint(
    team_id: uuid.UUID,
    run_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> EvalRunDetailRead:
    try:
        return await cancel_eval_run(session, team_id, run_id)
    except EvalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{run_id}/compare", response_model=EvalCompareResponse)
async def compare_eval_run_endpoint(
    team_id: uuid.UUID,
    run_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> EvalCompareResponse:
    try:
        return await compare_eval_run(session, team_id, run_id)
    except EvalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
