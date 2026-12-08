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
    print(json.dumps(stats, indent=2))

    push_to_home_assistant(build_entities(stats))


if __name__ == "__main__":
    main()
