"""HTTP contracts used to generate the frontend's TypeScript client."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator, model_validator

from startnummer.adapters.runtime import Backend
from startnummer.app.settings import DEFAULT_MAX_CONCURRENT_JOBS
from startnummer.core.analysis_setup import AnalysisSetup, ModelInfo, Preset
from startnummer.core.batch import Batch, DescriptionWrite, Job, Publication
from startnummer.core.description import caption_name_key
from startnummer.core.enums import Lang, Sport
from startnummer.core.interfaces import EntryList
from startnummer.core.models import CaptionNameOverride, RankingKind
from startnummer.core.sports.athletics import AthleticsDiscipline

# Races are named by an album; the service checks that the album has the race.
RaceId = Annotated[str, StringConstraints(pattern=r"^(contest|race)-[0-9a-z]{1,32}$")]
DisciplineChoice = AthleticsDiscipline | RaceId


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    username: str
    password: str


class GalleryInfo(BaseModel):
    kind: Literal["chevereto", "leafshutter"]
    url: str
    # Whether Apply can add photos the gallery doesn't have yet.
    creates: bool = False


class SessionInfo(BaseModel):
    username: str
    gallery_url: str | None = None
    galleries: list[GalleryInfo] = Field(default_factory=list)
    is_admin: bool = False
    # Two-factor authentication is required and this account must add a method first.
    second_factor_setup_required: bool = False


class SecondFactorPrompt(BaseModel):
    """A password was accepted; one more step completes the sign-in."""

    ticket: str
    totp: bool
    # PublicKeyCredentialRequestOptionsJSON when the account has passkeys.
    passkey_options: dict[str, Any] | None = None


class LoginResult(BaseModel):
    session: SessionInfo | None = None
    second_factor: SecondFactorPrompt | None = None


class SecondFactorLogin(Input):
    ticket: SecretStr = Field(min_length=1, max_length=128)
    code: str | None = Field(default=None, max_length=16)
    passkey: dict[str, Any] | None = None


class PasskeyChallenge(BaseModel):
    ticket: str
    options: dict[str, Any]


class PasskeyLogin(Input):
    ticket: SecretStr = Field(min_length=1, max_length=128)
    credential: dict[str, Any]


class PasswordConfirmation(Input):
    password: SecretStr = Field(min_length=1, max_length=1024)


class AuthenticatorSetup(BaseModel):
    ticket: str
    secret: str
    uri: str
    # An SVG data URI with the otpauth:// URI as a QR code.
    qr_code: str


class AuthenticatorConfirmation(Input):
    ticket: SecretStr = Field(min_length=1, max_length=128)
    label: str = Field(default="", max_length=120)
    code: str = Field(min_length=1, max_length=16)


class PasskeyRegistration(Input):
    ticket: SecretStr = Field(min_length=1, max_length=128)
    label: str = Field(default="", max_length=120)
    credential: dict[str, Any]


class SecondFactorInfo(BaseModel):
    id: UUID
    kind: Literal["totp", "passkey"]
    label: str
    created_at: datetime
    last_used_at: datetime | None = None


class SecondFactorOverview(BaseModel):
    required: bool
    authenticators: list[SecondFactorInfo]
    passkeys: list[SecondFactorInfo]


class SecondFactorPolicy(Input):
    revision: int = Field(ge=0)
    second_factor_required: bool


class AdminConfirmation(Input):
    administrator_password: SecretStr = Field(min_length=1, max_length=1024)


class AuthStatus(BaseModel):
    setup_required: bool
    registration_enabled: bool


class Registration(Input):
    username: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
    password: SecretStr = Field(min_length=12, max_length=1024)
    invitation: SecretStr | None = Field(default=None, max_length=128)


class Setup(Registration):
    code: SecretStr = Field(min_length=1, max_length=256)


class PasswordChange(Input):
    current_password: SecretStr = Field(min_length=1, max_length=1024)
    password: SecretStr = Field(min_length=12, max_length=1024)


class AdminPasswordReset(Input):
    administrator_password: SecretStr = Field(min_length=1, max_length=1024)
    password: SecretStr = Field(min_length=12, max_length=1024)


class AccountAccess(Input):
    disabled: bool


class AccountAccessResult(BaseModel):
    disabled: bool
    review_cleared: bool


class RegistrationPolicy(Input):
    revision: int = Field(ge=0)
    registration_enabled: bool


class UserInfo(BaseModel):
    id: UUID
    username: str
    is_admin: bool
    disabled: bool
    created_at: datetime
    second_factor: bool = False


class InvitationInfo(BaseModel):
    id: UUID
    label: str
    expires_at: datetime
    state: Literal["available", "expired", "used", "revoked"]


class InvitationCreated(InvitationInfo):
    token: str


class InvitationRequest(Input):
    label: str = Field(default="", max_length=120)
    hours: int = Field(default=48, ge=1, le=168)


class AccountAdministration(RegistrationPolicy):
    second_factor_required: bool = False
    users: list[UserInfo]
    invitations: list[InvitationInfo]


def valid_gallery_url(value):
    from urllib.parse import urlparse

    parsed = urlparse(value)
    port = parsed.port
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or (port is not None and port < 1)
    ):
        raise ValueError("Use an HTTP or HTTPS gallery URL without credentials, a query, or a fragment")
    return value.rstrip("/")


class LeafshutterConnection(Input):
    revision: int = Field(default=0, ge=0)
    url: str = Field(min_length=1, max_length=2048)
    token: SecretStr | None = None

    @field_validator("url")
    @classmethod
    def gallery_url(cls, value):
        return valid_gallery_url(value)

    @field_validator("token")
    @classmethod
    def api_token(cls, value):
        if value is not None and (
            not value.get_secret_value().startswith("lsh_")
            or len(value.get_secret_value()) > 200
            or any(char.isspace() for char in value.get_secret_value())
        ):
            raise ValueError("Paste a Leafshutter API token; it starts with lsh_")
        return value


class LeafshutterStatus(BaseModel):
    source: Literal["environment", "administration"]
    revision: int = 0
    configured: bool = False
    editable: bool = False
    url: str | None = None
    token_set: bool = False
    encryption_ready: bool = False
    error: str | None = None


class LeafshutterTest(BaseModel):
    scopes: dict[str, bool]
    message: str = "Token and scopes verified. No descriptions were written."


class CheveretoConnection(Input):
    revision: int = Field(default=0, ge=0)
    url: str = Field(min_length=1, max_length=2048)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=3306, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=255)
    username: str = Field(min_length=1, max_length=255)
    password: SecretStr | None = None
    # A user's API key for adding photos. Blank keeps the saved key.
    api_key: SecretStr | None = None
    remove_api_key: bool = False

    @field_validator("api_key")
    @classmethod
    def chevereto_key(cls, value):
        if value is not None and (
            not value.get_secret_value().startswith("chv_")
            or len(value.get_secret_value()) > 300
            or any(char.isspace() for char in value.get_secret_value())
        ):
            raise ValueError("Paste a Chevereto API key; it starts with chv_")
        return value

    @field_validator("url")
    @classmethod
    def gallery_url(cls, value):
        return valid_gallery_url(value)

    @field_validator("host")
    @classmethod
    def database_host(cls, value):
        if any(char.isspace() or char in "/@?#\\" for char in value):
            raise ValueError("Enter a database hostname or IP address")
        return value


class IntegrationStatus(BaseModel):
    source: Literal["environment", "administration"]
    revision: int = 0
    configured: bool = False
    editable: bool = False
    url: str | None = None
    host: str = ""
    port: int = 3306
    database: str = ""
    username: str = ""
    password_set: bool = False
    api_key_set: bool = False
    encryption_ready: bool = False
    error: str | None = None
    legacy_photos: int = 0
    legacy_confirmed: bool = False


class ConnectionTest(BaseModel):
    version: str
    message: str = "Connection and Chevereto 4.5.9 schema verified. No descriptions were written."
    # Set when an API key was checked: photos can be added.
    uploads: bool = False


class IntegrationRevision(Input):
    revision: int = Field(ge=0)


class RuntimeSettings(Input):
    revision: int = Field(default=0, ge=0)
    max_file_bytes: int = Field(ge=1024 * 1024, le=500 * 1024 * 1024)
    max_batch_bytes: int = Field(ge=1024 * 1024, le=100 * 1024 * 1024 * 1024)
    session_ttl: int = Field(ge=60, le=86400)
    max_concurrent_jobs: int = Field(default=DEFAULT_MAX_CONCURRENT_JOBS, ge=1, strict=True)

    @model_validator(mode="after")
    def batch_contains_file(self):
        if self.max_batch_bytes < self.max_file_bytes:
            raise ValueError("Batch limit must be at least the per-photo limit")
        return self


class AnalysisSettings(Input):
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)
    revision: int = Field(default=0, ge=0)
    setup: AnalysisSetup = Field(default_factory=AnalysisSetup)


class ThresholdRange(BaseModel):
    minimum: float
    maximum: float
    default: float


class AnalysisOptions(AnalysisSettings):
    models: list[ModelInfo]
    ranges: dict[str, ThresholdRange]
    # Starting points for each model's own thresholds.
    defaults: dict[str, dict[str, float]]
    presets: list[Preset]


class CaptionNames(Input):
    revision: int = Field(default=0, ge=0)
    overrides: list[CaptionNameOverride] = Field(default_factory=list, max_length=1000)
    # Wording of placings in running captions. Leave out to keep the saved language.
    caption_language: Lang | None = None

    @model_validator(mode="after")
    def unique_names(self):
        keys = [caption_name_key(rule.source_name) for rule in self.overrides]
        if len(set(keys)) != len(keys):
            raise ValueError("Each full source name can have only one override")
        return self


class RaceEdit(Input):
    # Leave out to add a race.
    id: str | None = Field(default=None, min_length=1, max_length=64)
    # Blank restores the published name of an imported race.
    name: str = Field(default="", max_length=200)

    @field_validator("name")
    @classmethod
    def trim_name(cls, value):
        return " ".join(value.split())


class AlbumSettings(CaptionNames):
    revision: int = Field(ge=0)
    name: str
    meet_name: str | None = None
    # Running albums: the complete list of races. Leave out to keep the saved ones.
    races: list[RaceEdit] | None = Field(default=None, max_length=200)

    @field_validator("name")
    @classmethod
    def require_name(cls, value):
        if not (name := value.strip()):
            raise ValueError("Enter an album name")
        return name

    @field_validator("meet_name")
    @classmethod
    def trim_meet_name(cls, value):
        return (value or "").strip() or None


class WorkerHealth(BaseModel):
    reachable: bool
    state: Literal["starting", "idle", "busy", "unavailable"]
    active_sessions: int = 0
    # Where this worker can run models; empty for a worker from before model tests.
    devices: list[Backend] = Field(default_factory=list)


class Administration(BaseModel):
    database: bool
    storage: bool
    worker: WorkerHealth
    jobs: dict[str, int]
    settings: RuntimeSettings


class BatchSummary(BaseModel):
    id: UUID
    name: str
    updated_at: datetime
    photo_count: int


class DisciplineOption(BaseModel):
    value: AthleticsDiscipline
    de: str | None
    en: str | None


class TargetChoice(Input):
    """Publish a batch to this gallery; expected is the current target's key."""

    expected: str | None = Field(default=None, max_length=2100)
    gallery: Literal["chevereto", "leafshutter"]
    instance: str = Field(min_length=1, max_length=2048)
    # Leafshutter: an existing album for new photos, or the title of a new one.
    album_url: str | None = Field(default=None, max_length=2048)
    album_title: str | None = Field(default=None, max_length=200)

    @field_validator("album_title")
    @classmethod
    def album_name(cls, value):
        return (value or "").strip() or None

    @field_validator("instance")
    @classmethod
    def gallery_url(cls, value):
        return valid_gallery_url(value)


class Selection(Input):
    photo_id: UUID
    revision: int = Field(ge=0)


class Selected(Input):
    photos: list[Selection] = Field(min_length=1)


class DisciplineAssignment(Selected):
    # Running albums take a race ID or "no_event".
    discipline: DisciplineChoice
    # Running albums: which ranking the captions include.
    placing: Literal["keep", "none"] | RankingKind = "keep"
    caption_names_revision: int | None = Field(default=None, ge=0)
    album_settings_revision: int | None = Field(default=None, ge=0)


class DisciplineChange(BaseModel):
    photo_id: UUID
    revision: int
    display_name: str
    before_discipline: DisciplineChoice | None
    manual_discipline: bool
    before_caption: str | None
    after_caption: str | None
    caption_preserved: bool
    changed: bool


class DisciplinePreview(BaseModel):
    caption_names_revision: int | None = None
    album_settings_revision: int | None = None
    discipline: DisciplineChoice
    photos: list[DisciplineChange]


class Revision(Input):
    revision: int = Field(ge=0)


class ManualPerson(Input):
    name: str = Field(min_length=1, max_length=200)
    bib: str = Field(default="", max_length=64)
    club: str = Field(default="", max_length=200)

    @field_validator("name", "bib", "club", mode="before")
    @classmethod
    def trim_details(cls, value):
        return " ".join(value.split()) if isinstance(value, str) else value


class AddPerson(Revision):
    roster_index: int | None = Field(default=None, ge=0)
    person: ManualPerson | None = None

    @model_validator(mode="after")
    def one_person_source(self):
        if (self.roster_index is None) == (self.person is None):
            raise ValueError("Select a roster entry or enter a person's details")
        return self


class SubjectEdit(Input):
    subject: int = Field(ge=0)
    bib: str | None = None
    roster_bib: str | None = None
    roster_index: int | None = Field(default=None, ge=0)
    athlete_name: str | None = None
    club: str | None = None
    excluded_from_caption: bool | None = None
    face_session_id: str | None = None


class Edit(Input):
    revision: int = Field(ge=0)
    caption: str | None = None
    subject: int | None = Field(default=None, ge=0)
    bib: str | None = None
    roster_bib: str | None = None
    roster_index: int | None = Field(default=None, ge=0)
    athlete_name: str | None = None
    club: str | None = None
    discipline: DisciplineChoice | None = None
    placing: RankingKind | None = None
    replace_existing: bool = False
    conflicts_resolved: bool = False
    face_session_id: str | None = None
    subjects: list[SubjectEdit] = Field(default_factory=list)
    use_generated_caption: bool = False


class RosterNameEdit(Input):
    index: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=200)

    @field_validator("name")
    @classmethod
    def trim_name(cls, value):
        value = " ".join(value.split())
        if not value:
            raise ValueError("Enter a name")
        return value


class RosterSourceInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    host: str
    # The first sport is selected when a link to this host is entered.
    sports: list[Sport]
    link_help: str
    example_url: str
    file_type: Literal["HTML", "PDF"] | None
    file_help: str | None


class RosterPreview(BaseModel):
    roster: EntryList
    digest: str


class ImportFileProblem(BaseModel):
    name: str
    detail: str
    index: int | None = None


class ImportProblem(BaseModel):
    field: Literal["photos", "album", "roster"] | None = None
    detail: str
    files: list[ImportFileProblem] = Field(default_factory=list)


class BatchView(BaseModel):
    batch: Batch
    jobs: list[Job]
    publications: list[Publication]


class ChangePreview(BaseModel):
    photo_id: UUID
    revision: int
    display_name: str
    kind: Literal["update", "create"] = "update"
    # Updates: the description change. Creates: the description the new photo gets.
    change: DescriptionWrite | None = None
    description: str | None = None


class FaceBox(BaseModel):
    subject: int
    box: list[float]


class FaceView(BaseModel):
    available: bool
    session_id: str | None
    photos: dict[str, list[FaceBox]]
    expires_at: float | None = None
    undo_id: str | None = None
    undo_count: int = 0
    propagation_available: bool = False
    propagation_unavailable_reason: str | None = None


class FaceTarget(Selection):
    subject: int = Field(ge=0)


class PropagationRequest(Input):
    source: FaceTarget
    face_session_id: str = Field(min_length=1)
    caption_names_revision: int | None = Field(default=None, ge=0)
    album_settings_revision: int | None = Field(default=None, ge=0)


class PropagationApply(PropagationRequest):
    targets: list[FaceTarget] = Field(min_length=1)
    acknowledge_unsupported_bibs: bool = False
    acknowledge_tentative_names: bool = False


class PropagationUndo(Input):
    face_session_id: str = Field(min_length=1)
    undo_id: str = Field(min_length=1)


class PropagationCandidate(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    target: FaceTarget
    display_name: str
    box: list[float]
    current_name: str | None
    before_caption: str | None
    proposed_caption: str | None
    caption_preserved: bool
    reason: str | None
    state: Literal["eligible", "already_named", "blocked"]
    requires_bib_confirmation: bool = False
    replaces_tentative_name: bool = False
    warnings: list[str] = Field(default_factory=list)


class PropagationPreview(PropagationRequest):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    athlete_name: str
    candidates: list[PropagationCandidate]
    expires_at: float
    warnings: list[str] = Field(default_factory=list)
