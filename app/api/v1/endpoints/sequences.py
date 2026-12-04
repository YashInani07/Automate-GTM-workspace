from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List
from datetime import datetime, timezone

import app.crud as crud
import app.schemas as schemas
from app.core.database import SessionLocal, get_db
from app.models.sequence_enrollment import SequenceEnrollment
from app.services.sequence_engine import EXECUTABLE_STATUSES, close_enrollment, dispatch, sequence_engine

router = APIRouter()
companies_router = APIRouter()
enrollments_router = APIRouter()
messages_router = APIRouter()


# -------------------- SEQUENCE CRUD --------------------

@router.post("", response_model=schemas.SequenceResponse, status_code=status.HTTP_201_CREATED)
async def create_sequence_endpoint(
    sequence_in: schemas.SequenceCreate, db: AsyncSession = Depends(get_db)
):
    return await crud.create_sequence(db, obj_in=sequence_in)


@router.get("", response_model=List[schemas.SequenceResponse])
async def list_sequences_endpoint(
    skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)
):
    return await crud.get_sequences(db, skip=skip, limit=limit)


@router.get("/{sequence_id}", response_model=schemas.SequenceResponse)
async def get_sequence_endpoint(
    sequence_id: int, db: AsyncSession = Depends(get_db)
):
    seq = await crud.get_sequence(db, sequence_id)
    if not seq:
        raise HTTPException(status_code=404, detail="Sequence not found")
    return seq


@router.put("/{sequence_id}", response_model=schemas.SequenceResponse)
async def update_sequence_endpoint(
    sequence_id: int, sequence_in: schemas.SequenceUpdate, db: AsyncSession = Depends(get_db)
):
    seq = await crud.update_sequence(db, sequence_id, obj_in=sequence_in)
    if not seq:
        raise HTTPException(status_code=404, detail="Sequence not found")
    return seq


@router.delete("/{sequence_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_sequence_endpoint(
    sequence_id: int, db: AsyncSession = Depends(get_db)
):
    success = await crud.delete_sequence(db, sequence_id)
    if not success:
        raise HTTPException(status_code=404, detail="Sequence not found")
    return None


# -------------------- COMPANY ENROLLMENTS --------------------

@companies_router.post("/{company_id}/enroll", response_model=schemas.EnrollmentResponse)
async def enroll_company_endpoint(
    company_id: int, enroll_in: schemas.EnrollmentCreate, db: AsyncSession = Depends(get_db)
):
    try:
        enrollment = await sequence_engine.enroll_company(
            db=db,
            company_id=company_id,
            sequence_id=enroll_in.sequence_id,
            contact_email=enroll_in.contact_email,
            start_immediately=enroll_in.start_immediately
        )
        return enrollment
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@companies_router.get("/{company_id}/enrollments", response_model=List[schemas.EnrollmentResponse])
async def list_company_enrollments_endpoint(
    company_id: int, db: AsyncSession = Depends(get_db)
):
    company = await crud.get_company(db, company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found")
    return await crud.get_enrollments_by_company(db, company_id=company_id)


# -------------------- ENROLLMENT ACTIONS --------------------

async def _get_enrollment_or_404(db: AsyncSession, enrollment_id: int) -> SequenceEnrollment:
    enrollment = await crud.get_enrollment(db, enrollment_id)
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    return enrollment


@enrollments_router.post("/{enrollment_id}/pause", response_model=schemas.EnrollmentResponse)
async def pause_enrollment_endpoint(enrollment_id: int, db: AsyncSession = Depends(get_db)):
    enrollment = await _get_enrollment_or_404(db, enrollment_id)
    if enrollment.status != "active":
        raise HTTPException(status_code=400, detail="Only active enrollments can be paused")
    await close_enrollment(db, enrollment, "paused", "sequence_paused")
    await db.commit()
    return await crud.get_enrollment(db, enrollment_id)


@enrollments_router.post("/{enrollment_id}/resume", response_model=schemas.EnrollmentResponse)
async def resume_enrollment_endpoint(enrollment_id: int, db: AsyncSession = Depends(get_db)):
    enrollment = await _get_enrollment_or_404(db, enrollment_id)
    if enrollment.status != "paused":
        raise HTTPException(status_code=400, detail="Only paused enrollments can be resumed")

    enrollment.status = "active"
    db.add(enrollment)

    # Re-arm the current step if it never went out; otherwise move on to the next step.
    current = next((m for m in enrollment.messages if m.step_number == enrollment.current_step), None)
    if current and current.status in ("cancelled", "scheduled", "failed", "draft"):
        current.status = "scheduled"
        current.scheduled_at = datetime.now(timezone.utc)
        await db.commit()
        dispatch(current)
        await crud.create_audit_log(db, enrollment.company_id, "sequence_resumed", "success", {
            "enrollment_id": enrollment.id, "rescheduled_message_id": current.id,
        })
    else:
        await crud.create_audit_log(db, enrollment.company_id, "sequence_resumed", "success", {
            "enrollment_id": enrollment.id,
        })
        await sequence_engine.schedule_next_step(db, enrollment_id)

    await db.commit()
    return await crud.get_enrollment(db, enrollment_id)


@enrollments_router.post("/{enrollment_id}/cancel", response_model=schemas.EnrollmentResponse)
async def cancel_enrollment_endpoint(enrollment_id: int, db: AsyncSession = Depends(get_db)):
    enrollment = await _get_enrollment_or_404(db, enrollment_id)
    await close_enrollment(db, enrollment, "cancelled", "sequence_cancelled", {"reason": "Cancelled by user"})
    await db.commit()
    return await crud.get_enrollment(db, enrollment_id)


# -------------------- MESSAGE ACTIONS --------------------

@messages_router.post("/{message_id}/send", response_model=schemas.OutreachMessageResponse)
async def send_message_endpoint(message_id: int, db: AsyncSession = Depends(get_db)):
    """Manually send a drafted/failed step now (human-in-the-loop approval)."""
    message = await crud.get_outreach_message(db, message_id)
    if not message:
        raise HTTPException(status_code=404, detail="Message not found")
    if message.status not in EXECUTABLE_STATUSES:
        raise HTTPException(status_code=400, detail=f"Message is '{message.status}' and cannot be sent")

    await sequence_engine.execute_step(message_id, manual_send=True)

    # execute_step uses its own session; read the result fresh.
    async with SessionLocal() as fresh:
        updated = await crud.get_outreach_message(fresh, message_id)
    if updated.status == "failed":
        raise HTTPException(status_code=502, detail=updated.error_message or "Send failed")
    return updated
