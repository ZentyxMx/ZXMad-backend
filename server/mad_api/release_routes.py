"""API routes for release management."""

from fastapi import APIRouter, Depends, HTTPException
from typing import List

from .main import state
from .release_engine import Release

router = APIRouter(prefix="/releases", tags=["releases"])

@router.post("/request")
async def request_release(
    version: str,
    environment: str,
    commit_hash: str,
    goal_id: str,
    metadata: dict = None
):
    """Request a new release."""
    if not state.release_engine:
        raise HTTPException(status_code=500, detail="Release engine not initialized")
    
    # For now, we'll use a mock employee ID
    # In production, this would come from the authenticated user
    employee_id = "employee_mock"
    
    # Get the goal to verify it exists
    goal = state.store.load_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    
    # Create and start the release
    release = await state.release_engine.request_release(
        goal=goal,
        version=version,
        environment=environment,
        commit_hash=commit_hash,
        metadata=metadata
    )
    
    return {
        "status": "success",
        "release_id": release.id,
        "status": release.status
    }

@router.get("/{release_id}")
async def get_release(release_id: str):
    """Get a specific release."""
    if not state.release_engine:
        raise HTTPException(status_code=500, detail="Release engine not initialized")
    
    release = state.release_engine.get_release(release_id)
    if not release:
        raise HTTPException(status_code=404, detail="Release not found")
    
    return release

@router.get("/goal/{goal_id}")
async def list_releases_for_goal(goal_id: str):
    """List all releases for a specific goal."""
    if not state.release_engine:
        raise HTTPException(status_code=500, detail="Release engine not initialized")
    
    releases = state.release_engine.list_releases(goal_id)
    return releases
