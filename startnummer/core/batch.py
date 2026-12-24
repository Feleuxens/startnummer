"""Saved batches, review revisions, jobs, and publication records."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from startnummer.core.analysis_setup import AnalysisSetup
from startnummer.core.enums import Status
from startnummer.core.interfaces import EntryList
from startnummer.core.record import Album, AnalysisRecord


def now() -> datetime:
    return datetime.now(UTC)


class WorkflowError(Exception):
    """An expected, safe-to-display workflow error."""


class Missing(WorkflowError):
    pass


class Conflict(WorkflowError):
    pass


class AnalysisDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    record: AnalysisRecord


GalleryKind = Literal["chevereto", "leafshutter"]


def gallery_key(gallery: str, instance: str) -> str:
    """Names one gallery installation: its kind and normalized base URL."""
    return f"{gallery}:{instance.rstrip('/')}"


class Destination(BaseModel):
    gallery: GalleryKind = "chevereto"
    instance: str
    # Chevereto uses positive integers; Leafshutter uses 10-character short IDs.
    image_id: int | str
    page_url: str
    gallery_identity: str | None = None
    # Leafshutter reads a photo through its album.
    album_id: str | None = None

    @model_validator(mode="after")
    def gallery_ids(self):
        if self.gallery == "chevereto":
            if not isinstance(self.image_id, int) or isinstance(self.image_id, bool) or self.image_id <= 0:
                raise ValueError("Chevereto image IDs are positive integers")
        elif not (
            isinstance(self.image_id, str)
            and len(self.image_id) == 10
            and self.image_id.isascii()
            and self.image_id.isalnum()
            and self.album_id is not None
            and len(self.album_id) == 10
            and self.album_id.isascii()
            and self.album_id.isalnum()
        ):
            raise ValueError("Leafshutter destinations need short photo and album IDs")
        return self

    @property
    def key(self) -> str:
        return gallery_key(self.gallery, self.instance)


class Placement(BaseModel):
    """A photo in one gallery, with the description Startnummer last saw there."""

    destination: Destination
    current_description: str | None = None


class PhotoSource(BaseModel):
    """Where a photo came from; it never changes after import."""

    kind: Literal["upload", "chevereto", "leafshutter"] = "upload"
    gallery_key: str | None = None


class PublishTarget(BaseModel):
    """The gallery a batch publishes to, and the album new photos go to there."""

    gallery: GalleryKind
    instance: str
    # The album for photos the gallery doesn't have yet. Without album_id, the
    # first Apply that creates photos resolves album_url (Chevereto) or makes a
    # new album with album_title (Leafshutter).
    album_id: str | None = None
    album_url: str | None = None
    album_title: str | None = None

    @property
    def key(self) -> str:
        return gallery_key(self.gallery, self.instance)


class Photo(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    id: UUID = Field(default_factory=uuid4)
    display_name: str
    blob_key: str
    content_hash: str
    size: int
    mime_type: str
    width: int = 0
    height: int = 0
    date_modified: datetime | None = None
    date_taken: datetime | None = None
    date_taken_read: bool = False
    source: PhotoSource = Field(default_factory=PhotoSource)
    # The photo in the batch's publishing target, or None while it isn't
    # there. Review and approval compare captions with this description.
    destination: Destination | None = None
    current_description: str | None = None
    # The photo in every other gallery, kept while another one is the target.
    placements: list[Placement] = Field(default_factory=list)
    analysis: AnalysisDocument | None = None
    proposal: str | None = None
    caption: str | None = None
    caption_edited: bool = False
    revision: int = 0
    approved_revision: int | None = None
    replace_existing: bool = False
    conflicts_resolved: bool = False

    @model_validator(mode="before")
    @classmethod
    def imported_source(cls, data):
        # Documents from before sources were recorded came from their destination.
        if isinstance(data, dict) and "source" not in data and (destination := data.get("destination")):
            parsed = Destination.model_validate(destination)
            data = {**data, "source": {"kind": parsed.gallery, "gallery_key": parsed.key}}
        return data

    def placement(self, key: str) -> Placement | None:
        if self.destination is not None and self.destination.key == key:
            return Placement(destination=self.destination, current_description=self.current_description)
        return next((p for p in self.placements if p.destination.key == key), None)

    def record_description(self, destination: Destination, value: str | None) -> bool:
        """Remember a gallery's live description; True when it is the target's."""
        if self.destination is not None and self.destination == destination:
            self.current_description = value
            return True
        for placement in self.placements:
            if placement.destination == destination:
                placement.current_description = value
                return False
        raise Missing("The photo is no longer recorded in this gallery")

    def _keep_approval(self, was_approved: bool) -> None:
        # An approval stays valid unless it would now replace a description
        # the photographer hasn't reviewed.
        if was_approved and self.can_approve:
            self.approved_revision = self.revision

    def place(self, destination: Destination, live: str | None, target_key: str | None) -> None:
        """Record a photo a gallery has now, such as one Startnummer created."""
        if self.destination is None and destination.key == target_key:
            was_approved = self.approved
            self.destination, self.current_description = destination, live
            self.replace_existing = False
            self.changed()
            self._keep_approval(was_approved)
            return
        try:
            if self.record_description(destination, live) and self.approved and not self.can_approve:
                self.changed()
        except Missing:
            self.placements.append(Placement(destination=destination, current_description=live))

    def forget(self, destination: Destination) -> None:
        """Remove a gallery's photo after it was moved to that gallery's trash."""
        if self.destination == destination:
            was_approved = self.approved
            self.destination, self.current_description, self.replace_existing = None, None, False
            self.changed()
            self._keep_approval(was_approved)
        else:
            self.placements = [p for p in self.placements if p.destination != destination]

    def retarget(self, key: str | None) -> None:
        """Make the placement in another gallery the one review compares with."""
        if (self.destination.key if self.destination else None) == key:
            return
        before, was_approved = self.current_description, self.approved
        if self.destination is not None:
            self.placements.append(
                Placement(destination=self.destination, current_description=self.current_description)
            )
        target = next((p for p in self.placements if p.destination.key == key), None)
        if target is not None:
            self.placements.remove(target)
        self.destination = target.destination if target else None
        self.current_description = target.current_description if target else None
        if self.current_description != before:
            self.replace_existing = False
        self.changed()
        self._keep_approval(was_approved)

    @property
    def approved(self) -> bool:
        return self.approved_revision is not None and self.approved_revision == self.revision

    @property
    def can_approve(self) -> bool:
        return bool(
            self.caption
            and self.caption.strip()
            and self.analysis is not None
            and (not self.current_description or self.replace_existing or self.current_description == self.caption)
        )

    @property
    def eligible(self) -> bool:
        status = self.analysis.record.status if self.analysis else Status.PENDING
        return self.can_approve and (status is Status.AUTO or self.conflicts_resolved)

    def changed(self) -> None:
        self.revision += 1
        self.approved_revision = None


class AnalysisRun(BaseModel):
    """The models, thresholds, and device behind a batch's latest analysis."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    setup: AnalysisSetup
    device: str | None = None
    finished_at: datetime = Field(default_factory=now)


class Batch(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    schema_version: Literal[1] = 1
    album: Album
    roster: EntryList
    photos: list[Photo]
    # None until a gallery is chosen, for example for uploaded photos.
    target: PublishTarget | None = None
    # None before the first analysis, and for analyses from before this was recorded.
    analyzed_with: AnalysisRun | None = None
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)

    @model_validator(mode="before")
    @classmethod
    def imported_target(cls, data):
        # Older batches publish where their photos came from.
        if isinstance(data, dict) and "target" not in data:
            for photo in data.get("photos") or []:
                destination = photo.get("destination") if isinstance(photo, dict) else None
                if destination:
                    parsed = Destination.model_validate(destination)
                    data = {**data, "target": {"gallery": parsed.gallery, "instance": parsed.instance}}
                    break
        return data

    def photo(self, photo_id: UUID) -> Photo:
        for photo in self.photos:
            if photo.id == photo_id:
                return photo
        raise Missing("Photo not found")


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    FAILED = "failed"
    DONE = "done"
    CANCELLED = "cancelled"


class Job(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    id: UUID = Field(default_factory=uuid4)
    owner_id: UUID
    batch_id: UUID
    state: JobState = JobState.QUEUED
    attempts: int = 0
    max_attempts: int = 3
    lease_token: UUID | None = None
    lease_until: datetime | None = None
    completed: int = 0
    total: int = 0
    phase: str = "queued"
    error: str | None = None
    created_at: datetime = Field(default_factory=now)


class JobSource(Protocol):
    def claim(self, lease_seconds: int) -> Job | None: ...
    def heartbeat(self, job: Job, lease_seconds: int, completed: int, phase: str) -> bool: ...
    def fail(self, job: Job, error: str) -> None: ...


class WriteState(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    UNCHANGED = "unchanged"
    CONFLICT = "conflict"
    FAILURE = "failure"


class DescriptionWrite(BaseModel):
    destination: Destination
    expected: str | None
    replacement: str | None


class PhotoCreate(BaseModel):
    """Upload a photo to a gallery that doesn't have it yet."""

    target: PublishTarget
    album_id: str
    filename: str
    mime_type: str
    blob_key: str
    description: str | None
    # Lets the gallery recognize a retried upload of this operation.
    external_id: str
    date_modified: datetime | None = None
    # The gallery's handle for this upload, saved before any bytes are sent so a
    # retry can find or resume it: Leafshutter's tus address, or Chevereto's
    # newest photo ID and the time of the one upload attempt it allows.
    upload_ref: str | None = None


class WriteResult(BaseModel):
    state: WriteState
    live_value: str | None = None
    error: str | None = None
    # The photo a create made, or found already in the album.
    destination: Destination | None = None


class DescriptionWriter(Protocol):
    def write(self, change: DescriptionWrite) -> WriteResult: ...
    def inspect(self, change: DescriptionWrite) -> WriteResult: ...


class PhotoCreator(Protocol):
    """A gallery that can receive new photos."""

    def begin_upload(self, create: PhotoCreate, size: int) -> str: ...
    # fresh: upload_ref was saved just now, so nothing was sent under it yet.
    def send_upload(self, create: PhotoCreate, data: bytes, *, fresh: bool = False) -> WriteResult: ...
    def upload_outcome(self, create: PhotoCreate) -> WriteResult: ...
    def trash(self, destination: Destination, expected: str | None) -> WriteResult: ...


class Publication(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    id: UUID = Field(default_factory=uuid4)
    owner_id: UUID
    batch_id: UUID
    photo_id: UUID
    revision: int
    kind: Literal["update", "create"] = "update"
    change: DescriptionWrite | None = None
    create: PhotoCreate | None = None
    result: WriteResult = Field(default_factory=lambda: WriteResult(state=WriteState.PENDING))
    restored: bool = False
    created_at: datetime = Field(default_factory=now)

    @model_validator(mode="after")
    def one_change(self):
        if (self.kind == "update") != (self.change is not None) or (self.kind == "create") != (self.create is not None):
            raise ValueError("An update needs a change and a create needs a photo to upload")
        return self
