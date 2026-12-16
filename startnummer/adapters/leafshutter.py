"""Leafshutter album imports and conditional description updates over its API.

The API token identifies the installation and its user, so no installation
identity is pinned. The token needs albums:read, albums:write and
media:originals; media:upload is needed only to create photos.
"""

import base64
import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx

from startnummer.adapters.chevereto import RemotePhoto
from startnummer.core.batch import (
    DescriptionWrite,
    Destination,
    PhotoCreate,
    WorkflowError,
    WriteResult,
    WriteState,
)

SHORT_ID = re.compile(r"[A-Za-z0-9]{10}")
# A valid short ID that a probe uses: answers 404 with a scope, 403 without.
PROBE_ID = "0000000000"
PAGE_SIZE = 200
SCOPES = ("albums:read", "albums:write", "media:originals", "media:upload")
REQUIRED_SCOPES = SCOPES[:3]
TUS_VERSION = "1.0.0"
# Same as Leafshutter's own uploader.
CHUNK_SIZE = 32 * 1024 * 1024
# Upload metadata travels in one request header, which reverse proxies limit
# (nginx: 8 KB per line). Longer descriptions are set after the upload.
MAX_METADATA_DESCRIPTION = 2000


class UploadExpired(WorkflowError):
    """The gallery no longer knows an upload; start a new one."""


@dataclass(frozen=True)
class Uploaded:
    """A finished upload: the photo it made, or the one already in the album."""

    item: str
    page_path: str
    # The album had a photo with the same bytes before this upload.
    adopted: bool


def stored_description(value: str | None) -> str:
    return value or ""


def read_description(value: str | None) -> str | None:
    # Leafshutter has no NULL description; Startnummer's "none" is empty there.
    return value or None


@dataclass
class Leafshutter:
    base_url: str
    token: str = field(repr=False)
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout: float = 20

    def __post_init__(self):
        self.base_url = self.base_url.rstrip("/")

    def _client(self):
        return httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
            follow_redirects=False,
            trust_env=False,
            timeout=self.timeout,
            transport=self.transport,
        )

    def owns(self, url: str) -> bool:
        """Whether a URL belongs to this gallery, so it may receive the token."""
        try:
            parsed, configured = urlparse(url), urlparse(self.base_url)
        except ValueError:
            return False
        return (
            (parsed.scheme, parsed.netloc) == (configured.scheme, configured.netloc)
            and parsed.username is None
            and parsed.password is None
            and (parsed.path + "/").startswith(configured.path.rstrip("/") + "/")
        )

    def request_headers(self, url: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.owns(url) else {}

    def _get(self, client, path, **params):
        response = client.get(path, params={k: v for k, v in params.items() if v is not None})
        if response.status_code in (401, 403):
            raise WorkflowError("Leafshutter refused the API token; check its scopes and expiry")
        if response.status_code == 404:
            raise WorkflowError("Gallery album not found")
        response.raise_for_status()
        return response

    def probe(self):
        """Check the token and each scope without changing anything."""
        scopes = {}
        try:
            with self._client() as client:
                albums = client.get("/api/v1/admin/albums")
                if albums.status_code == 401:
                    raise WorkflowError("Leafshutter refused the API token; check that it is valid and not expired")
                scopes["albums:read"] = albums.status_code == 200
                write = client.patch(f"/api/v1/media/{PROBE_ID}", json={})
                scopes["albums:write"] = write.status_code == 404
                original = client.get(f"/api/v1/media/{PROBE_ID}/original")
                scopes["media:originals"] = original.status_code == 404
                upload = client.get("/api/v1/uploads/defaults")
                scopes["media:upload"] = upload.status_code == 200
        except httpx.HTTPError:
            raise WorkflowError("Could not reach Leafshutter; check the gallery URL") from None
        missing = [scope for scope in REQUIRED_SCOPES if not scopes[scope]]
        if missing:
            raise WorkflowError("The API token lacks the scopes " + ", ".join(missing))
        return {"scopes": scopes}

    def _album_reference(self, url):
        if not self.owns(url):
            raise WorkflowError("Album URL must belong to the configured gallery")
        parsed = urlparse(url)
        base_path = urlparse(self.base_url).path.rstrip("/")
        match = re.fullmatch(re.escape(base_path) + r"/a/([^/]+)(?:/[A-Za-z0-9]{10})?/*", parsed.path)
        if match is None or parsed.query or parsed.fragment:
            raise WorkflowError("Use a Leafshutter album URL")
        slug, _, secret = unquote(match[1]).partition("~")
        if not slug:
            raise WorkflowError("Use a Leafshutter album URL")
        return slug, secret or None

    def album(self, url: str) -> tuple[str, list[RemotePhoto]]:
        slug, secret = self._album_reference(url)
        try:
            with self._client() as client:
                resolved = self._get(client, "/api/v1/resolve", slug=slug, secret=secret).json()
                album_id, slug = resolved["album"], resolved["slug"]
                if not SHORT_ID.fullmatch(album_id):
                    raise WorkflowError("Leafshutter answered with an invalid album")
                album = self._get(client, f"/api/v1/albums/{album_id}").json()
                photos, offset, total = [], 0, None
                while total is None or offset < total:
                    response = self._get(client, f"/api/v1/albums/{album_id}/media", offset=offset, limit=PAGE_SIZE)
                    items = response.json()
                    total = int(response.headers.get("x-total-count", offset + len(items)))
                    if not items:
                        break
                    offset += len(items)
                    for item in items:
                        if item.get("kind") != "image" or not item.get("processed"):
                            continue
                        if "description" not in item or item.get("filename") is None:
                            raise WorkflowError("Use a token of a user who may change this Leafshutter album")
                        item_id = item["id"]
                        if not SHORT_ID.fullmatch(item_id):
                            raise WorkflowError("Leafshutter answered with an invalid photo")
                        photos.append(
                            RemotePhoto(
                                name=item["filename"] or f"{item_id}.jpg",
                                source_url=f"{self.base_url}/api/v1/media/{item_id}/original",
                                destination=Destination(
                                    gallery="leafshutter",
                                    instance=self.base_url,
                                    image_id=item_id,
                                    album_id=album_id,
                                    page_url=f"{self.base_url}/a/{quote(slug, safe='')}/{item_id}",
                                ),
                                description=read_description(item["description"]),
                            )
                        )
                return album.get("title") or slug, photos
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise WorkflowError("Could not read the Leafshutter album; retry later") from None

    def resolve_album(self, url: str) -> tuple[str, str, str]:
        """An existing album for new photos: its ID, page URL and title."""
        slug, secret = self._album_reference(url)
        try:
            with self._client() as client:
                resolved = self._get(client, "/api/v1/resolve", slug=slug, secret=secret).json()
                album_id = resolved["album"]
                if not SHORT_ID.fullmatch(album_id):
                    raise WorkflowError("Leafshutter answered with an invalid album")
                album = self._get(client, f"/api/v1/albums/{album_id}").json()
                if not album.get("can_manage_media"):
                    raise WorkflowError("The API token's user may not add photos to this album")
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise WorkflowError("Could not read the Leafshutter album; retry later") from None
        return album_id, f"{self.base_url}/a/{quote(resolved['slug'], safe='')}", album.get("title") or slug

    def create_album(self, title: str) -> tuple[str, str]:
        """A new private album for new photos: its ID and page URL."""
        try:
            with self._client() as client:
                response = client.post("/api/v1/albums", json={"title": title})
                if response.status_code in (401, 403):
                    raise WorkflowError("Leafshutter refused to create the album; check the token's albums:write scope")
                response.raise_for_status()
                album = response.json()
                if not SHORT_ID.fullmatch(album["id"]):
                    raise WorkflowError("Leafshutter answered with an invalid album")
                return album["id"], f"{self.base_url}/a/{quote(album['slug'], safe='')}"
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise WorkflowError("Could not create the Leafshutter album; retry later") from None

    def _upload_ref(self, location: str | None) -> str:
        url = urljoin(self.base_url + "/upload/", location or "")
        if (
            not location
            or not self.owns(url)
            or not urlparse(url).path.startswith(urlparse(self.base_url).path.rstrip("/") + "/upload/")
        ):
            raise WorkflowError("Leafshutter answered with an unexpected upload address")
        return url

    @staticmethod
    def _metadata(create: PhotoCreate) -> str:
        values = {
            "album": create.album_id,
            "filename": create.filename,
            "filetype": create.mime_type,
            "externalId": create.external_id,
        }
        if create.description and len(create.description.encode()) <= MAX_METADATA_DESCRIPTION:
            values["description"] = create.description
        if create.date_modified is not None:
            values["lastModified"] = str(int(create.date_modified.timestamp() * 1000))
        return ",".join(f"{key} {base64.b64encode(value.encode()).decode()}" for key, value in values.items())

    def begin_upload(self, create: PhotoCreate, size: int) -> str:
        """Announce an upload; the returned address receives its bytes."""
        try:
            with self._client() as client:
                response = client.post(
                    self.base_url + "/upload/",
                    headers={
                        "Tus-Resumable": TUS_VERSION,
                        "Upload-Length": str(size),
                        "Upload-Metadata": self._metadata(create),
                    },
                )
        except httpx.HTTPError:
            raise WorkflowError("Could not reach Leafshutter to upload the photo; retry later") from None
        if response.status_code in (401, 403):
            raise WorkflowError("Leafshutter refused the upload; check the token's media:upload scope")
        if response.status_code in (400, 431):
            raise WorkflowError("Leafshutter refused the upload; check the reverse proxy's header size limit")
        if response.status_code == 413:
            raise WorkflowError("The photo exceeds Leafshutter's upload size limit")
        if response.status_code != 201:
            raise WorkflowError(self._refusal(response) or "Leafshutter refused the upload; retry later")
        return self._upload_ref(response.headers.get("location"))

    @staticmethod
    def _refusal(response) -> str | None:
        try:
            body = response.json()
        except ValueError:
            return None
        messages = {
            "album_deleted": "The Leafshutter album was deleted; choose another album",
            "too_large": "The photo exceeds Leafshutter's upload size limit",
            "unsupported_type": "Leafshutter doesn't accept this file type",
        }
        code = body.get("code") or body.get("error") if isinstance(body, dict) else None
        return messages.get(code)

    def send_upload(self, create: PhotoCreate, data: bytes, *, fresh: bool = False) -> WriteResult:
        """Send what the gallery is missing of an upload, then finish the photo."""
        if create.upload_ref is None or not self.owns(create.upload_ref):
            return WriteResult(state=WriteState.FAILURE, error="The upload has no valid address")
        try:
            with self._client() as client:
                head = client.head(create.upload_ref, headers={"Tus-Resumable": TUS_VERSION})
                if head.status_code in (404, 410):
                    raise UploadExpired("The upload expired")
                head.raise_for_status()
                offset, answer = int(head.headers["upload-offset"]), None
                while offset < len(data):
                    response = client.patch(
                        create.upload_ref,
                        content=data[offset : offset + CHUNK_SIZE],
                        headers={
                            "Tus-Resumable": TUS_VERSION,
                            "Upload-Offset": str(offset),
                            "Content-Type": "application/offset+octet-stream",
                        },
                        timeout=max(self.timeout, 300),
                    )
                    if response.status_code in (404, 410):
                        raise UploadExpired("The upload expired")
                    if response.status_code == 409:  # Another attempt sent bytes meanwhile.
                        offset = int(
                            client.head(create.upload_ref, headers={"Tus-Resumable": TUS_VERSION}).headers[
                                "upload-offset"
                            ]
                        )
                        continue
                    if response.status_code not in (200, 204):
                        error = self._refusal(response) or "Leafshutter refused the photo"
                        return WriteResult(state=WriteState.FAILURE, error=error)
                    offset, answer = int(response.headers["upload-offset"]), response
            outcome = self._outcome(answer) if answer is not None else None
            return self._finish(create, outcome or self.upload_outcome(create))
        except UploadExpired:
            raise
        except WorkflowError as exc:
            return WriteResult(state=WriteState.FAILURE, error=str(exc))
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return WriteResult(state=WriteState.PENDING, error="The upload was interrupted; apply again to continue it")

    def _outcome(self, response) -> "Uploaded | WriteResult | None":
        """What happened to a finished upload, from Leafshutter's UploadResult."""
        try:
            body = response.json()
        except ValueError:
            return None
        if not isinstance(body, dict) or "status" not in body:
            return None
        if body["status"] == "rejected":
            return WriteResult(
                state=WriteState.FAILURE, error=self._refusal(response) or "Leafshutter refused the photo"
            )
        item, link = body.get("item"), body.get("link")
        if (
            not isinstance(item, str)
            or not SHORT_ID.fullmatch(item)
            or not isinstance(link, str)
            or not re.fullmatch(r"/a/[^/?#]+/" + re.escape(item), link)
        ):
            raise WorkflowError("Leafshutter answered with an invalid photo")
        # A duplicate_file is another photo with these bytes: adopt it, but
        # compare its description like any other photo already in the gallery.
        # duplicate_external_id is this operation's own earlier upload.
        adopted = body["status"] == "duplicate" and body.get("code") == "duplicate_file"
        return Uploaded(item=item, page_path=link, adopted=adopted)

    def upload_outcome(self, create: PhotoCreate) -> WriteResult:
        """Ask what happened to an upload without sending anything."""
        if create.upload_ref is None:
            return WriteResult(state=WriteState.PENDING, error="The upload didn't start; apply again to send it")
        upload_id = create.upload_ref.rstrip("/").rsplit("/", 1)[-1]
        try:
            with self._client() as client:
                response = client.get(f"/api/v1/uploads/{quote(upload_id, safe='')}")
                if response.status_code == 404:
                    return WriteResult(
                        state=WriteState.PENDING, error="The upload hasn't finished; apply again to continue it"
                    )
                response.raise_for_status()
                outcome = self._outcome(response)
        except WorkflowError as exc:
            return WriteResult(state=WriteState.FAILURE, error=str(exc))
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return WriteResult(
                state=WriteState.FAILURE, error="Could not ask Leafshutter about the upload; retry later"
            )
        if outcome is None:
            return WriteResult(state=WriteState.FAILURE, error="Leafshutter answered with an invalid upload result")
        return self._finish(create, outcome, write=False)

    def _finish(self, create: PhotoCreate, outcome: "Uploaded | WriteResult", *, write: bool = True) -> WriteResult:
        """Turn an upload outcome into the created photo with its live description."""
        if isinstance(outcome, WriteResult):
            return outcome
        destination = Destination(
            gallery="leafshutter",
            instance=self.base_url,
            image_id=outcome.item,
            album_id=create.album_id,
            page_url=self.base_url + outcome.page_path,
        )
        live = self.inspect(DescriptionWrite(destination=destination, expected=None, replacement=create.description))
        if live.state is WriteState.FAILURE:
            return live.model_copy(update={"destination": destination})
        if live.live_value == create.description:
            return WriteResult(state=WriteState.APPLIED, live_value=live.live_value, destination=destination)
        # The description didn't fit in the upload's metadata: set it now on
        # the new, still empty photo.
        if write and not outcome.adopted and live.live_value is None:
            written = self.write(
                DescriptionWrite(destination=destination, expected=None, replacement=create.description)
            )
            return written.model_copy(update={"destination": destination})
        if not outcome.adopted and live.live_value is None:
            return WriteResult(
                state=WriteState.FAILURE,
                live_value=None,
                destination=destination,
                error="The photo was created without its description; apply again to add it",
            )
        return WriteResult(state=WriteState.CONFLICT, live_value=live.live_value, destination=destination)

    def trash(self, destination: Destination, expected: str | None) -> WriteResult:
        """Move a photo Startnummer created to the trash, while it is unchanged."""
        live = self.inspect(DescriptionWrite(destination=destination, expected=None, replacement=expected))
        if live.state is not WriteState.UNCHANGED:
            return live
        try:
            self._check_destination(destination)
            with self._client() as client:
                response = client.delete(f"/api/v1/media/{destination.image_id}")
                if response.status_code == 404:
                    return WriteResult(state=WriteState.UNCHANGED, live_value=None)
                if response.status_code in (401, 403):
                    return WriteResult(
                        state=WriteState.FAILURE,
                        error="Leafshutter refused the API token; check its albums:write scope",
                    )
                if response.status_code not in (200, 204):
                    return WriteResult(state=WriteState.FAILURE, error="Could not move the photo to the trash")
        except WorkflowError as exc:
            return WriteResult(state=WriteState.FAILURE, error=str(exc))
        except httpx.HTTPError:
            return WriteResult(state=WriteState.FAILURE, error="Could not move the photo to the trash; retry later")
        return WriteResult(state=WriteState.APPLIED, live_value=None)

    def _check_destination(self, destination: Destination):
        if destination.gallery != "leafshutter" or destination.instance.rstrip("/") != self.base_url:
            raise WorkflowError("Destination is not the configured gallery")

    def inspect(self, change: DescriptionWrite) -> WriteResult:
        """Read the live value without applying or restoring anything."""
        destination = change.destination
        try:
            self._check_destination(destination)
            with self._client() as client:
                response = client.get(f"/api/v1/albums/{destination.album_id}/media/{destination.image_id}")
                if response.status_code == 404:
                    return WriteResult(state=WriteState.FAILURE, error="Gallery image no longer exists in its album")
                if response.status_code in (401, 403):
                    return WriteResult(state=WriteState.FAILURE, error="Leafshutter refused the API token")
                response.raise_for_status()
                live = read_description(response.json()["description"])
        except WorkflowError as exc:
            return WriteResult(state=WriteState.FAILURE, error=str(exc))
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return WriteResult(state=WriteState.FAILURE, error="Could not read the gallery description; retry later")
        return WriteResult(
            state=WriteState.UNCHANGED if live == change.replacement else WriteState.CONFLICT, live_value=live
        )

    def write(self, change: DescriptionWrite) -> WriteResult:
        destination = change.destination
        replacement = stored_description(change.replacement)
        try:
            self._check_destination(destination)
            with self._client() as client:
                # Leafshutter compares and changes in one statement.
                response = client.patch(
                    f"/api/v1/media/{destination.image_id}",
                    json={"description": replacement, "expected_description": stored_description(change.expected)},
                )
                if response.status_code == 200:
                    return WriteResult(state=WriteState.APPLIED, live_value=change.replacement)
                if response.status_code == 409:
                    live = read_description(response.json()["current"]["description"])
                    # A retry after a lost answer finds its own value.
                    state = WriteState.UNCHANGED if live == change.replacement else WriteState.CONFLICT
                    return WriteResult(state=state, live_value=live)
                if response.status_code == 404:
                    return WriteResult(state=WriteState.FAILURE, error="Gallery image no longer exists")
                if response.status_code in (401, 403):
                    error = "Leafshutter refused the API token; check its albums:write scope"
                    return WriteResult(state=WriteState.FAILURE, error=error)
                if response.status_code == 422:
                    return WriteResult(state=WriteState.FAILURE, error="Leafshutter refused the description")
                response.raise_for_status()
                return WriteResult(state=WriteState.FAILURE, error="Unexpected gallery answer; retry to reconcile")
        except WorkflowError as exc:
            return WriteResult(state=WriteState.FAILURE, error=str(exc))
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return WriteResult(state=WriteState.FAILURE, error="Gallery write failed; retry to reconcile")
