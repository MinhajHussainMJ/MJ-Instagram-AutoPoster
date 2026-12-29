import os
import sys

import httpx


def main() -> int:
    api_url = os.environ.get("PUBLISHER_API_URL", "").rstrip("/")
    cron_secret = os.environ.get("CRON_SECRET", "")
    if not api_url or not cron_secret:
        print("PUBLISHER_API_URL and CRON_SECRET must be configured", file=sys.stderr)
        return 2
    if not api_url.startswith(("http://", "https://")):
        api_url = f"https://{api_url}"
    try:
        response = httpx.post(
            f"{api_url}/internal/cron/publish",
            headers={"X-Cron-Secret": cron_secret},
            timeout=55,
        )
        response.raise_for_status()
    except httpx.HTTPError as error:
        print(f"Publishing cron request failed: {error}", file=sys.stderr)
        return 1
    print(response.json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())