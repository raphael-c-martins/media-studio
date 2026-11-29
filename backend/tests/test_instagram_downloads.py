"""Testes offline de regressão para extração e download do Instagram (carrosséis, fotos e Reels)."""
import asyncio
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.downloads import downloader, instagram_helper, profile_scanner, routes_info
from app.downloads.models import DownloadRequest
from app.downloads.queue_manager import QueueManager
from tests.conftest import LOCAL_HEADERS


def test_extract_shortcode_e_url_canonica_aceitam_formato_com_usuario():
    url_user = "https://www.instagram.com/jornitrack/p/Dcrhp_1lh2D/?img_index=2"
    assert instagram_helper.extract_shortcode(url_user) == "Dcrhp_1lh2D"
    assert instagram_helper.extract_img_index(url_user) == 2
    assert instagram_helper.canonical_instagram_url(url_user) == "https://www.instagram.com/p/Dcrhp_1lh2D/"
    assert (
        instagram_helper.canonical_instagram_url(url_user, preserve_img_index=True)
        == "https://www.instagram.com/p/Dcrhp_1lh2D/?img_index=2"
    )

    reel_plural = "https://www.instagram.com/jornitrack/reels/DRPMC5kDmoH/"
    assert instagram_helper.extract_shortcode(reel_plural) == "DRPMC5kDmoH"
    assert instagram_helper.canonical_instagram_url(reel_plural) == "https://www.instagram.com/reel/DRPMC5kDmoH/"
    assert downloader.is_instagram_post(url_user) is True
    assert downloader.is_instagram_post(reel_plural) is True
    assert downloader.is_instagram_post("https://www.instagram.com/jornitrack/") is False


def test_inspect_carrossel_misto_usa_fallback_ytdlp_quando_instaloader_da_401(client, monkeypatch):
    def _fail_instaloader(*_args, **_kwargs):
        raise RuntimeError("401 Unauthorized - graphql/query")

    fake_payload = {
        "_type": "playlist",
        "id": "Dcrhp_1lh2D",
        "title": "Post by jornitrack",
        "description": "Passeio Nikity - Petrópolis/RJ",
        "channel": "jornitrack",
        "uploader": "Jorni TrackDay",
        "entries": [
            {
                "id": "DcrhpyFFhK2",
                "formats": [],
                "thumbnails": [
                    {"url": "https://cdn.exemplo.com/a.jpg?stp=dst-jpg_e35_s1080x1080_tt6"},
                    {"url": "https://cdn.exemplo.com/a.jpg?stp=dst-jpg_e35_tt6"},
                ],
                "thumbnail": "https://cdn.exemplo.com/a.jpg?stp=dst-jpg_e35_tt6",
            },
            {
                "id": "Dcrhjj8j_e_",
                "formats": [
                    {"format_id": "1", "ext": "mp4", "url": "https://cdn.exemplo.com/v.mp4"},
                    {"format_id": "dash-v", "ext": "mp4", "width": 720, "height": 720, "vcodec": "avc1", "acodec": "none", "url": "https://cdn.exemplo.com/dv.mp4"},
                    {"format_id": "dash-a", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.5", "url": "https://cdn.exemplo.com/da.m4a"},
                ],
                "thumbnails": [{"url": "https://cdn.exemplo.com/vthumb.jpg?stp=dst-jpg_e35_tt6"}],
            },
        ],
    }

    async def _fake_assert_public(_url: str) -> None:
        return None

    monkeypatch.setattr(routes_info, "assert_public_url", _fake_assert_public)
    monkeypatch.setattr(instagram_helper.instaloader.Post, "from_shortcode", _fail_instaloader)
    monkeypatch.setattr(instagram_helper, "_extract_ytdlp_info_sync", lambda _url: fake_payload)

    resp = client.post(
        "/api/info/inspect",
        json={"url": "https://www.instagram.com/jornitrack/p/Dcrhp_1lh2D/"},
        headers=LOCAL_HEADERS,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["platform"] == "Instagram"
    assert data["author"] == "jornitrack"
    assert data["is_carousel"] is True
    assert len(data["carousel_items"]) == 2
    assert data["carousel_items"][0]["media_type"] == "image"
    assert data["carousel_items"][0]["download_url"] == "https://cdn.exemplo.com/a.jpg?stp=dst-jpg_e35_tt6"
    assert data["carousel_items"][1]["media_type"] == "video"
    assert data["carousel_items"][1]["url"] == "https://www.instagram.com/p/Dcrhp_1lh2D/?img_index=2"


def test_download_carrossel_e_item_especifico_com_fallback_ytdlp(test_root, monkeypatch):
    out_dir = test_root / "ig_fallback"
    out_dir.mkdir(parents=True, exist_ok=True)

    def _fail_instaloader(*_args, **_kwargs):
        raise RuntimeError("401 Unauthorized - graphql/query")

    fake_payload = {
        "_type": "playlist",
        "id": "DWALgg4Dt0n",
        "channel": "jornitrack",
        "entries": [
            {
                "id": "slide1",
                "formats": [],
                "thumbnails": [{"url": "https://cdn.exemplo.com/foto1.jpg?stp=dst-jpg_e35_tt6"}],
            },
            {
                "id": "slide2",
                "formats": [{"format_id": "dash-v", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "url": "https://cdn.exemplo.com/v2.mp4"}],
                "thumbnails": [{"url": "https://cdn.exemplo.com/v2thumb.jpg"}],
            },
        ],
    }

    async def _fake_download_file(url, dest: Path, *_args, **_kwargs):
        dest.write_bytes(b"JPEGDATA:" + url.encode("utf-8"))
        return dest.stat().st_size

    def _fake_download_video(_url: str, idx: int, dest: Path) -> Path:
        dest.write_bytes(f"MP4DATA:{idx}".encode("utf-8"))
        return dest

    monkeypatch.setattr(instagram_helper.instaloader.Post, "from_shortcode", _fail_instaloader)
    monkeypatch.setattr(instagram_helper, "_extract_ytdlp_info_sync", lambda _url: fake_payload)
    monkeypatch.setattr(instagram_helper, "download_public_file", _fake_download_file)
    monkeypatch.setattr(instagram_helper, "_download_ytdlp_video_slide_sync", _fake_download_video)

    zip_result = asyncio.run(
        instagram_helper.download_instagram_media_direct("https://www.instagram.com/jornitrack/p/DWALgg4Dt0n/", out_dir)
    )
    assert zip_result.endswith(".zip")
    with zipfile.ZipFile(zip_result) as zf:
        names = sorted(zf.namelist())
    assert names == ["jornitrack_DWALgg4Dt0n_1.jpg", "jornitrack_DWALgg4Dt0n_2.mp4"]

    single_video = asyncio.run(
        instagram_helper.download_instagram_media_direct(
            "https://www.instagram.com/p/DWALgg4Dt0n/?img_index=2", out_dir, custom_title="slide_dois"
        )
    )
    assert Path(single_video).name == "slide_dois.mp4"
    assert Path(single_video).read_bytes() == b"MP4DATA:2"


def test_queue_manager_roteia_reel_para_ytdlp_e_carrossel_para_instagram(test_root, monkeypatch):
    qm = QueueManager()
    called = []

    async def _fake_target_folder():
        d = test_root / "qm_ig"
        d.mkdir(parents=True, exist_ok=True)
        return d

    async def _fake_ytdlp(download_id, req, folder, cancel_event):
        called.append(("ytdlp", req.url))
        p = folder / "reel.mp4"
        p.write_bytes(b"mp4")
        return str(p), "Reel OK"

    async def _fake_ig(download_id, req, folder):
        called.append(("ig", req.url))
        p = folder / "carrossel.zip"
        p.write_bytes(b"zip")
        return str(p), "Carrossel OK"

    async def _fake_db_noop(*_args, **_kwargs):
        return None

    class _FakeDb:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, *_args, **_kwargs):
            return MagicMock()

        async def commit(self):
            return None

    monkeypatch.setattr("app.downloads.queue_manager.get_db_connection", lambda: _FakeDb())
    monkeypatch.setattr(qm, "_target_folder", _fake_target_folder)
    monkeypatch.setattr(qm, "_download_with_ytdlp", _fake_ytdlp)
    monkeypatch.setattr(qm, "_download_instagram", _fake_ig)
    monkeypatch.setattr(qm, "broadcast", _fake_db_noop)

    reel_req = DownloadRequest(url="https://www.instagram.com/jornitrack/reel/DRPMC5kDmoH/", media_type="video")
    carousel_req = DownloadRequest(url="https://www.instagram.com/p/Dcrhp_1lh2D/", format_id="carousel_all", media_type="image")
    slide_req = DownloadRequest(url="https://www.instagram.com/p/Dcrhp_1lh2D/?img_index=2", media_type="video")

    asyncio.run(qm._process_download("id-reel", reel_req, asyncio.Event()))
    asyncio.run(qm._process_download("id-car", carousel_req, asyncio.Event()))
    asyncio.run(qm._process_download("id-slide", slide_req, asyncio.Event()))

    assert called == [
        ("ytdlp", "https://www.instagram.com/jornitrack/reel/DRPMC5kDmoH/"),
        ("ig", "https://www.instagram.com/p/Dcrhp_1lh2D/"),
        ("ig", "https://www.instagram.com/p/Dcrhp_1lh2D/?img_index=2"),
    ]


def test_profile_scan_orienta_claro_quando_instagram_retorna_401(monkeypatch):
    def _fail_profile(*_args, **_kwargs):
        raise RuntimeError("401 Unauthorized when accessing graphql/query")

    monkeypatch.setattr(profile_scanner.instaloader.Profile, "from_username", _fail_profile)
    with pytest.raises(ValueError) as exc_info:
        asyncio.run(profile_scanner.scan_instagram_profile("@jornitrack"))
    assert "Post, Foto, Carrossel ou Reels" in str(exc_info.value)
