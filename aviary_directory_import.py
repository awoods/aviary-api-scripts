#!/usr/bin/env python3
"""
aviary_directory_import.py
==========================

Extract metadata and files from a structured deposit directory (or a parent
directory containing several deposit directories) and import them into the
Aviary platform (https://www.aviaryplatform.com) using its public REST API
(https://www.aviaryplatform.com/api/v1/documentation).

What the script does
--------------------
1. Walks the directory the user supplies and finds every "resource directory"
   (a directory that directly contains a ``project.prop`` file).
2. Reads the Aviary organization ID from the ``aviaryOrg`` field of EACH
   resource directory's ``project.prop`` file, so one batch can contain
   deposits for several organizations. A deposit with no ``aviaryOrg`` is
   skipped and logged as a Failure; it is never sent to another deposit's
   organization.
3. For each organization in the batch, reuses the Aviary collection titled
   ``MPS Upload {today's date}`` if one already exists in that organization;
   otherwise creates it with ``is_public = false`` and ``is_featured = true``.
   Before anything is created, each deposit is checked:
     * If the CSV log (``--log-file``) already has a Success row for the same
       aviaryOrg, depositnumber and shelfnum, an error is shown and the deposit
       is skipped. Use ``--force`` to import it again.
     * If no media file is found, an error is shown, the deposit is logged as a
       Failure, and no resource or URN is created (even with ``--force``).
4. For each resource directory creates one Aviary resource. By default the
   resource is built from the project.prop metadata mapping:
       title       <- project.prop "title" (falls back to "shelfnum", then
                      the directory name, if "title" is NULL/blank)
       description <- project.prop "metsLabel"
       access      <- project.prop "access"
       plus additional metadata fields (Description/Agent/Date/Format/Subject/
       Identifier with per-field vocabularies) mapped from project.prop fields
       such as abstract, creator, composer, performer, subject, date, genre,
       alephID, findingAid, etc. (see RESOURCE_METADATA_MAP /
       build_resource_metadata).
   If the optional ``--importMarc`` flag is given AND project.prop has a usable
   ``alephID``, the resource is instead built from the Harvard HOLLIS MARC XML
   record:
     a. The alephID is normalized to a HOLLIS id. It may be supplied as 9, 17,
        or 18 digits. A 17- or 18-digit value is used as-is; a 9-digit value
        is expanded by prepending "99" and appending "0203941" (e.g.
        "014511460" -> "990145114600203941").
     b. The MARC XML record is fetched from the Harvard HOLLIS webservice
        (https://webservices.lib.harvard.edu/rest/marc/hollis/<HOLLIS id>).
     c. The MARC XML file is submitted to Aviary's MARC XML import API
        (POST /api/v1/imports/marc_xml, with status = 2 so the import worker
        is scheduled). This import runs asynchronously, so the script then
        polls the import job (GET /api/v1/imports/{id}) and WAITS until it
        reports a terminal status before continuing.
     d. The import job does not return the id of the resource it creates, and
        that resource appears in the collection a moment after the import
        reports complete, so the script polls the collection's resource list
        and waits for the new resource to appear, then forces the project.prop
        access mapping onto it (PUT /api/v1/resources/{id}).
   Only once the import has completed and the resource is in hand does media
   import proceed. If ``--importMarc`` is not given, or ``alephID`` is NULL, or
   the MARC fetch/import fails, the project.prop metadata mapping above is used.
5. Imports one Aviary media file for every ``.mp3`` / ``.mp4`` / ``.mov`` found
   anywhere under that resource's ``deliverable`` subdirectory (ignoring any
   ``*-playlist`` folder, which holds a separate DRS playlist object), sorted
   alphanumerically by filename. Each media file is created with
       access = true, is_downloadable = false, is_360 = false.
   Media is uploaded straight to Wasabi as a multipart (chunked)
   upload. The file is sent in ``--part-size-mb`` chunks (default 100 MB),
   each with its own presigned URL and its own retries, and Aviary joins the
   parts when the upload is completed. This handles files over 5 GB (up to
   25 GB per file) and keeps memory use at about one chunk. Empty (0-byte)
   files, and every file when ``--no-multipart`` is given, use a single-PUT
   upload instead (5 GB max per file).
6. Imports one Aviary index for every ``*playlist.xml`` file found in the
   ``deliverable/playlists`` subdirectory. Each index is linked (via
   ``resource_file_id``) to the media file whose filename (without extension)
   equals the playlist's ``<dc:identifier>`` value -- e.g. a playlist with
   ``<dc:identifier>T-529_0006_DM_01_01_{...}</dc:identifier>`` links to the
   media file ``T-529_0006_DM_01_01_{...}.mp3``. An index with no matching
   media file is skipped with a warning. Each index is created with
       is_public = true, language = en, title = filename without extension.
7. Imports one Aviary caption transcript for every ``.vtt`` file found in the
   resource's ``captions`` subdirectory. Each caption is matched to a specific
   media file by the same naming rule used for indexes: the caption's base
   identifier (its filename stem minus a trailing ``_captions``) matches the
   media file whose stem equals that base or begins with base + ``_`` -- e.g.
   ``Vt-286_0096_captions.vtt`` (base ``Vt-286_0096``) attaches to media
   ``Vt-286_0096_DM_01_01.mov``. Each media file receives at most one caption,
   and a caption with no matching media file is skipped with a warning. Each
   caption is created with
       is_caption = true, is_public = true, language = en,
       title = filename without extension.

If the optional ``--mint-urns`` flag is given, the script mints a persistent NRS
URN (using the ``urn-minter`` library) BEFORE it creates each resource, then
creates the resource with that URN as its ``custom_unique_identifier`` and as an
Identifier / "URN" metadata element. The URN is minted for the NRS delivery
application "AVIARY", whose target should be
``https://av.lib.harvard.edu/c/<URN>``. That address cannot be sent when minting,
because the URN is not known until NRS returns it; NRS builds it from its own
AVIARY setting. The script prints the address for each resource and checks that
it redirects to that resource. Aviary finds the resource by its custom_unique_identifier, so the URN only
works if that field is set. If minting fails, the deposit is logged as a Failure
and no resource is created. With ``--importMarc``, Aviary creates the resource
itself, so the URN is added to it right after the import. The URN is recorded in
the log's ``URN`` column. NRS credentials come from the environment/.env (NRS_ENDPOINT,
NRS_AGENT, NRS_APIGEE_API_KEY). The authority path is read from the
``authorityPath`` field of ``audio.properties`` or ``video.properties`` at the
resource-directory root, falling back to ``--urn-authority`` (default
``HUL.TEST``) if neither file provides one.

The HTTP request patterns (resource create, presigned media upload, index
create) follow AVP's own published bulk-import script (except the media
upload, which uses the multipart flow described in step 5)
(https://github.com/WeAreAVP/aviary-api-scripts).

The API base URL does NOT need to be supplied: it is derived automatically
from each deposit's ``aviaryOrg`` value (see ``resolve_base_url``).

Usage
-----
    export AVIARY_TOKEN="your_api_key"

    # Default: build every resource from the project.prop metadata mapping.
    python3 aviary_directory_import.py /path/to/top_level_directory

    # Opt in to building resources from Harvard HOLLIS MARC XML (when a usable
    # alephID is present), falling back to the metadata mapping on failure.
    python3 aviary_directory_import.py /path/to/dir --importMarc

    # Mint a persistent NRS URN per resource, set it as the resource's custom
    # unique identifier, add it to the metadata (Identifier / "URN"), and record
    # it in the log's URN column.
    # Requires the urn-minter library and NRS credentials in a .env file.
    python3 aviary_directory_import.py /path/to/dir --mint-urns

    # Media uploads in chunks by default (handles files over 5 GB, up to
    # 25 GB); set the chunk size in MB (5-5120, default 100) if needed.
    python3 aviary_directory_import.py /path/to/dir --part-size-mb 250

    # Force the old single-request upload (5 GB max per file).
    python3 aviary_directory_import.py /path/to/dir --no-multipart

    # Import again even if the log already shows the deposit as successful.
    # This creates a second resource; to redo just one deposit, give its folder.
    python3 aviary_directory_import.py /path/to/one_deposit --force

    # Preview the planned API calls without contacting Aviary.
    python3 aviary_directory_import.py /path/to/dir --dry-run

Run ``python3 aviary_directory_import.py --help`` for all options.
"""

import argparse
import csv
import datetime
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

import requests

# urn-minter (HUIT Artifactory, lts-python index) is only needed when the
# --mint-urns flag is used, so the import is optional: the script still runs
# for plain imports on a machine without it installed. main() errors out if
# --mint-urns is passed while the library is missing.
try:
    from urn_minter import (
        mint_urns, MintItem, CreateResourceDetails, Status, SequenceName,
    )
    _URN_MINTER_AVAILABLE = True
except ImportError:
    _URN_MINTER_AVAILABLE = False


# --------------------------------------------------------------------------- #
# Configuration constants (override most of these from the command line)
# --------------------------------------------------------------------------- #

# Format used in the collection title "MPS Upload {today's date}".
DATE_FORMAT = "%Y-%m-%d"

# Central Aviary platform host. Used as the API base URL when project.prop's
# aviaryOrg is a numeric organization ID (the org is then identified by the
# organization_id sent in API payloads). See resolve_base_url().
AVIARY_PLATFORM_HOST = "https://www.aviaryplatform.com/"

# Polite delay (seconds) between API calls. AVP rate-limits the API; a small
# wait plus ret/backoff keeps a bulk run from tripping the limiter.
WAIT_SECONDS = 1.0

# (connect, read) timeouts for HTTP calls so a stalled server can't hang the
# run. UPLOAD_TIMEOUT is used for the small multipart uploads (MARC XML import,
# index file). The large media PUT to presigned storage uses NO client-side
# timeout (matching AVP's bulk-import script), since a read timeout was cutting
# off multi-GB transfers mid-upload.
# Each multipart media chunk (<= --part-size-mb) is sent with UPLOAD_TIMEOUT,
# which allows up to an hour for each chunk.
HTTP_TIMEOUT = (30, 300)
UPLOAD_TIMEOUT = (30, 3600)

# Multipart (chunked) media upload. Each file is split into
# MULTIPART_PART_SIZE chunks, and each chunk is PUT straight to Wasabi with its
# own presigned URL. Aviary accepts part sizes from 5 MB to 5 GB (100 MB by
# default) and files up to 25 GB. Override with --part-size-mb, or use
# --no-multipart for the old single-PUT upload.
MULTIPART_PART_SIZE = 100 * 1024 * 1024
MULTIPART_MIN_PART_SIZE = 5 * 1024 * 1024
MULTIPART_MAX_PART_SIZE = 5 * 1024 * 1024 * 1024

# Retry/backoff for media and index creation (transient network/server errors).
RETRY_ATTEMPTS = 3       # total attempts per operation
RETRY_BACKOFF = 2.0      # base seconds; delay grows as RETRY_BACKOFF * 2**(n-1)

# Aviary transcodes uploaded media asynchronously; an index cannot be attached
# until the media file finishes processing. These bound how long to wait.
MEDIA_READY_TIMEOUT = 600.0    # max seconds to wait for one media file
MEDIA_READY_INTERVAL = 5.0     # seconds between status checks

# Harvard HOLLIS MARC XML webservice (one MARC record per normalized HOLLIS id).
HOLLIS_MARC_BASE_URL = "https://webservices.lib.harvard.edu/rest/marc/hollis/"

# NRS authority path under which persistent URNs are minted (--mint-urns). The
# authority must already exist in NRS and the configured agent must have
# permission for it. Override with --urn-authority.
URN_AUTHORITY_PATH = "HUL.TEST"

# NRS delivery application that URNs are minted for. NRS builds the target URL
# from the URN itself (.../c/<URN>), so no Aviary URL is needed to mint one.
URN_DELIVERY_APPLICATION = "AVIARY"

# Aviary address for a URN: this base + the URN. It works for every Harvard
# organization, and redirects to the resource whose custom_unique_identifier is
# that URN. Used to show and check each address (NRS has its own setting).
URN_AVIARY_BASE_URL = "https://av.lib.harvard.edu/c/"

# A MARC XML import runs asynchronously and can take a while; bound the wait.
MARC_IMPORT_TIMEOUT = 900.0    # max seconds to wait for one MARC import job
MARC_IMPORT_INTERVAL = 5.0     # seconds between import-status checks

# After a MARC import completes, the created resource becomes visible in the
# collection listing a little later; bound how long to wait for it to appear.
RESOURCE_APPEAR_TIMEOUT = 120.0  # max seconds to wait for the new resource

# Files matched as media (anywhere under the "deliverable" directory).
MEDIA_EXTENSIONS = (".mp3", ".mp4", ".mov")

# Index files: XML files in deliverable/playlists whose name ends with this.
# This intentionally matches "...-playlist.xml" but NOT "...-playlist-1.xml"
# or the ".properties" sidecars, so indexes pair 1:1 with media files.
INDEX_FILENAME_SUFFIX = "playlist.xml"

# Names of the sub-directories to look for inside each resource directory.
DELIVERABLE_DIR_NAME = "deliverable"
PLAYLISTS_DIR_NAME = "playlists"
CAPTIONS_DIR_NAME = "captions"

# Sibling "<item>-playlist" folders hold a separate DRS playlist object. They
# contain their own deliverable/playlists but no media, so they are ignored.
PLAYLIST_OBJECT_DIR_SUFFIX = "-playlist"

# Caption transcript files: .vtt files in the resource's "captions" subdir.
CAPTION_EXTENSIONS = (".vtt",)

# Aviary resource Access Status values used here: public / private / internal
# ("internal" requires an Aviary API that accepts it). project.prop "access"
# uses short codes:
#   "PublicS" or "P" -> public
#   "R"              -> private
#   "N"              -> internal
ACCESS_STATUS_MAP = {
    "publics": "public",
    "p": "public",
    "r": "private",
    "n": "internal",
}
ACCESS_DEFAULT = "private"     # safe default if the value is unrecognized


# --------------------------------------------------------------------------- #
# project.prop parsing
# --------------------------------------------------------------------------- #

def parse_prop_file(path):
    """Parse a key=value .prop file into a dict.

    Handles quoted values (``key="value"``), bare values (``key=719``) and
    empty values (``key=``). Lines without '=' are ignored.
    """
    props = {}
    with open(path, "rt", encoding="utf-8-sig", errors="ignore") as fh:
        for line in fh:
            line = line.rstrip("\n").rstrip("\r")
            if not line or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            props[key] = value
    return props


def is_null_value(value):
    """True if a prop value is missing/blank or the literal token ``NULL``.

    Export formats frequently write an absent field as the bare string
    ``NULL`` rather than leaving it empty, so both are treated as "no value".
    """
    return value is None or value.strip() == "" or value.strip().upper() == "NULL"


def normalize_aleph_id(value):
    """Normalize a project.prop alephID into a HOLLIS id.

    * 17 or 18 digits -> used as-is (HOLLIS ids can be either length).
    * 9 digits        -> prefixed with "99" and suffixed with "0203941"
                         (e.g. "014511460" -> "990145114600203941").
    * NULL/blank or any other length -> None (caller falls back to the old
      project.prop metadata mapping).
    """
    if is_null_value(value):
        return None
    digits = re.sub(r"\D", "", value)
    if len(digits) in (17, 18):
        return digits
    if len(digits) == 9:
        return "99" + digits + "0203941"
    return None


def fetch_marc_xml(hollis_id, dest_path, timeout=30):
    """Download MARC XML for a HOLLIS id and write it to dest_path.

    Raises RuntimeError on a non-200 response or content that does not look
    like MARC XML, so the caller can fall back to the metadata mapping.
    """
    url = HOLLIS_MARC_BASE_URL + hollis_id
    response = requests.get(url, timeout=timeout)
    if response.status_code != 200:
        raise RuntimeError(
            f"HOLLIS fetch for {hollis_id} returned HTTP {response.status_code}")
    text = response.text or ""
    if "<" not in text or "record" not in text.lower():
        raise RuntimeError(
            f"HOLLIS response for {hollis_id} does not look like MARC XML")
    with open(dest_path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return dest_path


def map_access_status(raw_value):
    """Map a project.prop 'access' code onto Aviary's access vocabulary.

    "PublicS"/"P" -> public, "R" -> private, "N" -> internal. Unrecognized or
    missing values fall back to ACCESS_DEFAULT.
    """
    if not raw_value:
        return ACCESS_DEFAULT
    return ACCESS_STATUS_MAP.get(raw_value.strip().lower(), ACCESS_DEFAULT)


# project.prop field -> (Aviary metadata field, vocabulary) for the metadata
# mapping used when creating a resource. Order is preserved in the output.
# "metsLabel" is handled separately (Description with no vocabulary).
RESOURCE_METADATA_MAP = [
    ("abstract", "Description", "Abstract"),
    ("actor", "Agent", "Actor"),
    ("adapter", "Agent", "Adapter"),
    ("arranger", "Agent", "Arranger"),
    ("commentator", "Agent", "Commentator"),
    ("composer", "Agent", "Composer"),
    ("creator", "Agent", "Creator"),
    ("date", "Date", ""),
    ("director", "Agent", "Director"),
    ("genre", "Type", ""),
    ("instrumentalist", "Agent", "Instrumentalist"),
    ("interviewee", "Agent", "Interviewee"),
    ("interviewer", "Agent", "Interviewer"),
    ("librettist", "Agent", "Librettist"),
    ("lyricist", "Agent", "Lyricist"),
    ("moderator", "Agent", "Moderator"),
    ("musicaldirector", "Agent", "Musical Director"),
    ("musician", "Agent", "Musician"),
    ("narrator", "Agent", "Narrator"),
    ("performer", "Agent", "Performer"),
    ("publisher", "Agent", "Publisher"),
    ("singer", "Agent", "Singer"),
    ("speaker", "Agent", "Speaker"),
    ("storyteller", "Agent", "Storyteller"),
    ("subject", "Subject", ""),
    ("vocalist", "Agent", "Vocalist"),
    ("alephID", "Identifier", "alephID"),
    ("findingAid", "Identifier", "findingAid"),
    ("shelfnum", "Identifier", "shelfnum"),
    ("depositnumber", "Identifier", "depositnumber"),
    ("collectionname", "Relation", "is part of"),
]


def build_resource_metadata(props):
    """Build the Aviary resource metadata dict from project.prop fields.

    Returns a dict mapping each Aviary metadata field (Description, Agent,
    Date, Format, Subject, Identifier) to a list of {vocabulary, value}
    entries. Fields whose project.prop value is NULL/blank are skipped.
    """
    metadata = {}

    def add(field, vocabulary, value):
        if not is_null_value(value):
            metadata.setdefault(field, []).append(
                {"vocabulary": vocabulary, "value": value.strip()})

    # metsLabel maps to Description with no vocabulary (the original mapping).
    add("Description", "", props.get("metsLabel"))
    for prop_key, field, vocabulary in RESOURCE_METADATA_MAP:
        add(field, vocabulary, props.get(prop_key))
    return metadata


def resolve_base_url(aviary_org, override=None):
    """Derive the Aviary API base URL from the project.prop ``aviaryOrg`` value.

    The user does not need to supply a base URL separately. Resolution order:

    * An explicit ``override`` (e.g. an org's custom domain) always wins.
    * If ``aviaryOrg`` is already a URL (``http(s)://...``) it is used as-is.
    * If ``aviaryOrg`` looks like a hostname (contains a dot, e.g.
      ``hfa.av.lib.harvard.edu``) it is used as the host.
    * If ``aviaryOrg`` is a bare subdomain label it becomes
      ``https://<label>.aviaryplatform.com/``.
    * If ``aviaryOrg`` is a numeric organization ID (as in the example
      project.prop, ``aviaryOrg=719``) there is no algorithmic mapping from the
      number to a subdomain, so the central Aviary platform host is used; the
      organization is identified by the ``organization_id`` sent in each API
      payload. Aviary custom/subdomain URLs are CNAME aliases of this same
      backend, so the central host serves the API for any organization.

    Returns a base URL guaranteed to end in a single trailing slash.
    """
    if override:
        return override.rstrip("/") + "/"

    value = ("" if aviary_org is None else str(aviary_org)).strip()
    if not value:
        return AVIARY_PLATFORM_HOST
    if value.startswith(("http://", "https://")):
        return value.rstrip("/") + "/"
    if "." in value:
        return "https://" + value.strip("/") + "/"
    if value.isdigit():
        return AVIARY_PLATFORM_HOST
    return f"https://{value}.aviaryplatform.com/"


# --------------------------------------------------------------------------- #
# Directory discovery
# --------------------------------------------------------------------------- #

def find_resource_directories(top_level):
    """Return sorted list of directories that directly contain project.prop.

    The supplied path itself counts if it contains a project.prop; otherwise
    every descendant directory is searched. Resource directories do not nest:
    once a directory is identified as a resource root, its subtree is NOT
    searched further. This prevents a backup copy of project.prop tucked inside
    a resource's own tree (e.g. ``MP01413/misc/prop_files/project.prop``) from
    creating a second, media-less resource.
    """
    if os.path.isfile(os.path.join(top_level, "project.prop")):
        return [top_level]
    resource_dirs = []
    for root, dirs, files in os.walk(top_level):
        if "project.prop" in files:
            resource_dirs.append(root)
            # Prune: everything below a resource root belongs to that resource,
            # so don't descend into it looking for more project.prop files.
            dirs[:] = []
    return sorted(set(resource_dirs))


def media_display_name(file_path):
    """Derive a media file's display name from its filename.

    The name is trimmed at the last ``_`` that occurs before the first ``{``.
    For example::

        T-529_0006_DM_01_01_{7B18028D-91CF-...}.mp3  ->  T-529_0006_DM_01_01

    If the filename has no ``{`` (or no ``_`` before it), the basename without
    its extension is used.
    """
    base = os.path.basename(file_path)
    brace_index = base.find("{")
    if brace_index == -1:
        return os.path.splitext(base)[0]
    prefix = base[:brace_index]
    underscore_index = prefix.rfind("_")
    if underscore_index == -1:
        return os.path.splitext(base)[0]
    return prefix[:underscore_index]


def find_subdirectory(start_dir, target_name):
    """Find the first directory named ``target_name`` (case-insensitive).

    Folders ending in "-playlist" (DRS playlist objects, e.g.
    ``sch00240c00185-playlist/deliverable``) are never searched. Folders are
    visited in alphabetical order so the result does not depend on the order
    the file system lists them.
    """
    target = target_name.lower()
    if os.path.basename(start_dir.rstrip(os.sep)).lower() == target:
        return start_dir
    for root, dirs, _files in os.walk(start_dir):
        dirs[:] = sorted(
            d for d in dirs
            if not d.lower().endswith(PLAYLIST_OBJECT_DIR_SUFFIX))
        for d in dirs:
            if d.lower() == target:
                return os.path.join(root, d)
    return None


def is_macos_hidden(name):
    """True if a filename is a macOS AppleDouble sidecar (starts with "._")."""
    return os.path.basename(name).startswith("._")


def find_media_files(deliverable_dir):
    """All media files under the deliverable dir, sorted alphanumerically."""
    matches = []
    for root, _dirs, files in os.walk(deliverable_dir):
        for name in files:
            if is_macos_hidden(name):
                continue
            if name.lower().endswith(MEDIA_EXTENSIONS):
                matches.append(os.path.join(root, name))
    return sorted(matches, key=lambda p: os.path.basename(p).lower())


def find_index_files(deliverable_dir):
    """All *playlist.xml index files in deliverable/playlists, sorted."""
    playlists_dir = find_subdirectory(deliverable_dir, PLAYLISTS_DIR_NAME)
    if not playlists_dir:
        return []
    matches = []
    for name in os.listdir(playlists_dir):
        if is_macos_hidden(name):
            continue
        full = os.path.join(playlists_dir, name)
        if os.path.isfile(full) and name.lower().endswith(INDEX_FILENAME_SUFFIX):
            matches.append(full)
    return sorted(matches, key=lambda p: os.path.basename(p).lower())


def find_caption_files(resource_dir):
    """All .vtt caption files in the resource's "captions" subdir, sorted."""
    captions_dir = find_subdirectory(resource_dir, CAPTIONS_DIR_NAME)
    if not captions_dir:
        return []
    matches = []
    for name in os.listdir(captions_dir):
        if is_macos_hidden(name):
            continue
        full = os.path.join(captions_dir, name)
        if os.path.isfile(full) and name.lower().endswith(CAPTION_EXTENSIONS):
            matches.append(full)
    return sorted(matches, key=lambda p: os.path.basename(p).lower())


def parse_playlist_identifiers(xml_path):
    """Return the <dc:identifier> values from a playlist XML file.

    Namespace-agnostic: matches any element whose local tag name is
    "identifier" (e.g. dc:identifier). Returns a list of stripped strings; an
    unparseable file yields an empty list.
    """
    identifiers = []
    try:
        tree = ET.parse(xml_path)
    except (ET.ParseError, OSError):
        return identifiers
    for elem in tree.iter():
        tag = elem.tag.rsplit("}", 1)[-1] if isinstance(elem.tag, str) else ""
        if tag == "identifier" and elem.text and elem.text.strip():
            identifiers.append(elem.text.strip())
    return identifiers


def media_match_key(media_path):
    """The key used to match a media file to a playlist's dc:identifier:
    the filename without its extension."""
    return os.path.splitext(os.path.basename(media_path))[0]


def caption_match_key(caption_path):
    """Base identifier for matching a caption to a media file.

    The caption filename stem with a trailing "_captions" removed
    (case-insensitive). A caption matches the media file whose stem equals this
    base or begins with base + "_". E.g. "Vt-286_0096_captions" -> base
    "Vt-286_0096", which matches media "Vt-286_0096_DM_01_01".
    """
    stem = os.path.splitext(os.path.basename(caption_path))[0]
    if stem.lower().endswith("_captions"):
        stem = stem[: -len("_captions")]
    return stem


def parse_dmart_email_success(resource_dir):
    """Return the <emailSuccess> text from a dmart.conf in the resource dir.

    Looks for dmart.conf at the resource directory root, then anywhere beneath
    it. Returns "" if not found or unparseable.
    """
    conf_path = os.path.join(resource_dir, "dmart.conf")
    if not os.path.isfile(conf_path):
        conf_path = None
        for root, _dirs, files in os.walk(resource_dir):
            if "dmart.conf" in files:
                conf_path = os.path.join(root, "dmart.conf")
                break
    if not conf_path:
        return ""
    try:
        tree = ET.parse(conf_path)
    except (ET.ParseError, OSError):
        return ""
    for elem in tree.iter():
        tag = elem.tag.rsplit("}", 1)[-1] if isinstance(elem.tag, str) else ""
        if tag == "emailSuccess" and elem.text and elem.text.strip():
            return elem.text.strip()
    return ""


# Java-style ".properties" files at the resource-directory root that carry the
# NRS authorityPath for URN minting.
PROPERTIES_FILENAMES = ("audio.properties", "video.properties")


def read_properties_value(path, key):
    """Return a single key's value from a Java-style .properties file.

    Lines are ``key=value``; ``#``/``!`` lines are comments. Split on the first
    ``=``. Returns None if the key is absent or the file can't be read.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or line[0] in "#!":
                    continue
                k, sep, v = line.partition("=")
                if sep and k.strip() == key:
                    return v.strip()
    except OSError:
        return None
    return None


def find_authority_path(resource_dir):
    """Return the NRS authorityPath for a resource, or None.

    Read from audio.properties or video.properties at the resource directory
    root ONLY (the "highest level") -- not from nested copies such as a
    misc/prop_files/ backup, which would otherwise be ambiguous.
    """
    for fname in PROPERTIES_FILENAMES:
        path = os.path.join(resource_dir, fname)
        if os.path.isfile(path):
            value = read_properties_value(path, "authorityPath")
            if value:
                return value
    return None


# --------------------------------------------------------------------------- #
# Aviary API client
# --------------------------------------------------------------------------- #

class AviaryClient:
    def __init__(self, base_url, token, organization_id, wait=WAIT_SECONDS,
                 dry_run=False, retry_attempts=RETRY_ATTEMPTS,
                 retry_backoff=RETRY_BACKOFF, multipart=True,
                 part_size=MULTIPART_PART_SIZE):
        # Guarantee exactly one trailing slash on the base URL.
        self.base_url = base_url.rstrip("/") + "/"
        self.token = token
        # The Aviary API requires the organization id as a header on every
        # endpoint used here (resources, media_files, indexes, collections).
        self.organization_id = str(organization_id)
        self.wait = wait
        self.dry_run = dry_run
        self.retry_attempts = max(1, int(retry_attempts))
        self.retry_backoff = retry_backoff
        # Multipart media upload settings (see upload_media_file).
        self.multipart = multipart
        self.part_size = int(part_size)

    # -- helpers ----------------------------------------------------------- #

    def _headers(self):
        return {
            "Authorization": f"Bearer {self.token}",
            "organization-id": self.organization_id,
        }

    def _url(self, path):
        return self.base_url + path.lstrip("/")

    def _pace(self):
        if self.wait:
            time.sleep(self.wait)

    def _with_retries(self, what, func):
        """Call func() with retries and exponential backoff.

        Retries transient network errors (timeouts, connection drops) and
        server-side failures up to retry_attempts times, then re-raises the
        last exception so the caller's per-item handler can log it.
        """
        last_exc = None
        for attempt in range(1, self.retry_attempts + 1):
            try:
                return func()
            except (requests.exceptions.RequestException, RuntimeError) as exc:
                last_exc = exc
                if attempt >= self.retry_attempts:
                    break
                delay = self.retry_backoff * (2 ** (attempt - 1))
                print(f"      {what} attempt {attempt} failed ({exc}); "
                      f"retrying in {delay:.0f}s")
                time.sleep(delay)
        raise last_exc

    @staticmethod
    def _extract_id(payload):
        """Pull the new record's id out of an Aviary create response.

        Aviary nests the id differently per endpoint (resources return it under
        data.update.id, media under data.id), so try the known shapes.
        """
        if not isinstance(payload, dict):
            return None
        data = payload.get("data", payload)
        if isinstance(data, dict):
            for key in ("update", "resource", "media_file", "index"):
                nested = data.get(key)
                if isinstance(nested, dict) and "id" in nested:
                    return nested["id"]
            if "id" in data:
                return data["id"]
        return payload.get("id")

    @staticmethod
    def _has_error(payload):
        return isinstance(payload, dict) and payload.get("error")

    def _require_ok(self, response, what):
        """Validate an Aviary create/update response or raise RuntimeError.

        Catches every failure shape seen from the API: an ``error`` or
        ``errors`` field, an explicit ``success: false``, or a non-2xx HTTP
        status. A successful Aviary response is ``{"data": {...},
        "success": true}`` (or simply carries a record id).
        """
        payload = self._safe_json(response)
        if isinstance(payload, dict):
            if payload.get("error"):
                raise RuntimeError(f"{what} failed: {payload['error']}")
            if payload.get("errors"):
                raise RuntimeError(f"{what} failed: {payload['errors']}")
            if payload.get("success") is False:
                raise RuntimeError(f"{what} failed: {payload}")
        if not (200 <= response.status_code < 300):
            raise RuntimeError(
                f"{what} failed: HTTP {response.status_code}: "
                f"{str(payload)[:300]}")
        return payload

    # -- collections ------------------------------------------------------- #

    def find_collection_by_title(self, title, page_size=100, max_pages=200):
        """Return the id of an existing collection whose title matches exactly.

        Pages through GET /api/v1/collections (which requires the
        organization-id header) and returns the first collection whose ``title``
        equals ``title``. Returns ``None`` if no match exists.
        """
        if self.dry_run:
            print(f"    [dry-run] GET {self._url('api/v1/collections')}  "
                  f"(would search for an existing collection titled {title!r})")
            return None

        url = self._url("api/v1/collections")
        for page_number in range(1, max_pages + 1):
            params = {"page_size": page_size, "page_number": page_number}
            response = requests.get(url, headers=self._headers(), params=params,
                                    timeout=HTTP_TIMEOUT)
            self._pace()
            payload = self._safe_json(response)
            if self._has_error(payload):
                raise RuntimeError(
                    f"Collection list failed: {payload['error']}")
            items = payload.get("data") if isinstance(payload, dict) else None
            if not items:
                break
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("title") == title:
                    # Collection objects use "id"; tolerate alternate keys.
                    for key in ("id", "collection_id", "resource_id"):
                        if key in item:
                            return item[key]
            if len(items) < page_size:
                break  # last page reached
        return None

    def create_collection(self, title, description="", is_public=False,
                          is_featured=True):
        """Create a collection and return its id.

        Per the Aviary OpenAPI spec, POST /api/v1/collections takes the
        organization id as the ``organization-id`` header and a
        multipart/form-data body. The resource "description" maps to the
        collection ``about`` field. The new id is returned at ``data.id``.
        """
        url = self._url("api/v1/collections")
        data = {
            "title": title,
            "about": description,
            "is_public": "true" if is_public else "false",
            "is_featured": "true" if is_featured else "false",
        }
        if self.dry_run:
            print(f"    [dry-run] POST {url}  "
                  f"(multipart) body={data} header organization-id="
                  f"{self.organization_id}")
            return "DRY-RUN-COLLECTION-ID"
        # files={} forces requests to send a multipart/form-data body.
        response = requests.post(url, headers=self._headers(), data=data,
                                 files={}, timeout=HTTP_TIMEOUT)
        self._pace()
        payload = self._require_ok(response, "Collection create")
        collection_id = self._extract_id(payload)
        if collection_id is None:
            raise RuntimeError(
                f"Could not find collection id in response: {payload}"
            )
        return collection_id

    # -- resources --------------------------------------------------------- #

    def create_resource(self, collection_id, resource_user_key, title,
                         metadata, access, custom_unique_identifier=""):
        """Create a resource and return its id.

        metadata is the Aviary metadata dict (field -> list of
        {vocabulary, value}), built from project.prop by
        build_resource_metadata(). custom_unique_identifier (the minted URN)
        is sent only if given; it must be unique within the organization.
        """
        url = self._url("api/v1/resources")
        data = {
            "resource_user_key": resource_user_key,
            "collection_id": collection_id,
            "title": title,
            "access": access,
            "metadata": metadata,
        }
        if custom_unique_identifier:
            data["custom_unique_identifier"] = custom_unique_identifier
        if self.dry_run:
            fields = ", ".join(f"{k}({len(v)})" for k, v in metadata.items())
            print(f"    [dry-run] POST {url}  "
                  f"title={title!r} access={access!r} metadata=[{fields}] "
                  f"custom_unique_identifier={custom_unique_identifier!r}")
            return "DRY-RUN-RESOURCE-ID"
        response = requests.post(url, headers=self._headers(), json=data,
                                 timeout=HTTP_TIMEOUT)
        self._pace()
        payload = self._require_ok(response, "Resource create")
        resource_id = self._extract_id(payload)
        if resource_id is None:
            raise RuntimeError(f"Could not find resource id in response: {payload}")
        return resource_id

    def update_resource_access(self, resource_id, access):
        """Set a resource's Access Status via PUT /api/v1/resources/{id}.

        Used to force the project.prop access mapping onto a resource created
        by the MARC XML import (the import sets its own default access).
        """
        url = self._url(f"api/v1/resources/{resource_id}")
        data = {"access": access}
        if self.dry_run:
            print(f"      [dry-run] PUT {url}  access={access!r}")
            return
        response = requests.put(url, headers=self._headers(), json=data,
                                timeout=HTTP_TIMEOUT)
        self._pace()
        self._require_ok(response, "Resource access update")

    def get_resource_info(self, resource_id):
        """Return {"direct_url": .., "custom_unique_identifier": ..} for a
        resource via GET /api/v1/resources/{id}.

        A missing direct_url is "". custom_unique_identifier is None if Aviary
        did not report the field at all, and "" if it is reported as blank.
        """
        result = {"direct_url": "", "custom_unique_identifier": None}
        if self.dry_run:
            result["direct_url"] = (
                f"https://example.aviaryplatform.com/collections/0/"
                f"collection_resources/{resource_id}")
            return result
        url = self._url(f"api/v1/resources/{resource_id}")
        try:
            response = requests.get(url, headers=self._headers(),
                                    timeout=HTTP_TIMEOUT)
            self._pace()
            payload = self._safe_json(response)
        except requests.exceptions.RequestException:
            return result
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        # The fields are on the resource object, or under data.update.
        for candidate in (data, (data or {}).get("update")
                          if isinstance(data, dict) else None):
            if not isinstance(candidate, dict):
                continue
            if not result["direct_url"] and candidate.get("direct_url"):
                result["direct_url"] = candidate["direct_url"]
            if (not result["custom_unique_identifier"]
                    and "custom_unique_identifier" in candidate):
                result["custom_unique_identifier"] = str(
                    candidate["custom_unique_identifier"] or "").strip()
        return result

    def set_custom_unique_identifier(self, resource_id, value):
        """Set custom_unique_identifier via PUT /api/v1/resources/{id}.

        It must be unique within the organization (a duplicate value returns an
        error and applies no change).
        """
        url = self._url(f"api/v1/resources/{resource_id}")
        if self.dry_run:
            print(f"      [dry-run] PUT {url}  "
                  f"custom_unique_identifier={value!r}")
            return
        response = requests.put(url, headers=self._headers(),
                                json={"custom_unique_identifier": value},
                                timeout=HTTP_TIMEOUT)
        self._pace()
        self._require_ok(response, "Resource custom_unique_identifier update")

    def add_urn_identifier_metadata(self, resource_id, urn):
        """Append an Identifier / "URN" metadata element to a resource.

        This PUT APPENDS to existing Identifier metadata, so only the new
        element is sent (re-sending existing entries would duplicate them).
        """
        url = self._url(f"api/v1/resources/{resource_id}")
        if self.dry_run:
            print(f"      [dry-run] PUT {url}  metadata.Identifier += "
                  f"{{vocabulary: 'URN', value: {urn!r}}}")
            return
        response = requests.put(
            url, headers=self._headers(),
            json={"metadata": {"Identifier": [{"vocabulary": "URN",
                                               "value": urn}]}},
            timeout=HTTP_TIMEOUT)
        self._pace()
        self._require_ok(response, "Resource URN metadata update")

    # -- media files ------------------------------------------------------- #

    def upload_media_file(self, file_path, resource_id, sort_order):
        """Upload a local media file via the presigned-URL flow.

        Returns the new media file id.

        Uses Aviary's multipart (chunked) presigned upload:
          1. POST media_files with media_file='presigned', multipart=true and
             file_size -> media id + multipart_upload (upload_id, part_size,
             parts_count, and one presigned PUT url per part)
          2. PUT each part_size chunk of the file straight to Wasabi at its
             part url (each chunk is retried on its own if it fails)
          3. GET media_files/{id}/complete?upload_id=...&parts_count=... --
             Aviary joins the parts into the final file on Wasabi and starts
             processing.
        The file is read one chunk at a time, so memory use stays at about one
        part_size no matter how big the file is, and files over 5 GB (the
        single-PUT limit) upload fine. The single-PUT flow is used instead
        when --no-multipart is set, when the file is empty (Aviary needs a
        file_size above 0 for multipart), or when the server returns no
        multipart_upload (an Aviary release without multipart support).
        Per the task, every media file is access=true, is_downloadable=false,
        is_360=false.
        """
        url = self._url("api/v1/media_files")
        filename = os.path.basename(file_path)
        display_name = media_display_name(file_path)
        # The server needs the exact byte size to work out the parts.
        file_size = os.path.getsize(os.path.abspath(file_path))
        multipart = self.multipart and file_size > 0
        params = {
            "collection_resource_id": resource_id,
            "access": "true",
            "is_downloadable": "false",
            "is_360": "false",
            "media_file": "presigned",
            "display_name": display_name,
            "filename": filename,
            "sort_order": sort_order,
            "thumbnail_path": "",
        }
        # Ask for a multipart upload (see MULTIPART_* constants).
        if multipart:
            params["multipart"] = "true"
            params["file_size"] = file_size
            params["part_size"] = self.part_size
        if self.dry_run:
            mode = (f"multipart part_size={self.part_size}" if multipart
                    else "single PUT")
            print(f"    [dry-run] POST {url}  "
                  f"file={filename!r} display_name={display_name!r} "
                  f"sort_order={sort_order} size={file_size} ({mode}) "
                  f"access=true is_downloadable=false is_360=false")
            return f"DRY-RUN-MEDIA-ID-{sort_order}"

        # Step 1: request the presigned upload slot.
        files = {"media_file": "presigned"}
        response = requests.post(url, headers=self._headers(),
                                 params=params, files=files,
                                 timeout=HTTP_TIMEOUT)
        self._pace()
        payload = self._require_ok(response, "Media create")
        try:
            data = payload["data"]
            media_id = data["id"]
        except (KeyError, TypeError):
            raise RuntimeError(f"Unexpected media create response: {payload}")

        size_mb = file_size / (1024 * 1024)
        # multipart_upload is only in the response when the server started a
        # multipart upload.
        multipart_upload = data.get("multipart_upload")
        if multipart_upload:
            print(f"        uploading {filename} ({size_mb:.1f} MB) in "
                  f"{multipart_upload['parts_count']} part(s)...")
            self._upload_parts(file_path, multipart_upload)
            complete_params = {
                "upload_id": multipart_upload["upload_id"],
                "parts_count": multipart_upload["parts_count"],
            }
        else:
            if "presigned_url" not in data:
                raise RuntimeError(
                    f"Unexpected media create response: {payload}")
            if multipart:
                print("        server returned no multipart_upload; "
                      "falling back to a single PUT")
            print(f"        uploading {filename} ({size_mb:.1f} MB)...")
            self._upload_single(file_path, data["presigned_url"])
            complete_params = {}

        # Step 3: tell Aviary the upload is complete.
        # The response is checked, and a failed complete is retried by itself.
        # The parts are already on Wasabi, so the upload is not repeated and no
        # second media record is created.
        complete_url = self._url(f"api/v1/media_files/{media_id}/complete")
        attempts = []

        def _complete():
            attempts.append(1)
            resp = requests.get(complete_url, headers=self._headers(),
                                params=complete_params, timeout=HTTP_TIMEOUT)
            payload = self._safe_json(resp)
            errors = payload.get("errors") if isinstance(payload, dict) else None
            # If an earlier attempt joined the parts but its response was lost,
            # Aviary no longer knows the upload_id. The file is already joined
            # and processing, so treat that as done instead of failing (which
            # would make the caller upload the whole file again).
            if (len(attempts) > 1 and complete_params and errors
                    and "already completed" in str(errors)):
                print(f"        upload of {filename} was already completed")
                return
            self._require_ok(resp, "Media complete")

        self._with_retries(f"media complete '{filename}'", _complete)
        self._pace()
        return media_id

    def _upload_single(self, file_path, presigned_url):
        """Legacy flow: PUT the whole file to one presigned URL (max 5 GB).

        The file is streamed from disk instead of read fully into memory. The
        Aviary bearer token is not sent: Wasabi does not need it, since the
        presigned URL carries its own signature, and sending it would leak the
        Aviary API key to a third party. There is no read timeout, so multi-GB
        transfers are not cut off mid-upload.
        """
        with open(os.path.abspath(file_path), "rb") as fh:
            put_resp = requests.put(presigned_url, data=fh)
        put_resp.raise_for_status()

    def _upload_parts(self, file_path, multipart_upload):
        """Upload each chunk of the file to its presigned part URL.

        Part N is the bytes [(N-1) * part_size, N * part_size) of the file;
        the last part can be smaller. Each part is retried on its own, so a
        network error never restarts the whole file. The part URLs are valid
        for multipart_upload['expires_in'] seconds (12 hours by default).
        """
        part_size = int(multipart_upload["part_size"])
        parts = sorted(multipart_upload["parts"],
                       key=lambda p: int(p["part_number"]))
        with open(os.path.abspath(file_path), "rb") as fh:
            for part in parts:
                number = int(part["part_number"])

                def _put_part(number=number, part_url=part["url"]):
                    fh.seek((number - 1) * part_size)
                    chunk = fh.read(part_size)
                    # No Authorization header: the part URL is presigned.
                    resp = requests.put(part_url, data=chunk,
                                        timeout=UPLOAD_TIMEOUT)
                    if not (200 <= resp.status_code < 300):
                        raise RuntimeError(
                            f"part {number} upload failed: HTTP "
                            f"{resp.status_code}: {resp.text[:300]}")

                self._with_retries(f"part {number}/{len(parts)}", _put_part)
                print(f"          part {number}/{len(parts)} uploaded")

    def get_media_file(self, media_id):
        """GET a media file record (used to check processing status)."""
        url = self._url(f"api/v1/media_files/{media_id}")
        response = requests.get(url, headers=self._headers(),
                                timeout=HTTP_TIMEOUT)
        self._pace()
        return self._safe_json(response)

    @staticmethod
    def _media_is_ready(data):
        """Heuristic readiness check for a media file GET payload.

        Aviary transcodes uploads asynchronously: right after /complete the
        file reports processing=true. We treat it as ready when processing has
        cleared, or (if that field is absent) when a transcode_url or real
        duration has been populated.
        """
        if not isinstance(data, dict):
            return False
        processing = data.get("processing")
        if processing is True:
            return False
        if processing is False:
            return True
        # processing not reported: fall back to other positive signals.
        if data.get("transcode_url"):
            return True
        # Coerce to str first: the API may return a numeric duration, and
        # calling .strip() on a number would raise AttributeError.
        duration = str(data.get("duration") or "").strip()
        if duration and duration not in ("00:00:00", "00:00:00.000", "0"):
            return True
        return False

    def wait_for_media_ready(self, media_id, timeout, interval):
        """Poll until a media file finishes processing, or timeout.

        Returns True if the file became ready, False on timeout. An index
        cannot be attached to a media file that is still processing, so this is
        called before creating the linked index.
        """
        if self.dry_run:
            return True
        deadline = time.time() + max(0, timeout)
        while True:
            payload = self.get_media_file(media_id)
            data = payload.get("data") if isinstance(payload, dict) else None
            if self._media_is_ready(data):
                return True
            if time.time() >= deadline:
                return False
            time.sleep(max(1, interval))

    # -- MARC XML imports -------------------------------------------------- #

    def create_marc_import(self, collection_id, title, marc_xml_path):
        """Submit a MARC XML import job; returns the import job id.

        POST /api/v1/imports/marc_xml (multipart/form-data) with the
        organization-id header. Required fields: collection_id, title,
        marc_xml_file. status is set to 2 ("In Progress"): the import worker is
        only scheduled when status is In Progress. send_success_notification is
        false so Aviary sends no completion/failure email per import. All form
        values are sent as strings, since requests can mis-encode non-string
        multipart fields.
        """
        url = self._url("api/v1/imports/marc_xml")
        data = {
            "collection_id": str(collection_id),
            "title": title,
            "status": "2",  # In Progress -> schedules the import worker
            "send_success_notification": "false",  # no per-import email
        }
        if self.dry_run:
            print(f"      [dry-run] POST {url}  (multipart) "
                  f"collection_id={collection_id} title={title!r} status=2 "
                  f"send_success_notification=false "
                  f"marc_xml_file={os.path.basename(marc_xml_path)!r}")
            return "DRY-RUN-IMPORT-ID"
        with open(marc_xml_path, "rb") as fh:
            files = {"marc_xml_file":
                     (os.path.basename(marc_xml_path), fh, "application/xml")}
            response = requests.post(url, headers=self._headers(),
                                     data=data, files=files,
                                     timeout=UPLOAD_TIMEOUT)
        self._pace()
        payload = self._require_ok(response, "MARC import create")
        import_id = self._extract_id(payload)
        if import_id is None:
            raise RuntimeError(f"MARC import returned no id: {payload}")
        return import_id

    def get_import(self, import_id):
        """GET an import job record."""
        url = self._url(f"api/v1/imports/{import_id}")
        response = requests.get(url, headers=self._headers(),
                                timeout=HTTP_TIMEOUT)
        self._pace()
        return self._safe_json(response)

    @staticmethod
    def _first_record(payload):
        """Import GETs may return data as a one-element list or a dict."""
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, list):
            return data[0] if data else {}
        if isinstance(data, dict):
            return data
        return {}

    def wait_for_import(self, import_id, timeout, interval):
        """Poll an import job until it reaches a terminal status, or timeout.

        Returns the final import record (dict) once it is no longer "Not
        Started"/"In Progress", or None on timeout. The caller inspects
        status_readable to tell success from failure.
        """
        if self.dry_run:
            return {"status": 3, "status_readable": "Completed"}
        non_terminal = ("", "not started", "in progress", "queued",
                        "pending", "scheduled")
        deadline = time.time() + max(0, timeout)
        while True:
            record = self._first_record(self.get_import(import_id))
            status = record.get("status") if isinstance(record, dict) else None
            readable = ((record.get("status_readable") or "").strip().lower()
                        if isinstance(record, dict) else "")
            terminal = (status not in (1, 2, None)) or \
                       (readable not in non_terminal)
            if terminal:
                return record
            if time.time() >= deadline:
                return None
            time.sleep(max(1, interval))

    def list_collection_resource_ids(self, collection_id, page_size=100,
                                     max_pages=200):
        """Return the set of resource ids currently in a collection.

        Used to identify the resource a MARC import creates, by diffing the
        collection before and after the import.
        """
        if self.dry_run:
            return set()
        url = self._url(f"api/v1/collections/{collection_id}/resources")
        ids = set()
        for page_number in range(1, max_pages + 1):
            params = {"page_size": page_size, "page_number": page_number}
            response = requests.get(url, headers=self._headers(), params=params,
                                    timeout=HTTP_TIMEOUT)
            self._pace()
            payload = self._safe_json(response)
            items = payload.get("data") if isinstance(payload, dict) else None
            if not items:
                break
            for item in items:
                if not isinstance(item, dict):
                    continue
                # A resource object's id field is "resource_id"; tolerate "id".
                rid = item.get("resource_id", item.get("id"))
                if rid is not None:
                    ids.add(rid)
            if len(items) < page_size:
                break
        return ids

    def wait_for_new_collection_resource(self, collection_id, before_ids,
                                         timeout, interval):
        """Poll a collection until a resource id not in before_ids appears.

        A MARC import's status flips to Complete before the created resource
        becomes visible in the (eventually-consistent) collection listing, so
        the before/after diff must be retried rather than checked once.
        Returns the set of new resource ids (empty on timeout).
        """
        if self.dry_run:
            return set()
        start = time.time()
        deadline = start + max(0, timeout)
        attempt = 0
        while True:
            attempt += 1
            new_ids = (self.list_collection_resource_ids(collection_id)
                       - before_ids)
            if new_ids:
                return new_ids
            if time.time() >= deadline:
                return new_ids
            print(f"        waiting for new resource to appear "
                  f"(attempt {attempt}, {int(time.time() - start)}s elapsed)")
            time.sleep(max(1, interval))

    # -- indexes ----------------------------------------------------------- #

    def create_index(self, index_file, media_id):
        """Create an index from a playlist XML file linked to a media file.

        Per the task: is_public=true, language=en, title = filename without
        extension, resource_file_id = the linked media file id.

        The indexes endpoint requires language, title, is_public,
        associated_file and resource_file_id. The playlist XML files are AES60
        (FADGI) XML, so is_aes60_xml is set true; otherwise Aviary tries to
        parse them as OHMS XML and fails with an internal nil error.
        """
        url = self._url("api/v1/indexes")
        title = os.path.splitext(os.path.basename(index_file))[0]
        data = {
            "language": "en",
            "title": title,
            "is_public": "true",
            "resource_file_id": media_id,
            "is_aes60_xml": "true",
        }
        if self.dry_run:
            print(f"    [dry-run] POST {url}  "
                  f"title={title!r} resource_file_id={media_id} "
                  f"is_public=true language=en is_aes60_xml=true "
                  f"file={os.path.basename(index_file)!r}")
            return f"DRY-RUN-INDEX-{title}"

        file_type = mimetypes.guess_type(index_file)[0] or "application/xml"
        with open(index_file, "rb") as fh:
            files = {"associated_file": (os.path.basename(index_file), fh, file_type)}
            response = requests.post(url, headers=self._headers(),
                                     data=data, files=files,
                                     timeout=UPLOAD_TIMEOUT)
        self._pace()
        payload = self._require_ok(response, "Index create")
        index_id = self._extract_id(payload)
        if index_id is None:
            raise RuntimeError(f"Index create returned no id: {payload}")
        return index_id

    def create_transcript(self, transcript_file, media_id):
        """Create a caption transcript from a VTT file linked to a media file.

        Per the task: is_caption=true, language=en, is_public=true,
        title = filename without extension, resource_file_id = the media id.
        POST /api/v1/transcripts requires is_caption, language, title,
        is_public, associated_file and resource_file_id.
        """
        url = self._url("api/v1/transcripts")
        title = os.path.splitext(os.path.basename(transcript_file))[0]
        data = {
            "is_caption": "true",
            "language": "en",
            "title": title,
            "is_public": "true",
            "resource_file_id": media_id,
        }
        if self.dry_run:
            print(f"    [dry-run] POST {url}  "
                  f"title={title!r} resource_file_id={media_id} "
                  f"is_caption=true is_public=true language=en "
                  f"file={os.path.basename(transcript_file)!r}")
            return f"DRY-RUN-TRANSCRIPT-{title}"

        file_type = mimetypes.guess_type(transcript_file)[0] or "text/vtt"
        with open(transcript_file, "rb") as fh:
            files = {"associated_file": (os.path.basename(transcript_file), fh,
                                         file_type)}
            response = requests.post(url, headers=self._headers(),
                                     data=data, files=files,
                                     timeout=UPLOAD_TIMEOUT)
        self._pace()
        payload = self._require_ok(response, "Transcript create")
        transcript_id = self._extract_id(payload)
        if transcript_id is None:
            raise RuntimeError(f"Transcript create returned no id: {payload}")
        return transcript_id

    # -- misc -------------------------------------------------------------- #

    @staticmethod
    def _safe_json(response):
        try:
            return response.json()
        except ValueError:
            return {"error": f"Non-JSON response (HTTP {response.status_code}): "
                             f"{response.text[:300]}"}


# --------------------------------------------------------------------------- #
# Per-resource processing
# --------------------------------------------------------------------------- #

def build_resource_user_key(props, resource_dir):
    """A stable, unique-ish key for the resource within the collection."""
    deposit = props.get("depositnumber", "").strip()
    shelf = props.get("shelfnum", "").strip()
    if deposit and shelf:
        return f"{deposit}_{shelf}"
    if deposit:
        return deposit
    return os.path.basename(resource_dir.rstrip(os.sep))


def create_resource_via_marc(client, collection_id, hollis_id, job_title,
                             work_dir, timeout, interval, resource_appear_timeout):
    """Fetch MARC XML for a HOLLIS id and import it as an Aviary resource.

    Returns the new resource id, or None if anything fails (the caller then
    falls back to the project.prop metadata mapping). The created resource is
    identified by diffing the collection's resource ids around the import,
    since the import job response does not include the resulting resource id.
    """
    marc_path = os.path.join(work_dir, f"{hollis_id}.xml")
    try:
        if client.dry_run:
            print(f"      [dry-run] GET {HOLLIS_MARC_BASE_URL}{hollis_id}")
        else:
            fetch_marc_xml(hollis_id, marc_path)
            print(f"      fetched MARC XML for HOLLIS {hollis_id}")
    except Exception as exc:
        print(f"      ERROR fetching MARC XML for {hollis_id}: {exc}")
        return None

    resources_before = client.list_collection_resource_ids(collection_id)

    try:
        import_id = client.create_marc_import(collection_id, job_title, marc_path)
    except Exception as exc:
        print(f"      ERROR submitting MARC import: {exc}")
        return None

    print(f"      MARC import job id {import_id}; waiting for it to finish...")
    record = client.wait_for_import(import_id, timeout, interval)
    if record is None:
        print(f"      WARNING: MARC import {import_id} did not finish within "
              f"{timeout}s.")
        return None
    readable = (record.get("status_readable") or "").strip()
    if "fail" in readable.lower() or "error" in readable.lower():
        print(f"      ERROR: MARC import {import_id} failed (status "
              f"{readable!r}); logs: {record.get('logs')}")
        return None
    print(f"      MARC import complete (status {readable or 'unknown'}).")

    if client.dry_run:
        return "DRY-RUN-MARC-RESOURCE-ID"

    # The resource appears in the collection listing slightly after the import
    # reports Complete, so poll for it rather than checking once.
    new_ids = client.wait_for_new_collection_resource(
        collection_id, resources_before, resource_appear_timeout, interval)
    if len(new_ids) == 1:
        return next(iter(new_ids))
    if not new_ids:
        print(f"      WARNING: MARC import finished but no new resource appeared "
              f"in the collection within {resource_appear_timeout}s.")
        return None
    chosen = max(new_ids)
    print(f"      WARNING: MARC import produced multiple new resources "
          f"{sorted(new_ids)}; using {chosen}.")
    return chosen


def mint_resource_urn(application_id, authority_path, dry_run):
    """Mint a persistent NRS URN for an Aviary resource. Returns (urn, error).

    The URN is minted for the AVIARY delivery application, so NRS builds its
    target from the URN and the resource does not have to exist yet. It starts
    working once a resource has the URN as its custom_unique_identifier.

    NRS credentials come from the environment (NRS_ENDPOINT / NRS_AGENT /
    NRS_APIGEE_API_KEY) via the library's NRSClientConfig.from_settings()
    fallback, so no config is passed. In a dry run nothing is minted and the
    placeholder "DRY-RUN-URN" is returned.
    """
    try:
        item = MintItem(application_id, CreateResourceDetails(
            authority_path=authority_path,
            status=Status.ACTIVE,
            delivery_application_name=URN_DELIVERY_APPLICATION,
            sequence=SequenceName.FILE,
        ))
        result = mint_urns([item], dry_run=dry_run)[0]
    except Exception as exc:  # e.g. an urn-minter version without this form
        return "", f"{type(exc).__name__}: {exc}"
    if dry_run:
        # dry_run returns a MintResult with no urn: the payload was built but
        # NRS was never called.
        return ("", str(result.error)) if result.error else ("DRY-RUN-URN", "")
    if result.ok and result.urn:
        return result.urn, ""
    return "", str(result.error or "NRS returned no URN")


def check_urn_address(urn, resource_id):
    """Check that a URN's Aviary address redirects to the given resource.

    Returns "" if it does, or a description of the problem. This checks the
    Aviary address only, not where NRS sends the URN.
    """
    try:
        # Only the redirect is needed, so the page itself is not followed. No
        # Aviary token is sent: this is the public address.
        response = requests.get(URN_AVIARY_BASE_URL + urn,
                                allow_redirects=False, timeout=HTTP_TIMEOUT)
    except requests.exceptions.RequestException as exc:
        return f"request failed: {exc}"
    target = response.headers.get("Location", "")
    if re.search(rf"/collection_resources/{re.escape(str(resource_id))}(?!\d)",
                 target):
        return ""
    return (f"HTTP {response.status_code}, redirects to "
            f"{target or 'nothing'}")


def read_organization_id(resource_dir):
    """Return the aviaryOrg value from a deposit's project.prop, or ""."""
    props = parse_prop_file(os.path.join(resource_dir, "project.prop"))
    value = props.get("aviaryOrg")
    return "" if is_null_value(value) else value.strip()


def resolve_collection(client, title, description):
    """Return the id of the client's organization's collection with this title,
    creating the collection if it does not exist."""
    print(f"\n--- Resolving collection for organization "
          f"{client.organization_id} ---")
    collection_id = client.find_collection_by_title(title)
    if collection_id is not None:
        print(f"    Found existing collection titled {title!r}; "
              f"reusing it (id {collection_id}).")
        return collection_id
    print(f"    No existing collection titled {title!r}; creating a new one.")
    collection_id = client.create_collection(
        title=title, description=description)
    print(f"    -> collection id: {collection_id}")
    return collection_id


def deposit_log_key(props):
    """Key that identifies a deposit in the log, or None.

    ``props`` is a project.prop dict or a CSV log row (same field names).
    Returns None if there is no depositnumber, since the other fields are not
    enough to say that two deposits are the same.
    """
    def clean(name):
        value = props.get(name)
        return "" if is_null_value(value) else value.strip()

    if not clean("depositnumber"):
        return None
    return (clean("aviaryOrg"), clean("depositnumber"), clean("shelfnum"))


def read_logged_successes(log_path):
    """Return {deposit key: log row} for deposits logged as successful.

    Rows from dry runs are ignored, including those that older versions of
    this script logged as "Success".
    """
    if not os.path.isfile(log_path):
        return {}
    successes = {}
    with open(log_path, newline="", encoding="utf-8-sig",
              errors="replace") as fh:
        for row in csv.DictReader(fh):
            if (row.get("Success") or "").strip().lower() != "success":
                continue
            if "DRY-RUN" in (row.get("URL") or ""):
                continue
            key = deposit_log_key(row)
            if key:
                successes[key] = row
    return successes


def has_media(resource_dir):
    """True if the deposit has at least one media file to import."""
    deliverable_dir = find_subdirectory(resource_dir, DELIVERABLE_DIR_NAME)
    return bool(deliverable_dir and find_media_files(deliverable_dir))


def build_failure_log_row(resource_dir):
    """CSV log row for a deposit that failed before its import could start."""
    props = parse_prop_file(os.path.join(resource_dir, "project.prop"))
    title = next((props[k].strip() for k in ("title", "shelfnum")
                  if not is_null_value(props.get(k))),
                 os.path.basename(resource_dir.rstrip(os.sep)))
    return {
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "title": title,
        "aviaryOrg": props.get("aviaryOrg", "").strip(),
        "ownercode": props.get("ownercode", "").strip(),
        "depositnumber": props.get("depositnumber", "").strip(),
        "shelfnum": props.get("shelfnum", "").strip(),
        "Success": "Failure",
        "#media": 0,
        "#indexes": 0,
        "#captions": 0,
        "URL": "",
        "URN": "",
        "emailSuccess": parse_dmart_email_success(resource_dir),
    }


def process_resource_directory(client, collection_id, resource_dir, args,
                               work_dir):
    """Create one resource plus its media files and indexes."""
    media_ready_timeout = args.media_ready_timeout
    media_ready_interval = args.media_ready_interval
    name = os.path.basename(resource_dir.rstrip(os.sep))
    print(f"\n=== Resource directory: {name} ===")
    print(f"    organization: {client.organization_id} "
          f"(collection id {collection_id})")

    props = parse_prop_file(os.path.join(resource_dir, "project.prop"))
    # Title comes from project.prop "title"; if that is NULL/blank, fall back
    # to the "shelfnum" field, then finally to the directory name.
    if not is_null_value(props.get("title")):
        title = props["title"].strip()
    elif not is_null_value(props.get("shelfnum")):
        title = props["shelfnum"].strip()
    else:
        title = name
    description = props.get("metsLabel", "").strip()
    access = map_access_status(props.get("access", ""))
    resource_user_key = build_resource_user_key(props, resource_dir)

    print(f"    title       : {title}")
    print(f"    access      : {props.get('access', '')!r} -> {access}")
    print(f"    description : {description[:80]}{'...' if len(description) > 80 else ''}")

    counts = {"resource": 0, "media": 0, "indexes": 0, "captions": 0}

    # Build the CSV log row for this resource (main() fills #media/#indexes
    # from counts and writes it). Success/URL are updated as we go.
    counts["log_row"] = {
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "title": title,
        "aviaryOrg": props.get("aviaryOrg", "").strip(),
        "ownercode": props.get("ownercode", "").strip(),
        "depositnumber": props.get("depositnumber", "").strip(),
        "shelfnum": props.get("shelfnum", "").strip(),
        "Success": "Failure",
        "#media": 0,
        "#indexes": 0,
        "#captions": 0,
        "URL": "",
        "URN": "",
        "emailSuccess": parse_dmart_email_success(resource_dir),
    }
    log_row = counts["log_row"]

    # Mint the URN first (opt-in), so the resource can be created with it as
    # its custom_unique_identifier.
    urn = ""
    if args.mint_urns:
        # Authority path comes from audio/video.properties (authorityPath) at
        # the resource-dir root; --urn-authority is the fallback if absent.
        authority_path = find_authority_path(resource_dir)
        if authority_path:
            print(f"    authorityPath: {authority_path}")
        else:
            authority_path = args.urn_authority
            print(f"    authorityPath: not found in audio/video.properties; "
                  f"using fallback {authority_path!r}")
        urn, mint_error = mint_resource_urn(resource_user_key, authority_path,
                                            args.dry_run)
        if not urn:
            print(f"    ERROR: URN mint failed ({mint_error}); no resource "
                  f"created.")
            return counts
        log_row["URN"] = "" if args.dry_run else urn
        print(f"    -> URN: {urn}")

    # Resource creation. By default the resource is built from the project.prop
    # metadata mapping. Only when --importMarc is passed AND project.prop has a
    # usable alephID is the resource built from the Harvard HOLLIS MARC XML
    # record (falling back to the metadata mapping on any MARC failure).
    resource_id = None
    if args.import_marc:
        aleph_raw = props.get("alephID")
        hollis_id = normalize_aleph_id(aleph_raw)
        if hollis_id:
            print(f"    alephID     : {aleph_raw!r} -> HOLLIS {hollis_id}")
            resource_id = create_resource_via_marc(
                client, collection_id, hollis_id,
                job_title=f"MARC import {hollis_id} ({name})",
                work_dir=work_dir,
                timeout=args.marc_import_timeout,
                interval=args.marc_import_interval,
                resource_appear_timeout=args.resource_appear_timeout,
            )
            if resource_id is None:
                print("    Falling back to project.prop metadata mapping.")
            else:
                # The MARC import sets its own default access, so force the
                # project.prop access mapping onto the new resource.
                try:
                    client.update_resource_access(resource_id, access)
                    print(f"      forced access on MARC resource -> {access}")
                except Exception as exc:
                    print(f"      WARNING: could not set access on resource "
                          f"{resource_id}: {exc}")
                if urn:
                    # The import API cannot take a URN, so add it now. (The
                    # custom_unique_identifier is checked further down.)
                    for what, call in (
                            ("custom unique identifier",
                             client.set_custom_unique_identifier),
                            ("Identifier metadata",
                             client.add_urn_identifier_metadata)):
                        try:
                            call(resource_id, urn)
                        except Exception as exc:
                            print(f"      WARNING: could not record URN as "
                                  f"{what} on resource {resource_id}: {exc}")
        elif not is_null_value(aleph_raw):
            print(f"    alephID     : {aleph_raw!r} (could not normalize to a "
                  f"9-, 17-, or 18-digit id; using metadata mapping)")
        else:
            print("    alephID     : NULL; using metadata mapping")

    if resource_id is None:
        metadata = build_resource_metadata(props)
        if urn:
            metadata.setdefault("Identifier", []).append(
                {"vocabulary": "URN", "value": urn})
        try:
            resource_id = client.create_resource(
                collection_id=collection_id,
                resource_user_key=resource_user_key,
                title=title,
                metadata=metadata,
                access=access,
                custom_unique_identifier=urn,
            )
        except Exception as exc:
            print(f"    ERROR creating resource: {exc}")
            if urn and not args.dry_run:
                print(f"    ERROR: {urn} was already minted but has no "
                      f"resource; it is recorded in the log.")
            return counts
    counts["resource"] = 1
    info = client.get_resource_info(resource_id)
    log_row["URL"] = info["direct_url"]
    print(f"    -> resource id: {resource_id}")

    # The URN only resolves if Aviary has it as the custom_unique_identifier,
    # so confirm that it was saved, and set it if not.
    if urn and not args.dry_run:
        saved = info["custom_unique_identifier"]
        if saved == urn:
            print("    -> URN saved as custom unique identifier")
        elif saved is None:
            print(f"    WARNING: could not confirm that {urn} is the custom "
                  f"unique identifier of resource {resource_id}; please check "
                  f"it in Aviary.")
        else:
            try:
                client.set_custom_unique_identifier(resource_id, urn)
                print("    -> URN set as custom unique identifier")
            except Exception as exc:
                print(f"    ERROR: {urn} will not resolve: could not set it as "
                      f"the custom unique identifier of resource "
                      f"{resource_id}: {exc}")
    if urn:
        print(f"    -> URN address: {URN_AVIARY_BASE_URL}{urn}")
        if not args.dry_run:
            problem = check_urn_address(urn, resource_id)
            if problem:
                print(f"    WARNING: the URN address does not lead to resource "
                      f"{resource_id} ({problem}).")
            else:
                print("       (checked: leads to this resource)")

    # Locate the deliverable directory for this resource.
    deliverable_dir = find_subdirectory(resource_dir, DELIVERABLE_DIR_NAME)
    if not deliverable_dir:
        print("    (no 'deliverable' subdirectory found; no media/indexes)")
        return counts

    media_files = find_media_files(deliverable_dir)
    index_files = find_index_files(deliverable_dir)
    print(f"    media files : {len(media_files)} | index files: {len(index_files)}")

    # Upload media files in alphanumeric order (this sets their Aviary
    # sort_order). Map each uploaded media's filename stem -> its id so indexes
    # can be matched to media by the playlist's <dc:identifier>.
    media_id_by_key = {}
    for sort_order, media_path in enumerate(media_files, start=1):
        print(f"      media[{sort_order}] {os.path.basename(media_path)}")
        try:
            media_id = client._with_retries(
                f"media upload '{os.path.basename(media_path)}'",
                lambda mp=media_path, so=sort_order: client.upload_media_file(
                    mp, resource_id, so))
            media_id_by_key[media_match_key(media_path)] = media_id
            counts["media"] += 1
        except Exception as exc:
            print(f"      ERROR uploading media "
                  f"'{os.path.basename(media_path)}': {exc}")

    # Match each index to a media file by the playlist's <dc:identifier>, which
    # equals the media filename without its extension.
    for index_path in index_files:
        index_name = os.path.basename(index_path)
        identifiers = parse_playlist_identifiers(index_path)
        media_id = None
        matched_key = None
        for ident in identifiers:
            if ident in media_id_by_key:
                media_id = media_id_by_key[ident]
                matched_key = ident
                break
        if media_id is None:
            detail = (f"dc:identifier {identifiers}" if identifiers
                      else "no <dc:identifier> found")
            print(f"      WARNING: index '{index_name}' has no matching media "
                  f"file ({detail}); skipping.")
            continue
        print(f"      index '{index_name}' -> media '{matched_key}' "
              f"(id {media_id})")
        # An index can't attach while the media file is still transcoding, so
        # wait for it to finish processing first.
        if not client.wait_for_media_ready(media_id, media_ready_timeout,
                                           media_ready_interval):
            print(f"      WARNING: media id {media_id} still processing after "
                  f"{media_ready_timeout}s; attempting index anyway.")
        else:
            print(f"      media id {media_id} ready; creating index")
        try:
            client._with_retries(
                f"index create '{index_name}'",
                lambda ip=index_path, mid=media_id: client.create_index(ip, mid))
            counts["indexes"] += 1
        except Exception as exc:
            print(f"      ERROR creating index '{index_name}': {exc}")

    # Import caption transcripts (.vtt) from the resource's "captions" subdir.
    # Each caption is matched to a specific media file by the same naming rule
    # used for indexes: the caption's base identifier (filename stem minus a
    # trailing "_captions") matches the media file whose stem equals that base
    # or begins with base + "_". Each media file receives at most one caption.
    caption_files = find_caption_files(resource_dir)
    if caption_files:
        print(f"    caption files: {len(caption_files)}")
        captioned_media = set()  # media ids that already have a caption
        for caption_path in caption_files:
            caption_name = os.path.basename(caption_path)
            base = caption_match_key(caption_path)
            match_id = None
            match_stem = None
            for stem, mid in media_id_by_key.items():
                if mid in captioned_media:
                    continue
                if stem == base or stem.startswith(base + "_"):
                    match_id = mid
                    match_stem = stem
                    break
            if match_id is None:
                print(f"      WARNING: caption '{caption_name}' has no matching "
                      f"media file (base '{base}'); skipping.")
                continue
            captioned_media.add(match_id)
            print(f"      caption '{caption_name}' -> media '{match_stem}' "
                  f"(id {match_id})")
            # A caption attaches to the media file, so wait for it to finish
            # processing first (as with indexes).
            if not client.wait_for_media_ready(match_id, media_ready_timeout,
                                               media_ready_interval):
                print(f"      WARNING: media id {match_id} still processing "
                      f"after {media_ready_timeout}s; attempting caption "
                      f"anyway.")
            try:
                client._with_retries(
                    f"caption create '{caption_name}'",
                    lambda cp=caption_path, mid=match_id:
                    client.create_transcript(cp, mid))
                counts["captions"] += 1
            except Exception as exc:
                print(f"      ERROR creating caption '{caption_name}': {exc}")

    return counts


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Import a deposit directory tree into Aviary via its API.")
    parser.add_argument(
        "input_dir",
        help="Path to the top-level directory (a single deposit directory, or "
             "a parent containing several deposit directories).")
    parser.add_argument(
        "--base-url", default=os.environ.get("AVIARY_BASE_URL"),
        help="Optional override for the API base URL. Normally NOT needed: the "
             "base URL is derived automatically from the aviaryOrg value in "
             "project.prop. Use this only to force a specific custom domain "
             "(or set AVIARY_BASE_URL).")
    parser.add_argument(
        "--token", default=os.environ.get("AVIARY_TOKEN"),
        help="Aviary API key/token (or set AVIARY_TOKEN).")
    parser.add_argument(
        "--collection-title", default=None,
        help="Override the collection title (default: 'MPS Upload <today>').")
    parser.add_argument(
        "--collection-description", default="",
        help="Optional description for the new collection.")
    parser.add_argument(
        "--wait", type=float, default=WAIT_SECONDS,
        help=f"Seconds to wait between API calls (default {WAIT_SECONDS}).")
    parser.add_argument(
        "--media-ready-timeout", type=float, default=MEDIA_READY_TIMEOUT,
        help="Max seconds to wait for a media file to finish processing before "
             f"creating its index (default {MEDIA_READY_TIMEOUT}).")
    parser.add_argument(
        "--media-ready-interval", type=float, default=MEDIA_READY_INTERVAL,
        help="Seconds between media-processing status checks "
             f"(default {MEDIA_READY_INTERVAL}).")
    parser.add_argument(
        "--marc-import-timeout", type=float, default=MARC_IMPORT_TIMEOUT,
        help="Max seconds to wait for a MARC XML import job to finish "
             f"(default {MARC_IMPORT_TIMEOUT}).")
    parser.add_argument(
        "--marc-import-interval", type=float, default=MARC_IMPORT_INTERVAL,
        help="Seconds between MARC import-status checks "
             f"(default {MARC_IMPORT_INTERVAL}).")
    parser.add_argument(
        "--resource-appear-timeout", type=float, default=RESOURCE_APPEAR_TIMEOUT,
        help="Max seconds to wait for a MARC-imported resource to appear in "
             f"the collection (default {RESOURCE_APPEAR_TIMEOUT}).")
    parser.add_argument(
        "--retry-attempts", type=int, default=RETRY_ATTEMPTS,
        help="Total attempts for each media upload / index create "
             f"(default {RETRY_ATTEMPTS}).")
    parser.add_argument(
        "--retry-backoff", type=float, default=RETRY_BACKOFF,
        help="Base seconds for exponential backoff between retries "
             f"(default {RETRY_BACKOFF}).")
    # Options for the multipart (chunked) media upload.
    parser.add_argument(
        "--part-size-mb", type=float,
        default=MULTIPART_PART_SIZE / (1024 * 1024),
        help="Chunk size in MB for multipart media uploads, between 5 and "
             f"5120 (default {MULTIPART_PART_SIZE // (1024 * 1024)}).")
    parser.add_argument(
        "--no-multipart", action="store_true",
        help="Upload each media file with a single PUT (old flow, max 5 GB "
             "per file) instead of the multipart chunked upload.")
    parser.add_argument(
        "--importMarc", dest="import_marc", action="store_true",
        help="Build each resource from its Harvard HOLLIS MARC XML record when "
             "project.prop has a usable alephID (falling back to the metadata "
             "mapping on failure). Without this flag, resources are always "
             "built from the project.prop metadata mapping.")
    parser.add_argument(
        "--mint-urns", dest="mint_urns", action="store_true",
        help="Before creating each resource, mint a persistent NRS URN and "
             "set it as the resource's custom unique identifier (also recorded "
             "in its metadata and the log's URN column). If minting fails, the "
             "resource is not created. "
             "Requires the urn-minter library and NRS credentials in the "
             "environment/.env (NRS_ENDPOINT, NRS_AGENT, NRS_APIGEE_API_KEY).")
    parser.add_argument(
        "--urn-authority", default=os.environ.get(
            "DEFAULT_AUTHORITY_PATH", URN_AUTHORITY_PATH),
        help="Fallback NRS authority path for --mint-urns, used only when a "
             "resource has no audio/video.properties 'authorityPath' at its "
             f"root (default {URN_AUTHORITY_PATH}; or set "
             "DEFAULT_AUTHORITY_PATH).")
    parser.add_argument(
        "--log-file", default="mps_aviary_import_log.csv",
        help="CSV log file; one row is appended per resource directory "
             "(default mps_aviary_import_log.csv in the current directory).")
    parser.add_argument(
        "--force", action="store_true",
        help="Import deposits even if the log file already shows them as "
             "successful. This creates a second resource (and, with "
             "--mint-urns, a second URN) for each one.")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Scan and print the planned API calls without contacting Aviary.")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    input_dir = os.path.abspath(args.input_dir)
    if not os.path.isdir(input_dir):
        sys.exit(f"ERROR: not a directory: {input_dir}")

    if not args.dry_run and not args.token:
        sys.exit("ERROR: --token (or AVIARY_TOKEN) is required.")

    # Validate the chunk size before any API call is made.
    part_size = int(args.part_size_mb * 1024 * 1024)
    if not MULTIPART_MIN_PART_SIZE <= part_size <= MULTIPART_MAX_PART_SIZE:
        sys.exit("ERROR: --part-size-mb must be between 5 and 5120.")

    if args.mint_urns and not _URN_MINTER_AVAILABLE:
        sys.exit("ERROR: --mint-urns requires the 'urn-minter' library "
                 "(install urn-minter>=1.0.1 from the HUIT Artifactory "
                 "lts-python index).")

    resource_dirs = find_resource_directories(input_dir)
    if not resource_dirs:
        sys.exit(f"ERROR: no directories containing project.prop found under "
                 f"{input_dir}")

    # Each deposit names its own organization, so read aviaryOrg from every
    # project.prop: a batch may mix deposits for several organizations.
    org_by_dir = {d: read_organization_id(d) for d in resource_dirs}
    org_counts = {}
    for org_id in org_by_dir.values():
        if org_id:
            org_counts[org_id] = org_counts.get(org_id, 0) + 1
    if not org_counts:
        sys.exit("ERROR: 'aviaryOrg' not found in any project.prop.")

    today = datetime.date.today().strftime(DATE_FORMAT)
    collection_title = args.collection_title or f"MPS Upload {today}"

    print(f"Input directory     : {input_dir}")
    print(f"Resource directories: {len(resource_dirs)}")
    print(f"Organizations       : {len(org_counts)}")
    for org_id, count in org_counts.items():
        # Base URL is derived from aviaryOrg automatically (no separate input).
        print(f"    {org_id}: {count} deposit(s), API base URL "
              f"{resolve_base_url(org_id, override=args.base_url)}")
    missing = [d for d, org_id in org_by_dir.items() if not org_id]
    for d in missing:
        print(f"    WARNING: no aviaryOrg in {d}; it will be skipped.")
    if args.base_url and len(org_counts) > 1:
        print(f"    WARNING: --base-url/AVIARY_BASE_URL ({args.base_url}) is "
              f"used for all {len(org_counts)} organizations.")
    print(f"Collection title    : {collection_title}")
    print(f"Mode                : {'DRY RUN' if args.dry_run else 'LIVE'}")

    # One client and one collection per organization, set up when the first
    # deposit for that organization is reached.
    clients = {}
    collections = {}

    def client_and_collection(org_id):
        if not org_id:
            raise RuntimeError("'aviaryOrg' not found in project.prop; "
                               "deposit skipped.")
        if org_id not in clients:
            clients[org_id] = AviaryClient(
                base_url=resolve_base_url(org_id, override=args.base_url),
                token=args.token or "",
                organization_id=org_id,
                wait=args.wait,
                dry_run=args.dry_run,
                retry_attempts=args.retry_attempts,
                retry_backoff=args.retry_backoff,
                # Multipart media upload settings.
                multipart=not args.no_multipart,
                part_size=part_size,
            )
        if org_id not in collections:
            collections[org_id] = resolve_collection(
                clients[org_id], collection_title, args.collection_description)
        return clients[org_id], collections[org_id]

    log_fields = ["date", "title", "aviaryOrg", "ownercode", "depositnumber",
                  "shelfnum", "Success", "#media", "#indexes", "#captions",
                  "URL", "URN", "emailSuccess"]
    log_path = os.path.abspath(args.log_file)
    write_header = not os.path.exists(log_path) or os.path.getsize(log_path) == 0
    logged = read_logged_successes(log_path)
    print(f"Log file            : {log_path}")
    if write_header:
        print("    WARNING: this log is new or empty, so earlier imports cannot "
              "be detected.")
    else:
        print(f"    {len(logged)} deposit(s) already logged as successful")
    already_imported = []
    no_media = []

    work_dir = tempfile.mkdtemp(prefix="aviary_marc_")
    totals = {"resource": 0, "media": 0, "indexes": 0, "captions": 0}
    try:
        with open(log_path, "a", newline="", encoding="utf-8") as log_fh:
            log_writer = csv.DictWriter(log_fh, fieldnames=log_fields)
            if write_header:
                log_writer.writeheader()
            for resource_dir in resource_dirs:
                name = os.path.basename(resource_dir.rstrip(os.sep))
                key = deposit_log_key(parse_prop_file(
                    os.path.join(resource_dir, "project.prop")))
                if key is None:
                    print(f"\n    WARNING: {name} has no depositnumber, so the "
                          f"log cannot show whether it was already imported.")
                elif key in logged:
                    earlier = logged[key]
                    where = (f"{earlier.get('date', '')} "
                             f"{earlier.get('URL', '')}").strip()
                    if not args.force:
                        print(f"\n    ERROR: {name} was already imported "
                              f"successfully ({where}); skipping it. Use "
                              f"--force to import it again.")
                        already_imported.append(name)
                        continue
                    print(f"\n    WARNING: {name} was already imported "
                          f"successfully ({where}); importing it again "
                          f"because of --force.")
                # Check for media before a collection, resource or URN is made.
                if not has_media(resource_dir):
                    print(f"\n    ERROR: no media files found for {name}; no "
                          f"resource or URN created.")
                    no_media.append(name)
                    log_writer.writerow(build_failure_log_row(resource_dir))
                    log_fh.flush()
                    continue
                try:
                    client, collection_id = client_and_collection(
                        org_by_dir[resource_dir])
                except Exception as exc:  # skip only this deposit
                    print(f"\n    ERROR preparing {resource_dir}: {exc}")
                    log_writer.writerow(build_failure_log_row(resource_dir))
                    log_fh.flush()
                    continue
                try:
                    counts = process_resource_directory(
                        client, collection_id, resource_dir, args, work_dir)
                    for k in totals:
                        totals[k] += counts.get(k, 0)
                    log_row = counts.get("log_row")
                    if log_row is not None:
                        log_row["#media"] = counts.get("media", 0)
                        log_row["#indexes"] = counts.get("indexes", 0)
                        log_row["#captions"] = counts.get("captions", 0)
                        # Success only if the resource was created AND at least
                        # one media file was imported successfully.
                        log_row["Success"] = (
                            "Success" if counts.get("resource") and
                            counts.get("media", 0) > 0 else "Failure")
                        if log_row["Success"] == "Success":
                            if key:
                                logged[key] = log_row
                            if args.dry_run:
                                # Never let a preview look like a real import.
                                log_row["Success"] = "Dry run"
                        log_writer.writerow(log_row)
                        log_fh.flush()
                except Exception as exc:  # keep going through the rest of the batch
                    print(f"    ERROR processing {resource_dir}: {exc}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    print(f"\n    Log written to: {log_path}")

    print("\n=== Summary ===")
    print(f"    Collection : {collection_title}")
    for org_id, collection_id in collections.items():
        print(f"        organization {org_id} -> collection id {collection_id}")
    print(f"    Resources  : {totals['resource']}")
    print(f"    Media files: {totals['media']}")
    print(f"    Indexes    : {totals['indexes']}")
    print(f"    Captions   : {totals['captions']}")
    if already_imported:
        print(f"    ERROR: {len(already_imported)} deposit(s) skipped, already "
              f"imported (use --force to import again): "
              f"{', '.join(already_imported)}")
    if no_media:
        print(f"    ERROR: {len(no_media)} deposit(s) skipped, no media files "
              f"found: {', '.join(no_media)}")


if __name__ == "__main__":
    main()
