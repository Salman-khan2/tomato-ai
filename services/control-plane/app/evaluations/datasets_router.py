"""HTTP routes for team-isolated evaluation datasets (M6)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.evaluations.schemas import (
    DatasetCreateRequest,
    DatasetDetailRead,
    DatasetRead,
    DatasetUpdateRequest,
)
from app.evaluations.service import (
    DatasetConflictError,
    DatasetNotFoundError,
    create_dataset,
    delete_dataset,
    get_dataset_detail,
    list_datasets,
    update_dataset,
)
from app.teams.service import TeamNotFoundError

router = APIRouter(prefix="/api/teams/{team_id}/datasets", tags=["Datasets"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.post("", response_model=DatasetDetailRead, status_code=status.HTTP_201_CREATED)
async def create_dataset_endpoint(
    team_id: uuid.UUID,
    payload: DatasetCreateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> DatasetDetailRead:
    try:
        return await create_dataset(session, team_id, payload)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DatasetConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("", response_model=list[DatasetRead])
async def list_datasets_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> list[DatasetRead]:
    try:
        return await list_datasets(session, team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{dataset_id}", response_model=DatasetDetailRead)
async def get_dataset_endpoint(
    team_id: uuid.UUID,
    dataset_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> DatasetDetailRead:
    try:
        return await get_dataset_detail(session, team_id, dataset_id)
    except DatasetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/{dataset_id}", response_model=DatasetDetailRead)
async def update_dataset_endpoint(
    team_id: uuid.UUID,
    dataset_id: uuid.UUID,
    payload: DatasetUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> DatasetDetailRead:
    try:
        return await update_dataset(session, team_id, dataset_id, payload)
    except DatasetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dataset_endpoint(
    team_id: uuid.UUID,
    dataset_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    try:
        await delete_dataset(session, team_id, dataset_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except DatasetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
