"""Read statistics from a Plex server and push them to Home Assistant.

Set PLEX_URL, PLEX_TOKEN, HA_URL and HA_TOKEN before you run this script,
for example in a .env file. HA_TOKEN is a long-lived access token from
your Home Assistant user profile.
"""

import json
import os
import random
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv
from plexapi.server import PlexServer

load_dotenv()

PLEX_URL = os.environ.get("PLEX_URL", "")
PLEX_TOKEN = os.environ.get("PLEX_TOKEN", "")
HA_URL = os.environ.get("HA_URL", "").rstrip("/")
HA_TOKEN = os.environ.get("HA_TOKEN", "")
HA_ENTITY_PREFIX = os.environ.get("HA_ENTITY_PREFIX", "plex")

REQUEST_TIMEOUT = 15
HISTORY_MAXRESULTS = 50
WATCHED_WINDOW_DAYS = 30
RECENT_WINDOW_DAYS = 7
MAX_STATE_LENGTH = 255


def slugify(text: str, fallback: str = "") -> str:
    """Turn text into a form that is safe for an entity id.

    Accents are removed, other characters become single underscores, and an
    empty result uses the fallback so an entity id is never left empty.
    """
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")
    return slug or fallback


def clean_state(value: object) -> str:
    """Make a text value safe to use as an entity state."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_STATE_LENGTH] or "unknown"


def collect_stats(server: PlexServer) -> dict:
    """Return a dictionary of server statistics."""
    libraries = []
    for section in server.library.sections():
        libraries.append(
            {
                "title": section.title,
                "type": section.type,
                "count": section.totalSize,
            }
        )

    return {
        "server_name": server.friendlyName,
        "version": server.version,
        "library_count": len(libraries),
        "total_items": sum(lib["count"] for lib in libraries),
        "libraries": libraries,
    }


def build_entities(stats: dict, prefix: str = HA_ENTITY_PREFIX) -> list[dict]:
    """Turn the statistics into a list of Home Assistant sensor states."""
    entities = [
        {
            "entity_id": f"sensor.{prefix}_total_items",
            "state": stats["total_items"],
            "attributes": {
                "friendly_name": f"{stats['server_name']} total items",
                "icon": "mdi:plex",
                "unit_of_measurement": "items",
                "server_name": stats["server_name"],
                "plex_version": stats["version"],
            },
        },
        {
            "entity_id": f"sensor.{prefix}_libraries",
            "state": stats["library_count"],
            "attributes": {
                "friendly_name": f"{stats['server_name']} libraries",
                "icon": "mdi:video-box-multiple",
                "unit_of_measurement": "libraries",
                "server_name": stats["server_name"],
            },
        },
    ]

    for index, library in enumerate(stats["libraries"]):
        key = slugify(library["title"], f"library_{index + 1}")
        entities.append(
            {
                "entity_id": f"sensor.{prefix}_{key}_items",
                "state": library["count"],
                "attributes": {
                    "friendly_name": f"{library['title']} items",
                    "icon": "mdi:plex",
                    "unit_of_measurement": "items",
                    "library_title": library["title"],
                    "library_type": library["type"],
                },
            }
        )

    return entities


def as_utc(value: datetime | None) -> datetime | None:
    """Return a timezone-aware UTC datetime. Plex may send naive times."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def describe_media(item) -> str:
    """Return a readable title for a history item."""
    if item.type == "episode":
        show = item.grandparentTitle or ""
        season = getattr(item, "parentIndex", None)
        number = getattr(item, "index", None)
        parts = [show] if show else []
        if season is not None and number is not None:
            parts.append(f"S{season:02d}E{number:02d}")
        parts.append(item.title)
        return " - ".join(parts)
    if item.type == "movie" and getattr(item, "year", None):
        return f"{item.title} ({item.year})"
    return item.title or "unknown"


def item_minutes(item, server=None, cache: dict | None = None) -> float:
    """Return the full length of a history item in minutes.

    History rows from Plex have no length, so load the media item itself.
    """
    duration = getattr(item, "duration", None) or 0
    if duration:
        return duration / 60000
    if server is None:
        return 0.0

    key = getattr(item, "ratingKey", None)
    if key is None:
        return 0.0

    cache = cache if cache is not None else {}
    if key not in cache:
        try:
            source = item.source() if hasattr(item, "source") else server.fetchItem(key)
            cache[key] = (getattr(source, "duration", None) or 0) / 60000
        except Exception as error:  # the media may be gone from the server
            print(f"Could not read the length of item {key}: {error}")
            cache[key] = 0.0
    return cache[key]


def summarize_history(
    entries: list,
    username: str,
    now: datetime,
    account_id: int | None = None,
    server=None,
    duration_cache: dict | None = None,
) -> dict:
    """Build the summary for one user from their recent history."""
    now = as_utc(now)
    duration_cache = duration_cache if duration_cache is not None else {}
    watched_cutoff = now - timedelta(days=WATCHED_WINDOW_DAYS)
    recent_cutoff = now - timedelta(days=RECENT_WINDOW_DAYS)

    genres = Counter()
    shows = Counter()
    watched_count = 0
    watched_minutes = 0

    for item in entries:
        viewed_at = as_utc(getattr(item, "viewedAt", None))
        if viewed_at is not None and viewed_at >= watched_cutoff:
            watched_count += 1

        if viewed_at is not None and viewed_at >= recent_cutoff:
            watched_minutes += item_minutes(item, server, duration_cache)

        if item.type == "episode" and getattr(item, "grandparentTitle", None):
            shows[item.grandparentTitle] += 1

        for genre in getattr(item, "genres", None) or []:
            genres[genre.tag] += 1

    latest = entries[0] if entries else None

    return {
        "username": username,
        "account_id": account_id,
        "last_watched": describe_media(latest) if latest else None,
        "last_watched_at": (
            as_utc(latest.viewedAt).isoformat()
            if latest is not None and getattr(latest, "viewedAt", None)
            else None
        ),
        "watched_last_30_days": watched_count,
        "top_genre": genres.most_common(1)[0][0] if genres else None,
        "top_show": shows.most_common(1)[0][0] if shows else None,
        "minutes_last_7_days": round(watched_minutes),
        "history_size": len(entries),
    }


def find_movie_on_this_day(server: PlexServer, now: datetime | None = None) -> dict | None:
    """Pick a random movie that had its original release on today's day and month."""
    now = now or datetime.now()
    matches = []

    for section in server.library.sections():
        if section.type != "movie":
            continue
        for movie in section.all():
            released = getattr(movie, "originallyAvailableAt", None)
            if released is None:
                continue
            if released.month == now.month and released.day == now.day:
                matches.append(movie)

    if not matches:
        return None

    # Keep the same movie for the whole day, but pick a new one each day.
    picker = random.Random(f"{now.date().isoformat()}")
    movie = picker.choice(matches)
    released = movie.originallyAvailableAt

    return {
        "title": movie.title,
        "year": getattr(movie, "year", None),
        "released": released.date().isoformat(),
        "summary": getattr(movie, "summary", None),
        "genres": [genre.tag for genre in getattr(movie, "genres", None) or []],
        "rating": getattr(movie, "rating", None),
        "duration_minutes": round((getattr(movie, "duration", None) or 0) / 60000),
        "matches": len(matches),
    }


def collect_user_stats(
    server: PlexServer, maxresults: int = HISTORY_MAXRESULTS, now: datetime | None = None
) -> list[dict]:
    """Return a summary for each Plex user from their own recent history."""
    now = now or datetime.now(timezone.utc)

    summaries = []
    duration_cache: dict = {}
    for account in server.systemAccounts():
        name = (getattr(account, "name", None) or "").strip()
        if not name:
            # Some accounts have no name, and they cannot make an entity id.
            continue
        entries = server.history(accountID=account.id, maxresults=maxresults)
        if not entries:
            continue
        summaries.append(
            summarize_history(
                entries, name, now, account.id, server, duration_cache
            )
        )

    return summaries


def build_user_entities(
    summaries: list[dict], prefix: str = HA_ENTITY_PREFIX
) -> list[dict]:
    """Turn the per-user summaries into Home Assistant sensor states."""
    entities = []
    for summary in summaries:
        name = summary["username"]
        account_id = summary.get("account_id")
        key = slugify(name, f"user_{account_id}" if account_id else "user")
        state = clean_state(summary["last_watched"])
        entities.append(
            {
                "entity_id": f"sensor.{prefix}_{key}_last_watched",
                "state": state,
                "attributes": {
                    "friendly_name": f"{name} last watched",
                    "icon": "mdi:play-circle-outline",
                    "username": name,
                    "viewed_at": summary["last_watched_at"],
                },
            }
        )
        entities.append(
            {
                "entity_id": f"sensor.{prefix}_{key}_watched_last_30_days",
                "state": summary["watched_last_30_days"],
                "attributes": {
                    "friendly_name": f"{name} watched in last 30 days",
                    "icon": "mdi:calendar-check",
                    "unit_of_measurement": "items",
                    "username": name,
                },
            }
        )
        entities.append(
            {
                "entity_id": f"sensor.{prefix}_{key}_top_genre",
                "state": clean_state(summary["top_genre"]),
                "attributes": {
                    "friendly_name": f"{name} top genre",
                    "icon": "mdi:tag-multiple",
                    "username": name,
                },
            }
        )
        entities.append(
            {
                "entity_id": f"sensor.{prefix}_{key}_top_show",
                "state": clean_state(summary["top_show"]),
                "attributes": {
                    "friendly_name": f"{name} top show",
                    "icon": "mdi:television-classic",
                    "username": name,
                },
            }
        )
        entities.append(
            {
                "entity_id": f"sensor.{prefix}_{key}_minutes_last_7_days",
                "state": summary["minutes_last_7_days"],
                "attributes": {
                    "friendly_name": f"{name} minutes in last 7 days",
                    "icon": "mdi:clock-outline",
                    "unit_of_measurement": "min",
                    "username": name,
                },
            }
        )

    return entities


def build_on_this_day_entities(
    pick: dict | None, prefix: str = HA_ENTITY_PREFIX
) -> list[dict]:
    """Turn the movie picked for today into a Home Assistant sensor state."""
    if pick is None:
        return [
            {
                "entity_id": f"sensor.{prefix}_movie_on_this_day",
                "state": "unknown",
                "attributes": {
                    "friendly_name": "Movie released on this day",
                    "icon": "mdi:cake-variant",
                },
            }
        ]

    label = f"{pick['title']} ({pick['year']})" if pick["year"] else pick["title"]
    return [
        {
            "entity_id": f"sensor.{prefix}_movie_on_this_day",
            "state": clean_state(label),
            "attributes": {
                "friendly_name": "Movie released on this day",
                "icon": "mdi:cake-variant",
                "title": pick["title"],
                "year": pick["year"],
                "original_release_date": pick["released"],
                "genres": pick["genres"],
                "rating": pick["rating"],
                "duration": pick["duration_minutes"],
                "summary": pick["summary"],
                "matches": pick["matches"],
            },
        }
    ]


def push_to_home_assistant(entities: list[dict]) -> None:
    """Set each entity state through the Home Assistant REST API."""
    session = requests.Session()
    session.headers.update(
        {
            "Authorization": f"Bearer {HA_TOKEN}",
            "Content-Type": "application/json",
        }
    )

    rejected = []
    for entity in entities:
        url = f"{HA_URL}/api/states/{entity['entity_id']}"
        response = session.post(
            url,
            data=json.dumps(
                {"state": entity["state"], "attributes": entity["attributes"]}
            ),
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code >= 400:
            # Show why Home Assistant said no, and keep the other entities.
            rejected.append(entity["entity_id"])
            print(
                f"Rejected {entity['entity_id']} "
                f"({response.status_code}): {response.text[:200]}"
            )
            continue
        print(f"Sent {entity['entity_id']} = {entity['state']}")

    if rejected:
        raise SystemExit(
            f"Home Assistant rejected {len(rejected)} entities: {', '.join(rejected)}"
        )


def main() -> None:
    missing = [
        name
        for name, value in (
            ("PLEX_URL", PLEX_URL),
            ("PLEX_TOKEN", PLEX_TOKEN),
            ("HA_URL", HA_URL),
            ("HA_TOKEN", HA_TOKEN),
        )
        if not value
    ]
    if missing:
        raise SystemExit(f"Set these environment variables first: {', '.join(missing)}")

    server = PlexServer(PLEX_URL, PLEX_TOKEN)
    stats = collect_stats(server)
    users = collect_user_stats(server)
    on_this_day = find_movie_on_this_day(server)
    print(
        json.dumps(
            {"stats": stats, "users": users, "on_this_day": on_this_day}, indent=2
        )
    )

    push_to_home_assistant(
        build_entities(stats)
        + build_user_entities(users)
        + build_on_this_day_entities(on_this_day)
    )


if __name__ == "__main__":
    main()
