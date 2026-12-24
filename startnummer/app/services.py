"""Batch import, caption review, and publication use cases."""

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import PurePath
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from PIL import Image

from startnummer.adapters.db.store import Store
from startnummer.adapters.entrylist.ergebnisse_leichtathletik_de import (
    LeichtathletikDeEntryListParser,
    UnsupportedRosterPage,
)
from startnummer.adapters.entrylist.raceresult import EventResults, RaceResultEvent, is_raceresult
from startnummer.adapters.entrylist.resultoverview import result_discipline
from startnummer.adapters.face.sessions import propagation_problem
from startnummer.adapters.leafshutter import UploadExpired
from startnummer.adapters.photo_dates import capture_time, modified_time
from startnummer.app.captions import album_caption_overrides, caption_overrides, caption_preferences
from startnummer.app.contracts import (
    DisciplineChange,
    DisciplinePreview,
    FaceTarget,
    ImportFileProblem,
    ImportProblem,
    PropagationCandidate,
    PropagationPreview,
    RosterPreview,
    SubjectEdit,
)
from startnummer.app.operations import effective_settings
from startnummer.core.batch import (
    AnalysisDocument,
    Batch,
    Conflict,
    DescriptionWrite,
    Missing,
    Photo,
    PhotoCreate,
    PhotoSource,
    Publication,
    PublishTarget,
    WorkflowError,
    WriteResult,
    WriteState,
)
from startnummer.core.description import build_description
from startnummer.core.entrytable import ATHLETE_AUTO, match_subject, trusted_bib_values
from startnummer.core.enums import Lang, NameOrder, Source, Sport, Status
from startnummer.core.errors import BlobNotFound
from startnummer.core.interfaces import EntryList
from startnummer.core.models import Athlete, Confident, Race, RankingKind, Subject
from startnummer.core.pipeline import STRONG_BIB_CONFIDENCE
from startnummer.core.record import Album, AnalysisRecord
from startnummer.core.sports import get
from startnummer.core.sports.athletics import AthleticsDiscipline, AthleticsEvent
from startnummer.core.sports.running import NO_EVENT, RunningEvent


@dataclass
class InputPhoto:
    name: str
    data: bytes
    destination: object = None
    description: str | None = None
    date_modified: datetime | None = None
    exceeded_limit: int | None = None


class ImportRejected(WorkflowError):
    def __init__(self, field, detail, files=()):
        super().__init__(detail)
        self.problem = ImportProblem(field=field, detail=detail, files=list(files))


class ImportConflict(ImportRejected, Conflict):
    pass


# Startnummer words placings in German or English. Countries where the event's
# language isn't clear use the account's choice.
GERMAN_COUNTRIES = {"DE", "AT", "LI"}
MULTILINGUAL_COUNTRIES = {"CH", "BE", "LU"}


def import_size_limit(limit):
    if limit < 1024 * 1024:
        return f"{limit:,} {'byte' if limit == 1 else 'bytes'}"
    return f"{limit / (1024 * 1024):g} MiB"


def run(awaitable):
    """Run an async blob operation from synchronous code."""
    return asyncio.run(awaitable)


async def chunks(data):
    yield data


@dataclass
class DownloadedSource:
    data: bytes
    date_modified: datetime | None


class Services:
    def __init__(self, store: Store, blobs, settings, sessions, gallery=None, fetch=None):
        self.store, self.blobs, self.settings = store, blobs, settings
        self.sessions, self.gallery = sessions, gallery
        self.fetch = fetch or self._fetch

    def _fetch(self, url: str, *, roster: bool = False, gallery_base: str | None = None) -> bytes:
        return self._download(url, roster=roster, gallery_base=gallery_base).data

    def _download(
        self, url: str, *, roster: bool = False, gallery_base: str | None = None, headers=None
    ) -> DownloadedSource:
        try:
            parsed = urlparse(url)
            if roster:
                allowed = parsed.scheme in ("http", "https") and parsed.hostname in self.settings.roster_hosts
                allowed = allowed and parsed.port in (None, 80, 443)
            else:
                configured = urlparse(gallery_base or self.settings.chevereto_url or "")
                allowed = (parsed.scheme, parsed.netloc) == (configured.scheme, configured.netloc)
            allowed = allowed and parsed.username is None and parsed.password is None
        except ValueError:
            allowed = False
        if not allowed:
            if roster:
                raise WorkflowError("Use a supported roster URL, upload its HTML, or choose No roster.")
            raise WorkflowError(
                "The photo URL does not belong to the configured gallery. Check the album in the gallery."
            )
        maximum = effective_settings(self.store, self.settings).max_file_bytes
        limit = min(maximum, 10 * 1024 * 1024) if roster else maximum
        try:
            with httpx.stream(
                "GET", url, headers=headers or {}, follow_redirects=False, timeout=60, trust_env=False
            ) as response:
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > limit:
                        source = "roster" if roster else "photo"
                        raise WorkflowError(f"The {source} exceeds the {import_size_limit(limit)} size limit.")
                return DownloadedSource(bytes(data), modified_time(response.headers.get("last-modified")))
        except httpx.HTTPError as exc:
            if roster:
                raise WorkflowError("Could not open the roster page. Check the URL or upload the roster HTML.") from exc
            raise WorkflowError(
                "Could not download the original. Check that it opens in the gallery, then retry."
            ) from exc

    def _gallery(self, *, kind=None, url=None):
        """The configured adapter for a destination's gallery kind or an album URL."""
        if self.gallery is None:
            raise WorkflowError("No gallery is configured")
        if not hasattr(self.gallery, "snapshot"):
            return self.gallery
        if hasattr(self.gallery, "configured"):  # Several galleries: route by kind or URL.
            return self.gallery.snapshot(kind=kind, url=url)
        return self.gallery.snapshot()

    def _read_roster(self, roster_html, roster_url, name_order, sport=Sport.ATHLETICS):
        roster_url = (roster_url or "").strip() or None
        if roster_html is not None and roster_url:
            raise ImportRejected("roster", "Choose only one roster source, Upload HTML or Supported URL.")
        raceresult = is_raceresult(roster_url)
        if roster_url and not raceresult:
            try:
                roster_html = self.fetch(roster_url, roster=True)
            except WorkflowError as exc:
                raise ImportRejected("roster", str(exc)) from exc
        roster = EntryList(name_order=name_order)
        if raceresult:
            try:
                roster = self._raceresult(roster_url).roster(name_order=name_order)
            except WorkflowError as exc:
                raise ImportRejected("roster", str(exc)) from exc
            except ValueError as exc:
                raise ImportRejected(
                    "roster", "Could not read this event's lists on my.raceresult.com. Try again or choose No roster."
                ) from exc
        elif roster_html is not None:
            try:
                roster = LeichtathletikDeEntryListParser().parse_content(
                    roster_html.decode("utf-8-sig"), name_order=name_order
                )
            except (UnsupportedRosterPage, UnicodeError) as exc:
                raise ImportRejected(
                    "roster", "Use a Competitoroverview or Resultoverview page, upload its HTML, or choose No roster."
                ) from exc
            except ValueError as exc:
                raise ImportRejected(
                    "roster",
                    "Could not read the roster entries. Try the competition's other roster page or choose No roster.",
                ) from exc
        if (raceresult or roster_html is not None) and not roster.athletes:
            raise ImportRejected(
                "roster", "This roster has no athlete entries. Choose a populated roster or No roster."
            )
        bibs = [athlete.bib for athlete in roster.athletes if athlete.bib]
        if len(set(bibs)) != len(bibs):
            raise ImportRejected(
                "roster", "The roster contains duplicate bib numbers. Correct the roster or choose No roster."
            )
        self._fit_events(roster, sport)
        return roster

    def _raceresult(self, url) -> RaceResultEvent:
        return RaceResultEvent(url, lambda address: self.fetch(address, roster=True))

    @staticmethod
    def _fit_events(roster, sport):
        """Express roster events as races for running, or as disciplines for athletics."""
        if sport is Sport.RUNNING:
            if not roster.races:
                entered = {event for athlete in roster.athletes for event in athlete.entered_events}
                roster.races = [
                    Race(id=d.value, source_name=d.de) for d in AthleticsDiscipline if d.value in entered and d.de
                ]
            known = {race.id for race in roster.races}
            for athlete in roster.athletes:
                athlete.entered_events = [event for event in athlete.entered_events if event in known]
        elif roster.races:
            disciplines = {race.id: result_discipline(race.source_name) for race in roster.races}
            for athlete in roster.athletes:
                found = [disciplines.get(event) for event in athlete.entered_events]
                athlete.entered_events = list(dict.fromkeys(d.value for d in found if d))
            roster.races = []

    def _event_results(self, url):
        """Results are optional at import: they may not be published yet."""
        try:
            return self._raceresult(url).results()
        except (WorkflowError, ValueError, KeyError, TypeError, AttributeError):
            return EventResults()

    @staticmethod
    def _roster_digest(roster):
        return hashlib.sha256(roster.model_dump_json().encode()).hexdigest()

    def preview_roster(self, roster_html, roster_url, name_order=NameOrder.AUTO, sport=Sport.ATHLETICS):
        roster = self._read_roster(roster_html, roster_url, name_order, sport)
        if not roster.athletes:
            raise ImportRejected("roster", "Choose a roster to preview.")
        return RosterPreview(roster=roster, digest=self._roster_digest(roster))

    def import_batch(
        self,
        owner_id,
        name,
        meet_name,
        photos,
        gallery_url,
        roster_html,
        roster_url,
        import_id=None,
        *,
        name_order=NameOrder.AUTO,
        roster_digest=None,
        roster_names=(),
        sport=Sport.ATHLETICS,
    ) -> Batch:
        limits = effective_settings(self.store, self.settings)
        if import_id:
            try:
                return self.store.get(owner_id, import_id)
            except Missing:
                pass
        roster_url = (roster_url or "").strip() or None
        roster = self._read_roster(roster_html, roster_url, name_order, sport)
        if roster_names and not roster_digest:
            raise ImportRejected("roster", "Preview roster names before correcting them.")
        if roster_digest is not None and roster_digest != self._roster_digest(roster):
            raise ImportConflict(
                "roster", "Roster changed since the preview. Choose Preview roster names and try again."
            )
        if len({correction.index for correction in roster_names}) != len(roster_names):
            raise ImportRejected("roster", "Correct each roster name only once.")
        for correction in roster_names:
            if correction.index >= len(roster.athletes):
                raise ImportRejected("roster", "Choose a valid roster entry.")
            roster.athletes[correction.index].name = correction.name
            roster.name_parsing[correction.index].needs_review = False
        if gallery_url:
            if photos:
                raise ImportRejected("photos", "Choose either a gallery album or uploaded photos.")
            try:
                gallery = self._gallery(url=gallery_url)
                album_name, remote = gallery.album(gallery_url)
            except Conflict as exc:
                raise ImportConflict("album", str(exc)) from exc
            except WorkflowError as exc:
                detail = str(exc).rstrip(".")
                raise ImportRejected("album", f"{detail}. Check the album URL or choose Upload images.") from exc
            except ValueError as exc:
                raise ImportRejected("album", "Enter a gallery album URL or choose Upload images.") from exc
            if not remote:
                raise ImportRejected(
                    "album", "This gallery album contains no photos. Choose another album or Upload images."
                )
            photos = []
            total = 0
            for remote_photo in remote:
                try:
                    downloaded = (
                        self._download(
                            remote_photo.source_url,
                            gallery_base=gallery.base_url,
                            headers=gallery.request_headers(remote_photo.source_url)
                            if hasattr(gallery, "request_headers")
                            else None,
                        )
                        if self.fetch == self._fetch
                        else DownloadedSource(self.fetch(remote_photo.source_url), None)
                    )
                except WorkflowError as exc:
                    failure = ImportFileProblem(name=PurePath(remote_photo.name).name, detail=str(exc))
                    raise ImportRejected("album", "A photo in the album could not be imported.", [failure]) from exc
                data = downloaded.data
                total += len(data)
                if total > limits.max_batch_bytes:
                    raise ImportRejected(
                        "album",
                        f"This album exceeds the {import_size_limit(limits.max_batch_bytes)} batch limit. "
                        "Choose a smaller album.",
                    )
                photos.append(
                    InputPhoto(
                        remote_photo.name,
                        data,
                        remote_photo.destination,
                        remote_photo.description,
                        downloaded.date_modified,
                    )
                )
            name = (name or "").strip() or album_name
        if not photos:
            raise ImportRejected("photos", "Choose at least one image to import.")
        if sum(len(p.data) for p in photos) > limits.max_batch_bytes:
            raise ImportRejected(
                "photos",
                f"The selected photos exceed the {import_size_limit(limits.max_batch_bytes)} batch limit. "
                "Select fewer photos and try again.",
            )
        # Reject invalid images before storing the batch or its bytes.
        checked = []
        failures = []
        for index, photo in enumerate(photos):
            try:
                if photo.exceeded_limit is not None or len(photo.data) > limits.max_file_bytes:
                    limit = photo.exceeded_limit or limits.max_file_bytes
                    raise WorkflowError(f"This file exceeds the {import_size_limit(limit)} per-photo limit.")
                with Image.open(BytesIO(photo.data)) as image:
                    if image.format not in {"JPEG", "MPO", "PNG", "WEBP"}:
                        raise WorkflowError(f"{image.format or 'Unknown'} format. Upload a JPEG, PNG, or WebP image.")
                    width, height = image.size
                    if width * height > 50_000_000:
                        raise WorkflowError("This image exceeds 50 megapixels. Resize it and try again.")
                    # MPO stores additional JPEG frames; serve the unchanged primary JPEG to the browser.
                    mime = "image/jpeg" if image.format == "MPO" else Image.MIME[image.format]
                    if image.getexif().get(274, 1) in {5, 6, 7, 8}:
                        width, height = height, width
                    date_taken = capture_time(image)
                    image.verify()
            except (WorkflowError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                detail = (
                    str(exc)
                    if isinstance(exc, WorkflowError)
                    else "This image could not be read. Try the original file."
                )
                failures.append(
                    ImportFileProblem(
                        name=PurePath(photo.name).name, detail=detail, index=None if gallery_url else index
                    )
                )
                continue
            checked.append((photo, width, height, mime, date_taken))
        if failures:
            if gallery_url:
                raise ImportRejected("album", "Some photos in this album could not be imported.", failures)
            raise ImportRejected("photos", "Replace or remove the files below, then retry.", failures)
        album = Album(
            owner_id=owner_id,
            name=(name or "").strip() or "New batch",
            sport=sport,
            meet_name=(meet_name or "").strip() or (roster.competition or "").strip() or None,
            roster_source=roster_url or ("uploaded roster HTML" if roster_html is not None else None),
        )
        if import_id:
            album.id = import_id
        if sport is Sport.RUNNING:
            album.races, roster.races = roster.races, []
            event = self._event_results(roster_url) if is_raceresult(roster_url) else EventResults()
            self._save_results(album, event.placings)
            if event.country in GERMAN_COUNTRIES:
                album.caption_language = Lang.DE
            elif event.country and event.country not in MULTILINGUAL_COUNTRIES:
                album.caption_language = Lang.EN
            else:
                album.caption_language = caption_preferences(self.store, owner_id).caption_language
        batch = Batch(album=album, roster=roster, photos=[])
        # A gallery album publishes back to its own gallery by default.
        if first := next((photo.destination for photo in photos if photo.destination), None):
            batch.target = PublishTarget(gallery=first.gallery, instance=first.instance)
            if first.gallery == "leafshutter":
                # Photos missing there later go back to the imported album.
                batch.target.album_id, batch.target.album_url = first.album_id, first.page_url.rsplit("/", 1)[0]
                batch.target.album_title = (name or "").strip() or None
            elif gallery_url:
                # Resolved, with its owner checked, when the first new photo needs it.
                batch.target.album_url, batch.target.album_title = gallery_url.strip(), album_name
        written = set()
        try:
            with self.store.transaction(owner_id) as session:
                if import_id:
                    try:
                        return self.store.load(session, owner_id, import_id)
                    except Missing:
                        pass
                for photo, width, height, mime, date_taken in checked:
                    digest = "sha256:" + hashlib.sha256(photo.data).hexdigest()
                    ref = run(self.blobs.put(owner_id, digest, chunks(photo.data)))
                    written.add(ref.key)
                    batch.photos.append(
                        Photo(
                            display_name=PurePath(photo.name).name,
                            content_hash=digest,
                            blob_key=ref.key,
                            size=ref.size,
                            mime_type=mime,
                            width=width,
                            height=height,
                            date_modified=photo.date_modified,
                            date_taken=date_taken,
                            date_taken_read=True,
                            source=PhotoSource(kind=photo.destination.gallery, gallery_key=photo.destination.key)
                            if photo.destination
                            else PhotoSource(),
                            destination=photo.destination,
                            current_description=photo.description,
                        )
                    )
                self.store.save(session, batch)
                session.flush()
        except BaseException:
            # Cleanup also covers commit failures. Reference checks keep blobs
            # if the commit succeeded but its acknowledgement was lost.
            with self.store.transaction(owner_id) as cleanup:
                self.store.schedule_cleanup(cleanup, owner_id, written)
            self.store.cleanup(owner_id, lambda key: run(self.blobs.delete(owner_id, key)))
            raise
        return batch

    def read_photo_dates(self, owner_id, batch_id):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            pending = [photo for photo in batch.photos if not photo.date_taken_read]
            for photo in pending:
                try:
                    with self.blobs.open(owner_id, photo.blob_key) as original, Image.open(original) as image:
                        photo.date_taken = capture_time(image)
                except (BlobNotFound, OSError, ValueError) as exc:
                    raise WorkflowError(f"Could not read photo dates: {photo.display_name}") from exc
                photo.date_taken_read = True
            if pending:
                self.store.save(session, batch)
            return batch

    def delete_batch(self, owner_id, batch_id):
        with self.store.transaction(owner_id) as session:
            self.store.load(session, owner_id, batch_id, lock=True)
            # Serialize session cleanup with worker completion and new analysis.
            self.sessions.finish(owner_id, batch_id)
            keys = self.store.delete_batch(session, owner_id, batch_id)
            self.store.schedule_cleanup(session, owner_id, keys)
        self.store.cleanup(owner_id, lambda key: run(self.blobs.delete(owner_id, key)))

    def analyze(self, owner_id, batch_id):
        def discard_session():
            if self.sessions.get(owner_id, batch_id)["available"]:
                self.sessions.finish(owner_id, batch_id)

        return self.store.enqueue(owner_id, batch_id, before_queue=discard_session)

    def edit_album_settings(self, owner_id, batch_id, settings):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            album = batch.album
            if settings.revision != album.settings_revision:
                raise Conflict("Album settings changed; reload the saved settings before editing")
            previous = album.model_copy(deep=True)
            album.name = settings.name
            album.meet_name = settings.meet_name
            album.caption_name_overrides = settings.overrides
            if settings.caption_language is not None:
                album.caption_language = settings.caption_language
            if settings.races is not None:
                album.races = self._edited_races(batch, settings.races)
            if album == previous:
                return album
            if album != previous.model_copy(update={"name": album.name}):
                self._refresh_album_captions(session, batch, previous)
            album.settings_revision += 1
            self.store.save(session, batch)
            return album

    @staticmethod
    def _edited_races(batch, edits):
        album = batch.album
        if album.sport is not Sport.RUNNING:
            if edits:
                raise WorkflowError("Only running albums have their own races")
            return []
        saved = {race.id: race for race in album.races}
        races = []
        for edit in edits:
            if edit.id is None:
                race = Race(id=f"race-{uuid4().hex[:12]}", name=edit.name or None)
            elif edit.id in saved:
                source = saved.pop(edit.id).source_name
                race = Race(id=edit.id, source_name=source, name=edit.name if edit.name != source else None)
                race.name = race.name or None
            else:
                raise Conflict("The races changed; reload the album settings before editing")
            if not race.label:
                raise WorkflowError("Enter a name for each race")
            races.append(race)
        used = {event for athlete in batch.roster.athletes for event in athlete.entered_events}
        used |= {
            photo.analysis.record.event.discipline.value
            for photo in batch.photos
            if photo.analysis and photo.analysis.record.event.discipline
        }
        for race in saved.values():
            if race.id in used:
                raise WorkflowError(f"“{race.label}” is used by photos or the roster and cannot be removed")
        return races

    def _refresh_album_captions(self, session, batch, previous):
        """Regenerate suggestions that depend on changed album details."""
        album = batch.album
        _, account_names = caption_overrides(self.store, batch.album.owner_id, session=session)
        old_names = album_caption_overrides(previous, account_names)
        new_names = album_caption_overrides(album, account_names)
        for photo in batch.photos:
            if photo.analysis is None:
                continue
            record = photo.analysis.record
            before = build_description(record, name_overrides=old_names, album=previous)
            record.meet_name = album.meet_name
            suggestion = build_description(record, name_overrides=new_names, album=album)
            if before != suggestion and self._replace_caption_suggestion(photo, suggestion):
                photo.changed()

    @staticmethod
    def _save_results(album, placings):
        races = {race.id for race in album.races}
        album.results = [placing for placing in placings if placing.race in races]
        album.results_updated_at = datetime.now(UTC) if album.results else None

    def refresh_results(self, owner_id, batch_id, revision):
        """Read the event's current results again; captions with a changed placing need approval."""
        album = self.store.get(owner_id, batch_id).album
        if album.sport is not Sport.RUNNING or not is_raceresult(album.roster_source):
            raise WorkflowError("Results are available for running albums imported from my.raceresult.com")
        try:
            event = self._raceresult(album.roster_source).results()
        except WorkflowError as exc:
            raise WorkflowError("Could not open the event's results. Saved results were kept; try again.") from exc
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise WorkflowError("Could not read the event's results. Saved results were kept.") from exc
        if not event.placings:
            raise WorkflowError("This event has no published rankings yet. Saved results were kept.")
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            if batch.album.settings_revision != revision:
                raise Conflict("Album settings changed; reload the saved settings before refreshing results")
            previous = batch.album.model_copy(deep=True)
            self._save_results(batch.album, event.placings)
            self._refresh_album_captions(session, batch, previous)
            batch.album.settings_revision += 1
            self.store.save(session, batch)
            return batch.album

    def cancel_analysis(self, owner_id, batch_id, *, require_face_cleanup=True):
        with self.store.transaction(owner_id) as session:
            self.store.load(session, owner_id, batch_id, lock=True)
            self.store.cancel(session, owner_id, batch_id)
            try:
                self.sessions.finish(owner_id, batch_id)
            except Conflict:
                if require_face_cleanup:
                    raise
                # Account containment must cancel queued work even if the worker is offline.
                return False
        return True

    def add_person(self, owner_id, batch_id, photo_id, request):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            photo = batch.photo(photo_id)
            if photo.revision != request.revision:
                raise Conflict("This photo changed; reload before adding a person")
            if request.person is not None:
                person = request.person
                athlete = Athlete(name=person.name, bib=person.bib or None, club=person.club or None)
                note = "Added manually during review"
            else:
                if not 0 <= request.roster_index < len(batch.roster.athletes):
                    raise WorkflowError("Choose a person from this batch's roster")
                athlete = batch.roster.athletes[request.roster_index].model_copy(deep=True)
                if not athlete.name.strip():
                    raise WorkflowError("The selected roster entry has no name")
                note = "Added from the roster during review"
            if photo.analysis is None:
                photo.analysis = AnalysisDocument(
                    record=AnalysisRecord(
                        owner_id=owner_id,
                        album_id=batch_id,
                        content_hash=photo.content_hash,
                        meet_name=batch.album.meet_name,
                        event=get(batch.album.sport).new_event(),
                        status=Status.NEEDS_REVIEW,
                    )
                )
            if any(
                subject.athlete
                and (subject.athlete.value.name, subject.athlete.value.bib or None)
                == (athlete.name, athlete.bib or None)
                for subject in photo.analysis.record.subjects
            ):
                raise WorkflowError(
                    "This person is already listed in the photo; select their existing entry to edit it"
                )
            photo.analysis.record.subjects.append(
                Subject(
                    athlete=Confident[Athlete](
                        value=athlete,
                        confidence=1,
                        source=Source.MANUAL,
                        note=note,
                    ),
                    identity_edited=True,
                    added_manually=True,
                )
            )
            _, names = caption_overrides(self.store, owner_id, session=session, album=batch.album)
            self._regenerate_subject_caption(photo, names, batch.album)
            photo.conflicts_resolved = False
            photo.changed()
            self.store.save(session, batch)
            return photo

    def remove_person(self, owner_id, batch_id, photo_id, subject_index, revision):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            photo = batch.photo(photo_id)
            if photo.revision != revision:
                raise Conflict("This photo changed; reload before removing a person")
            if photo.analysis is None or not 0 <= subject_index < len(photo.analysis.record.subjects):
                raise WorkflowError("Select a valid person")
            if not photo.analysis.record.subjects[subject_index].added_manually:
                raise Conflict("Only people added manually can be removed with this action")
            photo.analysis.record.subjects.pop(subject_index)
            _, names = caption_overrides(self.store, owner_id, session=session, album=batch.album)
            self._regenerate_subject_caption(photo, names, batch.album)
            photo.conflicts_resolved = False
            photo.changed()
            self.store.save(session, batch)
            return photo

    def edit(self, owner_id, batch_id, photo_id, patch):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            photo = batch.photo(photo_id)
            if photo.revision != patch.revision:
                raise Conflict("This photo changed since it was opened; reload before saving")
            fields = patch.model_fields_set
            record = photo.analysis.record if photo.analysis else None
            identity_fields = {"bib", "athlete_name", "roster_bib", "roster_index", "club"}
            corrections = patch.subjects
            if corrections and fields & (identity_fields | {"subject", "face_session_id"}):
                raise WorkflowError("Use either individual or multiple subject corrections, not both")
            if fields & identity_fields:
                if patch.subject is None:
                    raise WorkflowError("Select a valid subject")
                values = {key: getattr(patch, key) for key in fields & (identity_fields | {"face_session_id"})}
                corrections = [SubjectEdit(subject=patch.subject, **values)]
            if len({correction.subject for correction in corrections}) != len(corrections):
                raise WorkflowError("Correct each subject only once")
            if patch.use_generated_caption and "caption" in fields:
                raise WorkflowError("Choose either a manual caption or the generated caption")
            if corrections or fields & {"discipline", "placing"} or patch.use_generated_caption:
                if record is None:
                    raise Conflict("Analyze the photo before correcting subjects or discipline")
                _, names = caption_overrides(self.store, owner_id, session=session, album=batch.album)
                for correction in corrections:
                    self._edit_subject(batch, photo, correction)
                if patch.use_generated_caption:
                    photo.caption_edited = False
                if "placing" in fields:
                    self._set_placing(photo, patch.placing)
                if corrections:
                    self._regenerate_subject_caption(photo, names, batch.album)
                if "discipline" in fields:
                    self._set_discipline(photo, patch.discipline, names, batch.album)
                elif not corrections:
                    self._suggest_caption(photo, names, batch.album)
            if "caption" in fields:
                photo.caption = patch.caption
                photo.caption_edited = True
            if "replace_existing" in fields:
                photo.replace_existing = patch.replace_existing
            if "conflicts_resolved" in fields:
                photo.conflicts_resolved = patch.conflicts_resolved
            photo.changed()
            self.store.save(session, batch)
            return photo

    def refresh_caption_suggestion(self, owner_id, batch_id, photo_id, revision):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            photo = batch.photo(photo_id)
            if photo.revision != revision:
                raise Conflict("This photo changed; reload before refreshing its caption suggestion")
            if photo.analysis is None:
                raise Conflict("Analyze the photo before generating a caption suggestion")
            _, names = caption_overrides(self.store, owner_id, session=session, album=batch.album)
            suggestion = build_description(photo.analysis.record, name_overrides=names, album=batch.album)
            if self._replace_caption_suggestion(photo, suggestion):
                photo.changed()
                self.store.save(session, batch)
            return photo

    @staticmethod
    def _replace_caption_suggestion(photo, suggestion):
        if suggestion == photo.proposal and (photo.caption_edited or suggestion == photo.caption):
            return False
        photo.proposal = photo.analysis.record.description = suggestion
        if not photo.caption_edited:
            photo.caption = suggestion
        return True

    def _edit_subject(self, batch, photo, correction):
        record = photo.analysis.record
        if not 0 <= correction.subject < len(record.subjects):
            raise WorkflowError("Select a valid subject")
        subject = record.subjects[correction.subject]
        fields = correction.model_fields_set
        if correction.face_session_id is not None:
            self.sessions.validate(
                batch.album.owner_id, batch.album.id, photo.id, correction.subject, correction.face_session_id
            )
        if "excluded_from_caption" in fields:
            if correction.excluded_from_caption is None:
                raise WorkflowError("Choose whether to include the person in the caption")
            subject.excluded_from_caption = correction.excluded_from_caption
        if fields & {"bib", "athlete_name", "roster_bib", "roster_index", "club"}:
            subject.identity_edited = True
        if "bib" in fields and subject.added_manually and subject.athlete is not None:
            subject.athlete.value = subject.athlete.value.model_copy(update={"bib": correction.bib or None})
        elif "bib" in fields:
            subject.bibs = (
                [Confident[str](value=correction.bib, confidence=1, source=Source.MANUAL)] if correction.bib else []
            )
            subject.athlete = None
            match_subject(subject, [], batch.roster)
        if "roster_bib" in fields and "roster_index" in fields:
            raise WorkflowError("Choose only one roster athlete reference")
        if "roster_index" in fields:
            if correction.roster_index is None or not 0 <= correction.roster_index < len(batch.roster.athletes):
                raise WorkflowError("Choose a person from this batch's roster")
            subject.athlete = Confident[Athlete](
                value=batch.roster.athletes[correction.roster_index], confidence=1, source=Source.MANUAL
            )
        elif "roster_bib" in fields:
            if not correction.roster_bib:
                raise WorkflowError("Select a roster athlete")
            athlete = batch.roster.by_bib(correction.roster_bib)
            if athlete is None:
                raise WorkflowError("Roster athlete not found")
            subject.athlete = Confident[Athlete](value=athlete, confidence=1, source=Source.MANUAL)
        elif "athlete_name" in fields:
            if not correction.athlete_name or not correction.athlete_name.strip():
                raise WorkflowError("Enter a name or select a roster athlete")
            added = subject.athlete.value if subject.added_manually and subject.athlete is not None else None
            club = correction.club if "club" in fields else (added.club if added else None)
            subject.athlete = Confident[Athlete](
                value=Athlete(
                    name=correction.athlete_name.strip(), bib=added.bib if added else None, club=club or None
                ),
                confidence=1,
                source=Source.MANUAL,
            )
        if "club" in fields and subject.athlete is not None:
            subject.athlete = Confident[Athlete](
                value=subject.athlete.value.model_copy(update={"club": correction.club or None}),
                confidence=1,
                source=Source.MANUAL,
            )

    @staticmethod
    def _set_discipline(photo, discipline, name_overrides=None, album=None):
        record = photo.analysis.record
        if isinstance(record.event, RunningEvent):
            if discipline not in {None, NO_EVENT, *(race.id for race in (album.races if album else []))}:
                raise WorkflowError("Choose one of this album's races")
            value_type, discipline = str, str(discipline) if discipline is not None else None
        elif isinstance(record.event, AthleticsEvent):
            value_type = AthleticsDiscipline
            try:
                discipline = AthleticsDiscipline(discipline) if discipline is not None else None
            except ValueError as exc:
                raise WorkflowError("Choose a supported discipline") from exc
            record.event.custom_kind = record.event.custom_label = None
        else:
            raise WorkflowError("This discipline editor supports athletics and running")
        record.event.discipline = (
            Confident[value_type](
                value=discipline,
                confidence=1,
                source=Source.MANUAL,
                note="discipline selected in review",
            )
            if discipline is not None
            else None
        )
        Services._suggest_caption(photo, name_overrides, album)

    @staticmethod
    def _set_placing(photo, placing):
        event = photo.analysis.record.event
        if not isinstance(event, RunningEvent):
            raise WorkflowError("Placings are available for running albums")
        event.placing = placing

    @staticmethod
    def _suggest_caption(photo, name_overrides, album):
        record = photo.analysis.record
        photo.proposal = record.description = build_description(record, name_overrides=name_overrides, album=album)
        if not photo.caption_edited:
            photo.caption = photo.proposal

    def _discipline_changes(self, batch, request, caption_names_revision=None, name_overrides=None):
        ids = [selection.photo_id for selection in request.photos]
        if len(set(ids)) != len(ids):
            raise WorkflowError("Select each photo only once")
        changes, updated = [], []
        for selection in request.photos:
            photo = batch.photo(selection.photo_id)
            if photo.revision != selection.revision:
                raise Conflict("A selected photo changed; reload and preview the discipline changes again")
            if photo.analysis is None:
                raise Conflict("Analyze all selected photos before assigning a discipline")
            after = photo.model_copy(deep=True)
            if request.placing != "keep":
                self._set_placing(after, None if request.placing == "none" else RankingKind(request.placing))
            self._set_discipline(after, request.discipline, name_overrides, batch.album)
            before = photo.analysis.record.event.discipline
            changed = after != photo
            changes.append(
                DisciplineChange(
                    photo_id=photo.id,
                    revision=photo.revision,
                    display_name=photo.display_name,
                    before_discipline=before.value if before else None,
                    manual_discipline=bool(before and before.source is Source.MANUAL),
                    before_caption=photo.caption,
                    after_caption=after.caption,
                    caption_preserved=photo.caption_edited,
                    changed=changed,
                )
            )
            if changed:
                after.changed()
            updated.append(after)
        return DisciplinePreview(
            discipline=request.discipline,
            photos=changes,
            caption_names_revision=caption_names_revision,
            album_settings_revision=batch.album.settings_revision,
        ), updated

    def preview_discipline(self, owner_id, batch_id, request):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            revision, names = caption_overrides(
                self.store,
                owner_id,
                session=session,
                expected_revision=request.caption_names_revision,
                album=batch.album,
                expected_album_revision=request.album_settings_revision,
            )
            preview, _ = self._discipline_changes(batch, request, revision, names)
            return preview

    def assign_discipline(self, owner_id, batch_id, request):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            revision, names = caption_overrides(
                self.store,
                owner_id,
                session=session,
                expected_revision=request.caption_names_revision,
                album=batch.album,
                expected_album_revision=request.album_settings_revision,
            )
            _, updated = self._discipline_changes(batch, request, revision, names)
            by_id = {photo.id: photo for photo in updated}
            batch.photos = [by_id.get(photo.id, photo) for photo in batch.photos]
            self.store.save(session, batch)
            return updated

    def approve_photo(self, owner_id, batch_id, photo_id, revision):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            photo = batch.photo(photo_id)
            if photo.revision != revision:
                raise Conflict("This photo changed since it was opened; reload before approving")
            if not photo.can_approve:
                raise Conflict("Approval requires an analyzed photo, a nonblank caption, and replacement consent")
            photo.conflicts_resolved = True
            photo.approved_revision = photo.revision
            self.store.save(session, batch)
            return photo

    def approve(self, owner_id, batch_id, selected):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            for selection in selected:
                photo = batch.photo(selection.photo_id)
                if photo.revision != selection.revision:
                    raise Conflict("Selected caption changed; reload before approving")
                if not photo.eligible:
                    raise Conflict("Only nonblank, resolved captions with explicit replacement consent can be approved")
                photo.approved_revision = photo.revision
            self.store.save(session, batch)

    def unapprove(self, owner_id, batch_id, photo_id, revision):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            photo = batch.photo(photo_id)
            if photo.revision != revision:
                raise Conflict("This photo changed since it was opened; reload before removing approval")
            photo.approved_revision = None
            self.store.save(session, batch)
            return photo

    def finish(self, owner_id, batch_id):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            self.store.save(session, batch)
            self.sessions.finish(owner_id, batch_id)

    @staticmethod
    def _assign_face_name(photo, subject_index, athlete, name_overrides=None, album=None):
        record = photo.analysis.record
        record.subjects[subject_index].athlete = Confident[Athlete](
            value=athlete.model_copy(deep=True),
            confidence=1,
            source=Source.MANUAL,
            note="Name confirmed from a matching face in this batch",
        )
        record.subjects[subject_index].identity_edited = True
        Services._regenerate_subject_caption(photo, name_overrides, album)

    @staticmethod
    def _regenerate_subject_caption(photo, name_overrides=None, album=None):
        record = photo.analysis.record
        if record.event.discipline is not None and record.event.discipline.source is not Source.MANUAL:
            placing = getattr(record.event, "placing", None)
            record.event = get(record.sport).new_event()
            if placing is not None:
                record.event.placing = placing
        record.event = get(record.sport).resolve(
            record.event, [subject for subject in record.subjects if not subject.excluded_from_caption]
        )
        Services._suggest_caption(photo, name_overrides, album)

    @staticmethod
    def _propagation_bibs(subject, roster):
        trusted = trusted_bib_values(subject.bibs, roster)
        strong = {bib.value for bib in subject.bibs if bib.confidence >= STRONG_BIB_CONFIDENCE}
        warnings = [
            f"Bib read {value} is not in the saved roster; it will remain as uncertain evidence."
            for value in sorted(strong - trusted)
        ]
        return strong & trusted, warnings

    def _propagation_preview(self, batch, request, caption_names_revision=None, name_overrides=None):
        data = self.sessions.get(batch.album.owner_id, batch.album.id)
        source = batch.photo(request.source.photo_id)
        if source.revision != request.source.revision:
            raise Conflict("Source photo changed; save and reopen matching faces")
        if data["session_id"] != request.face_session_id or not data["available"]:
            raise Conflict("Face session expired; saved names and captions are unchanged")
        problem = propagation_problem(data)
        if problem:
            raise Conflict(problem)
        source_face = next(
            (face for face in data["photos"].get(str(source.id), []) if face["subject"] == request.source.subject),
            None,
        )
        if (
            source_face is None
            or source.analysis is None
            or request.source.subject >= len(source.analysis.record.subjects)
        ):
            raise Conflict("Selected face is unavailable")
        identity = source.analysis.record.subjects[request.source.subject].athlete
        if identity is None or identity.source is not Source.MANUAL:
            raise Conflict("Save a name or roster assignment for this face before finding matches")
        source_bibs, source_warnings = self._propagation_bibs(
            source.analysis.record.subjects[request.source.subject], batch.roster
        )
        if len(source_bibs) > 1 or (identity.value.bib and source_bibs and identity.value.bib not in source_bibs):
            raise Conflict("Resolve conflicting bib and name evidence in the source photo before propagating")
        expected_bib = identity.value.bib or next(iter(source_bibs), None)
        candidates = []
        group = source_face.get("group")
        for photo in batch.photos:
            seen = set()
            for face in data["photos"].get(str(photo.id), []):
                index = face["subject"]
                if not group or face.get("group") != group or index in seen or photo.id == source.id:
                    continue
                seen.add(index)
                if photo.analysis is None or not 0 <= index < len(photo.analysis.record.subjects):
                    continue
                subject = photo.analysis.record.subjects[index]
                target_bibs, warnings = self._propagation_bibs(subject, batch.roster)
                requires_bib_confirmation = bool(warnings)
                replaces_tentative_name = False
                reason = None
                state = "eligible"
                if subject.athlete is not None and subject.athlete.value == identity.value:
                    reason = "This name is already assigned"
                    state = "already_named"
                elif (
                    subject.identity_edited
                    or (subject.athlete and subject.athlete.source is Source.MANUAL)
                    or any(bib.source is Source.MANUAL for bib in subject.bibs)
                ):
                    reason = "Manual identity or bib correction; review individually"
                elif len(target_bibs) > 1 or any(
                    bib.note
                    and bib.note.startswith("ambiguous")
                    and bib.value in trusted_bib_values(subject.bibs, batch.roster)
                    for bib in subject.bibs
                ):
                    reason = "Conflicting bib evidence; review individually"
                elif expected_bib and target_bibs and expected_bib not in target_bibs:
                    reason = "Bib differs from the selected person; review individually"
                elif photo.analysis.record.status is Status.FAILED:
                    reason = "Photo analysis failed; review individually"
                elif subject.athlete is not None:
                    if subject.athlete.source is Source.ROSTER and subject.athlete.confidence < ATHLETE_AUTO:
                        replaces_tentative_name = True
                        warnings.append(
                            f'Tentative name "{subject.athlete.value.name}" '
                            f"({subject.athlete.confidence:.0%} confidence) "
                            f'will be replaced by "{identity.value.name}".'
                        )
                    else:
                        reason = "Different athlete already matched; review individually"
                if reason and state != "already_named":
                    state = "blocked"
                proposed = photo.model_copy(deep=True)
                if reason is None:
                    self._assign_face_name(proposed, index, identity.value, name_overrides, batch.album)
                candidates.append(
                    PropagationCandidate(
                        target=FaceTarget(photo_id=photo.id, revision=photo.revision, subject=index),
                        display_name=photo.display_name,
                        box=face["box"],
                        current_name=subject.athlete.value.name if subject.athlete else None,
                        before_caption=photo.caption,
                        proposed_caption=proposed.caption,
                        caption_preserved=photo.caption_edited,
                        reason=reason,
                        state=state,
                        requires_bib_confirmation=requires_bib_confirmation,
                        replaces_tentative_name=replaces_tentative_name,
                        warnings=warnings,
                    )
                )
        return PropagationPreview(
            source=request.source,
            face_session_id=request.face_session_id,
            athlete_name=identity.value.name,
            candidates=candidates,
            expires_at=data["expires_at"],
            warnings=[f"Source photo: {warning}" for warning in source_warnings],
            caption_names_revision=caption_names_revision,
            album_settings_revision=batch.album.settings_revision,
        )

    def preview_propagation(self, owner_id, batch_id, request):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            revision, names = caption_overrides(
                self.store,
                owner_id,
                session=session,
                expected_revision=request.caption_names_revision,
                album=batch.album,
                expected_album_revision=request.album_settings_revision,
            )
            return self._propagation_preview(batch, request, revision, names)

    def propagate(self, owner_id, batch_id, request):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            revision, names = caption_overrides(
                self.store,
                owner_id,
                session=session,
                expected_revision=request.caption_names_revision,
                album=batch.album,
                expected_album_revision=request.album_settings_revision,
            )
            preview = self._propagation_preview(batch, request, revision, names)
            candidates = {(c.target.photo_id, c.target.subject): c for c in preview.candidates}
            keys = [(target.photo_id, target.subject) for target in request.targets]
            if len(set(keys)) != len(keys):
                raise WorkflowError("Select each matching face only once")
            for target in request.targets:
                candidate = candidates.get((target.photo_id, target.subject))
                if candidate is None or candidate.state != "eligible" or candidate.target.revision != target.revision:
                    raise Conflict("A selected match changed or needs individual review; reopen matching faces")
            if (
                preview.warnings or any(candidates[key].requires_bib_confirmation for key in keys)
            ) and not request.acknowledge_unsupported_bibs:
                raise Conflict("Confirm the unsupported bib reads before assigning names to the selected faces")
            if any(candidates[key].replaces_tentative_name for key in keys) and not request.acknowledge_tentative_names:
                raise Conflict("Confirm replacement of the tentative names before assigning the selected name")
            athlete = (
                batch.photo(request.source.photo_id).analysis.record.subjects[request.source.subject].athlete.value
            )
            changed = {}
            before = {}
            for target in request.targets:
                photo = batch.photo(target.photo_id)
                before.setdefault(photo.id, photo.model_dump(mode="json"))
                self._assign_face_name(photo, target.subject, athlete, names, batch.album)
                photo.conflicts_resolved = False
                changed[photo.id] = photo
            for photo in changed.values():
                photo.changed()
            self.sessions.remember(
                owner_id,
                batch_id,
                request.face_session_id,
                [
                    {
                        "photo_id": str(photo.id),
                        "revision": photo.revision,
                        "before": before[photo.id],
                        "album_settings_revision": batch.album.settings_revision,
                    }
                    for photo in changed.values()
                ],
            )
            self.store.save(session, batch)
            return list(changed.values())

    def undo_propagation(self, owner_id, batch_id, request):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            changes = self.sessions.undo(owner_id, batch_id, request.face_session_id, request.undo_id)
            _, names = caption_overrides(self.store, owner_id, session=session, album=batch.album)
            restored = {}
            for change in changes:
                current = batch.photo(UUID(change["photo_id"]))
                if current.revision != change["revision"]:
                    raise Conflict("A photo changed after propagation; correct it individually instead of undoing")
                previous = Photo.model_validate(change["before"])
                if previous.analysis and change.get("album_settings_revision", 0) != batch.album.settings_revision:
                    record = previous.analysis.record
                    record.meet_name = batch.album.meet_name
                    self._replace_caption_suggestion(
                        previous, build_description(record, name_overrides=names, album=batch.album)
                    )
                if previous.current_description != current.current_description:
                    previous.replace_existing = False
                # Publishing state isn't part of a propagation.
                previous.source, previous.placements = current.source, current.placements
                previous.destination = current.destination
                previous.current_description = current.current_description
                previous.revision = current.revision
                previous.changed()
                restored[previous.id] = previous
            batch.photos = [restored.get(photo.id, photo) for photo in batch.photos]
            self.sessions.undo(owner_id, batch_id, request.face_session_id, request.undo_id, consume=True)
            self.store.save(session, batch)
            return list(restored.values())

    @staticmethod
    def merge_analysis(batch: Batch, results: dict[UUID, AnalysisDocument], name_overrides=None):
        retained = set()
        for photo in batch.photos:
            result = results[photo.id]
            result.record.source_path = None
            previous = photo.analysis.record if photo.analysis else None
            if previous is not None:
                # Keep records with manual identity or discipline decisions. Fresh
                # detections cannot be mapped reliably to the old subject indexes.
                has_manual = any(
                    s.identity_edited
                    or s.excluded_from_caption
                    or (s.athlete and s.athlete.source is Source.MANUAL)
                    or any(b.source is Source.MANUAL for b in s.bibs)
                    for s in previous.subjects
                ) or (getattr(previous.event, "discipline", None) and previous.event.discipline.source is Source.MANUAL)
                if has_manual:
                    result = AnalysisDocument(record=previous.model_copy(deep=True))
                    retained.add(photo.id)
                elif isinstance(previous.event, RunningEvent) and isinstance(result.record.event, RunningEvent):
                    result.record.event.placing = previous.event.placing
            photo.analysis = result
            if name_overrides is not None:
                result.record.meet_name = batch.album.meet_name
                result.record.description = build_description(
                    result.record, name_overrides=name_overrides, album=batch.album
                )
            photo.proposal = result.record.description
            if not photo.caption_edited:
                photo.caption = photo.proposal
            photo.conflicts_resolved = False
            # Rerunning invalidates approval even when the caption is unchanged.
            photo.changed()
        return retained

    def _creates_photos(self, batch):
        """Whether the batch's gallery can receive photos it doesn't have yet."""
        if batch.target is None:
            return False
        if batch.target.gallery == "leafshutter":
            return True
        # Chevereto needs an API key; asking the configuration contacts no gallery.
        creates = getattr(self.gallery, "creates", None)
        return bool(creates and creates(batch.target.gallery))

    def preview(self, owner_id, batch_id):
        batch = self.store.get(owner_id, batch_id)
        items = []
        for p in batch.photos:
            if p.destination is not None:
                if p.approved and p.eligible:
                    change = DescriptionWrite(
                        destination=p.destination, expected=p.current_description, replacement=p.caption
                    )
                    items.append(
                        {"photo_id": p.id, "revision": p.revision, "display_name": p.display_name, "change": change}
                    )
            elif self._creates_photos(batch):
                # Every photo goes to the new gallery; only approved ones get their caption.
                items.append(
                    {
                        "photo_id": p.id,
                        "revision": p.revision,
                        "display_name": p.display_name,
                        "kind": "create",
                        "description": p.caption if p.approved and p.eligible else None,
                    }
                )
        return items

    @staticmethod
    def _remember(photo, destination, value):
        """Record a gallery's description on the photo; True for the publishing target."""
        try:
            return photo.record_description(destination, value)
        except Missing:
            # The outcome stays in the publication history.
            return False

    def _kind_gallery(self, kind, cache=None):
        cache = {} if cache is None else cache
        if kind not in cache:
            cache[kind] = self._gallery(kind=kind)
        return cache[kind]

    def _destination_gallery(self, destination, cache=None):
        return self._kind_gallery(destination.gallery, cache)

    def _target_album(self, owner_id, batch_id, selections):
        """The album new photos go to, created on the first Apply that needs it."""
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            if not self._creates_photos(batch) or batch.target.album_id is not None:
                return
            if not any(batch.photo(s.photo_id).destination is None for s in selections):
                return
            gallery = self._gallery(kind=batch.target.gallery)
            if batch.target.gallery == "chevereto":
                if not batch.target.album_url:
                    raise Conflict("Choose an existing Chevereto album for new photos before applying")
                album_id, album_url, title = gallery.resolve_album(batch.target.album_url)
            else:
                title = batch.target.album_title or batch.album.name
                # An album created by a commit that then fails stays empty in the gallery.
                album_id, album_url = gallery.create_album(title)
            batch.target = batch.target.model_copy(
                update={"album_id": album_id, "album_url": album_url, "album_title": title}
            )
            self.store.save(session, batch)

    def _new_photo(self, owner_id, batch, photo):
        target = batch.target
        operation = Publication(
            owner_id=owner_id,
            batch_id=batch.album.id,
            photo_id=photo.id,
            revision=photo.revision,
            kind="create",
            create=PhotoCreate(
                target=target,
                album_id=target.album_id,
                filename=photo.display_name,
                mime_type=photo.mime_type,
                blob_key=photo.blob_key,
                description=photo.caption if photo.approved and photo.eligible else None,
                external_id="pending",
                date_modified=photo.date_modified,
            ),
        )
        operation.create.external_id = f"startnummer:{operation.id}"
        return operation

    def _send(self, owner_id, operation, galleries, fresh):
        """Upload a new photo; a saved upload handle finds or resumes the earlier attempt."""
        create = operation.create
        gallery = self._kind_gallery(create.target.gallery, galleries)
        data = run(self.blobs.read(owner_id, create.blob_key))
        try:
            return gallery.send_upload(create, data, fresh=fresh)
        except UploadExpired:
            # The gallery forgot the upload; its external ID still prevents a copy.
            operation.create.upload_ref = gallery.begin_upload(create, len(data))
            return gallery.send_upload(operation.create, data, fresh=True)

    def apply(self, owner_id, batch_id, selections):
        galleries = {}
        results = []
        self._target_album(owner_id, batch_id, selections)
        # Commit the intended change before writing to the gallery so retries
        # can reconcile an interrupted write. The second transaction rechecks
        # approval and holds the lock through the write and outcome save.
        for selection in selections:
            with self.store.transaction(owner_id) as session:
                batch = self.store.load(session, owner_id, batch_id, lock=True)
                self.store.require_idle(session, owner_id, batch_id)
                photo = batch.photo(selection.photo_id)
                creating = photo.destination is None
                if photo.revision != selection.revision:
                    raise Conflict("Caption changed; review before applying")
                if creating and not self._creates_photos(batch):
                    raise Conflict("This photo is not in the publishing gallery")
                if not creating and (not photo.approved or not photo.eligible):
                    raise Conflict("Caption changed or is not approved/eligible; review before applying")
                if creating and batch.target.album_id is None:
                    raise Conflict("Choose the album for new photos before applying")
                kind = "create" if creating else "update"
                history = self.store.publications(session, owner_id, batch_id)
                pending = next(
                    (
                        p
                        for p in reversed(history)
                        if p.photo_id == photo.id and p.revision == photo.revision and p.kind == kind and not p.restored
                    ),
                    None,
                )
                if pending is not None:
                    operation = pending
                elif creating:
                    operation = self._new_photo(owner_id, batch, photo)
                else:
                    operation = Publication(
                        owner_id=owner_id,
                        batch_id=batch_id,
                        photo_id=photo.id,
                        revision=photo.revision,
                        change=DescriptionWrite(
                            destination=photo.destination, expected=photo.current_description, replacement=photo.caption
                        ),
                    )
                fresh = creating and operation.create.upload_ref is None
                if fresh:
                    # Announce the upload before sending bytes, so a retry finds or resumes it.
                    gallery = self._kind_gallery(operation.create.target.gallery, galleries)
                    operation.create.upload_ref = gallery.begin_upload(operation.create, photo.size)
                self.store.save_publication(session, operation)
            with self.store.transaction(owner_id) as session:
                batch = self.store.load(session, owner_id, batch_id, lock=True)
                self.store.require_idle(session, owner_id, batch_id)
                photo = batch.photo(selection.photo_id)
                if photo.revision != selection.revision or (not creating and not photo.approved):
                    raise Conflict("Caption changed before the gallery write")
                if creating:
                    result = self._send(owner_id, operation, galleries, fresh)
                    operation.result = result
                    if result.destination is not None:
                        photo.place(result.destination, result.live_value, batch.target.key if batch.target else None)
                else:
                    result = self._destination_gallery(operation.change.destination, galleries).write(operation.change)
                    operation.result = result
                    if result.state in (WriteState.APPLIED, WriteState.UNCHANGED):
                        self._remember(photo, operation.change.destination, operation.change.replacement)
                self.store.save_publication(session, operation)
                self.store.save(session, batch)
                results.append(operation)
        return results

    def reconcile(self, owner_id, batch_id, operation_id):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            operation = next(
                (p for p in self.store.publications(session, owner_id, batch_id) if p.id == operation_id), None
            )
            if operation is None or operation.restored:
                raise Conflict("Publishing operation is unavailable or was already restored")
            if operation.kind == "create":
                return self._reconcile_create(session, batch, operation)
            result = self._destination_gallery(operation.change.destination).inspect(operation.change)
            operation.result = result
            self.store.save_publication(session, operation)
            if result.state is WriteState.UNCHANGED:
                photo = batch.photo(operation.photo_id)
                placement = photo.placement(operation.change.destination.key)
                if placement is not None and placement.current_description != result.live_value:
                    if self._remember(photo, operation.change.destination, result.live_value):
                        photo.changed()
                self.store.save(session, batch)
            return operation

    def _reconcile_create(self, session, batch, operation):
        """Ask the gallery what an upload did, without sending anything."""
        result = self._gallery(kind=operation.create.target.gallery).upload_outcome(operation.create)
        if result.state is WriteState.APPLIED:
            # Confirmed, and nothing was written now.
            result = result.model_copy(update={"state": WriteState.UNCHANGED})
        operation.result = result
        self.store.save_publication(session, operation)
        if result.destination is not None:
            photo = batch.photo(operation.photo_id)
            photo.place(result.destination, result.live_value, batch.target.key if batch.target else None)
            self.store.save(session, batch)
        return operation

    def set_target(self, owner_id, batch_id, request):
        """Publish the batch to another configured gallery from now on."""
        target = PublishTarget(gallery=request.gallery, instance=request.instance.rstrip("/"))
        configured = self.gallery.configured() if hasattr(self.gallery, "configured") else None
        if configured is not None and not any(
            (g.kind, g.url.rstrip("/")) == (target.gallery, target.instance) for g in configured
        ):
            raise WorkflowError("Choose a configured gallery")
        if request.album_url:
            album_id, album_url, title = self._gallery(kind=target.gallery).resolve_album(request.album_url)
            target = target.model_copy(update={"album_id": album_id, "album_url": album_url, "album_title": title})
        elif target.gallery == "leafshutter":
            target = target.model_copy(update={"album_title": request.album_title})
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            current = batch.target.key if batch.target else None
            if request.expected != current:
                raise Conflict("The publishing gallery changed; reload the batch before choosing another")
            same = current == target.key
            if same and not request.album_url and request.album_title is None:
                # Keep the album already chosen or created there.
                return batch
            batch.target = target
            if not same:
                for photo in batch.photos:
                    photo.retarget(target.key)
            self.store.save(session, batch)
            return batch

    def _restore_create(self, session, batch, operation):
        """Move a photo Startnummer created to the gallery's trash, while unchanged."""
        created = operation.result.destination
        if operation.restored:
            return WriteResult(state=WriteState.UNCHANGED, live_value=None)
        if created is None:
            raise Conflict("Only a completed publishing operation can be restored")
        if created.gallery == "chevereto":
            raise WorkflowError("Chevereto has no trash. Delete the photo in Chevereto if it shouldn't be there")
        result = self._gallery(kind=created.gallery).trash(created, operation.create.description)
        if result.state in (WriteState.APPLIED, WriteState.UNCHANGED):
            operation.restored = True
            batch.photo(operation.photo_id).forget(created)
            self.store.save_publication(session, operation)
            self.store.save(session, batch)
        return result

    def refresh_description(self, owner_id, batch_id, photo_id, revision):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            photo = batch.photo(photo_id)
            if photo.revision != revision or photo.destination is None:
                raise Conflict("Photo changed or has no gallery destination; reload before refreshing")
            result = self._destination_gallery(photo.destination).inspect(
                DescriptionWrite(
                    destination=photo.destination, expected=photo.current_description, replacement=photo.caption
                )
            )
            if result.state is WriteState.FAILURE:
                raise WorkflowError(result.error or "Gallery description could not be read")
            photo.current_description = result.live_value
            photo.replace_existing = False
            photo.changed()
            self.store.save(session, batch)
            return photo

    def restore(self, owner_id, batch_id, operation_id):
        with self.store.transaction(owner_id) as session:
            batch = self.store.load(session, owner_id, batch_id, lock=True)
            self.store.require_idle(session, owner_id, batch_id)
            operation = next(
                (p for p in self.store.publications(session, owner_id, batch_id) if p.id == operation_id), None
            )
            if operation is None or operation.result.state not in (WriteState.APPLIED, WriteState.UNCHANGED):
                raise Conflict("Only a completed publishing operation can be restored")
            if operation.kind == "create":
                return self._restore_create(session, batch, operation)
            if operation.restored:
                return WriteResult(state=WriteState.UNCHANGED, live_value=operation.change.expected)
            result = self._destination_gallery(operation.change.destination).write(
                DescriptionWrite(
                    destination=operation.change.destination,
                    expected=operation.change.replacement,
                    replacement=operation.change.expected,
                )
            )
            if result.state in (WriteState.APPLIED, WriteState.UNCHANGED):
                operation.restored = True
                photo = batch.photo(operation.photo_id)
                if self._remember(photo, operation.change.destination, operation.change.expected):
                    photo.changed()
                self.store.save_publication(session, operation)
                self.store.save(session, batch)
            return result
