"""Records of model tests: their settings, progress, and counts. Never photo-level results."""

from uuid import UUID, uuid4

from sqlalchemy import delete, select, update

from startnummer.adapters.db.schema import BatchRow, InstanceRow, JobRow, ModelTestRow
from startnummer.adapters.db.store import Store
from startnummer.core.batch import Conflict, JobState, Missing, now

ACTIVE = ("queued", "running", "open")


class ModelTestStore:
    def __init__(self, store: Store):
        self.store = store

    def create(self, owner_id: UUID, batch_id: UUID, document: dict) -> ModelTestRow:
        with self.store.transaction(owner_id) as session:
            # Administrators share the worker, so the whole installation runs one test at a time.
            session.scalar(select(InstanceRow).where(InstanceRow.id == 1).with_for_update())
            if session.scalar(select(ModelTestRow.id).where(ModelTestRow.state.in_(ACTIVE)).limit(1)):
                raise Conflict("Another model test is still open; close it before starting a new one")
            batch = select(BatchRow.id).where(BatchRow.id == batch_id, BatchRow.owner_id == owner_id)
            if session.scalar(batch.with_for_update()) is None:
                raise Missing("Batch not found")
            row = ModelTestRow(
                id=uuid4(), owner_id=owner_id, batch_id=batch_id, state="queued", document=document, created_at=now()
            )
            session.add(row)
            return row

    def list(self, owner_id: UUID) -> list[ModelTestRow]:
        with self.store.transaction() as session:
            return list(
                session.scalars(
                    select(ModelTestRow)
                    .where(ModelTestRow.owner_id == owner_id)
                    .order_by(ModelTestRow.created_at.desc())
                )
            )

    def get(self, owner_id: UUID, test_id: UUID) -> ModelTestRow:
        with self.store.transaction() as session:
            row = session.scalar(
                select(ModelTestRow).where(ModelTestRow.id == test_id, ModelTestRow.owner_id == owner_id)
            )
            if row is None:
                raise Missing("Model test not found")
            return row

    def claim(self) -> ModelTestRow | None:
        """The waiting test, unless an album is waiting for analysis."""
        with self.store.transaction() as session:
            if session.scalar(select(JobRow.id).where(JobRow.state == JobState.QUEUED).limit(1)):
                return None
            row = session.scalar(
                select(ModelTestRow)
                .where(ModelTestRow.state == "queued")
                .order_by(ModelTestRow.created_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if row is not None:
                row.state = "running"
            return row

    def save(self, test_id: UUID, document: dict, *, expected: str, state: str | None = None) -> bool:
        """Update an active test; False once it was closed elsewhere."""
        with self.store.transaction() as session:
            changed = session.execute(
                update(ModelTestRow)
                .where(ModelTestRow.id == test_id, ModelTestRow.state == expected)
                .values(document=document, state=state or expected)
            )
            return changed.rowcount == 1

    def state(self, test_id: UUID) -> str | None:
        with self.store.transaction() as session:
            return session.scalar(select(ModelTestRow.state).where(ModelTestRow.id == test_id))

    def close(self, owner_id: UUID, test_id: UUID | None = None) -> None:
        with self.store.transaction() as session:
            statement = update(ModelTestRow).where(ModelTestRow.owner_id == owner_id, ModelTestRow.state.in_(ACTIVE))
            if test_id is not None:
                statement = statement.where(ModelTestRow.id == test_id)
            session.execute(statement.values(state="closed"))

    def lost(self, owner_id: UUID, test_id: UUID, error: str) -> None:
        """Close an open test and say why, keeping its counts."""
        document = {**self.get(owner_id, test_id).document, "error": error}
        if not self.save(test_id, document, expected="open", state="closed"):
            self.close(owner_id, test_id)

    def close_abandoned(self) -> None:
        """Tests end with the worker that held them."""
        with self.store.transaction() as session:
            session.execute(
                update(ModelTestRow).where(ModelTestRow.state.in_(("running", "open"))).values(state="closed")
            )

    def delete(self, owner_id: UUID, test_id: UUID) -> None:
        self.get(owner_id, test_id)
        with self.store.transaction() as session:
            removed = session.execute(
                delete(ModelTestRow).where(
                    ModelTestRow.id == test_id, ModelTestRow.owner_id == owner_id, ModelTestRow.state.not_in(ACTIVE)
                )
            )
            if removed.rowcount != 1:
                raise Conflict("Close this model test before deleting its results")
