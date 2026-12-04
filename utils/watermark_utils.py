"""Watermark apply for photos/videos — aligned with ReposterBot."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import tempfile
from io import BytesIO

from PIL import Image, ImageDraw, ImageEnhance, ImageFont

WATERMARKABLE_MEDIA_TYPES = frozenset({"photo", "video", "animation"})

# Один ffmpeg паралельно: event loop лишається живим через to_thread.
_ffmpeg_semaphore: asyncio.Semaphore | None = None


def _get_ffmpeg_semaphore() -> asyncio.Semaphore:
    global _ffmpeg_semaphore
    if _ffmpeg_semaphore is None:
        _ffmpeg_semaphore = asyncio.Semaphore(1)
    return _ffmpeg_semaphore


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def find_ffprobe() -> str | None:
    return shutil.which("ffprobe")


def watermark_publish_cache_key(wm: dict | None) -> tuple | None:
    """Ключ кешу водяного знаку (як у ReposterBot) — однакові WM шарять encode."""
    if not wm:
        return None
    fp = wm.get("file_path") or ""
    if not fp and wm.get("watermark_data"):
        fp = str(wm["watermark_data"])[:96]
    return (
        fp,
        wm.get("position"),
        wm.get("size_percent"),
        wm.get("opacity"),
        wm.get("indent", 0),
    )


def _prepare_resized_watermark(
    watermark_data: str,
    main_width: int,
    main_height: int,
    size_percent: int,
    opacity: int,
) -> tuple[Image.Image, int, int] | None:
    try:
        watermark_bytes = base64.b64decode(watermark_data)
        watermark = Image.open(BytesIO(watermark_bytes)).convert("RGBA")
    except Exception as wm_error:
        print(f"❌ Не можу відкрити водяний знак: {wm_error}")
        return None

    watermark_width = max(1, int(main_width * size_percent / 100))
    watermark_height = max(1, int(watermark.height * watermark_width / watermark.width))
    watermark = watermark.resize((watermark_width, watermark_height), Image.Resampling.LANCZOS)

    if opacity < 100:
        alpha = watermark.split()[-1]
        alpha = ImageEnhance.Brightness(alpha).enhance(opacity / 100.0)
        watermark.putalpha(alpha)

    return watermark, watermark_width, watermark_height


def _overlay_position(
    main_width: int,
    main_height: int,
    watermark_width: int,
    watermark_height: int,
    position: str,
    indent: int,
) -> tuple[int, int]:
    pad = max(0, int(indent) if indent is not None else 10)
    positions = {
        "top-left": (pad, pad),
        "top-center": ((main_width - watermark_width) // 2, pad),
        "top-right": (main_width - watermark_width - pad, pad),
        "center-left": (pad, (main_height - watermark_height) // 2),
        "center": ((main_width - watermark_width) // 2, (main_height - watermark_height) // 2),
        "center-right": (main_width - watermark_width - pad, (main_height - watermark_height) // 2),
        "bottom-left": (pad, main_height - watermark_height - pad),
        "bottom-center": ((main_width - watermark_width) // 2, main_height - watermark_height - pad),
        "bottom-right": (main_width - watermark_width - pad, main_height - watermark_height - pad),
    }
    return positions.get(position, positions["bottom-right"])


def apply_watermark_to_image(
    image_data: bytes,
    watermark_data: str,
    position: str = "bottom-right",
    size_percent: int = 50,
    opacity: int = 100,
    indent: int = 10,
):
    try:
        if not image_data or len(image_data) < 100:
            print(f"❌ Недійсні дані зображення: {len(image_data) if image_data else 0} байт")
            return None

        try:
            main_image = Image.open(BytesIO(image_data)).convert("RGBA")
        except Exception as img_error:
            print(f"❌ Не можу відкрити основне зображення: {img_error}")
            return None

        main_width, main_height = main_image.size
        prepared = _prepare_resized_watermark(
            watermark_data, main_width, main_height, size_percent, opacity
        )
        if not prepared:
            return None
        watermark, watermark_width, watermark_height = prepared
        x, y = _overlay_position(
            main_width, main_height, watermark_width, watermark_height, position, indent
        )

        main_image.paste(watermark, (x, y), watermark)

        output = BytesIO()
        main_image.convert("RGB").save(
            output, format="JPEG", quality=97, optimize=True, subsampling=0
        )
        return output.getvalue()

    except Exception as e:
        print(f"❌ Помилка накладання водяного знаку: {e}")
        return None


def _probe_video_dimensions(video_path: str) -> tuple[int, int] | None:
    hints = _probe_video_encode_hints(video_path)
    if not hints:
        return None
    return hints["width"], hints["height"]


def _probe_video_encode_hints(video_path: str) -> dict | None:
    """width/height + bitrate джерела, щоб не стискати повторно нижче оригіналу."""
    ffprobe = find_ffprobe()
    if not ffprobe or not video_path:
        return None
    try:
        out = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,bit_rate:format=bit_rate,duration",
                "-of",
                "json",
                video_path,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if out.returncode != 0 or not (out.stdout or "").strip():
            return None
        payload = json.loads(out.stdout)
        streams = payload.get("streams") or []
        fmt = payload.get("format") or {}
        if not streams:
            return None
        stream = streams[0]
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
        if width <= 0 or height <= 0:
            return None

        bitrate = None
        for raw in (stream.get("bit_rate"), fmt.get("bit_rate")):
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
            if value > 0:
                bitrate = value
                break
        if not bitrate:
            try:
                size = os.path.getsize(video_path)
                duration = float(fmt.get("duration") or 0)
                if size > 0 and duration > 0.2:
                    bitrate = int(size * 8 / duration)
            except Exception:
                bitrate = None

        has_audio = False
        try:
            audio_probe = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=codec_type",
                    "-of",
                    "csv=p=0",
                    video_path,
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            has_audio = "audio" in (audio_probe.stdout or "")
        except Exception:
            has_audio = False

        return {
            "width": width,
            "height": height,
            "bitrate": bitrate,
            "has_audio": has_audio,
        }
    except Exception as e:
        print(f"❌ ffprobe: {e}")
        return None


def _fit_even_frame(width: int, height: int, max_edge: int = 1920) -> tuple[int, int]:
    """Telegram ріже вище 1080p; менший кадр кодується швидше."""
    w = max(2, int(width))
    h = max(2, int(height))
    edge = max(w, h)
    if edge > max_edge:
        scale = max_edge / edge
        w = max(2, int(w * scale))
        h = max(2, int(h * scale))
    if w % 2:
        w -= 1
    if h % 2:
        h -= 1
    return max(2, w), max(2, h)


def _x264_quality_args(
    width: int,
    height: int,
    source_bitrate: int | None,
    has_audio: bool,
) -> list[str]:
    """Швидкий veryfast + CRF 20, стеля бітрейту не вища за джерело (як Reposter)."""
    pixels = max(1, int(width) * int(height))
    if pixels >= int(1920 * 1080 * 0.85):
        cap = 5_000_000
    elif pixels >= int(1280 * 720 * 0.85):
        cap = 2_800_000
    else:
        cap = 1_600_000

    if source_bitrate and source_bitrate > 250_000:
        maxrate = min(max(int(source_bitrate), 700_000), cap)
    else:
        maxrate = cap

    audio = ["-c:a", "copy"] if has_audio else ["-an"]
    return [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-maxrate",
        str(maxrate),
        "-bufsize",
        str(maxrate * 2),
        "-pix_fmt",
        "yuv420p",
        "-threads",
        "0",
        *audio,
        "-movflags",
        "+faststart",
    ]


def apply_watermark_to_video_file(
    input_path: str,
    watermark_data: str,
    position: str = "bottom-right",
    size_percent: int = 50,
    opacity: int = 100,
    indent: int = 10,
) -> str | None:
    """Overlay PNG watermark via ffmpeg. Caller deletes returned path."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        print("❌ ffmpeg не знайдено — водяний знак для відео недоступний")
        return None
    if not input_path or not os.path.isfile(input_path) or os.path.getsize(input_path) < 500:
        print("❌ Недійсний файл відео для водяного знаку")
        return None

    tmp_dir = tempfile.mkdtemp(prefix="skypost_wm_")
    out_path = wm_path = None
    try:
        hints = _probe_video_encode_hints(input_path)
        if not hints:
            print("❌ Не вдалося визначити розмір відео для водяного знаку")
            return None
        src_w, src_h = hints["width"], hints["height"]
        out_w, out_h = _fit_even_frame(src_w, src_h)

        prepared = _prepare_resized_watermark(
            watermark_data, out_w, out_h, size_percent, opacity
        )
        if not prepared:
            return None
        watermark, wm_w, wm_h = prepared
        x, y = _overlay_position(out_w, out_h, wm_w, wm_h, position, indent)

        with tempfile.NamedTemporaryFile(delete=False, suffix=".png", dir=tmp_dir) as wm_f:
            watermark.save(wm_f, format="PNG")
            wm_path = wm_f.name

        out_f = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4", dir=tmp_dir)
        out_path = out_f.name
        out_f.close()

        if (out_w, out_h) != (src_w, src_h):
            filter_complex = (
                f"[0:v]scale={out_w}:{out_h}:flags=fast_bilinear[base];"
                f"[base][1:v]overlay={x}:{y}:format=auto,format=yuv420p"
            )
        elif src_w % 2 or src_h % 2:
            filter_complex = (
                f"[0:v]pad={out_w}:{out_h}:0:0:color=black[base];"
                f"[base][1:v]overlay={x}:{y}:format=auto,format=yuv420p"
            )
        else:
            filter_complex = f"[0:v][1:v]overlay={x}:{y}:format=auto,format=yuv420p"

        x264_common = _x264_quality_args(
            out_w, out_h, hints.get("bitrate"), bool(hints.get("has_audio"))
        )

        def _run(encode_args: list[str]):
            cmd = [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                input_path,
                "-i",
                wm_path,
                "-filter_complex",
                filter_complex,
                *encode_args,
                out_path,
            ]
            return subprocess.run(
                cmd, capture_output=True, text=True, timeout=900, check=False
            )

        proc = _run(x264_common)
        if proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) < 500:
            if hints.get("has_audio") and "-c:a" in x264_common:
                retry_args = [arg for arg in x264_common if arg not in ("-c:a", "copy")]
                retry_args.extend(["-c:a", "aac", "-b:a", "128k"])
                proc = _run(retry_args)
        if proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) < 500:
            print(
                f"❌ ffmpeg watermark: {proc.stderr[-500:] if proc.stderr else proc.returncode}"
            )
            if out_path and os.path.exists(out_path):
                try:
                    os.remove(out_path)
                except OSError:
                    pass
            return None
        return out_path
    except subprocess.TimeoutExpired:
        print("❌ ffmpeg watermark: timeout")
        if out_path and os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass
        return None
    except Exception as e:
        print(f"❌ Помилка водяного знаку на відео: {e}")
        if out_path and os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass
        return None
    finally:
        if wm_path:
            try:
                os.remove(wm_path)
            except OSError:
                pass
        try:
            if tmp_dir and os.path.isdir(tmp_dir) and not os.listdir(tmp_dir):
                os.rmdir(tmp_dir)
        except OSError:
            pass


async def apply_watermark_to_image_async(*args, **kwargs):
    """Pillow поза event loop — бот лишається відповідальним під час публікації."""
    return await asyncio.to_thread(apply_watermark_to_image, *args, **kwargs)


async def apply_watermark_to_video_file_async(*args, **kwargs):
    """ffmpeg поза event loop, з лімітом паралельних encode (як Reposter)."""
    async with _get_ffmpeg_semaphore():
        return await asyncio.to_thread(apply_watermark_to_video_file, *args, **kwargs)


async def apply_watermark_to_video_async(*args, **kwargs):
    async with _get_ffmpeg_semaphore():
        return await asyncio.to_thread(apply_watermark_to_video, *args, **kwargs)


def apply_watermark_to_video(
    video_data: bytes,
    watermark_data: str,
    position: str = "bottom-right",
    size_percent: int = 50,
    opacity: int = 100,
    indent: int = 10,
) -> bytes | None:
    if not video_data or len(video_data) < 500:
        return None
    in_path = out_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".mp4") as in_f:
            in_f.write(video_data)
            in_path = in_f.name
        out_path = apply_watermark_to_video_file(
            in_path,
            watermark_data,
            position=position,
            size_percent=size_percent,
            opacity=opacity,
            indent=indent,
        )
        if not out_path:
            return None
        with open(out_path, "rb") as f:
            return f.read()
    finally:
        for path in (in_path, out_path):
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass


def image_to_base64(image_data: bytes):
    try:
        return base64.b64encode(image_data).decode("utf-8")
    except Exception as e:
        print(f"❌ Помилка конвертації у base64: {e}")
        return None


def create_preview_image(
    watermark_data: str,
    position: str = "bottom-right",
    size_percent: int = 50,
    opacity: int = 100,
    indent: int = 10,
):
    try:
        test_image = Image.new("RGBA", (400, 300), (240, 240, 240, 255))
        draw = ImageDraw.Draw(test_image)
        try:
            font = ImageFont.truetype("/System/Library/Fonts/Arial.ttf", 24)
        except Exception:
            font = ImageFont.load_default()

        text = "Превʼю водяного знаку"
        text_bbox = draw.textbbox((0, 0), text, font=font)
        text_width = text_bbox[2] - text_bbox[0]
        text_height = text_bbox[3] - text_bbox[1]
        draw.text(
            ((400 - text_width) // 2, (300 - text_height) // 2),
            text,
            fill=(100, 100, 100, 255),
            font=font,
        )

        output = BytesIO()
        test_image.convert("RGB").save(output, format="JPEG", quality=95)
        return apply_watermark_to_image(
            output.getvalue(),
            watermark_data,
            position,
            size_percent,
            opacity,
            indent,
        )
    except Exception as e:
        print(f"❌ Помилка створення превʼю: {e}")
        return None


async def apply_watermark_to_telegram_photo(
    bot,
    chat_id: int,
    user_id: int,
    channel_id: int,
    file_id: str,
    *,
    extras: dict | None = None,
):
    """Download photo, watermark, re-upload; return new file_id."""
    from aiogram.types import FSInputFile

    from utils.post_watermark import resolve_channel_watermark

    wm = resolve_channel_watermark(
        user_id, channel_id, extras=extras, media_type="photo"
    )
    if not wm:
        return None
    try:
        f = await bot.get_file(file_id)
        buf = await bot.download_file(f.file_path)
        raw = buf.read() if hasattr(buf, "read") else buf.getvalue()
        if not raw or len(raw) < 100:
            return None
        out = await apply_watermark_to_image_async(
            raw,
            wm["watermark_data"],
            wm["position"],
            wm["size_percent"],
            wm["opacity"],
            wm["indent"] if wm.get("indent") is not None else 10,
        )
        if not out:
            return None
        with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg") as tmp:
            tmp.write(out)
            tmp_path = tmp.name
        try:
            sent = await bot.send_photo(chat_id=chat_id, photo=FSInputFile(tmp_path))
            new_id = sent.photo[-1].file_id
            await bot.delete_message(chat_id=chat_id, message_id=sent.message_id)
            return new_id
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    except Exception as e:
        print(f"❌ apply_watermark_to_telegram_photo: {e}")
        return None


async def apply_watermark_to_telegram_video(
    bot,
    chat_id: int,
    user_id: int,
    channel_id: int,
    file_id: str,
    *,
    extras: dict | None = None,
    media_type: str = "video",
):
    """Download video/animation, watermark via ffmpeg, re-upload; return new file_id."""
    from aiogram.types import BufferedInputFile

    from utils.post_watermark import resolve_channel_watermark

    mt = (media_type or "video").lower()
    wm = resolve_channel_watermark(
        user_id, channel_id, extras=extras, media_type=mt
    )
    if not wm:
        return None
    try:
        f = await bot.get_file(file_id)
        buf = await bot.download_file(f.file_path)
        raw = buf.read() if hasattr(buf, "read") else buf.getvalue()
        if not raw or len(raw) < 500:
            return None
        out = await apply_watermark_to_video_async(
            raw,
            wm["watermark_data"],
            wm["position"],
            wm["size_percent"],
            wm["opacity"],
            wm["indent"] if wm.get("indent") is not None else 10,
        )
        if not out:
            return None
        filename = "wm_anim.mp4" if mt == "animation" else "wm_video.mp4"
        payload = BufferedInputFile(out, filename=filename)
        if mt == "animation":
            sent = await bot.send_animation(chat_id=chat_id, animation=payload)
            new_id = sent.animation.file_id if sent.animation else None
        else:
            sent = await bot.send_video(chat_id=chat_id, video=payload)
            new_id = sent.video.file_id if sent.video else None
        try:
            await bot.delete_message(chat_id=chat_id, message_id=sent.message_id)
        except Exception:
            pass
        return new_id
    except Exception as e:
        print(f"❌ apply_watermark_to_telegram_video: {e}")
        return None
