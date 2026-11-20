"""Read the latest public PyPI distribution without downloading it."""
from datetime import datetime
import re

import requests


def release_since(project, since, timeout):
    """Return current release facts if a non-yanked file was uploaded since."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", project):
        return None
    try:
        response = requests.get(f"https://pypi.org/pypi/{project}/json",
                                timeout=timeout, allow_redirects=False)
        if response.status_code != 200:
            return None
        result = response.json()
        version = result["info"]["version"]
        if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9.!+_-]+", version):
            return None
        published = min(
            datetime.fromisoformat(item["upload_time_iso_8601"]).timestamp()
            for item in result["urls"] if item.get("yanked") is False
        )
        if published <= since:
            return None
        return {"project": project, "version": version,
                "url": f"https://pypi.org/project/{project}/{version}/"}
    except (requests.RequestException, KeyError, TypeError, ValueError, AttributeError):
        return None
