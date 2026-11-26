import os

import pytest
import requests
import yaml

from projectionist.config import get_project_root

CONFIG_PATH = str(get_project_root() / "config.yaml")

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def overseerr_config():
    if not os.path.exists(CONFIG_PATH):
        pytest.skip("No config.yaml found, cannot test live Overseerr API")
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    os_cfg = config.get("overseerr", {})
    url = os_cfg.get("url", "").rstrip("/")
    api_key = os_cfg.get("api_key")
    if not url or not api_key:
        pytest.skip("Overseerr URL or API Key missing from config")
    return {"url": url, "headers": {"X-Api-Key": api_key}}


def test_overseerr_search_schema(overseerr_config):
    url = overseerr_config["url"]
    headers = overseerr_config["headers"]

    res = requests.get(f"{url}/api/v1/search?query=Inception", headers=headers)
    assert res.status_code == 200, f"Failed to search Overseerr: {res.text}"

    data = res.json()
    assert "results" in data
    results = data["results"]
    assert len(results) > 0

    first_result = results[0]
    assert "id" in first_result
    assert "mediaType" in first_result

    if first_result["mediaType"] == "movie":
        assert "title" in first_result
        assert "releaseDate" in first_result
    elif first_result["mediaType"] == "tv":
        assert "name" in first_result
        assert "firstAirDate" in first_result
    else:
        pytest.fail(f"Unknown mediaType: {first_result['mediaType']}")


def test_overseerr_tv_details_schema(overseerr_config):
    url = overseerr_config["url"]
    headers = overseerr_config["headers"]

    search_res = requests.get(f"{url}/api/v1/search?query=Breaking%20Bad", headers=headers)
    tv_id = None
    for r in search_res.json().get("results", []):
        if r.get("mediaType") == "tv":
            tv_id = r["id"]
            break

    if not tv_id:
        pytest.skip("Could not find a TV show to test details endpoint")

    res = requests.get(f"{url}/api/v1/tv/{tv_id}", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert "seasons" in data
    assert isinstance(data["seasons"], list)
    if data["seasons"]:
        assert "seasonNumber" in data["seasons"][0]
