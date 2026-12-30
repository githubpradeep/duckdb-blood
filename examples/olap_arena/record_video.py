#!/usr/bin/env python3
"""Record the generated OLAP Arena dashboard as an MP4 video.

Uses an installed Chrome/Chromium via Playwright's screen recording and the
system `ffmpeg` to encode H.264 MP4. Run run_demo.py first to generate
out/index.html (or pass --html).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent


def find_chrome() -> str | None:
    candidates = [
        os.environ.get("CHROME_PATH", ""),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("chromium-browser") or "",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def scroll_to_card(page, index: int, offset: int = 18) -> None:
    page.evaluate(
        """([index, offset]) => {
            const cards = document.querySelectorAll('.query-card');
            const node = cards[index];
            if (!node) return;
            const top = node.getBoundingClientRect().top + window.scrollY - offset;
            window.scrollTo({ top, behavior: 'smooth' });
        }""",
        [index, offset],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, default=HERE / "out" / "index.html")
    parser.add_argument("--out", type=Path, default=HERE / "media" / "olap_arena_demo.mp4")
    parser.add_argument("--poster", type=Path, default=HERE / "media" / "olap_arena_demo_poster.png")
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=1000)
    parser.add_argument("--keep-raw", action="store_true", help="keep the intermediate Playwright webm")
    args = parser.parse_args()

    html = args.html.resolve()
    if not html.exists():
        raise SystemExit(f"dashboard not found: {html}\nRun run_demo.sh first.")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg not found on PATH; it is required to encode the video.")
    chrome = find_chrome()

    out_path = args.out.resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    poster_path = args.poster.resolve()
    raw_dir = Path(tempfile.mkdtemp(prefix="olap_arena_video_"))

    with sync_playwright() as p:
        launch_kwargs = {"headless": True}
        if chrome:
            launch_kwargs["executable_path"] = chrome
        browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            viewport={"width": args.width, "height": args.height},
            device_scale_factor=1,
            record_video_dir=str(raw_dir),
            record_video_size={"width": args.width, "height": args.height},
        )
        page = context.new_page()
        page.goto(html.as_uri())
        page.wait_for_load_state("load")
        page.add_style_tag(content="::-webkit-scrollbar{display:none!important;} body{scrollbar-width:none;}")
        page.wait_for_timeout(300)

        # Intro: header, summary stats and timing bars animating.
        page.evaluate("window.scrollTo(0, 0)")
        page.evaluate("animateBars()")
        page.wait_for_timeout(1300)
        page.screenshot(path=str(poster_path))
        page.wait_for_timeout(1700)

        # Each query card: smooth scroll, replay bars, pause for readability.
        for i in range(4):
            scroll_to_card(page, i)
            page.wait_for_timeout(700)
            page.evaluate("animateBars()")
            page.wait_for_timeout(2150)

        # Closing: disclaimer and feature matrix.
        page.evaluate(
            """() => {
                const node = document.querySelector('.matrix');
                if (!node) return;
                const top = node.getBoundingClientRect().top + window.scrollY - 110;
                window.scrollTo({ top, behavior: 'smooth' });
            }"""
        )
        page.wait_for_timeout(3200)

        video = page.video
        context.close()
        raw_path = Path(video.path()) if video else None
        browser.close()

    if raw_path is None or not raw_path.exists():
        raise SystemExit("Playwright did not produce a raw video recording.")

    encode = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(raw_path),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-crf",
            "20",
            "-an",
            str(out_path),
        ],
        capture_output=True,
        text=True,
    )
    if encode.returncode != 0:
        raise SystemExit(f"ffmpeg failed:\n{encode.stderr}")

    if args.keep_raw:
        kept = out_path.with_suffix(".raw.webm")
        shutil.move(str(raw_path), str(kept))
        shutil.rmtree(raw_dir, ignore_errors=True)
        print(f"raw:    {kept}")
    else:
        shutil.rmtree(raw_dir, ignore_errors=True)

    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:stream=width,height,r_frame_rate,codec_name",
            "-of",
            "default=noprint_wrappers=1",
            str(out_path),
        ],
        capture_output=True,
        text=True,
    )
    info = {}
    for line in probe.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k] = v
    print(
        f"video:  {out_path} "
        f"({float(info.get('duration', 0)):.1f}s, {info.get('width', '?')}x{info.get('height', '?')}, "
        f"{info.get('r_frame_rate', '?')} fps, {info.get('codec_name', '?')})"
    )
    print(f"poster: {poster_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
