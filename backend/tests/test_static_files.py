from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from serversense.main import SPAStaticFiles


@pytest.fixture
def web(tmp_path: Path) -> TestClient:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<div id='root'></div>")
    (tmp_path / "manifest.webmanifest").write_text("{}")
    (tmp_path / "assets" / "index-abc123.js").write_text("export {}")
    app = FastAPI()
    app.mount("/", SPAStaticFiles(directory=tmp_path, html=True))
    return TestClient(app)


@pytest.mark.parametrize(
    "path", ["/", "/index.html", "/settings", "/disks/disk1", "/manifest.webmanifest"]
)
def test_unhashed_files_are_always_revalidated(web: TestClient, path: str) -> None:
    response = web.get(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_revalidated_index_keeps_no_cache(web: TestClient) -> None:
    etag = web.get("/").headers["etag"]
    response = web.get("/", headers={"If-None-Match": etag})
    assert response.status_code == 304
    assert response.headers["cache-control"] == "no-cache"


def test_hashed_assets_are_immutable_and_missing_ones_stay_404(web: TestClient) -> None:
    assert "immutable" in web.get("/assets/index-abc123.js").headers["cache-control"]
    missing = web.get("/assets/index-old.js")
    assert missing.status_code == 404
    assert "immutable" not in missing.headers.get("cache-control", "")
