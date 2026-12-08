"""Read statistics from a Plex server and push them to Home Assistant.

Set PLEX_URL, PLEX_TOKEN, HA_URL and HA_TOKEN before you run this script,
for example in a .env file. HA_TOKEN is a long-lived access token from
your Home Assistant user profile.
"""

import json
import os
import re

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
HISTORY_MAXRESULTS = 200
MAX_STATE_LENGTH = 255


def slugify(text: str) -> str:
    """Turn text into a form that is safe for an entity id."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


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

    for library in stats["libraries"]:
        key = slugify(library["title"])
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
    return item.title


def collect_last_watched(server: PlexServer, maxresults: int = HISTORY_MAXRESULTS) -> list[dict]:
    """Return the most recent history entry for each Plex user."""
    users = {account.id: account.name for account in server.systemAccounts()}

    latest = {}
    for item in server.history(maxresults=maxresults):
        account_id = getattr(item, "accountID", None)
        if account_id in latest:
            # History comes back newest first, so keep the first entry per user.
            continue
        latest[account_id] = {
            "account_id": account_id,
            "username": users.get(account_id, f"user {account_id}"),
            "title": describe_media(item),
            "media_type": item.type,
            "year": getattr(item, "year", None),
            "library": getattr(item, "librarySectionTitle", None),
            "viewed_at": item.viewedAt.isoformat() if getattr(item, "viewedAt", None) else None,
        }

    return list(latest.values())


def build_last_watched_entities(
    entries: list[dict], prefix: str = HA_ENTITY_PREFIX
) -> list[dict]:
    """Turn the last-watched entries into Home Assistant sensor states."""
    entities = []
    for entry in entries:
        key = slugify(entry["username"])
        state = entry["title"][:MAX_STATE_LENGTH]
        entities.append(
            {
                "entity_id": f"sensor.{prefix}_{key}_last_watched",
                "state": state,
                "attributes": {
                    "friendly_name": f"{entry['username']} last watched",
                    "icon": "mdi:play-circle-outline",
                    "username": entry["username"],
                    "media_type": entry["media_type"],
                    "year": entry["year"],
                    "library": entry["library"],
                    "viewed_at": entry["viewed_at"],
                },
            }
        )
    return entities


def push_to_home_assistant(entities: list[dict]) -> None:
    """Set each entity state through the Home Assistant REST API."""
    session = requests.Session()
    session.headers.update(
        {
            "Authorization": f"Bearer {HA_TOKEN}",
            "Content-Type": "application/json",
        }
    )

    for entity in entities:
        url = f"{HA_URL}/api/states/{entity['entity_id']}"
        response = session.post(
            url,
            data=json.dumps(
                {"state": entity["state"], "attributes": entity["attributes"]}
            ),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        print(f"Sent {entity['entity_id']} = {entity['state']}")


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
    last_watched = collect_last_watched(server)
    print(json.dumps({"stats": stats, "last_watched": last_watched}, indent=2))

    push_to_home_assistant(build_entities(stats) + build_last_watched_entities(last_watched))


if __name__ == "__main__":
    main()
