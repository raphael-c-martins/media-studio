import asyncio
import logging
import re
import zipfile
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

import httpx
import instaloader
import yt_dlp

from app import config
from app.downloads.models import CarouselMediaItem, FormatOption, MediaInfoResponse
from app.downloads.storage import safe_filename, unique_path
from app.net_guard import BROWSER_HEADERS, download_public_file

logger = logging.getLogger("media_studio.instagram")

ProgressCallback = Callable[[float, str], Awaitable[None]]

_IG_POST_RE = re.compile(
    r"(?:instagram\.com|instagr\.am)/(?:[A-Za-z0-9_.]+/)?(p|reel|reels|tv)/([A-Za-z0-9_\-]+)",
    re.IGNORECASE,
)
_IMG_INDEX_RE = re.compile(r"[?&]img_index=(\d+)")
_RESIZED_STP_RE = re.compile(r"(?:^|_)[sp]\d+x\d+(?:_|$)")


def _parse_instagram_target(url: str) -> Optional[Tuple[str, str]]:
    match = _IG_POST_RE.search(url or "")
    if not match:
        return None
    kind = match.group(1).lower()
    if kind == "reels":
        kind = "reel"
    return kind, match.group(2)


def extract_shortcode(url: str) -> Optional[str]:
    parsed = _parse_instagram_target(url)
    return parsed[1] if parsed else None


def extract_img_index(url: str) -> Optional[int]:
    match = _IMG_INDEX_RE.search(url or "")
    return int(match.group(1)) if match else None


def canonical_instagram_url(url: str, preserve_img_index: bool = False) -> str:
    parsed = _parse_instagram_target(url)
    if not parsed:
        return url
    kind, shortcode = parsed
    base = f"https://www.instagram.com/{kind}/{shortcode}/"
    if preserve_img_index:
        index = extract_img_index(url)
        if index is not None:
            return f"{base}?img_index={index}"
    return base


def _new_loader() -> instaloader.Instaloader:
    loader = instaloader.Instaloader(
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        save_metadata=False,
        compress_json=False,
        max_connection_attempts=1,
        sleep=False,
        quiet=True,
    )
    loader.context.user_agent = BROWSER_HEADERS["User-Agent"]
    return loader


def _ytdlp_opts(ignore_no_formats: bool = True) -> Dict[str, Any]:
    from app.downloads.downloader import get_base_ydl_opts

    opts = get_base_ydl_opts()
    opts["ignore_no_formats_error"] = ignore_no_formats
    return opts


def _is_unscaled_instagram_thumb(url: str) -> bool:
    if "?" not in url:
        return True
    stp_values = parse_qs(urlsplit(url).query).get("stp") or []
    return not any(_RESIZED_STP_RE.search(val) for val in stp_values)


def _pick_best_image_url(entry: Dict[str, Any]) -> Optional[str]:
    candidates: List[Tuple[int, int, int, str]] = []
    for idx, thumb in enumerate(entry.get("thumbnails") or []):
        url = (thumb or {}).get("url") or ""
        if not url.startswith(("http://", "https://")):
            continue
        area = int(thumb.get("width") or 0) * int(thumb.get("height") or 0)
        unscaled = 1 if _is_unscaled_instagram_thumb(url) else 0
        candidates.append((unscaled, area, idx, url))
    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1], item[2]))
        return candidates[-1][3]
    fallback = entry.get("thumbnail") or ""
    return fallback if fallback.startswith(("http://", "https://")) else None


def _entry_has_video(entry: Dict[str, Any]) -> bool:
    for fmt in entry.get("formats") or []:
        vcodec = fmt.get("vcodec")
        if vcodec and vcodec != "none":
            return True
        if fmt.get("ext") == "mp4" and fmt.get("url") and fmt.get("acodec") != "mp4a.40.5":
            return True
    return False


def _pick_preview_video_url(entry: Dict[str, Any]) -> Optional[str]:
    for fmt in entry.get("formats") or []:
        if fmt.get("ext") == "mp4" and fmt.get("url") and not str(fmt.get("format_id", "")).startswith("dash-"):
            return fmt["url"]
    url = entry.get("url") or ""
    return url if url.startswith(("http://", "https://")) else None


def extract_video_format_options(info: Dict[str, Any]) -> List[FormatOption]:
    formats: List[FormatOption] = []
    seen_resolutions = set()
    for item in info.get("formats") or []:
        vcodec = item.get("vcodec") or "none"
        acodec = item.get("acodec") or "none"
        resolution = item.get("resolution") or (
            f"{item['width']}x{item['height']}" if item.get("width") and item.get("height")
            else (f"{item.get('height')}p" if item.get('height') else None)
        )
        if not resolution or vcodec == "none" or resolution in seen_resolutions:
            continue
        seen_resolutions.add(resolution)
        formats.append(FormatOption(
            format_id=str(item.get("format_id", "")),
            ext=item.get("ext", "mp4"),
            resolution=resolution,
            filesize_approx=item.get("filesize") or item.get("filesize_approx"),
            note=item.get("format_note", ""),
            vcodec=vcodec,
            acodec=acodec,
            has_video=True,
            has_audio=acodec != "none",
        ))
    return formats


def _extract_ytdlp_info_sync(canonical_url: str) -> Dict[str, Any]:
    with yt_dlp.YoutubeDL(_ytdlp_opts(ignore_no_formats=True)) as ydl:
        info = ydl.extract_info(canonical_url, download=False)
    if not info:
        raise ValueError("Não foi possível extrair os dados dessa publicação do Instagram.")
    return info


def _build_info_from_ytdlp(info: Dict[str, Any], canonical_url: str, shortcode: str) -> MediaInfoResponse:
    parsed = _parse_instagram_target(canonical_url)
    kind = parsed[0] if parsed else "p"
    entries = list(info.get("entries") or [info])
    caption = info.get("description") or ""
    author = info.get("channel") or info.get("uploader") or "Instagram"
    raw_title = (caption or info.get("title") or f"Instagram {shortcode}").replace("\n", " ").strip()
    title = raw_title[:80] or f"Instagram {shortcode}"

    formats: List[FormatOption] = []
    carousel_items: List[CarouselMediaItem] = []

    if len(entries) > 1:
        media_type = "carousel"
        for idx, entry in enumerate(entries, start=1):
            is_vid = _entry_has_video(entry)
            thumb = _pick_best_image_url(entry) or ""
            dl_url = _pick_preview_video_url(entry) if is_vid else thumb
            carousel_items.append(CarouselMediaItem(
                index=idx,
                media_type="video" if is_vid else "image",
                url=f"https://www.instagram.com/{kind}/{shortcode}/?img_index={idx}",
                thumbnail=thumb,
                download_url=dl_url,
                caption=f"Mídia {idx}",
            ))
        formats.append(FormatOption(
            format_id="carousel_all",
            ext="zip",
            resolution=f"Carrossel completo ({len(entries)} mídias)",
            has_video=False,
            has_audio=False,
        ))
        cover = carousel_items[0].thumbnail or _pick_best_image_url(info)
        duration = 0
    elif _entry_has_video(entries[0]):
        media_type = "video"
        entry = entries[0]
        formats = extract_video_format_options(entry)
        if not formats:
            formats.append(FormatOption(
                format_id="best", ext="mp4", resolution="Vídeo original (MP4)", vcodec="h264", acodec="aac"
            ))
        cover = _pick_best_image_url(entry) or _pick_best_image_url(info)
        duration = int(entry.get("duration") or info.get("duration") or 0)
    else:
        media_type = "image"
        entry = entries[0]
        formats.append(FormatOption(
            format_id="photo_hd", ext="jpg", resolution="Foto original (JPG)", has_video=False, has_audio=False
        ))
        cover = _pick_best_image_url(entry) or _pick_best_image_url(info)
        duration = 0

    return MediaInfoResponse(
        url=canonical_url,
        id=shortcode,
        title=title,
        author=author,
        channel_url=f"https://www.instagram.com/{author}/",
        duration=duration,
        duration_string=f"{duration}s" if duration else None,
        thumbnail=cover,
        description=caption,
        platform="Instagram",
        formats=formats,
        media_type=media_type,
        is_carousel=len(entries) > 1,
        carousel_items=carousel_items,
    )


async def extract_instagram_post_info(url: str) -> Optional[MediaInfoResponse]:
    parsed = _parse_instagram_target(url)
    if not parsed:
        return None
    kind, shortcode = parsed
    canonical = canonical_instagram_url(url)

    def _load():
        try:
            post = instaloader.Post.from_shortcode(_new_loader().context, shortcode)
        except Exception as exc:
            logger.warning("Instaloader falhou para %s: %s", shortcode, exc)
            return None, []
        nodes = []
        if post.mediacount > 1:
            for idx, node in enumerate(post.get_sidecar_nodes(), start=1):
                nodes.append({
                    "index": idx,
                    "media_type": "video" if node.is_video else "image",
                    "thumbnail": node.display_url,
                    "download_url": node.video_url if node.is_video else node.display_url,
                })
        return post, nodes

    post, nodes = await asyncio.to_thread(_load)
    if not post:
        try:
            yt_info = await asyncio.to_thread(_extract_ytdlp_info_sync, canonical)
            return _build_info_from_ytdlp(yt_info, canonical, shortcode)
        except Exception as exc:
            logger.warning("Fallback yt-dlp no Instagram falhou para %s: %s", shortcode, exc)
            return None

    caption = post.caption or "Publicação do Instagram"
    title = caption.replace("\n", " ").strip()[:80] or f"Instagram {shortcode}"
    author = post.owner_username or "Instagram"
    formats: List[FormatOption] = []
    carousel_items: List[CarouselMediaItem] = []

    if post.is_video:
        media_type = "video"
        formats.append(FormatOption(format_id="best", ext="mp4", resolution="Vídeo original (MP4)",
                                    vcodec="h264", acodec="aac"))
    elif post.mediacount > 1:
        media_type = "carousel"
        for node in nodes:
            carousel_items.append(CarouselMediaItem(
                index=node["index"],
                media_type=node["media_type"],
                url=f"https://www.instagram.com/{kind}/{shortcode}/?img_index={node['index']}",
                thumbnail=node["thumbnail"],
                download_url=node["download_url"],
                caption=f"Mídia {node['index']}",
            ))
        formats.append(FormatOption(format_id="carousel_all", ext="zip",
                                    resolution=f"Carrossel completo ({post.mediacount} mídias)",
                                    has_video=False, has_audio=False))
    else:
        media_type = "image"
        formats.append(FormatOption(format_id="photo_hd", ext="jpg", resolution="Foto original (JPG)",
                                    has_video=False, has_audio=False))

    duration = int(post.video_duration or 0) if post.is_video else 0
    return MediaInfoResponse(
        url=canonical,
        id=shortcode,
        title=title,
        author=author,
        channel_url=f"https://www.instagram.com/{author}/",
        duration=duration,
        duration_string=f"{duration}s" if duration else None,
        thumbnail=post.url,
        description=caption,
        platform="Instagram",
        formats=formats,
        media_type=media_type,
        is_carousel=post.mediacount > 1,
        carousel_items=carousel_items,
    )


def _download_ytdlp_video_slide_sync(canonical_url: str, slide_index: int, destination: Path) -> Path:
    final_path = ""

    def _hook(data: Dict[str, Any]):
        nonlocal final_path
        if data.get("status") == "finished":
            candidate = (data.get("info_dict") or {}).get("filepath", "")
            if candidate and Path(candidate).exists():
                final_path = str(Path(candidate).resolve())

    opts = _ytdlp_opts(ignore_no_formats=False)
    opts["playlist_items"] = str(slide_index)
    opts["format"] = "bestvideo+bestaudio/best"
    opts["merge_output_format"] = "mp4"
    opts["outtmpl"] = f"{destination.with_suffix('')}.%(ext)s"
    opts["windowsfilenames"] = True
    opts["postprocessor_hooks"] = [_hook]

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(canonical_url, download=True)

    if final_path and Path(final_path).exists():
        return Path(final_path)
    if destination.exists():
        return destination
    if info:
        entries = list(info.get("entries") or [info])
        for entry in entries:
            for req_dl in entry.get("requested_downloads") or []:
                cand = req_dl.get("filepath") or req_dl.get("filename") or ""
                if cand and Path(cand).exists():
                    return Path(cand).resolve()
    raise ValueError(f"Não foi possível concluir o vídeo da mídia {slide_index}.")


async def _download_instagram_via_ytdlp(
    canonical_url: str,
    shortcode: str,
    target_index: Optional[int],
    target_folder: Path,
    custom_title: Optional[str],
    progress_callback: Optional[ProgressCallback],
) -> str:
    info = await asyncio.to_thread(_extract_ytdlp_info_sync, canonical_url)
    entries = list(info.get("entries") or [info])
    author = info.get("channel") or info.get("uploader") or "instagram"
    stem = safe_filename(custom_title or f"{author}_{shortcode}")

    if target_index is not None and 1 <= target_index <= len(entries):
        selected = [(target_index, entries[target_index - 1])]
    else:
        selected = list(enumerate(entries, start=1))

    total = len(selected)
    saved: List[Path] = []
    async with httpx.AsyncClient(timeout=60.0, headers=BROWSER_HEADERS) as client:
        for pos, (slide_index, entry) in enumerate(selected, start=1):
            name = stem if total == 1 else f"{stem}_{slide_index}"
            try:
                if _entry_has_video(entry):
                    destination = unique_path(target_folder, name, "mp4")
                    saved_video = await asyncio.to_thread(
                        _download_ytdlp_video_slide_sync, canonical_url, slide_index, destination
                    )
                    saved.append(saved_video)
                else:
                    media_url = _pick_best_image_url(entry)
                    if not media_url:
                        raise ValueError(f"URL da imagem {slide_index} indisponível.")
                    destination = unique_path(target_folder, name, "jpg")
                    await download_public_file(media_url, destination, config.MAX_DIRECT_MEDIA_BYTES, client=client)
                    saved.append(destination)
            except Exception as exc:
                logger.warning("Falha ao baixar mídia %s de %s via yt-dlp: %s", slide_index, shortcode, exc)
            if progress_callback:
                await progress_callback(round(pos / total * 90, 1), f"Mídia {pos} de {total}")

    if not saved:
        raise ValueError("Não foi possível baixar as mídias desse post.")
    if len(saved) == 1:
        return str(saved[0])

    zip_path = unique_path(target_folder, stem, "zip")
    if progress_callback:
        await progress_callback(95.0, "Compactando em .zip")

    def _zip():
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as archive:
            for item in saved:
                archive.write(item, arcname=item.name)

    await asyncio.to_thread(_zip)
    return str(zip_path)


async def download_instagram_media_direct(
    url: str,
    target_folder: Path,
    custom_title: Optional[str] = None,
    progress_callback: Optional[ProgressCallback] = None,
) -> str:
    """Baixa foto, vídeo ou carrossel. No carrossel completo, os arquivos soltos ficam na pasta e um .zip
    com todos é devolvido para o navegador."""
    shortcode = extract_shortcode(url)
    if not shortcode:
        raise ValueError("URL de post do Instagram inválida.")

    canonical = canonical_instagram_url(url)
    target_index = extract_img_index(url)

    def _collect():
        post = instaloader.Post.from_shortcode(_new_loader().context, shortcode)
        if post.mediacount > 1:
            nodes = list(post.get_sidecar_nodes())
            if target_index is not None and 1 <= target_index <= len(nodes):
                node = nodes[target_index - 1]
                return post, [(node.video_url if node.is_video else node.display_url,
                               "mp4" if node.is_video else "jpg")]
            return post, [(n.video_url if n.is_video else n.display_url, "mp4" if n.is_video else "jpg")
                          for n in nodes]
        return post, [(post.video_url if post.is_video else post.url, "mp4" if post.is_video else "jpg")]

    try:
        post, media_items = await asyncio.to_thread(_collect)
    except Exception as exc:
        logger.warning("Instaloader bloqueado/falhou ao baixar %s (%s); usando fallback yt-dlp.", shortcode, exc)
        return await _download_instagram_via_ytdlp(
            canonical, shortcode, target_index, target_folder, custom_title, progress_callback
        )

    stem = safe_filename(custom_title or f"{post.owner_username}_{shortcode}")
    total = len(media_items)
    saved: List[Path] = []

    async with httpx.AsyncClient(timeout=60.0, headers=BROWSER_HEADERS) as client:
        for position, (media_url, ext) in enumerate(media_items, start=1):
            name = stem if total == 1 else f"{stem}_{position}"
            destination = unique_path(target_folder, name, ext)
            try:
                await download_public_file(media_url, destination, config.MAX_DIRECT_MEDIA_BYTES, client=client)
                saved.append(destination)
            except Exception as exc:
                logger.warning("Falha ao baixar mídia %s de %s: %s", position, shortcode, exc)
            if progress_callback:
                await progress_callback(round(position / total * 90, 1), f"Mídia {position} de {total}")

    if not saved:
        raise ValueError("Não foi possível baixar as mídias desse post.")
    if len(saved) == 1:
        return str(saved[0])

    zip_path = unique_path(target_folder, stem, "zip")
    if progress_callback:
        await progress_callback(95.0, "Compactando em .zip")

    def _zip():
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as archive:
            for item in saved:
                archive.write(item, arcname=item.name)

    await asyncio.to_thread(_zip)
    return str(zip_path)
