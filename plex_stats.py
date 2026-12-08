"""Read statistics from a Plex server with plexapi.

Set PLEX_URL and PLEX_TOKEN before you run this script, for example in a .env file.
The script prints the statistics as JSON. A later step sends them to Home Assistant.
"""

import json
import os

from dotenv import load_dotenv
from plexapi.server import PlexServer

load_dotenv()

PLEX_URL = os.environ.get("PLEX_URL", "")
PLEX_TOKEN = os.environ.get("PLEX_TOKEN", "")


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


def main() -> None:
    if not PLEX_URL or not PLEX_TOKEN:
        raise SystemExit("Set PLEX_URL and PLEX_TOKEN first.")

    server = PlexServer(PLEX_URL, PLEX_TOKEN)
    print(json.dumps(collect_stats(server), indent=2))


if __name__ == "__main__":
    main()
