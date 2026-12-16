"""Chevereto 4.5.9 album imports, conditional description updates, and uploads.

URL IDs use the instance's Legacy\\cheveretoID encoding. Imports support only
configured local image storage.

New photos go through the API v1 upload (`POST /api/1/upload`) with a user's API
key; everything else reads and writes the database. Chevereto knows no external
ID, so each upload attempt saves a marker first: the newest photo ID and the
time of the one upload it allows. A retry finds an earlier upload by a newer
photo of the key's user with the same album and original filename, and uploads
again only once the earlier attempt can no longer arrive.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urlparse

import httpx
import pymysql
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from pymysql.cursors import DictCursor

from startnummer.core.batch import (
    DescriptionWrite,
    Destination,
    PhotoCreate,
    WorkflowError,
    WriteResult,
    WriteState,
    now,
)

# Longer than an upload can take in Chevereto (PHP's execution limit), so an
# attempt that hasn't arrived by then never will.
UPLOAD_SETTLE = timedelta(minutes=15)
API_KEY = re.compile(r"chv_([a-zA-Z0-9]{1,24})_[^_\s]{1,200}_[0-9a-f]{64}")


@dataclass
class RemotePhoto:
    name: str
    source_url: str
    destination: Destination
    description: str | None


class Chevereto:
    def __init__(
        self,
        base_url: str,
        dsn: str,
        *,
        identity: str | None = None,
        allow_legacy: bool = False,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.identity = identity
        self.allow_legacy = allow_legacy
        # A user's API key; without one, photos can't be added.
        self.api_key = api_key
        self.transport = transport
        parsed = urlparse(dsn)
        if parsed.scheme not in ("mysql", "mariadb"):
            raise ValueError("Chevereto DSN must use mysql:// or mariadb://")
        self._connection = dict(
            host=parsed.hostname,
            port=parsed.port or 3306,
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            database=unquote(parsed.path.lstrip("/")),
            charset="utf8mb4",
            cursorclass=DictCursor,
            connect_timeout=10,
            read_timeout=20,
            write_timeout=20,
        )

    def connect(self):
        return pymysql.connect(**self._connection)

    def _variables(self, cursor):
        cursor.execute(
            "SELECT variable_name, variable_value FROM chv_variables "
            "WHERE variable_name IN ('crypt_salt', 'id_padding', 'chevereto_version_installed')"
        )
        return {row["variable_name"]: row["variable_value"] for row in cursor.fetchall()}

    def _verified_identity(self, variables):
        if str(variables.get("chevereto_version_installed", "")) != "4.5.9":
            raise WorkflowError("This adapter is verified for Chevereto 4.5.9; verify other versions before use")
        salt = variables.get("crypt_salt")
        if not isinstance(salt, str) or not salt:
            raise WorkflowError("The gallery has no usable installation identity")
        identity = hashlib.sha256(("chevereto:" + salt).encode()).hexdigest()
        if self.identity is not None and identity != self.identity:
            raise WorkflowError("The database belongs to a different gallery; the connection was not used")
        return identity

    def probe(self):
        """Verify the supported schema using reads only; never return the installation salt."""
        try:
            with self.connect() as db, db.cursor() as cursor:
                identity = self._verified_identity(self._variables(cursor))
                cursor.execute("SELECT album_id,album_name FROM chv_albums LIMIT 0")
                cursor.execute("SELECT setting_name,setting_value FROM chv_settings LIMIT 0")
                cursor.execute(
                    "SELECT image_id,image_album_id,image_name,image_extension,image_date,image_storage_mode,"
                    "image_path,image_storage_id,image_description,image_original_filename FROM chv_images LIMIT 0"
                )
                return {"identity": identity, "version": "4.5.9"}
        except pymysql.MySQLError:
            raise WorkflowError("Could not read the Chevereto database; check the connection and schema") from None

    def _check_destination(self, cursor, destination):
        if destination.gallery != "chevereto":
            raise WorkflowError("Destination is not the configured gallery")
        identity = self._verified_identity(self._variables(cursor))
        if destination.gallery_identity is None:
            if not self.allow_legacy:
                raise WorkflowError("Confirm this gallery for older batches in Administration before publishing")
        elif destination.gallery_identity != identity:
            raise WorkflowError("This photo belongs to a different gallery; its description was not accessed")

    @staticmethod
    def _alphabet(variables):
        alphabet = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        hashed = hashlib.sha256((variables.get("crypt_salt") or "").encode()).hexdigest()
        # PHP array_multisort sorts hash chars descending, then alphabet chars
        # ascending for ties. Both are ASCII, with numeric characters first.
        return "".join(sorted(alphabet, key=lambda char: (-ord(hashed[alphabet.index(char)]), char)))

    def encode(self, value: int, variables) -> str:
        value *= max(1, int(variables.get("id_padding") or 0))
        alphabet, result = self._alphabet(variables), ""
        while value:
            value, remainder = divmod(value, len(alphabet))
            result = alphabet[remainder] + result
        return result or alphabet[0]

    def decode(self, encoded: str, variables, error: str = "Invalid Chevereto album ID") -> int:
        alphabet, value = self._alphabet(variables), 0
        if not encoded or not re.fullmatch(r"[a-zA-Z0-9]{1,24}", encoded):
            raise WorkflowError(error)
        for char in encoded:
            value = value * len(alphabet) + alphabet.index(char)
        padding = max(1, int(variables.get("id_padding") or 0))
        if value % padding or value <= 0:
            raise WorkflowError(error)
        return value // padding

    def _album_reference(self, url: str) -> str:
        """The encoded album ID of an album page URL on this gallery."""
        parsed, configured = urlparse(url), urlparse(self.base_url)
        base_path = configured.path.rstrip("/")
        if (parsed.scheme, parsed.netloc) != (configured.scheme, configured.netloc):
            raise WorkflowError("Album URL must belong to the configured gallery")
        match = re.fullmatch(re.escape(base_path) + r"/album/([^/]+)/*", parsed.path)
        if match is None or parsed.username or parsed.password:
            raise WorkflowError("Use a Chevereto album URL")
        return match[1].rsplit(".", 1)[-1]

    def album(self, url: str) -> tuple[str, list[RemotePhoto]]:
        encoded = self._album_reference(url)
        with self.connect() as db, db.cursor() as cursor:
            variables = self._variables(cursor)
            identity = self._verified_identity(variables)
            album_id = self.decode(encoded, variables)
            cursor.execute("SELECT album_name FROM chv_albums WHERE album_id=%s", (album_id,))
            album = cursor.fetchone()
            if album is None:
                raise WorkflowError("Gallery album not found")
            cursor.execute("SELECT setting_value FROM chv_settings WHERE setting_name='upload_image_path'")
            path_setting = cursor.fetchone()
            image_root = (path_setting["setting_value"] if path_setting else "images").strip("/")
            if not re.fullmatch(r"[a-zA-Z0-9_/-]+", image_root) or ".." in image_root:
                raise WorkflowError("Unsupported gallery image storage path")
            cursor.execute(
                "SELECT image_id,image_name,image_extension,image_date,image_storage_mode,image_path,"
                "image_storage_id,image_description,image_original_filename FROM chv_images "
                "WHERE image_album_id=%s ORDER BY image_id",
                (album_id,),
            )
            photos = []
            for image in cursor.fetchall():
                if image["image_storage_id"] is not None:
                    raise WorkflowError("External Chevereto image storage is not supported yet")
                mode = image["image_storage_mode"]
                if mode == "datefolder":
                    directory = image["image_date"].strftime("%Y/%m/%d/")
                elif mode == "direct":
                    directory = ""
                elif mode == "path":
                    directory = (image["image_path"] or "").strip("/") + "/"
                else:
                    raise WorkflowError("Unsupported Chevereto image storage mode")
                if ".." in directory or ":" in directory or "\\" in directory:
                    raise WorkflowError("Invalid gallery image path")
                filename = image["image_name"] + "." + image["image_extension"]
                page_url = self.base_url + "/image/" + self.encode(image["image_id"], variables)
                photos.append(
                    RemotePhoto(
                        name=image["image_original_filename"] or filename,
                        source_url=self.base_url + "/" + image_root + "/" + directory + quote(filename, safe=""),
                        destination=Destination(
                            instance=self.base_url,
                            image_id=image["image_id"],
                            page_url=page_url,
                            gallery_identity=identity,
                        ),
                        description=image["image_description"],
                    )
                )
            return album["album_name"], photos

    def inspect(self, change: DescriptionWrite) -> WriteResult:
        """Read the live value without applying or restoring anything."""
        if change.destination.instance.rstrip("/") != self.base_url:
            return WriteResult(state=WriteState.FAILURE, error="Destination is not the configured gallery")
        try:
            with self.connect() as db, db.cursor() as cursor:
                self._check_destination(cursor, change.destination)
                cursor.execute(
                    "SELECT image_description FROM chv_images WHERE image_id=%s", (change.destination.image_id,)
                )
                row = cursor.fetchone()
                if row is None:
                    return WriteResult(state=WriteState.FAILURE, error="Gallery image no longer exists")
                live = row["image_description"]
                return WriteResult(
                    state=WriteState.UNCHANGED if live == change.replacement else WriteState.CONFLICT,
                    live_value=live,
                )
        except WorkflowError as exc:
            return WriteResult(state=WriteState.FAILURE, error=str(exc))
        except pymysql.MySQLError:
            return WriteResult(state=WriteState.FAILURE, error="Could not read the gallery description; retry later")

    def write(self, change: DescriptionWrite) -> WriteResult:
        if change.destination.instance.rstrip("/") != self.base_url:
            return WriteResult(state=WriteState.FAILURE, error="Destination is not the configured gallery")
        try:
            with self.connect() as db, db.cursor() as cursor:
                self._check_destination(cursor, change.destination)
                cursor.execute(
                    "SELECT image_description FROM chv_images WHERE image_id=%s FOR UPDATE",
                    (change.destination.image_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    return WriteResult(state=WriteState.FAILURE, error="Gallery image no longer exists")
                live = row["image_description"]
                if live == change.replacement:
                    return WriteResult(state=WriteState.UNCHANGED, live_value=live)
                if live != change.expected:
                    return WriteResult(state=WriteState.CONFLICT, live_value=live)
                # BINARY avoids the gallery's case/accent-insensitive text
                # collation. <=> provides NULL-safe equality.
                cursor.execute(
                    "UPDATE chv_images SET image_description=%s WHERE image_id=%s "
                    "AND BINARY image_description <=> BINARY %s",
                    (change.replacement, change.destination.image_id, change.expected),
                )
                if cursor.rowcount != 1:
                    db.rollback()
                    return WriteResult(state=WriteState.CONFLICT, live_value=live)
                db.commit()
                return WriteResult(state=WriteState.APPLIED, live_value=change.replacement)
        except WorkflowError as exc:
            return WriteResult(state=WriteState.FAILURE, error=str(exc))
        except pymysql.MySQLError:
            return WriteResult(state=WriteState.FAILURE, error="Gallery database write failed; retry to reconcile")

    # Adding photos. The SQL lives in the small methods below; the rest decides.

    @property
    def can_create(self) -> bool:
        return self.api_key is not None

    def _key_user(self, cursor, variables) -> int:
        """The user an API key belongs to, checked against its stored hash."""
        if self.api_key is None:
            raise WorkflowError("Add a Chevereto API key to the connection to add photos")
        match = API_KEY.fullmatch(self.api_key)
        if match is None:
            raise WorkflowError("The Chevereto API key has an unknown format; create a new key in Chevereto")
        key_id = self.decode(match[1], variables, "The Chevereto API key has an unknown format")
        cursor.execute("SELECT api_key_user_id,api_key_hash FROM chv_api_keys WHERE api_key_id=%s", (key_id,))
        row = cursor.fetchone()
        try:
            if row is None or row["api_key_user_id"] is None:
                raise VerificationError
            PasswordHasher().verify(row["api_key_hash"], self.api_key)
        except (VerificationError, InvalidHashError):
            raise WorkflowError(
                "Chevereto doesn't know this API key; it may have been replaced. Copy the current key"
            ) from None
        return int(row["api_key_user_id"])

    def probe_key(self):
        """Check the API key against the database without uploading anything."""
        try:
            with self.connect() as db, db.cursor() as cursor:
                variables = self._variables(cursor)
                self._verified_identity(variables)
                return self._key_user(cursor, variables)
        except pymysql.MySQLError:
            raise WorkflowError("Could not read the Chevereto database; check the connection and schema") from None

    def _owned_album(self, cursor, variables, album_id: int):
        cursor.execute("SELECT album_id,album_name,album_user_id FROM chv_albums WHERE album_id=%s", (album_id,))
        album = cursor.fetchone()
        if album is None:
            raise WorkflowError("Gallery album not found")
        if album["album_user_id"] != self._key_user(cursor, variables):
            # Chevereto would quietly upload the photo outside the album.
            raise WorkflowError("The API key's user must own this album to add photos to it")
        return album

    def resolve_album(self, url: str) -> tuple[str, str, str]:
        """An existing album for new photos: its ID, page URL and title."""
        encoded = self._album_reference(url)
        try:
            with self.connect() as db, db.cursor() as cursor:
                variables = self._variables(cursor)
                self._verified_identity(variables)
                album = self._owned_album(cursor, variables, self.decode(encoded, variables))
                page = f"{self.base_url}/album/{self.encode(album['album_id'], variables)}"
                return str(album["album_id"]), page, album["album_name"]
        except pymysql.MySQLError:
            raise WorkflowError("Could not read the Chevereto database; check the connection and schema") from None

    def create_album(self, title: str) -> tuple[str, str]:
        raise WorkflowError("Chevereto albums can't be created from Startnummer; choose an existing album")

    @staticmethod
    def _filename(create: PhotoCreate) -> str:
        # Chevereto keeps the basename as the original filename; retries look for it.
        name = PurePosixPath(create.filename.replace("\\", "/")).name.strip()
        return name[:200] or "photo"

    @staticmethod
    def _marker(create: PhotoCreate) -> tuple[int, datetime]:
        after, _, attempted = (create.upload_ref or "").partition("@")
        try:
            return int(after), datetime.fromisoformat(attempted)
        except ValueError:
            raise WorkflowError("The upload has no valid marker") from None

    def begin_upload(self, create: PhotoCreate, size: int) -> str:
        """Check the key and album, then mark the photos that existed before."""
        try:
            with self.connect() as db, db.cursor() as cursor:
                variables = self._variables(cursor)
                self._verified_identity(variables)
                self._owned_album(cursor, variables, int(create.album_id))
                cursor.execute("SELECT COALESCE(MAX(image_id),0) AS newest FROM chv_images")
                newest = int(cursor.fetchone()["newest"])
        except pymysql.MySQLError:
            raise WorkflowError("Could not read the Chevereto database; retry later") from None
        return f"{newest}@{now().isoformat()}"

    def _find(self, cursor, create: PhotoCreate, user_id: int, image_id: int | None = None):
        after, _ = self._marker(create)
        if image_id is not None:
            # The photo the upload answered with.
            cursor.execute(
                "SELECT image_id,image_description FROM chv_images WHERE image_id=%s AND image_id>%s "
                "AND image_user_id=%s AND image_album_id=%s",
                (image_id, after, user_id, int(create.album_id)),
            )
            return cursor.fetchone()
        cursor.execute(
            "SELECT image_id,image_description FROM chv_images WHERE image_id>%s AND image_user_id=%s "
            "AND image_album_id=%s AND BINARY image_original_filename = BINARY %s ORDER BY image_id LIMIT 1",
            (after, user_id, int(create.album_id), self._filename(create)),
        )
        return cursor.fetchone()

    def _outcome(self, create: PhotoCreate, encoded: str | None = None):
        """The photo an earlier attempt made, or None."""
        with self.connect() as db, db.cursor() as cursor:
            variables = self._variables(cursor)
            identity = self._verified_identity(variables)
            user_id = self._key_user(cursor, variables)
            row = None
            if encoded is not None:
                try:
                    row = self._find(cursor, create, user_id, self.decode(encoded, variables))
                except WorkflowError:
                    row = None
            row = row or self._find(cursor, create, user_id)
            if row is None:
                return None
            destination = Destination(
                gallery="chevereto",
                instance=self.base_url,
                image_id=int(row["image_id"]),
                page_url=f"{self.base_url}/image/{self.encode(int(row['image_id']), variables)}",
                gallery_identity=identity,
            )
            return destination, row["image_description"]

    @staticmethod
    def _finish(create: PhotoCreate, destination: Destination, live: str | None) -> WriteResult:
        # Without a caption, Chevereto may copy the file's embedded description;
        # that is simply what the photo has now.
        if create.description is None or live == create.description:
            return WriteResult(state=WriteState.APPLIED, live_value=live, destination=destination)
        return WriteResult(state=WriteState.CONFLICT, live_value=live, destination=destination)

    def _unfound(self, create: PhotoCreate) -> WriteResult:
        _, attempted = self._marker(create)
        if now() - attempted < UPLOAD_SETTLE:
            return WriteResult(
                state=WriteState.PENDING,
                error="Chevereto may still be processing the upload; choose Check gallery outcome in a few minutes",
            )
        # The attempt can no longer arrive: the next Apply starts a new one.
        create.upload_ref = None
        return WriteResult(
            state=WriteState.PENDING, error="The upload didn't reach Chevereto; apply again to upload it"
        )

    def upload_outcome(self, create: PhotoCreate, encoded: str | None = None) -> WriteResult:
        """What an upload did, without sending anything."""
        try:
            found = self._outcome(create, encoded)
        except WorkflowError as exc:
            return WriteResult(state=WriteState.FAILURE, error=str(exc))
        except pymysql.MySQLError:
            return WriteResult(state=WriteState.PENDING, error="Could not read the Chevereto database; retry later")
        return self._finish(create, *found) if found else self._unfound(create)

    def send_upload(self, create: PhotoCreate, data: bytes, *, fresh: bool = False) -> WriteResult:
        """Upload a new photo once per marker; otherwise find the earlier upload."""
        if create.upload_ref is None:
            return WriteResult(state=WriteState.FAILURE, error="The upload has no valid marker")
        if not fresh:
            return self.upload_outcome(create)
        fields = {"format": "json", "album_id": None}
        try:
            with self.connect() as db, db.cursor() as cursor:
                fields["album_id"] = self.encode(int(create.album_id), self._variables(cursor))
        except pymysql.MySQLError:
            raise WorkflowError("Could not read the Chevereto database; retry later") from None
        if create.description is not None:
            fields["description"] = create.description
        try:
            with httpx.Client(transport=self.transport, timeout=httpx.Timeout(30, read=600)) as client:
                response = client.post(
                    f"{self.base_url}/api/1/upload",
                    headers={"X-API-Key": self.api_key or ""},
                    data=fields,
                    files={"source": (self._filename(create), data, create.mime_type)},
                )
        except httpx.HTTPError:
            # It may still arrive; the marker lets a check find it.
            return WriteResult(
                state=WriteState.PENDING, error="Chevereto didn't answer the upload; choose Check gallery outcome"
            )
        refusal = self._refusal(response)
        if refusal is None:
            image = response.json().get("image")
            encoded = image.get("id_encoded") if isinstance(image, dict) else None
            found = self.upload_outcome(create, encoded if isinstance(encoded, str) else None)
            if found.state is WriteState.PENDING:
                return WriteResult(
                    state=WriteState.FAILURE,
                    error="Chevereto accepted the upload but the photo isn't in the album; check the album's owner",
                )
            return found
        # Chevereto refused before storing anything; the next Apply starts over.
        create.upload_ref = None
        return WriteResult(state=WriteState.FAILURE, error=refusal)

    @staticmethod
    def _refusal(response: httpx.Response) -> str | None:
        """Chevereto's reason for refusing an upload, or None when it succeeded."""
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 200 and isinstance(body, dict) and body.get("status_code") == 200:
            return None
        error = body.get("error") if isinstance(body, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        if response.status_code == 413:
            return "The photo is larger than Chevereto or its reverse proxy accepts"
        if message == "Invalid API key.":
            return "Chevereto refused the API key; copy the current key into the connection"
        if message == "Duplicated upload":
            return "Chevereto refused a duplicate of a recent upload; enable duplicate uploads or upload as an admin"
        if isinstance(message, str) and message:
            return f"Chevereto refused the upload: {message[:200]}"
        return f"Chevereto refused the upload (HTTP {response.status_code})"

    def trash(self, destination: Destination, expected: str | None) -> WriteResult:
        return WriteResult(
            state=WriteState.FAILURE, error="Chevereto has no trash; delete the photo in Chevereto if needed"
        )
