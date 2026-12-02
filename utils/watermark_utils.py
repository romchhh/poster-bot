"""Watermark apply for photos/videos — aligned with ReposterBot."""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
from io import BytesIO

from PIL import Image, ImageDraw, ImageEnhance, ImageFont

from database_functions.watermark_db import get_any_watermark_for_channel, get_watermark

WATERMARKABLE_MEDIA_TYPES = frozenset({"photo", "video", "animation"})


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def find_ffprobe() -> str | None:
    return shutil.which("ffprobe")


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
    ffprobe = find_ffprobe()
    if not ffprobe:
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
                "stream=width,height",
                "-of",
                "csv=p=0:s=x",
                video_path,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        line = (out.stdout or "").strip()
        if "x" not in line:
            return None
        w, h = line.split("x", 1)
        return int(w), int(h)
    except Exception as e:
        print(f"❌ ffprobe: {e}")
        return None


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
        dims = _probe_video_dimensions(input_path)
        if not dims:
            print("❌ Не вдалося визначити розмір відео для водяного знаку")
            return None
        main_width, main_height = dims

        prepared = _prepare_resized_watermark(
            watermark_data, main_width, main_height, size_percent, opacity
        )
        if not prepared:
            return None
        watermark, wm_w, wm_h = prepared
        x, y = _overlay_position(main_width, main_height, wm_w, wm_h, position, indent)

        with tempfile.NamedTemporaryFile(delete=False, suffix=".png", dir=tmp_dir) as wm_f:
            watermark.save(wm_f, format="PNG")
            wm_path = wm_f.name

        out_f = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4", dir=tmp_dir)
        out_path = out_f.name
        out_f.close()

        even_w = main_width + (main_width % 2)
        even_h = main_height + (main_height % 2)
        filter_complex = (
            f"[0:v]pad={even_w}:{even_h}:0:0:color=black[base];"
            f"[base][1:v]overlay={x}:{y}:format=auto,format=yuv420p"
        )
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
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "17",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            out_path,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900, check=False)
        if proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) < 500:
            cmd_fb = [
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
                f"[0:v][1:v]overlay={x}:{y}:format=auto,format=yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "17",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                out_path,
            ]
            proc = subprocess.run(
                cmd_fb, capture_output=True, text=True, timeout=900, check=False
            )
            if (
                proc.returncode != 0
                or not os.path.isfile(out_path)
                or os.path.getsize(out_path) < 500
            ):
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
        out = apply_watermark_to_image(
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
        out = apply_watermark_to_video(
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
